"""
database.py — SQLite (чистый sqlite3), три таблицы по ТЗ выпускного проекта:
  documents  — сырьё: title + text
  reviews    — рецензии: review_json текстом + needs_review + error
  audit_runs — журнал каждого запуска: action, input, output, status, error, duration_ms
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

from app.config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    title      TEXT NOT NULL,
    text       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reviews (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at   TEXT NOT NULL,
    document_id  INTEGER NOT NULL,
    review_json  TEXT NOT NULL,
    needs_review INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    FOREIGN KEY (document_id) REFERENCES documents(id)
);

CREATE TABLE IF NOT EXISTS audit_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    action      TEXT NOT NULL,
    input       TEXT,
    output      TEXT,
    status      TEXT NOT NULL,
    error       TEXT,
    duration_ms INTEGER
);

CREATE INDEX IF NOT EXISTS idx_reviews_document ON reviews(document_id);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_runs(action);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Соединение на одну операцию: безопасно для потоков FastAPI."""
    conn = sqlite3.connect(settings.db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.executescript(SCHEMA)


# ---------- documents ----------

def insert_document(title: str, text: str) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO documents (created_at, title, text) VALUES (?, ?, ?)",
            (utc_now(), title, text),
        )
        return int(cur.lastrowid)


def get_document(document_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM documents WHERE id = ?", (document_id,)
        ).fetchone()
    return dict(row) if row else None


def list_documents(limit: int = 50) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, created_at, title FROM documents ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- reviews ----------

def insert_review(
    document_id: int,
    review_json: str,
    needs_review: bool,
    error: str | None = None,
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO reviews (created_at, document_id, review_json, needs_review, error) "
            "VALUES (?, ?, ?, ?, ?)",
            (utc_now(), document_id, review_json, int(needs_review), error),
        )
        return int(cur.lastrowid)


def get_review(review_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM reviews WHERE id = ?", (review_id,)
        ).fetchone()
    return dict(row) if row else None


def list_reviews(limit: int = 50) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, created_at, document_id, needs_review, error "
            "FROM reviews ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------- audit_runs ----------

def insert_audit(
    *,
    action: str,
    status: str,
    input_text: str | None = None,
    output_text: str | None = None,
    error: str | None = None,
    duration_ms: int | None = None,
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO audit_runs (created_at, action, input, output, status, error, duration_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (utc_now(), action, input_text, output_text, status, error, duration_ms),
        )
        return int(cur.lastrowid)


def list_audit(limit: int = 50) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def stats() -> dict[str, int]:
    with get_conn() as conn:
        documents = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        reviews = conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
        audit = conn.execute("SELECT COUNT(*) FROM audit_runs").fetchone()[0]
        needs = conn.execute(
            "SELECT COUNT(*) FROM reviews WHERE needs_review = 1"
        ).fetchone()[0]
    return {
        "documents": documents,
        "reviews": reviews,
        "audit_runs": audit,
        "needs_review": needs,
    }


if __name__ == "__main__":
    init_db()
    print(f"База готова: {settings.db_path}")
    with get_conn() as conn:
        tables = [
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        print(f"Таблицы: {', '.join(tables)}")
        for table in tables:
            cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
            print(f"  {table}: {', '.join(c[1] for c in cols)}")
    print(f"Счётчики: {stats()}")