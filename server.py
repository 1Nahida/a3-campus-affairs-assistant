"""A3 校园事务咨询 · Web 前端服务。

启动：
    uvicorn server:app --host 127.0.0.1 --port 7861

接口：
    GET  /          前端页面
    POST /api/ask   问一句，返回回答 + 本次涉及的事项
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app import answer
from common import datastore
from common.config import get_config

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"

app = FastAPI(title="A3 校园事务咨询")


class AskBody(BaseModel):
    question: str


_ITEM_RE = re.compile(r"ITEM-\d{4}", re.IGNORECASE)
_PAREN_RE = re.compile(r"[（(][^（）()]*[)）]")


def _detect_item(question: str) -> dict | None:
    """从问题里定位涉及的事项，供右侧办事条展示。

    优先认事项编号；其次用事项名（去掉括号补充）匹配问题文本；
    问旧版时优先给已废止的那条。
    """
    matched = _ITEM_RE.search(question)
    if matched:
        item = datastore.get_item(matched.group(0).upper())
        if item:
            return item

    wants_old = any(word in question for word in ("2025", "旧版", "已废止"))
    best_key = None
    best_item = None
    for item in datastore.all_items().values():
        base = _PAREN_RE.sub("", item.get("item_name", "")).strip()
        # 先看原文是否直接出现；再放宽为「这几个字都在问句里」，覆盖「补办学生证」这类倒装说法
        if not base or not (base in question or (len(base) >= 4 and all(ch in question for ch in base))):
            continue
        is_deprecated = item.get("status") == "deprecated"
        key = (len(base), is_deprecated == wants_old, is_deprecated)
        if best_key is None or key > best_key:
            best_key = key
            best_item = item
    return best_item



@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (WEB_DIR / "index.html").read_text(encoding="utf-8")


@app.post("/api/ask")
async def api_ask(body: AskBody) -> dict:
    question = body.question.strip()
    if not question:
        return {"ok": False, "error": "问题不能为空"}

    try:
        result = await answer(question)
    except Exception as exc:  # noqa: BLE001 - 统一转成前端可读的错误
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    item = _detect_item(question)
    return {
        "ok": True,
        "answer": result.answer,
        "item": item,
        "tools": result.tools_used,
        "hits": len(result.hits),
        "rounds": result.rounds,
        "latency_ms": result.latency_ms,
        "model": get_config().llm.model,
    }
