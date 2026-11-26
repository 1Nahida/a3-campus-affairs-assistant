# -*- coding: utf-8 -*-
"""A3 校园事务咨询助手 —— 最小命令行入口。

当前阶段：本地模型直连测试。
尚未接入校园知识库与业务工具，输出只用于验证「配置 → 客户端 → 模型」链路，
不作为实际办事依据。
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
import time
from typing import Any, Sequence

from common.config import AppConfig, ConfigError, get_config
from common.llm_client import LLMClient, LLMConfigError, LLMLogError

DEFAULT_QUESTION = "学籍证明在哪个窗口办？要几天？"

# qwen3.5:9b 这类本地 thinking 模型会先生成一大段内部推理，
# 上限 1024 时常被截断在推理阶段，导致正文为空。
# 只对下表中的本地模型生效，不写回配置对象。
LOCAL_OUTPUT_TOKEN_FLOOR = 4096
LOCAL_THINKING_MODELS = ("qwen3.5:9b",)

# 只保留中性约束：不写任何校园业务规则、材料、窗口或时限。
SYSTEM_PROMPT = (
    "你是校园事务咨询助手的基础模型直连测试版。"
    "如果没有可靠依据，请明确说明不确定，不要编造事实，建议向相关窗口核实。"
)

STAGE_NOTICE = "（基础模型直连测试：尚未接入校园知识库和业务工具，回答不作为办事依据）"


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="app.py",
        description="A3 校园事务咨询助手 · 基础模型直连测试入口",
    )
    parser.add_argument(
        "question",
        nargs="?",
        default=None,
        help=f"要提问的内容；不传则使用内置测试问题：{DEFAULT_QUESTION}",
    )
    return parser.parse_args(argv)


def _format_meta(provider: str, model: str, usage: Any, latency_ms: int) -> str:
    if usage is None:
        tokens = "tokens=未知"
    else:
        tokens = (
            f"tokens={usage.prompt_tokens}/{usage.completion_tokens}/{usage.total_tokens}"
        )
    return f"[meta] provider={provider} model={model} {tokens} latency={latency_ms}ms"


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


async def ask(question: str) -> int:
    """跑一次最小对话；返回进程退出码。"""
    try:
        cfg = get_config()
        cfg.require_ready()
    except ConfigError as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 2

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]

    llm_config = _effective_llm_config(cfg)
    started = time.perf_counter()
    try:
        # async with 保证无论成功还是抛异常，客户端都会被关闭。
        async with LLMClient(llm_config, log_dir=cfg.log_dir) as client:
            response = await client.chat(messages)
    except LLMConfigError as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 2
    except LLMLogError as exc:
        print(f"[日志错误] {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - 命令行入口统一收敛为退出码
        print(f"[调用失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    latency_ms = int((time.perf_counter() - started) * 1000)

    answer = ""
    if response.choices:
        answer = (response.choices[0].message.content or "").strip()
    if not answer:
        print("[调用失败] 模型返回了空内容", file=sys.stderr)
        return 1

    print(answer)
    print()
    print(STAGE_NOTICE)
    print(_format_meta(cfg.llm.provider, cfg.llm.model, response.usage, latency_ms), file=sys.stderr)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    question = (args.question or "").strip() or DEFAULT_QUESTION
    return asyncio.run(ask(question))


if __name__ == "__main__":
    sys.exit(main())
