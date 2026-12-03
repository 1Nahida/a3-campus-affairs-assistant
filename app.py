# -*- coding: utf-8 -*-
"""A3 校园事务咨询助手 —— 带 RAG 与工具调用循环的命令行入口。

流程：
1. 启动读取配置并校验；
2. 用知识库做一次检索，把命中片段注入 system prompt；
3. 调用大模型（带 TOOLS_SCHEMA）；
4. 有 tool_calls 就执行工具、把结果回传，继续下一轮；
5. 没有 tool_calls 就输出最终回答，最多 MAX_TOOL_ROUNDS 轮。

`answer()` 是可被测试/评测复用的核心逻辑，只返回结果不打印；
`ask()` 负责命令行输出与退出码映射。
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

try:
    from common.config import AppConfig, ConfigError, get_config
    from common.llm_client import LLMClient, LLMConfigError, LLMLogError
    from common.service_check import probe_llm_service
    from common.tools import TOOLS_SCHEMA, execute_tool
    from rag.ingest import load_chunks
    from rag.prompt import STAGE_NOTICE, build_system_prompt
    from rag.retriever import Hit, Retriever, render_context
except ModuleNotFoundError as exc:  # 常见于只装了核心依赖、漏装 python-frontmatter
    _PACKAGE_HINTS = {
        "frontmatter": "python-frontmatter",
        "yaml": "PyYAML",
        "dotenv": "python-dotenv",
        "openai": "openai",
        "httpx": "httpx",
    }
    _missing = exc.name or "未知包"
    _hint = _PACKAGE_HINTS.get(_missing, _missing)
    print(
        f"[依赖缺失] 缺少 Python 包：{_missing}（对应 {_hint}）\n"
        "请先安装依赖，再运行：\n"
        "    pip install -r requirements.txt\n"
        f"若刚装过仍报错，请确认当前解释器一致：{sys.executable}",
        file=sys.stderr,
    )
    raise SystemExit(2) from exc

DEFAULT_QUESTION = "学籍证明在哪个窗口办？要几天？"

BASE_DIR = Path(__file__).resolve().parent

# qwen3.5:9b 这类本地 thinking 模型会先生成一大段内部推理，
# 上限 1024 时常被截断在推理阶段，导致正文为空。
# 只对下表中的本地模型生效，不写回配置对象。
LOCAL_OUTPUT_TOKEN_FLOOR = 4096
LOCAL_THINKING_MODELS = ("qwen3.5:9b",)

# 单轮问答最多允许的工具调用轮数，防止模型无限循环。
MAX_TOOL_ROUNDS = 3


class AgentLoopError(RuntimeError):
    """工具循环无法收敛（超过轮数上限或最终回答为空）。"""


class EnvCheckError(RuntimeError):
    """本机模型服务不可用（Ollama 未启动或模型未安装）。"""


_ENV_HINT_SHOWN = False


def _preflight(cfg: AppConfig) -> None:
    """启动前环境防呆，把「跑不起来」变成可执行的修复提示。

    1. 没有 .env：提示用默认配置，并给出复制命令（只提示一次，不阻断）。
    2. 本地 Ollama 未启动 / 模型未拉取：直接抛 EnvCheckError，
       避免把连接错误包装成「模型回答为空」。
    """
    global _ENV_HINT_SHOWN
    if not (BASE_DIR / ".env").is_file() and not _ENV_HINT_SHOWN:
        print(
            "[提示] 未找到 .env，正在使用默认配置（dashscope / qwen4-max）。"
            "未填 Key 时无法调用；请复制 .env.example 为 .env 并填入 Key。",
            file=sys.stderr,
        )
        _ENV_HINT_SHOWN = True

    ready, message = probe_llm_service(
        cfg.llm.provider, cfg.llm.api_base, cfg.llm.model
    )
    if not ready:
        raise EnvCheckError(message)


@dataclass
class AnswerResult:
    """一次问答的结构化结果，供 CLI 打印与评测断言。"""

    answer: str
    rounds: int
    tools_used: list[str] = field(default_factory=list)
    hits: list[Hit] = field(default_factory=list)
    usage: dict[str, int] = field(
        default_factory=lambda: {"prompt": 0, "completion": 0, "total": 0}
    )
    latency_ms: int = 0


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="app.py",
        description="A3 校园事务咨询助手 · RAG + 工具调用入口",
    )
    parser.add_argument(
        "question",
        nargs="?",
        default=None,
        help=f"要提问的内容；不传则使用内置测试问题：{DEFAULT_QUESTION}",
    )
    return parser.parse_args(argv)


def _format_meta(cfg: AppConfig, result: AnswerResult) -> str:
    usage = result.usage
    tokens = (
        f"tokens={usage['prompt']}/{usage['completion']}/{usage['total']}"
        if usage["total"]
        else "tokens=未知"
    )
    deprecated = sum(1 for hit in result.hits if hit.chunk.deprecated)
    return (
        f"[meta] provider={cfg.llm.provider} model={cfg.llm.model} "
        f"rounds={result.rounds} tools={len(result.tools_used)} "
        f"rag_hits={len(result.hits)} deprecated_hits={deprecated} "
        f"{tokens} latency={result.latency_ms}ms"
    )


def _effective_llm_config(cfg: AppConfig):
    """入口层给本地 thinking 模型的输出上限兜底。

    只生成一个新的 LLMConfig 副本，不修改已加载的配置对象，
    且仅对 provider=ollama 且 model 在白名单内的本地模型生效。
    """
    llm = cfg.llm
    if (
        llm.provider == "ollama"
        and llm.model in LOCAL_THINKING_MODELS
        and llm.max_tokens < LOCAL_OUTPUT_TOKEN_FLOOR
    ):
        return dataclasses.replace(llm, max_tokens=LOCAL_OUTPUT_TOKEN_FLOOR)
    return llm


def _retrieve(question: str) -> list[Hit]:
    """检索知识库；解析失败时降级为空命中，不阻断问答。"""
    try:
        chunks = load_chunks()
        return Retriever(chunks).search(question)
    except Exception as exc:  # noqa: BLE001 - 检索失败要能继续走工具
        print(f"[检索警告] 知识库加载失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return []


def _accumulate_usage(total: dict[str, int], usage: Any) -> None:
    if usage is None:
        return
    for key, field_name in (
        ("prompt", "prompt_tokens"),
        ("completion", "completion_tokens"),
        ("total", "total_tokens"),
    ):
        value = getattr(usage, field_name, None)
        if isinstance(value, int):
            total[key] += value


def _assistant_message(message: Any) -> dict[str, Any]:
    """把 SDK 返回的 assistant 消息还原成请求格式，供下一轮回传。"""
    payload: dict[str, Any] = {"role": "assistant", "content": message.content or ""}
    calls: list[dict[str, Any]] = []
    for call in getattr(message, "tool_calls", None) or []:
        function = getattr(call, "function", None)
        calls.append(
            {
                "id": getattr(call, "id", None),
                "type": "function",
                "function": {
                    "name": getattr(function, "name", None),
                    "arguments": getattr(function, "arguments", None) or "{}",
                },
            }
        )
    if calls:
        payload["tool_calls"] = calls
    return payload


def _short(text: str, limit: int = 120) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


async def answer(
    question: str,
    *,
    config: AppConfig | None = None,
    log_dir: str | Path | None = None,
) -> AnswerResult:
    """执行一次完整问答（检索 → 模型 → 工具 → 模型），不打印任何内容。

    参数：
        question : 学生问题。
        config   : 配置对象；不传则用 get_config()，便于测试注入。
        log_dir  : 日志目录覆盖；评测时可指向临时目录，默认项目 logs/。

    失败时抛异常，由调用方决定退出码或记为评测失败。
    """
    cfg = config or get_config()
    cfg.require_ready()
    _preflight(cfg)

    hits = _retrieve(question)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": build_system_prompt(render_context(hits))},
        {"role": "user", "content": question},
    ]

    llm_config = _effective_llm_config(cfg)
    started = time.perf_counter()
    usage_total = {"prompt": 0, "completion": 0, "total": 0}
    rounds = 0
    tools_used: list[str] = []
    answer_text = ""

    async with LLMClient(llm_config, log_dir=log_dir or cfg.log_dir) as client:
        while rounds < MAX_TOOL_ROUNDS:
            response = await client.chat(
                messages,
                tools=TOOLS_SCHEMA,
                tool_choice="auto",
            )
            rounds += 1
            _accumulate_usage(usage_total, getattr(response, "usage", None))

            if not response.choices:
                break
            message = response.choices[0].message
            tool_calls = list(getattr(message, "tool_calls", None) or [])
            if not tool_calls:
                answer_text = (message.content or "").strip()
                break

            # 先把 assistant 的工具请求写回对话，再逐条执行并回传结果。
            messages.append(_assistant_message(message))
            for call in tool_calls:
                name = getattr(call.function, "name", "") or ""
                raw_args = getattr(call.function, "arguments", None) or "{}"
                print(f"[tool] {name}({_short(raw_args)})", file=sys.stderr)
                result = execute_tool(name, raw_args)
                tools_used.append(name)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": getattr(call, "id", None),
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
        else:
            raise AgentLoopError(
                f"工具调用超过 {MAX_TOOL_ROUNDS} 轮上限，未得到最终回答"
            )

    if not answer_text:
        raise AgentLoopError("模型返回了空内容")

    return AnswerResult(
        answer=answer_text,
        rounds=rounds,
        tools_used=tools_used,
        hits=hits,
        usage=usage_total,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


async def ask(question: str) -> int:
    """命令行入口：打印回答与元信息，返回进程退出码。"""
    try:
        cfg = get_config()
        cfg.require_ready()
    except ConfigError as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 2

    try:
        result = await answer(question, config=cfg)
    except EnvCheckError as exc:
        print(f"[环境错误] {exc}", file=sys.stderr)
        print("排查建议：python -m common.env_check", file=sys.stderr)
        return 2
    except LLMConfigError as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 2
    except LLMLogError as exc:
        print(f"[日志错误] {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - 命令行入口统一收敛为退出码
        print(f"[调用失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(result.answer)
    print()
    print(STAGE_NOTICE)
    print(_format_meta(cfg, result), file=sys.stderr)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    question = (args.question or "").strip() or DEFAULT_QUESTION
    return asyncio.run(ask(question))


if __name__ == "__main__":
    sys.exit(main())
