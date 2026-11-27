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
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

LOG_FILENAME = "llm_calls.jsonl"

_LOCK = threading.Lock()

# 兜底脱敏：即使错误信息或工具入参里出现 Key / Bearer 头，也不能落盘。
_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_\-]{6,}|Bearer\s+[A-Za-z0-9._\-]{6,})")
_SENSITIVE_KEYS = frozenset(
    {"api_key", "apikey", "authorization", "secret", "password", "token"}
)


class LLMLogError(RuntimeError):
    """日志写入失败。"""


def _redact_text(value: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", value)


def _redact(value: Any) -> Any:
    """递归脱敏：敏感键整值替换，字符串里的 sk-xxx / Bearer 打码。"""
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in _SENSITIVE_KEYS:
                redacted[key] = "[REDACTED]"
            else:
                redacted[key] = _redact(item)
        return redacted
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value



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


def _append_record(
    record: dict[str, Any],
    log_dir: str | Path | None,
    log_path: str | Path | None,
) -> None:
    """把一条记录整行追加到 JSONL；失败抛 LLMLogError。"""
    path = _resolve_log_path(log_dir, log_path)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    try:
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
    except OSError as exc:  # noqa: PERF203 - 只在异常分支处理
        raise LLMLogError(f"写入调用日志失败：{path}：{exc}") from exc


def append_llm_call_log(
    *,
    provider: str,
    model: str,
    messages: Sequence[dict[str, Any]],
    latency_ms: int,
    tool_calls: Sequence[dict[str, Any]] | None = None,
    usage: Any = None,
    ok: bool = True,
    error: str | None = None,
    log_dir: str | Path | None = None,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """追加一条调用记录，返回实际写入的字典（便于测试断言）。

    参数：
        provider/model   : 服务商与模型名，来自配置。
        messages         : 发给模型的原始消息列表，仅用于算摘要与条数；
                           正文不落盘，避免把学生信息或 Key 写进日志。
        latency_ms       : 本次请求耗时（毫秒），成功与失败都传。
        tool_calls       : 模型请求的真实工具调用列表，每项含
                           id / name / arguments；没有就是空列表。
        usage            : SDK 返回的 usage 对象；失败时为 None。
        ok / error       : 请求是否成功、失败时的错误摘要（自动脱敏）。
        log_dir/log_path : 日志目录（默认项目 logs/）或完整文件路径。

    失败时抛 LLMLogError，不吞异常。
    """
    calls = _redact(list(tool_calls)) if tool_calls else []
    record = {
        "type": "llm_call",
        "time": _now_iso(),
        "provider": provider,
        "model": model,
        "messages_digest": messages_digest(messages),
        "n_messages": len(messages),
        # 验收要求能直接看到真实的 {"tool_calls": [...]}；
        # 数量单独放 tool_call_count，避免下游把数组当计数用。
        "tool_calls": calls,
        "tool_call_count": len(calls),
        "tokens": _tokens_dict(usage),
        "latency_ms": int(latency_ms),
        "ok": bool(ok),
        "error": _redact_text(error) if error else None,
    }
    _append_record(record, log_dir, log_path)
    return record


def append_tool_call_log(
    *,
    tool_name: str,
    tool_args: dict[str, Any] | None,
    latency_ms: int,
    ok: bool = True,
    result_summary: str | None = None,
    error: str | None = None,
    log_dir: str | Path | None = None,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    """追加一条工具调用记录（tool_name + tool_args + 结果摘要）。

    与模型调用写同一个 JSONL，用 `type` 字段区分；
    入参与结果摘要会做脱敏处理，避免 Key / 敏感字段落盘。
    """
    record = {
        "type": "tool_call",
        "time": _now_iso(),
        "tool_name": tool_name,
        "tool_args": _redact(tool_args or {}),
        "latency_ms": int(latency_ms),
        "ok": bool(ok),
        "result_summary": _redact_text(result_summary) if result_summary else None,
        "error": _redact_text(error) if error else None,
    }
    _append_record(record, log_dir, log_path)
    return record
