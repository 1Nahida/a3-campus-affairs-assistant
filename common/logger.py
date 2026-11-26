# -*- coding: utf-8 -*-
"""模型调用日志：独立 JSONL 追加模块。

设计约定：
1. 本模块只负责“把一条记录安全地追加到 JSONL 文件”，不读配置、不调用模型、
   不在导入时创建目录或写文件。
2. 记录里不出现真实 API Key，也不出现完整的 messages 内容，只保留摘要与条数。
3. 写入失败不静默：抛 LLMLogError，由调用方决定如何向上暴露。
4. 用模块级锁 + 单次写入整行，避免并发追加时把一行拆成两截。
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

LOG_FILENAME = "llm_calls.jsonl"

_LOCK = threading.Lock()


class LLMLogError(RuntimeError):
    """日志写入失败。"""


def messages_digest(messages: Sequence[dict[str, Any]]) -> str:
    """按约定算法生成 messages 摘要（前 16 位十六进制）。"""
    payload = json.dumps(messages, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _now_iso() -> str:
    """本地时区的 ISO 8601 时间，保留毫秒和时区偏移。"""
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _tokens_dict(usage: Any) -> dict[str, Any] | None:
    """把 SDK 的 usage 对象转成只含三个计数的字典；没有 usage 时返回 None。"""
    if usage is None:
        return None
    return {
        "prompt_tokens": getattr(usage, "prompt_tokens", None),
        "completion_tokens": getattr(usage, "completion_tokens", None),
        "total_tokens": getattr(usage, "total_tokens", None),
    }


def _resolve_log_path(log_dir: str | Path | None, log_path: str | Path | None) -> Path:
    if log_path is not None:
        return Path(log_path)
    if log_dir is None:
        # 兜底：项目根目录下的 logs/（与 common/ 平级）。
        log_dir = Path(__file__).resolve().parent.parent / "logs"
    return Path(log_dir) / LOG_FILENAME


def append_llm_call_log(
    *,
    provider: str,
    model: str,
    messages: Sequence[dict[str, Any]],
    latency_ms: int,
    tool_calls: int | None = None,
    usage: Any = None,
    ok: bool = True,
    error: str | None = None,
    log_dir: str | Path | None = None,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """追加一条调用记录，返回实际写入的字典（便于测试断言）。

    参数：
        provider/model   : 服务商与模型名，来自配置。
        messages         : 发给模型的原始消息列表，仅用于算摘要与条数。
        latency_ms       : 本次请求耗时（毫秒），成功与失败都传。
        tool_calls       : 工具调用数量；本轮不做工具循环，没有就是 0 或 None。
        usage            : SDK 返回的 usage 对象；失败时为 None。
        ok / error       : 请求是否成功、失败时的错误摘要。
        log_dir/log_path : 日志目录（默认项目 logs/）或完整文件路径。

    失败时抛 LLMLogError，不吞异常。
    """
    path = _resolve_log_path(log_dir, log_path)
    record = {
        "time": _now_iso(),
        "provider": provider,
        "model": model,
        "messages_digest": messages_digest(messages),
        "n_messages": len(messages),
        "tool_calls": tool_calls,
        "tokens": _tokens_dict(usage),
        "latency_ms": int(latency_ms),
        "ok": bool(ok),
        "error": error,
    }

    line = json.dumps(record, ensure_ascii=False) + "\n"
    try:
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
    except OSError as exc:  # noqa: PERF203 - 只在异常分支处理
        raise LLMLogError(f"写入调用日志失败：{path}：{exc}") from exc

    return record
