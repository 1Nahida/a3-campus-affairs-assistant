# -*- coding: utf-8 -*-
"""A3 校园事务咨询 · Web 服务（登录 / 问答 / 上传 / 后台）。

启动：
    uvicorn server:app --host 127.0.0.1 --port 7861

页面：
    /            信息查询（学生视角，需登录）
    /admin       后台管理（仅管理员）
    /login       登录页

数据：
    MySQL 库 a3_campus（见 db/schema.sql），会话与消息落库，
    「昨天那个问题有答案了吗」靠 questions 表追踪。
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import secrets
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from app import answer
from common import auth, datastore, db, ingestion, memory
from common.config import _PROVIDER_PRESETS, get_config

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
UPLOAD_DIR = BASE_DIR / "uploads"

COOKIE_NAME = "a3_session"
COOKIE_MAX_AGE = 7 * 24 * 3600

app = FastAPI(title="A3 校园事务咨询")

# 启动时把 knowledge_base/ 里已有的 Markdown 同步进数据库，
# 否则后台「知识库」面板只显示上传记录，看不到内置的 8 份指南。
try:
    ingestion.sync_kb_dir()
except Exception:  # noqa: BLE001 - 数据库未就绪时不阻断服务启动
    pass

# ---------------------------------------------------------------- 登录态


def current_user(request: Request) -> dict | None:
    key = request.cookies.get(COOKIE_NAME)
    if not key:
        return None
    row = memory.get_session_by_key(key)
    if not row:
        return None
    user = auth.get_user(row["user_id"])
    if not user or not user.get("is_active"):
        return None
    return user


def require_user(user: dict | None = Depends(current_user)) -> dict:
    if not user:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_admin(user: dict = Depends(require_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


class LoginBody(BaseModel):
    username: str
    password: str


class RegisterBody(BaseModel):
    username: str
    password: str
    display_name: str = ""
    class_name: str = ""
    grade: str = ""


class AskBody(BaseModel):
    question: str
    session_key: str | None = None
    model: str | None = None


class SelectModelBody(BaseModel):
    model: str


class RenameSessionBody(BaseModel):
    title: str


class AdminUserBody(BaseModel):
    role: str | None = None
    display_name: str | None = None
    grade: str | None = None
    class_name: str | None = None


# ---------------------------------------------------------------- 模型清单


def ollama_models() -> list[str]:
    """读本机 Ollama 已安装模型；服务不可用时返回空表，前端会提示。"""
    import httpx

    base = str(_PROVIDER_PRESETS["ollama"]["api_base"]).rstrip("/")
    if base.endswith("/v1"):
        base = base[: -len("/v1")]
    try:
        resp = httpx.get(f"{base}/api/tags", timeout=3.0)
        resp.raise_for_status()
        return [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]
    except Exception:  # noqa: BLE001 - 列不出来就退回配置值
        return []


# 可以在界面上切换的云端模型（provider, model, Key 环境变量名）
CLOUD_MODELS: tuple[dict[str, str], ...] = (
    {"provider": "dashscope", "model": "qwen4-max", "key_env": "DASHSCOPE_API_KEY"},
    {"provider": "deepseek", "model": "deepseek-chat", "key_env": "DEEPSEEK_API_KEY"},
)

# Ollama 里的向量模型，不能用于对话，列表里要挡掉
_EMBEDDING_TAGS: tuple[str, ...] = ("bge", "embed")


def _is_chat_model(name: str) -> bool:
    low = name.lower()
    return not any(tag in low for tag in _EMBEDDING_TAGS)


def available_models() -> dict:
    """按「本地 / 云端」分组返回可切换模型，id 形如 provider|model。"""
    cfg = get_config()
    groups: list[dict] = []

    local = [m for m in ollama_models() if _is_chat_model(m)]
    if local:
        groups.append(
            {
                "name": "本地 Ollama",
                "items": [{"id": f"ollama|{m}", "label": m, "ready": True} for m in local],
            }
        )

    cloud = []
    for item in CLOUD_MODELS:
        has_key = bool(os.getenv(item["key_env"], "").strip())
        cloud.append(
            {
                "id": f"{item['provider']}|{item['model']}",
                "label": f"{item['model']}（{item['provider']}）",
                "ready": has_key,
            }
        )
    groups.append({"name": "云端", "items": cloud})

    return {"current": f"{cfg.llm.provider}|{cfg.llm.model}", "groups": groups}


def config_with_model(spec: str):
    """按「provider|model」生成一份临时配置，不改动全局配置。

    spec 为空、格式不对或与当前配置相同时，直接返回全局配置。
    云端模型缺 Key 时抛 ValueError，由调用方转成 400。
    """
    cfg = get_config()
    provider, _, model = (spec or "").partition("|")
    provider, model = provider.strip(), model.strip()
    if not provider or not model:
        return cfg
    if provider == cfg.llm.provider and model == cfg.llm.model:
        return cfg

    preset = _PROVIDER_PRESETS.get(provider)
    if not preset:
        raise ValueError(f"不支持的模型服务商：{provider}")
    key_env = str(preset["key_env"])
    key_required = bool(preset["key_required"])
    api_key = os.getenv(key_env, "").strip()
    if key_required and not api_key:
        raise ValueError(f"未配置 {key_env}，暂时不能使用 {provider} 云端模型")
    return dataclasses.replace(
        cfg,
        llm=dataclasses.replace(
            cfg.llm,
            provider=provider,
            api_base=str(preset["api_base"]),
            model=model,
            api_key=api_key,
            key_env=key_env,
            key_required=key_required,
        ),
    )


# ---------------------------------------------------------------- 页面


def _page(name: str) -> str:
    return (WEB_DIR / name).read_text(encoding="utf-8")


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=302)
    return HTMLResponse(_page("index.html"))


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if current_user(request):
        return RedirectResponse("/", status_code=302)
    return HTMLResponse(_page("login.html"))


@app.get("/admin", response_class=HTMLResponse)
def admin_page(request: Request):
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=302)
    if user.get("role") != "admin":
        return RedirectResponse("/", status_code=302)
    return HTMLResponse(_page("admin.html"))


# ---------------------------------------------------------------- 认证接口


@app.post("/api/login")
def api_login(body: LoginBody) -> JSONResponse:
    row = auth.authenticate(body.username.strip(), body.password)
    if not row:
        return JSONResponse({"ok": False, "error": "账号或密码不正确"}, status_code=401)
    sess = memory.create_session(row["id"], title="登录会话")
    resp = JSONResponse({
        "ok": True,
        "user": {"id": row["id"], "username": row["username"],
                 "display_name": row["display_name"], "role": row["role"]},
        "session_key": sess["session_key"],
        "redirect": "/admin" if row["role"] == "admin" else "/",
    })
    resp.set_cookie(COOKIE_NAME, sess["session_key"], max_age=COOKIE_MAX_AGE,
                    httponly=True, samesite="lax")
    try:
        db.execute("UPDATE users SET last_login_at = %s WHERE id = %s",
                   (datetime.now(), row["id"]))
        auth.log_action(row["id"], "login")
    except Exception:  # noqa: BLE001 - 登录成功不应因记录失败而失败
        pass
    return resp


@app.post("/api/register")
def api_register(body: RegisterBody) -> JSONResponse:
    username = body.username.strip()
    password = body.password
    if not 3 <= len(username) <= 32:
        return JSONResponse({"ok": False, "error": "账号长度需为 3-32 个字符"}, status_code=400)
    if len(password) < 6:
        return JSONResponse({"ok": False, "error": "密码至少 6 位"}, status_code=400)
    class_name = (body.class_name or "").strip()
    if not class_name:
        return JSONResponse({"ok": False, "error": "请填写班级名称"}, status_code=400)
    if len(class_name) > 64:
        return JSONResponse({"ok": False, "error": "班级名称不能超过 64 个字符"}, status_code=400)
    grade = (body.grade or "").strip()
    if not grade:
        return JSONResponse({"ok": False, "error": "请填写年级"}, status_code=400)
    if len(grade) > 16:
        return JSONResponse({"ok": False, "error": "年级不能超过 16 个字符"}, status_code=400)
    try:
        user_id = auth.create_user(
            username, password, role="student",
            display_name=body.display_name.strip()[:64],
            class_name=class_name,
            grade=grade,
        )
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001 - 数据库异常转成前端可读错误
        return JSONResponse({"ok": False, "error": f"注册失败：{exc}"}, status_code=500)

    row = auth.get_user(user_id)
    sess = memory.create_session(user_id, title="注册会话")
    auth.log_action(user_id, "register")
    resp = JSONResponse({
        "ok": True,
        "user": {"id": row["id"], "username": row["username"],
                 "display_name": row["display_name"], "role": row["role"],
                 "class_name": row["class_name"], "grade": row["grade"]},
        "session_key": sess["session_key"],
        "redirect": "/",
    })
    resp.set_cookie(COOKIE_NAME, sess["session_key"], max_age=COOKIE_MAX_AGE,
                    httponly=True, samesite="lax")
    return resp


@app.post("/api/logout")
def api_logout() -> JSONResponse:
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME)
    return resp


@app.get("/api/me")
def api_me(user: dict = Depends(require_user)) -> dict:
    return {"ok": True, "user": {
        "id": user["id"], "username": user["username"],
        "display_name": user["display_name"], "role": user["role"],
        "class_name": user.get("class_name", ""),
        "grade": user.get("grade", ""),
    }}


# ---------------------------------------------------------------- 问答


_ITEM_RE = re.compile(r"ITEM-\d{4}", re.IGNORECASE)
_PAREN_RE = re.compile(r"[（(][^（）()]*[)）]")

# 记忆召回：只认这几类说法，避免把普通提问误判成「问上次那个」
_RECALL_HINTS = ("昨天那个问题", "上次那个问题", "之前那个问题", "那个问题有答案",
                 "有答案了吗", "还没答上", "上次没答", "之前没答")
_NOT_FOUND_HINTS = ("未查到", "查不到", "无法确认", "没有找到", "无相关")


def _detect_item(question: str) -> dict | None:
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
        if not base or not (base in question or (len(base) >= 4 and all(ch in question for ch in base))):
            continue
        is_deprecated = item.get("status") == "deprecated"
        key = (len(base), is_deprecated == wants_old, is_deprecated)
        if best_key is None or key > best_key:
            best_key = key
            best_item = item
    return best_item


def _recall_answer(user_id: int) -> dict | None:
    """「我昨天那个问题有答案了吗」——按问题追踪表回答，不调模型。"""
    pending = memory.pending_questions(user_id, limit=5)
    if pending:
        lines = ["之前还有这些问题没查到确定答案："]
        for row in pending:
            when = row["created_at"].strftime("%m-%d %H:%M") if row["created_at"] else ""
            lines.append(f"- {row['question']}（{when} 问的）")
        lines.append("")
        lines.append("要不要我重新查一次？如果有新资料入库，我再试着答一遍。")
        return {"answer": "\n".join(lines), "recalled": pending}

    answered = memory.latest_questions(user_id, limit=3)
    if answered:
        row = answered[0]
        head = "你最近问过："
        body = f"「{row['question']}」"
        if row["status"] == "answered" and row["answer"]:
            body += f"\n当时的回答是：{row['answer']}"
        return {"answer": head + body, "recalled": [row]}
    return None


@app.post("/api/ask")
async def api_ask(body: AskBody, user: dict = Depends(require_user)) -> dict:
    question = body.question.strip()
    if not question:
        return {"ok": False, "error": "问题不能为空"}

    sess = memory.get_or_create_session(user["id"], body.session_key, title=question[:40])
    if not sess.get("title") or sess["title"] in ("登录会话", "注册会话"):
        memory.set_title(sess["id"], question[:40])
    memory.add_message(sess["id"], "user", question)

    # 跨会话记忆：识别「上次那个问题」
    if any(h in question for h in _RECALL_HINTS):
        recalled = _recall_answer(user["id"])
        if recalled:
            memory.add_message(sess["id"], "assistant", recalled["answer"], {"recall": True})
            return {
                "ok": True, "answer": recalled["answer"], "item": None,
                "tools": [], "hits": 0, "rounds": 0, "latency_ms": 0,
                "model": "（问题追踪）", "session_key": sess["session_key"],
                "recall": True,
            }

    try:
        cfg_for_call = config_with_model(body.model or "")
    except ValueError as exc:  # 模型不存在 / 云端缺 Key
        return {"ok": False, "error": str(exc), "session_key": sess["session_key"]}

    try:
        result = await answer(question, config=cfg_for_call)
    except Exception as exc:  # noqa: BLE001 - 统一转成前端可读的错误
        msg = f"{type(exc).__name__}: {exc}"
        memory.add_message(sess["id"], "assistant", msg, {"error": True})
        return {"ok": False, "error": msg, "session_key": sess["session_key"]}

    item = _detect_item(question)
    meta = {"tools": result.tools_used, "hits": len(result.hits), "rounds": result.rounds}
    memory.add_message(sess["id"], "assistant", result.answer, meta)

    # 没答上的登记成待追踪问题，供「昨天那个问题」召回
    if any(hint in result.answer for hint in _NOT_FOUND_HINTS):
        memory.register_question(user["id"], question, sess["id"], note="回答中未查到")

    return {
        "ok": True,
        "answer": result.answer,
        "item": item,
        "tools": result.tools_used,
        "hits": len(result.hits),
        "rounds": result.rounds,
        "latency_ms": result.latency_ms,
        "model": (body.model or get_config().llm.model),
        "session_key": sess["session_key"],
    }


# ---------------------------------------------------------------- 会话管理


@app.get("/api/sessions")
def api_sessions(user: dict = Depends(require_user)) -> dict:
    return {"ok": True, "sessions": memory.list_user_sessions(user["id"])}


@app.get("/api/sessions/{session_key}/messages")
def api_session_messages(session_key: str, user: dict = Depends(require_user)) -> dict:
    msgs = memory.get_session_messages(user["id"], session_key)
    if msgs is None:
        return {"ok": False, "error": "会话不存在"}
    return {"ok": True, "messages": msgs}


@app.patch("/api/sessions/{session_key}")
def api_rename_session(session_key: str, body: RenameSessionBody,
                       user: dict = Depends(require_user)) -> dict:
    title = body.title.strip()[:60]
    if not title:
        return {"ok": False, "error": "标题不能为空"}
    if not memory.rename_session(user["id"], session_key, title):
        return {"ok": False, "error": "会话不存在"}
    return {"ok": True, "title": title}


@app.delete("/api/sessions/{session_key}")
def api_delete_session(session_key: str, user: dict = Depends(require_user)) -> dict:
    if not memory.delete_session(user["id"], session_key):
        return {"ok": False, "error": "会话不存在"}
    return {"ok": True}


# ---------------------------------------------------------------- 模型切换


@app.get("/api/models")
def api_models(user: dict = Depends(require_user)) -> dict:
    return {"ok": True, **available_models()}


# ---------------------------------------------------------------- 知识库上传


@app.post("/api/upload")
async def api_upload(file: UploadFile = File(...), dept: str = Form(""),
                     user: dict = Depends(require_user)) -> dict:
    UPLOAD_DIR.mkdir(exist_ok=True)
    safe_name = Path(file.filename or "upload").name
    tmp_dir = Path(tempfile.mkdtemp(prefix="a3_up_"))
    target = tmp_dir / safe_name
    try:
        with target.open("wb") as fh:
            shutil.copyfileobj(file.file, fh)
        result = ingestion.ingest_file(target, filename=safe_name, dept=dept, uploaded_by=user["id"])
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        await file.close()

    return {
        "ok": result.status == "ok",
        "status": result.status,
        "message": result.message,
        "doc_id": result.doc_id,
        "title": result.title,
        "chunks": result.chunks,
        "chars": result.chars,
        "warnings": result.warnings,
        "elapsed": round(result.elapsed_sec, 2),
    }


@app.get("/api/docs")
def api_docs(user: dict = Depends(require_user)) -> dict:
    return {"ok": True, "docs": ingestion.list_docs(limit=200)}


@app.delete("/api/docs/{doc_id}")
def api_delete_doc(doc_id: int, user: dict = Depends(require_admin)) -> dict:
    if not ingestion.delete_doc(doc_id):
        return {"ok": False, "error": "文档不存在"}
    return {"ok": True}


# ---------------------------------------------------------------- 后台接口


@app.get("/api/admin/stats")
def admin_stats(user: dict = Depends(require_admin)) -> dict:
    return {"ok": True, "stats": memory.stats()}


@app.get("/api/admin/users")
def admin_users(user: dict = Depends(require_admin)) -> dict:
    rows = db.query(
        "SELECT id, username, display_name, class_name, grade, role, is_active, created_at, last_login_at "
        "FROM users ORDER BY id"
    )
    return {"ok": True, "users": rows}


@app.get("/api/admin/classes")
def admin_classes(user: dict = Depends(require_admin)) -> dict:
    rows = db.query(
        "SELECT grade, class_name, COUNT(*) AS total, "
        "SUM(role = 'student') AS students, SUM(role = 'teacher') AS teachers "
        "FROM users WHERE class_name <> '' GROUP BY grade, class_name "
        "ORDER BY grade DESC, class_name"
    )
    members = db.query(
        "SELECT grade, class_name, display_name, username, role FROM users "
        "WHERE class_name <> '' ORDER BY grade DESC, class_name, id"
    )
    by_class: dict[tuple, list] = {}
    for m in members:
        by_class.setdefault((m["grade"], m["class_name"]), []).append(m)
    for row in rows:
        row["members"] = by_class.get((row["grade"], row["class_name"]), [])
    return {"ok": True, "classes": rows}


@app.patch("/api/admin/users/{user_id}")
def admin_update_user(user_id: int, body: AdminUserBody,
                      user: dict = Depends(require_admin)) -> dict:
    target = auth.get_user(user_id)
    if not target:
        return {"ok": False, "error": "用户不存在"}

    fields: dict = {}
    if body.display_name is not None:
        name = body.display_name.strip()[:64]
        if not name:
            return {"ok": False, "error": "姓名不能为空"}
        fields["display_name"] = name
    if body.grade is not None:
        grade = body.grade.strip()
        if len(grade) > 16:
            return {"ok": False, "error": "年级不能超过 16 个字符"}
        fields["grade"] = grade
    if body.class_name is not None:
        class_name = body.class_name.strip()
        if len(class_name) > 64:
            return {"ok": False, "error": "班级名称不能超过 64 个字符"}
        fields["class_name"] = class_name
    if body.role is not None:
        role = body.role.strip()
        if role not in ("student", "teacher"):
            return {"ok": False, "error": "角色只能是 student 或 teacher"}
        if user_id == user["id"]:
            return {"ok": False, "error": "不能修改当前登录账号的角色"}
        if target["role"] == "admin":
            return {"ok": False, "error": "不能修改管理员账号的角色"}
        fields["role"] = role
    if not fields:
        return {"ok": False, "error": "没有需要修改的内容"}

    auth.update_user(user_id, fields)
    auth.log_action(user["id"], "update_user",
                    f"{target['username']}#{user_id} " + ", ".join(f"{k}={v}" for k, v in fields.items()))
    row = auth.get_user(user_id)
    return {"ok": True, "user": {
        "id": row["id"], "username": row["username"],
        "display_name": row["display_name"], "class_name": row["class_name"],
        "grade": row["grade"], "role": row["role"],
    }}


@app.delete("/api/admin/users/{user_id}")
def admin_delete_user(user_id: int, user: dict = Depends(require_admin)) -> dict:
    if user_id == user["id"]:
        return {"ok": False, "error": "不能删除当前登录账号"}
    target = auth.get_user(user_id)
    if not target:
        return {"ok": False, "error": "用户不存在"}
    if target["role"] == "admin":
        return {"ok": False, "error": "不能删除管理员账号"}
    auth.delete_user(user_id)
    auth.log_action(user["id"], "delete_user", f"{target['username']}#{user_id}")
    return {"ok": True}


@app.get("/api/admin/sessions")
def admin_sessions(user: dict = Depends(require_admin)) -> dict:
    return {"ok": True, "sessions": memory.list_sessions(limit=50)}


@app.get("/api/admin/questions")
def admin_questions(user: dict = Depends(require_admin)) -> dict:
    rows = db.query(
        "SELECT q.*, u.username FROM questions q LEFT JOIN users u ON u.id = q.user_id "
        "ORDER BY q.created_at DESC LIMIT 50"
    )
    return {"ok": True, "questions": rows}


@app.get("/api/admin/prechecks")
def admin_prechecks(user: dict = Depends(require_admin)) -> dict:
    return {"ok": True, "prechecks": memory.list_prechecks(limit=50)}


@app.get("/api/admin/messages")
def admin_messages(session_id: int, user: dict = Depends(require_admin)) -> dict:
    return {"ok": True, "messages": memory.recent_messages(session_id, limit=100)}


@app.get("/api/health")
def api_health() -> dict:
    """给部署自检用：不经过登录，只报进程与数据库是否正常。"""
    ok_db = True
    err = ""
    try:
        db.query_one("SELECT 1 AS x")
    except Exception as exc:  # noqa: BLE001
        ok_db, err = False, str(exc)
    return {"ok": ok_db, "db": ok_db, "error": err,
            "docs": memory.stats().get("kb_docs", 0),
            "time": datetime.now().isoformat(timespec="seconds")}
