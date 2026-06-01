"""
Lightweight SQLite persistence: per-channel/thread conversation memory.
Atomic writes via WAL mode. No ORM, just stdlib sqlite3.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "coworker.db"
_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.execute("PRAGMA journal_mode=WAL;")
    c.execute("PRAGMA synchronous=NORMAL;")
    return c


def init_db():
    with _lock, _conn() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                thread    TEXT NOT NULL,
                role      TEXT NOT NULL,
                content   TEXT NOT NULL,
                ts        REAL NOT NULL
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_thread ON messages(thread, ts)")


def add_message(thread: str, role: str, content: str):
    with _lock, _conn() as c:
        c.execute("INSERT INTO messages(thread, role, content, ts) VALUES (?,?,?,?)",
                  (thread, role, content, time.time()))


def get_history(thread: str, limit: int = 12) -> list[dict]:
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT role, content FROM messages WHERE thread=? ORDER BY ts DESC LIMIT ?",
            (thread, limit),
        ).fetchall()
    return [{"role": r, "content": ct} for r, ct in reversed(rows)]


def clear_thread(thread: str):
    with _lock, _conn() as c:
        c.execute("DELETE FROM messages WHERE thread=?", (thread,))
