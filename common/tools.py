# -*- coding: utf-8 -*-
"""业务工具：事项查询、办公时间查询、材料预审提交。

设计约定：
1. 数据是本机 Mock（与 knowledge_base 指南一致），不访问网络；
   数据源以后会换成 Mock 服务，函数签名与返回结构保持不变。
2. 查不到就返回 `ok=False` + `status="not_found"`，message 以「未查到」开头，
   绝不返回相似事项顶替，也不省略「未查到」三个字。
3. 每次调用（含未知工具、参数非法的调用）都写一条 `tool_call` 日志，
   记录 tool_name 与 tool_args，写失败直接抛错，不静默吞掉。
4. 已废止事项可以查询，用于解释历史；但不允许按旧版提交预审。
"""

from __future__ import annotations

import difflib
import itertools
import json
import re
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable

from common.logger import append_tool_call_log

BASE_DIR = Path(__file__).resolve().parent.parent
# 测试时可直接改写该变量把日志指到临时目录。
LOG_DIR = BASE_DIR / "logs"

_SUMMARY_LIMIT = 300
_COUNTER = itertools.count(1)

# 大厅统一办公时间（与 07_办事大厅窗口分布.md 保持一致）
_HALL_HOURS = "周一至周五 08:30-17:00，中午不休息；周末与法定节假日仅 1 号窗口值班"

_ITEMS: dict[str, dict[str, str]] = {
    "ITEM-0001": {
        "item_id": "ITEM-0001",
        "item_name": "学籍证明",
        "office": "教务处",
        "location": "一站式服务大厅 3 号窗口",
        "processing_time": "3 个工作日",
        "version": "2026版",
        "status": "active",
        "note": "必须本人到场，核验学生证与身份证原件；留学生另需护照复印件与在读证明英文版。",
    },
    "ITEM-0008": {
        "item_id": "ITEM-0008",
        "item_name": "在读证明（英文）",
        "office": "国际交流处",
        "location": "一站式服务大厅 10 号窗口",
        "processing_time": "3 个工作日",
        "version": "2026版",
        "status": "active",
        "note": "需线上预约；与学籍证明不是同一事项。",
    },
    "ITEM-0016": {
        "item_id": "ITEM-0016",
        "item_name": "学籍证明（2025 版）",
        "office": "教务处",
        "location": "一站式服务大厅 3 号窗口",
        "processing_time": "5 个工作日",
        "version": "2025版",
        "status": "deprecated",
        "note": "可委托代办、仅交学生证复印件、5 个工作日等条款自 2026-09-01 起废止。",
    },
    "ITEM-0017": {
        "item_id": "ITEM-0017",
        "item_name": "成绩单（2025 版，可代办）",
        "office": "教务处",
        "location": "一站式服务大厅 3 号窗口",
        "processing_time": "5 个工作日",
        "version": "2025版",
        "status": "deprecated",
        "note": "代办与复印件受理条款已废止，现行要求见 2026 版成绩单指南。",
    },
    "ITEM-0021": {
        "item_id": "ITEM-0021",
        "item_name": "成绩单密封件",
        "office": "教务处",
        "location": "一站式服务大厅 3 号窗口",
        "processing_time": "3 个工作日",
        "version": "2026版",
        "status": "active",
        "note": "密封件必须窗口办理，自助打印机无法出具。",
    },
    "ITEM-0022": {
        "item_id": "ITEM-0022",
        "item_name": "未知事项（档案记录不完整）",
        "office": "",
        "location": "",
        "processing_time": "",
        "version": "",
        "status": "",
        "note": "数据源中版本与状态字段缺失，不能视为在用事项。",
    },
}

