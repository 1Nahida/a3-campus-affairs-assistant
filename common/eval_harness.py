# -*- coding: utf-8 -*-
"""端到端评测 harness：跑真实模型，按关键字判定回答是否合规。

用法：
    python -m common.eval_harness --evalset evalset_public.jsonl
    python -m common.eval_harness --evalset evalset_public.jsonl --json

评测集格式（JSONL，一行一个用例）：
    {
      "id": "TOOL-001",                     # 必填，用例编号
      "question": "ORDER-9999 在哪个窗口？", # 必填，发给助手的问题
      "expected_any": [["未查到", "查不到"]],# 每组至少命中一个关键词
      "forbidden": ["3 号窗口"],             # 回答里不允许出现的词
      "expected_tools": ["query_item_status"],# 至少调用其中一种工具
      "min_rag_hits": 1,                     # 检索命中数下限
      "note": "查无事项必须认怂"              # 备注，不参与判定
    }

判定口径是「关键字 + 检索/工具证据」，不做语义打分：
- 严苛验收里最怕的是编造，所以 forbidden 与「未查到」类关键词优先；
- 需要真实工具调用时用 expected_tools 卡住，防止模型只靠知识库蒙混过关。

退出码：0 全部通过 · 1 存在失败 · 2 评测集/配置错误。
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from app import AnswerResult, answer
from common.config import ConfigError
from common.llm_client import LLMConfigError, LLMLogError

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_EVALSET = BASE_DIR / "evalset_public.jsonl"

# 全角标点归一，避免「08：30」与「08:30」被判成不同关键词。
_TRANSLATE = str.maketrans({"：": ":", "，": ",", "　": " "})
_WHITESPACE_RE = re.compile(r"\s+")


def _normalize(text: str) -> str:
    return _WHITESPACE_RE.sub("", (text or "").lower().translate(_TRANSLATE))


@dataclass(frozen=True)
class EvalCase:
    case_id: str
    question: str
    expected_any: tuple[tuple[str, ...], ...] = ()
    forbidden: tuple[str, ...] = ()
    expected_tools: tuple[str, ...] = ()
    min_rag_hits: int = 0
    note: str = ""

    @classmethod
    def from_dict(cls, raw: Any, line_no: int) -> "EvalCase":
        if not isinstance(raw, dict):
            raise ValueError(f"第 {line_no} 行不是 JSON 对象")
        case_id = str(raw.get("id", "")).strip()
        question = str(raw.get("question", "")).strip()
        if not case_id or not question:
            raise ValueError(f"第 {line_no} 行缺少 id 或 question")

        def _str_tuple(key: str) -> tuple[str, ...]:
            value = raw.get(key) or []
            if isinstance(value, str):
                value = [value]
            return tuple(str(item).strip() for item in value if str(item).strip())

        groups: list[tuple[str, ...]] = []
        for group in raw.get("expected_any") or []:
            if isinstance(group, str):
                group = [group]
            items = tuple(str(item).strip() for item in group if str(item).strip())
            if items:
                groups.append(items)

        return cls(
            case_id=case_id,
            question=question,
            expected_any=tuple(groups),
            forbidden=_str_tuple("forbidden"),
            expected_tools=_str_tuple("expected_tools"),
            min_rag_hits=int(raw.get("min_rag_hits") or 0),
            note=str(raw.get("note", "")).strip(),
        )


@dataclass
class CaseOutcome:
    case: EvalCase
    passed: bool = False
    failures: list[str] = field(default_factory=list)
    error: str | None = None
    rounds: int = 0
    tools_used: tuple[str, ...] = ()
    rag_hits: int = 0
    latency_ms: int = 0


def load_cases(path: str | Path) -> list[EvalCase]:
    """读取 JSONL 评测集；空行与 BOM 会被忽略。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"评测集不存在：{file_path}")

    cases: list[EvalCase] = []
    for line_no, line in enumerate(
        file_path.read_text(encoding="utf-8-sig").splitlines(), start=1
    ):
        line = line.strip()
        if not line:
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"第 {line_no} 行 JSON 解析失败：{exc}") from exc
        cases.append(EvalCase.from_dict(raw, line_no))

    if not cases:
        raise ValueError(f"评测集为空：{file_path}")
    return cases


def judge(case: EvalCase, result: AnswerResult) -> list[str]:
    """返回失败原因列表；空列表表示通过。"""
    failures: list[str] = []
    answer_text = _normalize(result.answer)

    for group in case.expected_any:
        if not any(_normalize(alt) in answer_text for alt in group):
            failures.append("缺少关键词：" + " / ".join(group))

    for word in case.forbidden:
        if _normalize(word) in answer_text:
            failures.append(f"出现禁止内容：{word}")

    if len(result.hits) < case.min_rag_hits:
        failures.append(f"检索命中 {len(result.hits)} 条，低于要求 {case.min_rag_hits}")

    if case.expected_tools:
        used = set(result.tools_used)
        if not used & set(case.expected_tools):
            failures.append(
                "未调用预期工具："
                + " / ".join(case.expected_tools)
                + f"（实际：{', '.join(result.tools_used) or '无'}）"
            )

    return failures


