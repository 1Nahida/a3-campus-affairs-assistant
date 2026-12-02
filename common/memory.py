# -*- coding: utf-8 -*-
"""会话、消息与「问题追踪」。

为什么要单独一张 questions 表：
老师举的例子是「我昨天那个问题有答案了吗？」——这不是把对话翻出来重念，
而是要知道「当时问的是什么」「现在有没有答案」。所以问题被当作一个可追踪的
实体：提问时登记，能答时回填，答不了时记下原因。
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta

from . import db


# ----------------------------------------------------------------- 会话

def new_session_key() -> str:
    return secrets.token_urlsafe(24)


def create_session(user_id: int, session_key: str | None = None, title: str = "") -> dict:
    key = session_key or new_session_key()
    sid = db.execute(
        "INSERT INTO sessions (user_id, session_key, title) VALUES (%s,%s,%s)",
        (user_id, key, (title or "")[:128]),
    )
    return {"id": sid, "session_key": key, "user_id": user_id, "title": title}


def get_session_by_key(session_key: str) -> dict | None:
    return db.query_one(
        "SELECT id, user_id, session_key, title, created_at, last_active_at "
        "FROM sessions WHERE session_key = %s",
        (session_key,),
    )


def get_or_create_session(user_id: int, session_key: str | None, title: str = "") -> dict:
    if session_key:
        row = get_session_by_key(session_key)
        if row and row["user_id"] == user_id:
            touch_session(row["id"])
            return row
    return create_session(user_id, session_key, title)


def touch_session(session_id: int) -> None:
    db.execute("UPDATE sessions SET last_active_at = %s WHERE id = %s", (datetime.now(), session_id))


def list_sessions(user_id: int | None = None, limit: int = 50) -> list[dict]:
    if user_id is None:
        return db.query(
            "SELECT s.id, s.session_key, s.title, s.created_at, s.last_active_at, "
            "u.username, COUNT(m.id) AS msg_count "
            "FROM sessions s JOIN users u ON u.id = s.user_id "
            "LEFT JOIN messages m ON m.session_id = s.id "
            "GROUP BY s.id ORDER BY s.last_active_at DESC LIMIT %s",
            (limit,),
        )
    return db.query(
        "SELECT s.id, s.session_key, s.title, s.created_at, s.last_active_at, COUNT(m.id) AS msg_count "
        "FROM sessions s LEFT JOIN messages m ON m.session_id = s.id "
        "WHERE s.user_id = %s GROUP BY s.id ORDER BY s.last_active_at DESC LIMIT %s",
        (user_id, limit),
    )


def list_user_sessions(user_id: int, limit: int = 100) -> list[dict]:
    """当前用户的会话列表，只保留有消息的会话。"""
    return db.query(
        "SELECT s.session_key, s.title, s.created_at, s.last_active_at, COUNT(m.id) AS msg_count "
        "FROM sessions s LEFT JOIN messages m ON m.session_id = s.id "
        "WHERE s.user_id = %s GROUP BY s.id HAVING msg_count > 0 "
        "ORDER BY s.last_active_at DESC LIMIT %s",
        (user_id, limit),
    )


def get_session_messages(user_id: int, session_key: str) -> list[dict] | None:
    sess = get_session_by_key(session_key)
    if not sess or sess["user_id"] != user_id:
        return None
    return db.query(
        "SELECT role, content, meta, created_at FROM messages "
        "WHERE session_id = %s ORDER BY id",
        (sess["id"],),
    )


def set_title(session_id: int, title: str) -> None:
    db.execute("UPDATE sessions SET title = %s WHERE id = %s", ((title or "")[:128], session_id))


def rename_session(user_id: int, session_key: str, title: str) -> bool:
    sess = get_session_by_key(session_key)
    if not sess or sess["user_id"] != user_id:
        return False
    set_title(sess["id"], title)
    return True


def delete_session(user_id: int, session_key: str) -> bool:
    sess = get_session_by_key(session_key)
    if not sess or sess["user_id"] != user_id:
        return False
    db.execute("DELETE FROM sessions WHERE id = %s", (sess["id"],))
    return True


# ----------------------------------------------------------------- 消息

def add_message(session_id: int, role: str, content: str, meta: dict | None = None) -> int:
    return db.execute(
        "INSERT INTO messages (session_id, role, content, meta) VALUES (%s,%s,%s,%s)",
        (session_id, role, (content or "")[:60000], json.dumps(meta, ensure_ascii=False) if meta else None),
    )


def recent_messages(session_id: int, limit: int = 20) -> list[dict]:
    rows = db.query(
        "SELECT role, content, meta, created_at FROM messages "
        "WHERE session_id = %s ORDER BY id DESC LIMIT %s",
        (session_id, limit),
    )
    return list(reversed(rows))


def count_messages(session_id: int | None = None) -> int:
    if session_id is None:
        row = db.query_one("SELECT COUNT(*) AS n FROM messages")
    else:
        row = db.query_one("SELECT COUNT(*) AS n FROM messages WHERE session_id = %s", (session_id,))
    return int(row["n"]) if row else 0


# ----------------------------------------------------------------- 问题追踪

def register_question(user_id: int, question: str, session_id: int | None = None,
                      note: str = "") -> int:
    """登记一个待跟踪的问题。同一用户 24 小时内重复提问会合并。"""
    q = (question or "").strip()[:500]
    if not q:
        raise ValueError("问题不能为空")
    dup = db.query_one(
        "SELECT id FROM questions WHERE user_id = %s AND question = %s "
        "AND status = 'open' AND created_at > %s LIMIT 1",
        (user_id, q, datetime.now() - timedelta(days=1)),
    )
    if dup:
        return int(dup["id"])
    return db.execute(
        "INSERT INTO questions (user_id, session_id, question, answer_note) VALUES (%s,%s,%s,%s)",
        (user_id, session_id, q, note[:255]),
    )


def answer_question(question_id: int, answer: str) -> None:
    db.execute(
        "UPDATE questions SET status = 'answered', answer = %s, answered_at = %s WHERE id = %s",
        ((answer or "")[:60000], datetime.now(), question_id),
    )


def pending_questions(user_id: int, limit: int = 10) -> list[dict]:
    return db.query(
        "SELECT id, question, status, answer, answer_note, created_at, answered_at "
        "FROM questions WHERE user_id = %s AND status = 'open' "
        "ORDER BY created_at DESC LIMIT %s",
        (user_id, limit),
    )


def latest_questions(user_id: int, limit: int = 10) -> list[dict]:
    return db.query(
        "SELECT id, question, status, answer, answer_note, created_at, answered_at "
        "FROM questions WHERE user_id = %s ORDER BY created_at DESC LIMIT %s",
        (user_id, limit),
    )


def find_question(user_id: int, question_id: int) -> dict | None:
    return db.query_one(
        "SELECT id, user_id, question, status, answer, answer_note, created_at, answered_at "
        "FROM questions WHERE user_id = %s AND id = %s",
        (user_id, question_id),
    )


def answer_pending_question(user_id: int, question_id: int, answer: str) -> bool:
    row = find_question(user_id, question_id)
    if not row or row["status"] != "open":
        return False
    answer_question(question_id, answer)
    return True


# ----------------------------------------------------------------- 预审记录

def add_precheck(user_id: int, pre_id: str, item_id: str, student_type: str,
                 materials: list | None = None) -> int:
    return db.execute(
        "INSERT INTO prechecks (user_id, pre_id, item_id, student_type, materials) VALUES (%s,%s,%s,%s,%s)",
        (user_id, pre_id, item_id, student_type, json.dumps(materials, ensure_ascii=False) if materials else None),
    )


def list_prechecks(user_id: int | None = None, limit: int = 50) -> list[dict]:
    if user_id is None:
        return db.query(
            "SELECT p.*, u.username FROM prechecks p LEFT JOIN users u ON u.id = p.user_id "
            "ORDER BY p.created_at DESC LIMIT %s",
            (limit,),
        )
    return db.query(
        "SELECT * FROM prechecks WHERE user_id = %s ORDER BY created_at DESC LIMIT %s",
        (user_id, limit),
    )


def stats() -> dict:
    """后台首页用的汇总。"""
    def one(sql: str, params=()):
        row = db.query_one(sql, params)
        return int(list(row.values())[0]) if row else 0

    return {
        "users": one("SELECT COUNT(*) FROM users"),
        "sessions": one("SELECT COUNT(*) FROM sessions"),
        "messages": one("SELECT COUNT(*) FROM messages"),
        "questions_open": one("SELECT COUNT(*) FROM questions WHERE status='open'"),
        "questions_answered": one("SELECT COUNT(*) FROM questions WHERE status='answered'"),
        "prechecks": one("SELECT COUNT(*) FROM prechecks"),
        "kb_docs": one("SELECT COUNT(*) FROM kb_docs WHERE status='active'"),
    }