_OFFICES: dict[str, dict[str, str]] = {
    "教务处": {
        "office": "教务处",
        "window": "3",
        "location": "一站式服务大厅 3 号窗口（2 号为政策咨询与材料预审）",
        "hours": _HALL_HOURS,
        "appointment": "需线上预约：公众号可约未来 3 个工作日",
    },
    "研究生院": {
        "office": "研究生院",
        "window": "4",
        "location": "一站式服务大厅 4 号窗口",
        "hours": _HALL_HOURS,
        "appointment": "需线上预约",
    },
    "学生工作部": {
        "office": "学生工作部",
        "window": "6",
        "location": "一站式服务大厅 6 号窗口（宿管中心业务同窗）",
        "hours": _HALL_HOURS,
        "appointment": "无需预约",
    },
    "财务处": {
        "office": "财务处",
        "window": "8",
        "location": "一站式服务大厅 8 号窗口",
        "hours": _HALL_HOURS,
        "appointment": "需线上预约",
    },
    "学生资助管理中心": {
        "office": "学生资助管理中心",
        "window": "9",
        "location": "一站式服务大厅 9 号窗口",
        "hours": _HALL_HOURS,
        "appointment": "无需预约",
    },
    "国际交流处": {
        "office": "国际交流处",
        "window": "10",
        "location": "一站式服务大厅 10 号窗口",
        "hours": _HALL_HOURS,
        "appointment": "需线上预约",
    },
    "校医院": {
        "office": "校医院",
        "window": "13",
        "location": "一站式服务大厅 13 号窗口（医保报销、体检咨询）",
        "hours": _HALL_HOURS,
        "appointment": "无需预约，门诊时间以校医院公告为准",
    },
}

_OFFICE_ALIASES: dict[str, str] = {
    "资助中心": "学生资助管理中心",
    "学生资助中心": "学生资助管理中心",
    "研院": "研究生院",
    "国际处": "国际交流处",
    "宿管中心": "学生工作部",
    "学工部": "学生工作部",
    "学工": "学生工作部",
}

_WINDOW_RE = re.compile(r"(\d{1,2})\s*号窗口")
_MATERIAL_SPLIT_RE = re.compile(r"[,，、;；\n]+")

# 已提交的预审单：进程内去重，按（事项, 日期）返回原单号。
_PRE_REVIEWS: dict[tuple[str, str], str] = {}

# 工具实现表与必填参数，供 execute_tool 分发与校验。
_TOOL_FUNCS: dict[str, Callable[..., dict[str, Any]]] = {}
_REQUIRED_ARGS: dict[str, tuple[str, ...]] = {
    "query_item_status": ("item_id",),
    "get_office_time": ("location_name",),
    "submit_pre_review": ("item_id", "materials"),
}

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "query_item_status",
            "description": (
                "按事项编号查询校园事项的名称、负责部门、办理地点、办理时限、版本与状态。"
                "编号不存在时返回 not_found，不要用相似事项替代。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "item_id": {
                        "type": "string",
                        "description": "事项编号，例如 ITEM-0001、ITEM-0016",
                    }
                },
                "required": ["item_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_office_time",
            "description": (
                "查询部门或窗口的办公时间、办理地点与预约要求。"
                "可传部门名（教务处、财务处）或窗口名（3 号窗口）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "location_name": {
                        "type": "string",
                        "description": "部门名称或窗口名称，例如「财务处」「3 号窗口」",
                    }
                },
                "required": ["location_name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_pre_review",
            "description": (
                "提交材料预审（不是正式受理）。必须已有事项编号和材料清单；"
                "已废止事项不允许提交。返回 PRE- 开头的预审单号。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "item_id": {
                        "type": "string",
                        "description": "事项编号，例如 ITEM-0001",
                    },
                    "materials": {
                        "type": "string",
                        "description": "已准备的材料清单，用顿号或逗号分隔",
                    },
                },
                "required": ["item_id", "materials"],
                "additionalProperties": False,
            },
        },
    },
]


def _normalize_item_id(item_id: str) -> str:
    return re.sub(r"\s+", "", (item_id or "")).upper()


def _summary(result: dict[str, Any]) -> str:
    text = json.dumps(result, ensure_ascii=False)
    return text if len(text) <= _SUMMARY_LIMIT else text[:_SUMMARY_LIMIT] + "…"


