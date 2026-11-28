# -*- coding: utf-8 -*-
"""A3 离线评测：工具行为、日志留痕、RAG 检索边界。

不依赖大模型，可重复运行：
    ./.conda/bin/python -m eval.run_eval
    ./.conda/bin/python -m eval.run_eval --json

覆盖的验收点：
1. ORDER-9999 必须返回「未查到」，不得用相似事项顶替；
2. ITEM-0016 识别为已废止并提示以 2026 版为准；
3. 每次工具调用都写 tool_call 日志，含 tool_name 与 tool_args；
4. 模型层日志能记录真实 tool_calls（id / name / arguments）；
5. 问到 2025 版能命中废弃片段并在上下文里提示；
6. 知识库外的问题检索为空（认怂，不硬凑依据）；
7. facility 片段固定召回，窗口类问题有依据。
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from common import llm_client, tools
from common.logger import append_tool_call_log
from rag.ingest import load_chunks
from rag.retriever import Retriever, render_context
from rag.schema import Chunk

BASE_DIR = Path(__file__).resolve().parent.parent

# 评测日志写到临时目录，避免污染项目 logs/ 与干扰真人日志统计。
LOG_DIR = Path(tempfile.mkdtemp(prefix="a3_eval_logs_"))
tools.LOG_DIR = LOG_DIR
TOOL_CALL_COUNT = 0

_chunks_cache: list[Chunk] | None = None
_retriever_cache: Retriever | None = None


def _call_tool(name: str, arguments: Any) -> dict[str, Any]:
    global TOOL_CALL_COUNT
    TOOL_CALL_COUNT += 1
    return tools.execute_tool(name, arguments)


def _chunks() -> list[Chunk]:
    global _chunks_cache
    if _chunks_cache is None:
        _chunks_cache = load_chunks()
    return _chunks_cache


def _retriever() -> Retriever:
    global _retriever_cache
    if _retriever_cache is None:
        _retriever_cache = Retriever(_chunks())
    return _retriever_cache


# --------------------------------------------------------------------------
# 工具用例
# --------------------------------------------------------------------------


def case_item_0001() -> None:
    result = _call_tool("query_item_status", '{"item_id":"ITEM-0001"}')
    assert result["ok"] is True, result
    assert result["status"] == "active", result
    assert "3 号窗口" in result["location"], result
    assert "3个工作日" in result["processing_time"], result


def case_order_9999() -> None:
    result = _call_tool("query_item_status", '{"item_id":"ORDER-9999"}')
    assert result["ok"] is False, result
    assert result["status"] == "not_found", result
    assert "未查到" in result["message"], result
    assert "location" not in result, "不得用相似事项顶替未找到的编号"


def case_deprecated_item() -> None:
    result = _call_tool("query_item_status", '{"item_id":"ITEM-0016"}')
    assert result["ok"] is True, result
    assert result["status"] == "deprecated", result
    assert "2026" in result["message"], result


def case_unknown_status_item() -> None:
    result = _call_tool("query_item_status", '{"item_id":"ITEM-0022"}')
    assert result["status"] == "unknown", result
    assert "无法确认" in result["message"], result


def case_check_material_list() -> None:
    intl = _call_tool(
        "check_material_list", '{"item_id":"ITEM-0001","student_type":"留学生"}'
    )
    assert intl["ok"] is True and intl["total"] == 4, intl
    names = [m["name"] for m in intl["materials"]]
    assert "护照复印件" in names and "在读证明英文版" in names, names

    alias = _call_tool(
        "check_material_list", '{"item_id":"ITEM-0001","student_type":"international"}'
    )
    assert alias["student_type"] == "留学生", alias

    none = _call_tool(
        "check_material_list", '{"item_id":"ITEM-0022","student_type":"本科"}'
    )
    assert none["ok"] is False and none["status"] == "no_material", none

    bad = _call_tool(
        "check_material_list", '{"item_id":"ITEM-0001","student_type":"博士生"}'
    )
    assert bad["status"] == "invalid", bad


def case_office_lookup() -> None:
    by_window = _call_tool("get_office_time", '{"location_name":"3号窗口"}')
    assert by_window["ok"] is True and by_window["office"] == "教务处", by_window
    assert "13:30-17:00" in by_window["hours"], by_window

    by_alias = _call_tool("get_office_time", '{"location_name":"资助中心"}')
    assert by_alias["office"] == "学生资助管理中心", by_alias

    missing = _call_tool("get_office_time", '{"location_name":"火星办公室"}')
    assert missing["ok"] is False and missing["status"] == "not_found", missing
    assert "未查到" in missing["message"], missing


def case_submit_pre_review() -> None:
    args = {"item_id": "ITEM-0001", "materials": "学生证原件、身份证原件"}
    first = _call_tool("submit_pre_review", json.dumps(args, ensure_ascii=False))
    assert first["ok"] is True and first["pre_id"].startswith("PRE-"), first
    assert "以窗口受理为准" in first["message"], first

    second = _call_tool("submit_pre_review", json.dumps(args, ensure_ascii=False))
    assert second["duplicate"] is True and second["pre_id"] == first["pre_id"], second

    empty = _call_tool(
        "submit_pre_review", '{"item_id":"ITEM-0001","materials":""}'
    )
    assert empty["ok"] is False, empty

    deprecated = _call_tool(
        "submit_pre_review", '{"item_id":"ITEM-0016","materials":"学生证复印件"}'
    )
    assert deprecated["ok"] is False and deprecated["status"] == "deprecated", deprecated


def case_tool_errors() -> None:
    unknown = _call_tool("unknown_tool", '{"x":1}')
    assert unknown["ok"] is False and "未知工具" in unknown["message"], unknown

    bad_json = _call_tool("query_item_status", "not-json")
    assert bad_json["ok"] is False and "JSON" in bad_json["message"], bad_json


def case_tool_logs() -> None:
    """必须在所有工具用例之后运行：核对调用次数与日志条数一致。"""
    log_file = LOG_DIR / "llm_calls.jsonl"
    assert log_file.exists(), "工具调用没有生成日志文件"
    records = [
        json.loads(line)
        for line in log_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(records) == TOOL_CALL_COUNT, (
        f"日志条数 {len(records)} 与工具调用次数 {TOOL_CALL_COUNT} 不一致"
    )
    for record in records:
        assert record["type"] == "tool_call", record
        assert record["tool_name"], record
        assert isinstance(record["tool_args"], dict), record

    names = {record["tool_name"] for record in records}
    assert {"query_item_status", "get_office_time", "submit_pre_review"} <= names, names
    not_found = [
        record
        for record in records
        if record["tool_name"] == "query_item_status"
        and record["tool_args"].get("item_id") == "ORDER-9999"
    ]
    assert not_found and not_found[0]["ok"] is False, "ORDER-9999 调用未留痕"


# --------------------------------------------------------------------------
# RAG 用例
# --------------------------------------------------------------------------


def case_chunk_metadata() -> None:
    chunks = _chunks()
    assert len(chunks) >= 50, f"切分数量异常：{len(chunks)}"

    facility = [chunk for chunk in chunks if chunk.doc_type == "facility"]
    assert facility and all("07_" in chunk.source for chunk in facility)

    deprecated = [chunk for chunk in chunks if chunk.deprecated]
    assert deprecated and all("2025" in chunk.source for chunk in deprecated)

    active = [chunk for chunk in chunks if chunk.source.startswith("01_")]
    assert active and all(not chunk.deprecated for chunk in active)


def case_deprecated_retrieval() -> None:
    hits = _retriever().search("2025版学籍证明要几天")
    assert any(hit.chunk.deprecated for hit in hits), "未命中 2025 废止片段"
    context = render_context(hits)
    assert "已废止" in context and "2026 版" in context, context[:200]


def case_no_basis() -> None:
    assert _retriever().search("今天食堂有什么菜") == []
    assert _retriever().search("火星基地通行证怎么办理") == []


def case_facility_recall() -> None:
    hits = _retriever().search("校医院在哪个窗口")
    facility_hits = [hit for hit in hits if hit.chunk.doc_type == "facility"]
    assert facility_hits, "facility 片段未被召回"
    assert any(
        "校医院" in hit.chunk.text and "13 号" in hit.chunk.text for hit in facility_hits
    ), "窗口分布表未包含校医院 13 号窗口"


# --------------------------------------------------------------------------
# 模型日志用例
# --------------------------------------------------------------------------


def case_llm_tool_call_logging() -> None:
    fake_response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    tool_calls=[
                        SimpleNamespace(
                            id="call_eval_1",
                            function=SimpleNamespace(
                                name="query_item_status",
                                arguments='{"item_id":"ITEM-0001"}',
                            ),
                        )
                    ]
                )
            )
        ]
    )
    details = llm_client._describe_tool_calls(fake_response)
    assert details == [
        {
            "id": "call_eval_1",
            "name": "query_item_status",
            "arguments": '{"item_id":"ITEM-0001"}',
        }
    ], details

    record = llm_client.append_llm_call_log(
        provider="eval",
        model="fake-model",
        messages=[{"role": "user", "content": "评测"}],
        latency_ms=1,
        tool_calls=details,
        ok=True,
        log_path=LOG_DIR / "llm_only.jsonl",
    )
    assert record["tool_calls"][0]["arguments"] == '{"item_id":"ITEM-0001"}'
    assert record["tool_call_count"] == 1, record


def case_log_redaction() -> None:
    """日志不得出现 API Key：错误文本与工具入参都要脱敏。"""
    record = llm_client.append_llm_call_log(
        provider="eval",
        model="fake-model",
        messages=[{"role": "user", "content": "评测"}],
        latency_ms=1,
        ok=False,
        error="auth failed with sk-abc123456789",
        log_path=LOG_DIR / "redact.jsonl",
    )
    dumped = json.dumps(record, ensure_ascii=False)
    assert "sk-abc123456789" not in dumped, dumped
    assert "[REDACTED]" in dumped, dumped

    tool_record = append_tool_call_log(
        tool_name="demo",
        tool_args={"api_key": "sk-should-not-leak", "item_id": "ITEM-0001"},
        latency_ms=1,
        ok=True,
        log_path=LOG_DIR / "redact.jsonl",
    )
    assert tool_record["tool_args"]["api_key"] == "[REDACTED]", tool_record


@dataclass
class CaseResult:
    name: str
    ok: bool
    detail: str


CASES: list[tuple[str, Callable[[], None]]] = [
    ("工具：ITEM-0001 返回 3 号窗口 / 3 个工作日", case_item_0001),
    ("工具：ORDER-9999 返回未查到且不顶替", case_order_9999),
    ("工具：ITEM-0016 识别为已废止并提示 2026 版", case_deprecated_item),
    ("工具：ITEM-0022 状态缺失不默认在用", case_unknown_status_item),
    ("工具：材料清单按学生类型区分且不顶替", case_check_material_list),
    ("工具：办公时间按部门 / 窗口 / 别名查询", case_office_lookup),
    ("工具：预审去重、空材料与废止拒收", case_submit_pre_review),
    ("工具：未知工具与非法 JSON 返回结构化错误", case_tool_errors),
    ("日志：每次工具调用都记录 tool_name / tool_args", case_tool_logs),
    ("RAG：Chunk 元数据（facility / deprecated）切分正确", case_chunk_metadata),
    ("RAG：命中 2025 废止片段并给出换版提示", case_deprecated_retrieval),
    ("RAG：知识库外问题检索为空", case_no_basis),
    ("RAG：窗口类问题固定召回 facility 片段", case_facility_recall),
    ("日志：模型层记录真实 tool_calls 及参数", case_llm_tool_call_logging),
    ("日志：API Key 不会落盘（自动脱敏）", case_log_redaction),
]


def run() -> list[CaseResult]:
    results: list[CaseResult] = []
    for name, case in CASES:
        try:
            case()
            results.append(CaseResult(name=name, ok=True, detail=""))
        except AssertionError as exc:
            results.append(CaseResult(name=name, ok=False, detail=str(exc) or "断言失败"))
        except Exception as exc:  # noqa: BLE001 - 单条用例失败不影响其他用例
            results.append(
                CaseResult(name=name, ok=False, detail=f"{type(exc).__name__}: {exc}")
            )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eval.run_eval", description="A3 离线评测")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args(argv)

    results = run()
    passed = sum(1 for result in results if result.ok)

    if args.json:
        print(
            json.dumps(
                {
                    "passed": passed,
                    "total": len(results),
                    "tool_calls": TOOL_CALL_COUNT,
                    "log_dir": str(LOG_DIR),
                    "cases": [
                        {"name": r.name, "ok": r.ok, "detail": r.detail} for r in results
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for result in results:
            mark = "PASS" if result.ok else "FAIL"
            suffix = "" if result.ok else f" — {result.detail}"
            print(f"[{mark}] {result.name}{suffix}")
        print(f"\n通过 {passed}/{len(results)} · 工具调用 {TOOL_CALL_COUNT} 次 · 日志目录 {LOG_DIR}")

    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
