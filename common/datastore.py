# -*- coding: utf-8 -*-
"""数据访问层：从 data/*.json 读取校园事项、材料与部门数据。

数据来源为课程提供的 mock 数据集（24 事项 / 40 材料 / 15 部门），
字段名保持原样，便于后续换成 Mock HTTP 服务时只改本模块的读取实现。

字段映射约定（对本项目工具层暴露的键）：
- 事项：item_id / item_name（原 name）/ office（原 dept）/ location /
  duration_days / processing_time / version / status / note
- 状态：中文「在用」→ active，「已废止」→ deprecated，空串保持空串（未知）
- 部门：office（原 name）/ window / location（原 building）/ hours /
  appointment / appointment_required / phone
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"

_WINDOW_RE = re.compile(r"(\d+)\s*号窗口")

_STATUS_MAP = {
    "在用": "active",
    "已废止": "deprecated",
    "": "",
}


def _load(name: str) -> list[dict[str, Any]]:
    path = DATA_DIR / name
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


@lru_cache(maxsize=1)
def _raw() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    return (
        _load("service_items.json"),
        _load("materials.json"),
        _load("offices.json"),
    )


def _to_item(raw: dict[str, Any]) -> dict[str, Any]:
    days = raw.get("duration_days")
    status = raw.get("status", "")
    return {
        "item_id": raw.get("item_id", ""),
        "item_name": raw.get("name", ""),
        "office": raw.get("dept", ""),
        "location": raw.get("location", ""),
        "duration_days": days,
        # 数据集中 duration_days 为数值，单位按课程数据约定为「工作日」
        "processing_time": f"{days}个工作日" if days else "",
        "version": raw.get("version", ""),
        "status": _STATUS_MAP.get(status, status),
        "raw_status": status,
        "note": "",
    }


def _window_of(location: str) -> str:
    matched = _WINDOW_RE.search(location or "")
    return matched.group(1) if matched else ""


@lru_cache(maxsize=1)
def _items_index() -> dict[str, dict[str, Any]]:
    items, _, _ = _raw()
    return {item["item_id"]: _to_item(item) for item in items}


@lru_cache(maxsize=1)
def _offices_index() -> dict[str, dict[str, Any]]:
    items, _, offices = _raw()

    windows: dict[str, list[str]] = {}
    for item in items:
        window = _window_of(item.get("location", ""))
        dept = item.get("dept", "")
        if window and dept:
            bucket = windows.setdefault(dept, [])
            if window not in bucket:
                bucket.append(window)

    result: dict[str, dict[str, Any]] = {}
    for office in offices:
        name = office.get("name", "")
        dept_windows = sorted(windows.get(name, []), key=int)
        result[name] = {
            "office": name,
            "window": dept_windows[0] if dept_windows else "",
            "windows": dept_windows,
            "location": office.get("building", ""),
            "hours": office.get("hours", ""),
            "appointment": "需线上预约" if office.get("appointment_required") else "无需预约",
            "appointment_required": bool(office.get("appointment_required")),
            "phone": office.get("phone", ""),
        }
    return result


def item_count() -> int:
    return len(_items_index())


def get_item(item_id: str) -> dict[str, Any] | None:
    """按事项编号取映射后的事项；不存在返回 None。"""
    return _items_index().get(item_id)


def all_items() -> dict[str, dict[str, Any]]:
    return _items_index()


def get_offices() -> dict[str, dict[str, Any]]:
    return _offices_index()


def find_office_by_window(window: str) -> str | None:
    """按窗口号反查部门名。"""
    for name, info in _offices_index().items():
        if window in info.get("windows", []):
            return name
    return None


def get_materials(item_id: str, student_type: str = "") -> list[dict[str, Any]]:
    """取某事项的材料清单；student_type 非空时按学生类型过滤。"""
    _, materials, _ = _raw()
    result = []
    for material in materials:
        if material.get("item_id") != item_id:
            continue
        if student_type and material.get("student_type") != student_type:
            continue
        result.append(dict(material))
    return result


def student_types_for(item_id: str) -> list[str]:
    _, materials, _ = _raw()
    seen: list[str] = []
    for material in materials:
        if material.get("item_id") != item_id:
            continue
        stype = material.get("student_type", "")
        if stype and stype not in seen:
            seen.append(stype)
    return seen