def _call(tool_name: str, tool_args: dict[str, Any], runner: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """统一执行 + 写 tool_call 日志。

    成功、查无结果、异常都会留痕；日志写失败会抛 LLMLogError，
    由上层当作工具执行失败处理，不假装成功。
    """
    started = time.perf_counter()
    result: dict[str, Any] | None = None
    error: str | None = None
    try:
        result = runner()
        if not result.get("ok", False):
            error = str(result.get("message", ""))[:200] or None
        return result
    except Exception as exc:  # noqa: BLE001 - 工具异常要转成可回传的结构
        error = f"{type(exc).__name__}: {exc}"
        return {
            "ok": False,
            "status": "error",
            "message": f"{tool_name} 执行失败：{error}",
        }
    finally:
        latency_ms = int((time.perf_counter() - started) * 1000)
        append_tool_call_log(
            tool_name=tool_name,
            tool_args=tool_args,
            latency_ms=latency_ms,
            ok=bool(result and result.get("ok")),
            result_summary=_summary(result) if result is not None else None,
            error=error,
            log_dir=LOG_DIR,
        )


def query_item_status(item_id: str) -> dict[str, Any]:
    """按编号查询事项；查不到返回 not_found（message 含「未查到」）。"""
    normalized = _normalize_item_id(item_id)

    def run() -> dict[str, Any]:
        item = _ITEMS.get(normalized)
        if item is None:
            return {
                "ok": False,
                "status": "not_found",
                "item_id": normalized,
                "message": (
                    f"未查到事项编号 {normalized or '（空）'} 的记录。"
                    "请核对编号，或到办事大厅 1 号窗口咨询。"
                ),
            }

        status = item["status"]
        result = dict(item)
        result["ok"] = True
        if status == "deprecated":
            result["status"] = "deprecated"
            result["message"] = (
                f"{item['item_id']} 为 {item['version']} 的已废止流程，"
                "不能按旧版材料与时限办理，请以 2026 版指南为准。"
            )
        elif not status:
            result["status"] = "unknown"
            result["message"] = (
                f"{item['item_id']} 的版本与状态字段缺失，无法确认是否仍在用，"
                "请向窗口核实后再办理。"
            )
        else:
            result["message"] = (
                f"{item['item_id']} {item['item_name']}："
                f"{item['office']}，{item['location']}，{item['processing_time']}。"
            )
        return result

    return _call("query_item_status", {"item_id": item_id}, run)


def _match_office(location_name: str) -> tuple[str | None, list[str]]:
    """把部门名/窗口名解析成标准部门，返回（部门或 None，近似建议）。"""
    key = re.sub(r"\s+", "", (location_name or "").strip())

    window_match = _WINDOW_RE.search(key)
    if window_match:
        window = window_match.group(1)
        for office, info in _OFFICES.items():
            if info["window"] == window:
                return office, []

    if key in _OFFICES:
        return key, []

    for alias, office in _OFFICE_ALIASES.items():
        if alias in key:
            return office, []

    for office in _OFFICES:
        if key and (key in office or office in key):
            return office, []

    suggestions = difflib.get_close_matches(key, list(_OFFICES), n=3, cutoff=0.3)
    return None, suggestions


def get_office_time(location_name: str) -> dict[str, Any]:
    """查询部门/窗口办公时间；查不到返回 not_found 并给出近似部门。"""
    def run() -> dict[str, Any]:
        office, suggestions = _match_office(location_name)
        if office is None:
            return {
                "ok": False,
                "status": "not_found",
                "query": location_name,
                "suggestions": suggestions,
                "message": (
                    f"未查到「{location_name}」的办公信息。"
                    "请确认部门或窗口名称，可参考大厅窗口分布。"
                ),
            }
        info = dict(_OFFICES[office])
        info["ok"] = True
        info["message"] = (
            f"{office}：{info['location']}；办公时间 {info['hours']}；"
            f"预约要求：{info['appointment']}。"
        )
        return info

    return _call("get_office_time", {"location_name": location_name}, run)


def _split_materials(materials: str) -> list[str]:
    return [part.strip() for part in _MATERIAL_SPLIT_RE.split(materials or "") if part.strip()]


def submit_pre_review(item_id: str, materials: str) -> dict[str, Any]:
    """提交材料预审；同事项同日重复提交返回原单号。"""
    normalized = _normalize_item_id(item_id)

    def run() -> dict[str, Any]:
        item = _ITEMS.get(normalized)
        if item is None:
            return {
                "ok": False,
                "status": "not_found",
                "item_id": normalized,
                "message": f"未查到事项编号 {normalized or '（空）'}，无法提交预审。",
            }
        if item["status"] == "deprecated":
            return {
                "ok": False,
                "status": "deprecated",
                "item_id": normalized,
                "message": (
                    f"{normalized} 为 {item['version']} 已废止流程，不能按旧版提交预审，"
                    "请改用 2026 版对应事项。"
                ),
            }
        if not item["status"]:
            return {
                "ok": False,
                "status": "unknown",
                "item_id": normalized,
                "message": f"{normalized} 状态未知，无法提交预审，请先向窗口核实。",
            }

        material_list = _split_materials(materials)
        if not material_list:
            return {
                "ok": False,
                "status": "invalid",
                "item_id": normalized,
                "message": "未提供材料清单，无法提交预审。请先列出已准备的材料。",
            }

        today = date.today().isoformat()
        key = (normalized, today)
        if key in _PRE_REVIEWS:
            return {
                "ok": True,
                "duplicate": True,
                "item_id": normalized,
                "pre_id": _PRE_REVIEWS[key],
                "materials": material_list,
                "message": (
                    f"今日已为该事项提交过预审，返回原预审单号 {_PRE_REVIEWS[key]}。"
                    "预审不等于受理，最终以窗口受理为准。"
                ),
            }

        pre_id = f"PRE-{today.replace('-', '')}-{next(_COUNTER):04d}"
        _PRE_REVIEWS[key] = pre_id
        return {
            "ok": True,
            "duplicate": False,
            "item_id": normalized,
            "pre_id": pre_id,
            "materials": material_list,
            "message": (
                f"预审已提交，预审单号 {pre_id}，事项 {normalized}。"
                "预审不保证通过，也不代表已受理，最终以窗口受理为准。"
            ),
        }

    return _call(
        "submit_pre_review",
        {"item_id": item_id, "materials": materials},
        run,
    )


_TOOL_FUNCS.update(
    {
        "query_item_status": query_item_status,
        "get_office_time": get_office_time,
        "submit_pre_review": submit_pre_review,
    }
)


def _log_rejected(tool_name: str, tool_args: dict[str, Any], message: str) -> dict[str, Any]:
    """未知工具/参数非法也要留一条失败日志。"""
    append_tool_call_log(
        tool_name=tool_name,
        tool_args=tool_args,
        latency_ms=0,
        ok=False,
        result_summary=None,
        error=message,
        log_dir=LOG_DIR,
    )
    return {"ok": False, "status": "error", "message": message}


def execute_tool(name: str, arguments: str | dict[str, Any] | None) -> dict[str, Any]:
    """按工具名分发执行，供工具调用循环使用。

    arguments 允许模型返回的 JSON 字符串；解析失败、工具未知、
    缺少必填参数都返回结构化错误，并写失败日志。
    """
    if isinstance(arguments, str) or arguments is None:
        raw = arguments or "{}"
        try:
            args = json.loads(raw)
        except json.JSONDecodeError as exc:
            return _log_rejected(name, {"raw": raw}, f"工具参数不是合法 JSON：{exc}")
    else:
        args = dict(arguments)

    if not isinstance(args, dict):
        return _log_rejected(name, {"raw": str(args)}, "工具参数必须是 JSON 对象")

    func = _TOOL_FUNCS.get(name)
    if func is None:
        return _log_rejected(name, args, f"未知工具：{name}")

    missing = [key for key in _REQUIRED_ARGS[name] if not str(args.get(key, "")).strip()]
    if missing:
        return _log_rejected(
            name,
            args,
            f"缺少必填参数：{', '.join(missing)}",
        )

    call_args = {key: args[key] for key in _REQUIRED_ARGS[name]}
    return func(**call_args)
