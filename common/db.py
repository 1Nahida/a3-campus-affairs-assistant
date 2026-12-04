# -*- coding: utf-8 -*-
"""MySQL 连接与查询封装。

设计取舍：
- 不引入 SQLAlchemy：项目只用到少量 SQL，手写更轻，也少一层依赖。
- 每次调用新建连接：本地 MySQL、并发很低，连接池带来的复杂度不值得。
- 默认值写在这里而不改 common/config.py：那个模块已经被验收，改动要走审查，
  数据库参数用环境变量覆盖即可（DB_HOST / DB_PORT / DB_USER / DB_PASSWORD / DB_NAME）。
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Sequence

import pymysql
from dotenv import load_dotenv
from pymysql.cursors import DictCursor

# 自己加载 .env：下面的 DB_* 在模块导入时就读定了，若依赖调用方先 import
# common.config 来触发 load_dotenv，换个入口（自检脚本、离线用例）就会
# 静默退回默认密码，并报一个误导性的 Access denied。
load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)

DB_HOST = os.environ.get("DB_HOST", "127.0.0.1")
DB_PORT = int(os.environ.get("DB_PORT", "3306"))
DB_USER = os.environ.get("DB_USER", "root")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "000000")
DB_NAME = os.environ.get("DB_NAME", "a3_campus")

CONNECT_TIMEOUT = 5


class DBError(RuntimeError):
    """数据库不可用或语句失败。"""


def _connect(with_db: bool = True):
    try:
        return pymysql.connect(
            host=DB_HOST,
            port=DB_PORT,
            user=DB_USER,
            password=DB_PASSWORD,
            database=DB_NAME if with_db else None,
            charset="utf8mb4",
            cursorclass=DictCursor,
            connect_timeout=CONNECT_TIMEOUT,
            autocommit=True,
        )
    except Exception as exc:  # noqa: BLE001 - 统一包装成可读错误
        raise DBError(f"连不上 MySQL（{DB_USER}@{DB_HOST}:{DB_PORT}/{DB_NAME}）：{exc}") from exc


@contextmanager
def cursor():
    conn = _connect()
    try:
        with conn.cursor() as cur:
            yield cur
    finally:
        conn.close()


def query(sql: str, params: Sequence[Any] | None = None) -> list[dict]:
    """执行 SELECT，返回字典列表。"""
    with cursor() as cur:
        cur.execute(sql, params or ())
        return list(cur.fetchall())


def query_one(sql: str, params: Sequence[Any] | None = None) -> dict | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: Sequence[Any] | None = None) -> int:
    """执行 INSERT/UPDATE/DELETE，返回自增 id（INSERT）或影响行数。"""
    with cursor() as cur:
        cur.execute(sql, params or ())
        return cur.lastrowid or cur.rowcount


def execute_many(sql: str, seq: Iterable[Sequence[Any]]) -> int:
    with cursor() as cur:
        cur.executemany(sql, list(seq))
        return cur.rowcount


def health() -> dict:
    """给自检与后台用的连通性探测。"""
    try:
        row = query_one("SELECT VERSION() AS version, DATABASE() AS db")
        tables = query(
            "SELECT TABLE_NAME AS name FROM information_schema.tables WHERE table_schema = %s",
            (DB_NAME,),
        )
        return {"ok": True, "version": row["version"], "db": row["db"],
                "tables": sorted(t["name"] for t in tables)}
    except DBError as exc:
        return {"ok": False, "error": str(exc)}


def init_schema(schema_path: str) -> None:
    """执行 schema.sql（幂等，建库建表都用 IF NOT EXISTS）。"""
    with open(schema_path, "r", encoding="utf-8") as f:
        sql = f.read()
    conn = _connect(with_db=False)
    try:
        with conn.cursor() as cur:
            for stmt in _split_statements(sql):
                cur.execute(stmt)
    finally:
        conn.close()


def _split_statements(sql: str) -> list[str]:
    """按分号切分，跳过注释行与空语句。"""
    out: list[str] = []
    buf: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        buf.append(line)
        if stripped.endswith(";"):
            stmt = "\n".join(buf).strip().rstrip(";").strip()
            if stmt:
                out.append(stmt)
            buf = []
    tail = "\n".join(buf).strip().rstrip(";").strip()
    if tail:
        out.append(tail)
    return out
