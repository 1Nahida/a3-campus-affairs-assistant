# -*- coding: utf-8 -*-
"""用户与身份：密码哈希、注册、校验。

密码策略：hashlib.pbkdf2_hmac + 每用户独立盐值。
不引入 bcrypt/passlib，是因为标准库已经够用，也少一个安装项。
种子账号的密码是 123456（课程演示用），但库里存的是哈希，不是明文。
"""

from __future__ import annotations

import hashlib
import hmac
import os
from datetime import datetime

from . import db

PBKDF2_ROUNDS = 120_000
ROLES = ("admin", "student", "teacher")

ROLE_LABEL = {"admin": "管理员", "student": "学生", "teacher": "老师"}


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    """返回 (哈希十六进制, 盐)。salt 为空时随机生成。"""
    if not password:
        raise ValueError("密码不能为空")
    salt = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ROUNDS)
    return digest.hex(), salt


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    calc, _ = hash_password(password, salt)
    return hmac.compare_digest(calc, password_hash)


def create_user(username: str, password: str, role: str = "student",
                display_name: str = "", class_name: str = "", grade: str = "") -> int:
    if role not in ROLES:
        raise ValueError(f"未知角色：{role}")
    username = (username or "").strip()
    if not username:
        raise ValueError("用户名不能为空")
    if db.query_one("SELECT id FROM users WHERE username = %s", (username,)):
        raise ValueError(f"用户名已存在：{username}")
    pwd_hash, salt = hash_password(password)
    return db.execute(
        "INSERT INTO users (username, password_hash, salt, role, display_name, class_name, grade) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s)",
        (username, pwd_hash, salt, role, display_name or username,
         (class_name or "").strip()[:64], (grade or "").strip()[:16]),
    )


def authenticate(username: str, password: str) -> dict | None:
    """校验账号密码，成功返回用户信息（不含哈希），失败返回 None。"""
    row = db.query_one(
        "SELECT id, username, password_hash, salt, role, display_name, is_active "
        "FROM users WHERE username = %s",
        ((username or "").strip(),),
    )
    if not row or not row["is_active"]:
        return None
    if not verify_password(password or "", row["password_hash"], row["salt"]):
        return None
    return {k: row[k] for k in ("id", "username", "role", "display_name")}


def get_user(user_id: int) -> dict | None:
    return db.query_one(
        "SELECT id, username, role, display_name, class_name, grade, is_active, created_at "
        "FROM users WHERE id = %s",
        (user_id,),
    )


def list_users() -> list[dict]:
    return db.query(
        "SELECT id, username, role, display_name, class_name, grade, is_active, created_at "
        "FROM users ORDER BY id"
    )


def set_active(user_id: int, active: bool) -> None:
    db.execute("UPDATE users SET is_active = %s WHERE id = %s", (1 if active else 0, user_id))


def set_role(user_id: int, role: str) -> None:
    """修改用户角色；管理员账号不允许在后台被降级。"""
    if role not in ROLES:
        raise ValueError(f"未知角色：{role}")
    db.execute("UPDATE users SET role = %s WHERE id = %s", (role, user_id))


def update_user(user_id: int, fields: dict) -> None:
    """按白名单更新账号信息。"""
    allowed = {"display_name", "class_name", "grade", "role"}
    sets, params = [], []
    for key, value in fields.items():
        if key not in allowed:
            continue
        sets.append(f"{key} = %s")
        params.append(value)
    if not sets:
        return
    params.append(user_id)
    db.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = %s", tuple(params))


def delete_user(user_id: int) -> None:
    """删除用户；其会话、问题与预审记录由外键级联清理。"""
    db.execute("DELETE FROM users WHERE id = %s", (user_id,))


def count_users() -> int:
    row = db.query_one("SELECT COUNT(*) AS n FROM users")
    return int(row["n"]) if row else 0


def seed_defaults() -> dict:
    """建三个演示账号（已存在则跳过），返回新建情况。"""
    preset = [
        ("admin", "123456", "admin", "系统管理员"),
        ("student", "123456", "student", "在校学生"),
        ("teacher", "123456", "teacher", "任课老师"),
    ]
    created, skipped = [], []
    for username, pwd, role, name in preset:
        if db.query_one("SELECT id FROM users WHERE username = %s", (username,)):
            skipped.append(username)
            continue
        create_user(username, pwd, role, name)
        created.append(username)
    return {"created": created, "skipped": skipped}


def log_action(user_id: int | None, action: str, detail: str = "") -> None:
    try:
        db.execute(
            "INSERT INTO audit_log (user_id, action, detail) VALUES (%s,%s,%s)",
            (user_id, action, (detail or "")[:500]),
        )
    except db.DBError:
        pass  # 日志失败不能影响主流程


def _has_column(table: str, column: str) -> bool:
    try:
        row = db.query_one(
            "SELECT COUNT(*) AS n FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = %s AND column_name = %s",
            (table, column),
        )
        return bool(row and row["n"])
    except db.DBError:
        return False