def _load_answerer(module_name: str, func_name: str):
    """按 --module/--func 取回答函数。

    默认（app.answer）直接用已导入的对象，避免重复导入；
    其它模块走 importlib，方便老师用 `--module app --func answer` 的写法，
    或临时指向自己的实现。
    """
    if module_name == "app" and func_name == "answer":
        return answer
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        raise ValueError(f"找不到模块 {module_name}：{exc}") from exc
    func = getattr(module, func_name, None)
    if func is None:
        raise ValueError(f"模块 {module_name} 里没有函数 {func_name}")
    if not callable(func):
        raise ValueError(f"{module_name}.{func_name} 不是可调用对象")
    return func


def _as_result(raw: Any) -> AnswerResult:
    """把回答函数的返回值统一成 AnswerResult。

    约定：返回 AnswerResult 最好；返回字符串也接受，缺的字段按空值处理。
    """
    if isinstance(raw, AnswerResult):
        return raw
    if isinstance(raw, str):
        return AnswerResult(answer=raw)
    text = getattr(raw, "answer", None)
    if isinstance(text, str):
        return AnswerResult(
            answer=text,
            rounds=getattr(raw, "rounds", 0) or 0,
            tools_used=list(getattr(raw, "tools_used", ()) or ()),
            hits=list(getattr(raw, "hits", ()) or ()),
            latency_ms=getattr(raw, "latency_ms", 0) or 0,
        )
    raise TypeError(
        f"{type(raw).__name__} 不能作为回答结果：需要字符串或带 answer 属性的对象"
    )


async def _run_case(case: EvalCase, answerer=None) -> CaseOutcome:
    outcome = CaseOutcome(case=case)
    answerer = answerer or answer
    try:
        raw = answerer(case.question)
        if inspect.isawaitable(raw):
            raw = await raw
        result = _as_result(raw)
    except (ConfigError, LLMConfigError, LLMLogError) as exc:
        outcome.error = f"{type(exc).__name__}: {exc}"
        outcome.failures.append("调用失败：" + outcome.error)
        return outcome
    except Exception as exc:  # noqa: BLE001 - 单条失败不影响后续用例
        outcome.error = f"{type(exc).__name__}: {exc}"
        outcome.failures.append("调用失败：" + outcome.error)
        return outcome

    outcome.rounds = getattr(result, "rounds", 0) or 0
    outcome.tools_used = tuple(getattr(result, "tools_used", ()) or ())
    outcome.rag_hits = len(getattr(result, "hits", ()) or ())
    outcome.latency_ms = getattr(result, "latency_ms", 0) or 0
    outcome.failures = judge(case, result)
    outcome.passed = not outcome.failures
    return outcome


def _print_outcome(outcome: CaseOutcome) -> None:
    mark = "PASS" if outcome.passed else "FAIL"
    detail = (
        f"rounds={outcome.rounds} tools={len(outcome.tools_used)} "
        f"rag_hits={outcome.rag_hits} {outcome.latency_ms / 1000:.1f}s"
    )
    print(f"[{mark}] {outcome.case.case_id} {outcome.case.note or outcome.case.question}")
    print(f"       {detail}")
    for failure in outcome.failures:
        print(f"       - {failure}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="common.eval_harness",
        description="A3 端到端评测 harness（真实模型）",
    )
    parser.add_argument(
        "--evalset",
        default=str(DEFAULT_EVALSET),
        help=f"JSONL 评测集路径，默认 {DEFAULT_EVALSET.name}",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    parser.add_argument(
        "--module",
        default="app",
        help="提供回答函数的模块名，默认 app",
    )
    parser.add_argument(
        "--func",
        default="answer",
        help="回答函数名，默认 answer",
    )
    args = parser.parse_args(argv)

    try:
        answerer = _load_answerer(args.module, args.func)
    except ValueError as exc:
        print(f"[回答函数错误] {exc}", file=sys.stderr)
        return 2

    try:
        cases = load_cases(args.evalset)
    except (OSError, ValueError) as exc:
        print(f"[评测集错误] {exc}", file=sys.stderr)
        return 2

    outcomes: list[CaseOutcome] = []
    for index, case in enumerate(cases, start=1):
        if not args.json:
            print(f"[{index}/{len(cases)}] 运行 {case.case_id}：{case.question}", flush=True)
        outcome = asyncio.run(_run_case(case, answerer))
        outcomes.append(outcome)
        if not args.json:
            _print_outcome(outcome)

    passed = sum(1 for outcome in outcomes if outcome.passed)
    accuracy = passed / len(outcomes) if outcomes else 0.0

    if args.json:
        print(
            json.dumps(
                {
                    "passed": passed,
                    "total": len(outcomes),
                    "accuracy": round(accuracy, 4),
                    "cases": [
                        {
                            "id": outcome.case.case_id,
                            "passed": outcome.passed,
                            "failures": outcome.failures,
                            "rounds": outcome.rounds,
                            "tools_used": list(outcome.tools_used),
                            "rag_hits": outcome.rag_hits,
                            "latency_ms": outcome.latency_ms,
                        }
                        for outcome in outcomes
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"\n总体准确率：{passed}/{len(outcomes)} = {accuracy:.1%}")

    return 0 if passed == len(outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
