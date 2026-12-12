"""
memory/session_store.py — Searchable episodic conversation history (SQLite FTS5 + LIKE fallback).

Privacy:
- Stored locally under get_user_data_dir() / "session_history.db".
- All text and tool arguments are passed through redact_secret() before writing.
- Respects retention_days (default 180; 0 = "never store").
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from memory.config_manager import get_user_data_dir, load_api_keys, redact_secret

logger = logging.getLogger(__name__)

_DEFAULT_RETENTION_DAYS = 180


def get_history_retention_days() -> int:
    """Return configured history retention in days (0 = never store)."""
    try:
        keys = load_api_keys()
        val = keys.get("history_retention_days", _DEFAULT_RETENTION_DAYS)
        return max(0, int(val))
    except Exception:
        return _DEFAULT_RETENTION_DAYS


class SessionStore:
    """Thread-safe SQLite store for conversation turns and session summaries."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._db_path = Path(db_path) if db_path else (get_user_data_dir() / "session_history.db")
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._fts_available = False
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    language TEXT DEFAULT '',
                    tool_calls TEXT DEFAULT '[]'
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_ts ON turns(timestamp)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS session_summaries (
                    session_id TEXT PRIMARY KEY,
                    timestamp TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    keywords TEXT DEFAULT '[]'
                )
                """
            )
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts
                    USING fts5(text, tool_calls, content='turns', content_rowid='id')
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS turns_ai AFTER INSERT ON turns BEGIN
                        INSERT INTO turns_fts(rowid, text, tool_calls)
                        VALUES (new.id, new.text, new.tool_calls);
                    END
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS turns_ad AFTER DELETE ON turns BEGIN
                        INSERT INTO turns_fts(turns_fts, rowid, text, tool_calls)
                        VALUES ('delete', old.id, old.text, old.tool_calls);
                    END
                    """
                )
                self._fts_available = True
            except sqlite3.OperationalError:
                self._fts_available = False

    def record_turn(
        self,
        session_id: str,
        role: str,
        text: str,
        language: str = "",
        tool_calls: Optional[list[dict[str, Any]]] = None,
        timestamp: Optional[str] = None,
        retention_days: Optional[int] = None,
    ) -> Optional[int]:
        """Record a single conversation turn. Returns row id or None if retention==0."""
        ret = get_history_retention_days() if retention_days is None else max(0, int(retention_days))
        if ret == 0:
            return None

        ts = timestamp or datetime.now(timezone.utc).isoformat()
        clean_text = redact_secret(str(text or ""))
        clean_tools: list[dict[str, Any]] = []
        for tc in tool_calls or []:
            if not isinstance(tc, dict):
                continue
            args_str = redact_secret(json.dumps(tc.get("args", {}), default=str))
            try:
                args_val = json.loads(args_str)
            except Exception:
                args_val = args_str
            clean_tools.append(
                {
                    "name": str(tc.get("name", "")),
                    "args": args_val,
                    "status": str(tc.get("status", "")),
                }
            )
        tools_json = json.dumps(clean_tools, ensure_ascii=False)

        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO turns (timestamp, session_id, role, text, language, tool_calls) VALUES (?, ?, ?, ?, ?, ?)",
                (ts, str(session_id), str(role), clean_text, str(language or ""), tools_json),
            )
            return cur.lastrowid

    def search(
        self,
        query: str,
        days: Optional[int] = None,
        limit: int = 20,
        use_fts: bool = True,
    ) -> list[dict[str, Any]]:
        """Search turns by query (FTS5 when available, LIKE fallback)."""
        q = (query or "").strip()
        lim = max(1, min(int(limit or 20), 100))
        cutoff_iso: Optional[str] = None
        if days is not None and int(days) > 0:
            cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=int(days))).isoformat()

        with self._lock, self._connect() as conn:
            if not q:
                if cutoff_iso:
                    rows = conn.execute(
                        "SELECT * FROM turns WHERE timestamp >= ? ORDER BY id DESC LIMIT ?",
                        (cutoff_iso, lim),
                    ).fetchall()
                else:
                    rows = conn.execute("SELECT * FROM turns ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
                return [self._row_to_dict(r) for r in rows]

            if use_fts and self._fts_available:
                try:
                    fts_q = '"' + q.replace('"', '""') + '"'
                    if cutoff_iso:
                        rows = conn.execute(
                            """
                            SELECT t.* FROM turns t
                            JOIN turns_fts f ON t.id = f.rowid
                            WHERE turns_fts MATCH ? AND t.timestamp >= ?
                            ORDER BY t.id DESC LIMIT ?
                            """,
                            (fts_q, cutoff_iso, lim),
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            """
                            SELECT t.* FROM turns t
                            JOIN turns_fts f ON t.id = f.rowid
                            WHERE turns_fts MATCH ?
                            ORDER BY t.id DESC LIMIT ?
                            """,
                            (fts_q, lim),
                        ).fetchall()
                    return [self._row_to_dict(r) for r in rows]
                except sqlite3.OperationalError:
                    pass

            # LIKE fallback
            like_q = f"%{q}%"
            if cutoff_iso:
                rows = conn.execute(
                    """
                    SELECT * FROM turns
                    WHERE (text LIKE ? OR tool_calls LIKE ?) AND timestamp >= ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (like_q, like_q, cutoff_iso, lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM turns
                    WHERE text LIKE ? OR tool_calls LIKE ?
                    ORDER BY id DESC LIMIT ?
                    """,
                    (like_q, like_q, lim),
                ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def recent(self, n: int = 10) -> list[dict[str, Any]]:
        """Return the most recent n turns."""
        lim = max(1, min(int(n or 10), 100))
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM turns ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def save_session_summary(
        self,
        session_id: str,
        summary: str,
        keywords: Optional[list[str]] = None,
        timestamp: Optional[str] = None,
    ) -> None:
        ts = timestamp or datetime.now(timezone.utc).isoformat()
        clean_summary = redact_secret(str(summary or ""))
        kw_json = json.dumps([redact_secret(str(k)) for k in (keywords or [])], ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO session_summaries (session_id, timestamp, summary, keywords)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    timestamp=excluded.timestamp,
                    summary=excluded.summary,
                    keywords=excluded.keywords
                """,
                (str(session_id), ts, clean_summary, kw_json),
            )

    def get_session_summary(self, session_id: str) -> Optional[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM session_summaries WHERE session_id = ?",
                (str(session_id),),
            ).fetchone()
        if not row:
            return None
        return {
            "session_id": row["session_id"],
            "timestamp": row["timestamp"],
            "summary": row["summary"],
            "keywords": json.loads(row["keywords"] or "[]"),
        }

    def prune_expired(self, retention_days: Optional[int] = None) -> int:
        """Delete turns older than retention_days. Returns deleted count."""
        ret = get_history_retention_days() if retention_days is None else max(0, int(retention_days))
        if ret == 0:
            return self.clear_history()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=ret)).isoformat()
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM turns WHERE timestamp < ?", (cutoff,))
            conn.execute("DELETE FROM session_summaries WHERE timestamp < ?", (cutoff,))
            return cur.rowcount

    def clear_history(self) -> int:
        """Delete all turns and session summaries. Returns deleted turn count."""
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM turns")
            conn.execute("DELETE FROM session_summaries")
            return cur.rowcount

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        try:
            tc = json.loads(row["tool_calls"] or "[]")
        except Exception:
            tc = []
        return {
            "id": row["id"],
            "timestamp": row["timestamp"],
            "session_id": row["session_id"],
            "role": row["role"],
            "text": row["text"],
            "language": row["language"],
            "tool_calls": tc,
        }


_default_store: Optional[SessionStore] = None
_store_lock = threading.Lock()


def get_session_store() -> SessionStore:
    global _default_store
    with _store_lock:
        if _default_store is None:
            _default_store = SessionStore()
        return _default_store
