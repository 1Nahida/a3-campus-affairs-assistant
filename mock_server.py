# -*- coding: utf-8 -*-
"""A3 校园事务咨询 · 只读 Mock 服务。

用途：把 `data/` 下的事项 / 材料 / 部门三张表挂成 HTTP 接口，
方便同伴或老师用浏览器、curl 直接核对数据，也便于将来把
`common/datastore.py` 的数据源从本地 JSON 切到 HTTP。

启动：
    python mock_server.py
    # 或
    python -m uvicorn mock_server:app --host 127.0.0.1 --port 8103

接口：
    GET /health                          健康检查与各表条数
    GET /service_items?q=&dept=&limit=   事项列表（模糊搜索）
    GET /service_items/{item_id}         单个事项
    GET /materials?item_id=&student_type=&limit=   材料列表
    GET /offices?q=&limit=               部门列表
    GET /offices/{office_id}             单个部门

说明：本服务只读，不提供写入与重置接口。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"

DEFAULT_PORT = 8103

app = FastAPI(
    title="A3 校园事务咨询 Mock 服务",
    description="只读数据接口，与项目内 data/ 三张表同源。",
    version="1.0.0",
)


def _load(name: str) -> list[dict[str, Any]]:
    path = DATA_DIR / name
    if not path.is_file():
        raise HTTPException(status_code=500, detail=f"数据文件缺失：{name}")
    return json.loads(path.read_text(encoding="utf-8"))


def _match(record: dict[str, Any], keyword: str, fields: tuple[str, ...]) -> bool:
    """关键词命中任意字段即算匹配（不区分大小写）。"""
    if not keyword:
        return True
    needle = keyword.strip().lower()
    if not needle:
        return True
    return any(needle in str(record.get(field, "")).lower() for field in fields)


@app.get("/health")
def health() -> dict[str, Any]:
    counts = {
        "service_items": len(_load("service_items.json")),
        "materials": len(_load("materials.json")),
        "offices": len(_load("offices.json")),
    }
    return {"ok": True, "counts": counts}


@app.get("/service_items")
def list_service_items(
    q: str = "", dept: str = "", limit: int = 100
) -> dict[str, Any]:
    rows = _load("service_items.json")
    if dept:
        rows = [row for row in rows if dept in str(row.get("dept", ""))]
    if q:
        rows = [row for row in rows if _match(row, q, ("item_id", "item_name", "dept"))]
    return {"total": len(rows), "data": rows[: max(1, limit)]}


@app.get("/service_items/{item_id}")
def get_service_item(item_id: str) -> dict[str, Any]:
    wanted = item_id.strip().upper()
    for row in _load("service_items.json"):
        if str(row.get("item_id", "")).upper() == wanted:
            return row
    raise HTTPException(status_code=404, detail=f"没有找到事项 {item_id}")


@app.get("/materials")
def list_materials(item_id: str = "", student_type: str = "", limit: int = 200) -> dict[str, Any]:
    rows = _load("materials.json")
    # 注意：这里逐条判断，不做「哪个参数先到用哪个」的短路，
    # 避免出现带 item_id 却返回别的材料的情况。
    if item_id:
        wanted = item_id.strip().upper()
        rows = [row for row in rows if str(row.get("item_id", "")).upper() == wanted]
    if student_type:
        rows = [row for row in rows if str(row.get("student_type", "")) == student_type]
    return {"total": len(rows), "data": rows[: max(1, limit)]}


@app.get("/offices")
def list_offices(q: str = "", limit: int = 100) -> dict[str, Any]:
    rows = _load("offices.json")
    if q:
        rows = [row for row in rows if _match(row, q, ("office_id", "name", "location"))]
    return {"total": len(rows), "data": rows[: max(1, limit)]}


@app.get("/offices/{office_id}")
def get_office(office_id: str) -> dict[str, Any]:
    wanted = office_id.strip().upper()
    for row in _load("offices.json"):
        if str(row.get("office_id", "")).upper() == wanted:
            return row
    raise HTTPException(status_code=404, detail=f"没有找到部门 {office_id}")


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=DEFAULT_PORT)


if __name__ == "__main__":
    main()
