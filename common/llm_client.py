# -*- coding: utf-8 -*-
"""本地模型最小调用客户端（OpenAI 兼容）。

设计约定：
1. 构造时只保存配置，不创建网络客户端、不发请求；导入模块也没有副作用。
2. 所有请求走 OpenAI 兼容协议，默认指向本地 Ollama 的 /v1。
3. 只做一次非流式对话；工具循环由调用方（app.py）负责，
   这里只透传 tools / tool_choice 并回传原始响应。
4. 每次成功或失败都尝试写一条 JSONL 调用日志；日志写失败不能静默吞掉，
   也不能掩盖模型请求本身的异常。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Sequence

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletion

from .config import LLMConfig
from .logger import LLMLogError, append_llm_call_log

DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_MAX_RETRIES = 0

# 本地 Ollama 不校验 Key，但 OpenAI SDK 要求 api_key 非空，构造时用占位值。
_OLLAMA_PLACEHOLDER_KEY = "ollama"

_ERROR_TEXT_LIMIT = 500


class LLMConfigError(RuntimeError):
    """配置不足以发起请求（例如云端服务商缺少 Key）。"""


class LLMClientClosedError(RuntimeError):
    """客户端已关闭后再次调用。"""


def _describe_tool_calls(response: ChatCompletion) -> list[dict[str, Any]] | None:
    """提取模型请求的真实工具调用（id / name / arguments），用于日志与评测。"""
    try:
        message = response.choices[0].message
    except (AttributeError, IndexError, TypeError):
        return None
    calls = getattr(message, "tool_calls", None) or []
    details: list[dict[str, Any]] = []
    for call in calls:
        function = getattr(call, "function", None)
        details.append(
            {
                "id": getattr(call, "id", None),
                "name": getattr(function, "name", None),
                "arguments": getattr(function, "arguments", None),
            }
        )
    return details


def _short_error(exc: BaseException | None) -> str | None:
    if exc is None:
        return None
    text = f"{type(exc).__name__}: {exc}"
    if len(text) > _ERROR_TEXT_LIMIT:
        text = text[:_ERROR_TEXT_LIMIT] + "…"
    return text


class LLMClient:
    """一次性非流式对话客户端。

    用法：
        config = get_config().llm
        async with LLMClient(config) as client:
            resp = await client.chat([{"role": "user", "content": "你好"}])
    """

    def __init__(
        self,
        config: LLMConfig,
        *,
        log_dir: str | Path | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        self._config = config
        self._log_dir = log_dir
        self._timeout = float(timeout)
        self._max_retries = int(max_retries)
        self._client: AsyncOpenAI | None = None
        self._closed = False

    # ---- 只读属性，便于测试与日志核对 --------------------------------

    @property
    def provider(self) -> str:
        return self._config.provider

    @property
    def model(self) -> str:
        return self._config.model

    @property
    def closed(self) -> bool:
        return self._closed

    # ---- 内部工具 ----------------------------------------------------

    def _resolve_api_key(self) -> str:
        """决定本次请求实际使用的 Key。

        - 配置里已有 Key：直接用。
        - Ollama 这类 key_required=False 的服务商：允许空 Key，用占位值；
          只影响 SDK 构造，不写回配置。
        - 云端服务商缺 Key：请求前明确报错，绝不使用占位值。
        """
        if self._config.api_key:
            return self._config.api_key
        if self._config.key_required:
            raise LLMConfigError(
                f"未设置 {self._config.key_env}，无法调用 {self._config.provider}"
            )
        return _OLLAMA_PLACEHOLDER_KEY

    def _ensure_client(self) -> AsyncOpenAI:
        if self._closed:
            raise LLMClientClosedError("LLMClient 已关闭，不能继续调用")
        if self._client is None:
            self._client = AsyncOpenAI(
                api_key=self._resolve_api_key(),
                base_url=self._config.api_base,
                timeout=self._timeout,
                max_retries=self._max_retries,
            )
        return self._client

    # ---- 对外接口 ----------------------------------------------------

    async def chat(
        self,
        messages: Sequence[dict[str, Any]],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
    ) -> ChatCompletion:
        """发送一次非流式对话，返回 SDK 原始 ChatCompletion 对象。

        tools / tool_choice 只在调用方显式传入时透传，
        不传就是纯对话请求，保持与第一阶段的兼容。
        """
        started = time.perf_counter()
        failure: BaseException | None = None
        response: ChatCompletion | None = None

        request: dict[str, Any] = {
            "model": self._config.model,
            "messages": list(messages),
            "temperature": self._config.temperature,
            "max_tokens": self._config.max_tokens,
        }
        if tools:
            request["tools"] = list(tools)
        if tool_choice:
            request["tool_choice"] = tool_choice

        try:
            client = self._ensure_client()
            response = await client.chat.completions.create(**request)
            return response
        except BaseException as exc:  # noqa: BLE001 - 失败要记日志，原异常照常抛出
            failure = exc
            raise
        finally:
            latency_ms = int((time.perf_counter() - started) * 1000)
            usage = getattr(response, "usage", None) if response is not None else None
            tool_calls = _describe_tool_calls(response) if response is not None else None
            try:
                append_llm_call_log(
                    provider=self._config.provider,
                    model=self._config.model,
                    messages=messages,
                    latency_ms=latency_ms,
                    tool_calls=tool_calls,
                    usage=usage,
                    ok=failure is None,
                    error=_short_error(failure),
                    log_dir=self._log_dir,
                )
            except LLMLogError as log_exc:
                if failure is None:
                    # 模型调用成功但日志没写进去：明确抛出，不假装成功。
                    raise LLMLogError(
                        f"模型调用已成功，但本次调用日志写入失败：{log_exc}"
                    ) from log_exc
                # 已经要抛模型异常：把日志失败挂到原异常上，不掩盖原异常。
                failure.add_note(f"另外，本次调用日志写入失败：{log_exc}")

    async def aclose(self) -> None:
        """关闭底层 HTTP 客户端；可重复调用。"""
        if self._client is not None:
            await self._client.close()
            self._client = None
        self._closed = True

    async def __aenter__(self) -> "LLMClient":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()
