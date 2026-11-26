"""SQLite persistence: scan history/results and the local document repository
(previous submissions that new uploads are compared against, like Turnitin's
student-paper repository)."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone

from .config import settings

_DB = settings.data_dir / "origincheck.db"
_lock = threading.Lock()
_conn = sqlite3.connect(_DB, check_same_thread=False)
_conn.row_factory = sqlite3.Row
_conn.executescript("""
CREATE TABLE IF NOT EXISTS scans (
    id TEXT PRIMARY KEY, filename TEXT, created_at TEXT, status TEXT, stage TEXT,
    progress REAL DEFAULT 0, word_count INTEGER, similarity REAL, ai_score REAL,
    options TEXT, result TEXT, error TEXT
);
CREATE TABLE IF NOT EXISTS repository (
    id TEXT PRIMARY KEY, scan_id TEXT, title TEXT, created_at TEXT, text TEXT
);
""")
_conn.commit()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_scan(scan_id: str, filename: str, options: dict) -> None:
    with _lock:
        _conn.execute("INSERT INTO scans (id, filename, created_at, status, stage, options) VALUES (?,?,?,?,?,?)",
                      (scan_id, filename, now(), "queued", "Queued", json.dumps(options)))
        _conn.commit()


def update_scan(scan_id: str, **fields) -> None:
    if "result" in fields and not isinstance(fields["result"], str):
        fields["result"] = json.dumps(fields["result"])
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _lock:
        _conn.execute(f"UPDATE scans SET {cols} WHERE id = ?", (*fields.values(), scan_id))
        _conn.commit()


def get_scan(scan_id: str) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM scans WHERE id = ?", (scan_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["options"] = json.loads(d["options"] or "{}")
    d["result"] = json.loads(d["result"]) if d["result"] else None
    return d


def list_scans(limit: int = 100) -> list[dict]:
    with _lock:
        rows = _conn.execute(
            "SELECT id, filename, created_at, status, word_count, similarity, ai_score FROM scans "
            "ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def delete_scan(scan_id: str) -> bool:
    with _lock:
        cur = _conn.execute("DELETE FROM scans WHERE id = ?", (scan_id,))
        _conn.execute("DELETE FROM repository WHERE scan_id = ?", (scan_id,))
        _conn.commit()
    return cur.rowcount > 0


def mark_interrupted() -> None:
    """Scans that were running when the server stopped can't resume."""
    with _lock:
        _conn.execute("UPDATE scans SET status='error', error='Server restarted during the scan.' "
                      "WHERE status IN ('queued', 'running')")
        _conn.commit()


def add_to_repository(scan_id: str, title: str, text: str) -> None:
    with _lock:
        _conn.execute("INSERT OR REPLACE INTO repository VALUES (?,?,?,?,?)", (scan_id, scan_id, title, now(), text))
        _conn.commit()


def repository_docs(exclude_scan: str | None = None, limit: int = 300) -> list[dict]:
    with _lock:
        rows = _conn.execute("SELECT id, title, created_at, text FROM repository WHERE scan_id != ? "
                             "ORDER BY created_at DESC LIMIT ?", (exclude_scan or "", limit)).fetchall()
    return [dict(r) for r in rows]


def repository_count() -> int:
    with _lock:
        return _conn.execute("SELECT COUNT(*) FROM repository").fetchone()[0]
