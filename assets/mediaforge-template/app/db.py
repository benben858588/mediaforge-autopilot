"""SQLite 状态库：所有环节都往这里记账，学习引擎只读这张账。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterable

from .config import cfg

SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    platform    TEXT,
    account     TEXT,
    angle       TEXT,
    keyword     TEXT,
    title_hint  TEXT,
    score       REAL DEFAULT 0,
    status      TEXT DEFAULT 'new',   -- new / used / dropped
    UNIQUE(platform, account, title_hint)
);

CREATE TABLE IF NOT EXISTS posts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT,
    topic_id    INTEGER,
    platform    TEXT NOT NULL,
    account     TEXT NOT NULL,
    title       TEXT,
    body        TEXT,
    tags        TEXT,                 -- JSON list
    images      TEXT,                 -- JSON list of absolute paths
    meta        TEXT,                 -- JSON: arms/engine/prompt 版本等
    status      TEXT DEFAULT 'draft', -- draft/queued/publishing/published/failed/skipped
    remote_url  TEXT,
    publish_at  TEXT,
    error       TEXT,
    run_id      TEXT
);

CREATE TABLE IF NOT EXISTS metrics (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id     INTEGER NOT NULL,
    platform    TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    day         INTEGER,              -- 发布后第几天
    views       INTEGER DEFAULT 0,
    likes       INTEGER DEFAULT 0,
    collects    INTEGER DEFAULT 0,
    comments    INTEGER DEFAULT 0,
    shares      INTEGER DEFAULT 0,
    follows     INTEGER DEFAULT 0,
    reward      REAL,
    raw         TEXT,
    UNIQUE(post_id, day)
);

CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    level       TEXT NOT NULL,        -- info / warn / error
    stage       TEXT,
    message     TEXT,
    payload     TEXT
);

CREATE INDEX IF NOT EXISTS idx_posts_status ON posts(status);
CREATE INDEX IF NOT EXISTS idx_metrics_post ON metrics(post_id);
"""


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@contextmanager
def conn():
    c = sqlite3.connect(cfg().db_path, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init() -> None:
    with conn() as c:
        c.executescript(SCHEMA)


def log(level: str, stage: str, message: str, payload: Any = None) -> None:
    with conn() as c:
        c.execute(
            "INSERT INTO events(ts, level, stage, message, payload) VALUES (?,?,?,?,?)",
            (now(), level, stage, message, json.dumps(payload, ensure_ascii=False) if payload else None),
        )


def one(sql: str, args: Iterable = ()) -> sqlite3.Row | None:
    with conn() as c:
        return c.execute(sql, args).fetchone()


def all_rows(sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
    with conn() as c:
        return c.execute(sql, args).fetchall()


def exec_sql(sql: str, args: Iterable = ()) -> int:
    with conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid or 0


def insert_post(**kw: Any) -> int:
    kw.setdefault("created_at", now())
    cols = ", ".join(kw)
    marks = ", ".join("?" * len(kw))
    return exec_sql(f"INSERT INTO posts({cols}) VALUES ({marks})", tuple(kw.values()))


def update_post(post_id: int, **kw: Any) -> None:
    kw["updated_at"] = now()
    sets = ", ".join(f"{k}=?" for k in kw)
    exec_sql(f"UPDATE posts SET {sets} WHERE id=?", (*kw.values(), post_id))
