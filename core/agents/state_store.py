"""SQLite WAL persisted state, run logs, and chat history store for small operative agents."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Optional

MAX_NOTES_CHARS = 1024
MAX_SEEN_IDS = 200
MAX_RUNS_PER_AGENT = 100
MAX_CHAT_MESSAGES_PER_AGENT = 40
MAX_CHAT_MESSAGE_CHARS = 2000
MAX_TASK_EXECUTIONS_PER_AGENT = 50


def compress_notes(notes: str, max_chars: int = MAX_NOTES_CHARS) -> str:
    text = (notes or "").strip()
    if len(text) <= max_chars:
        return text
    return "... " + text[-(max_chars - 4) :]


@dataclass
class AgentState:
    name: str
    last_run: float = 0.0
    last_result_summary: str = ""
    cursor: str = ""
    seen_ids: list[str] = field(default_factory=list)
    notes: str = ""
    consecutive_failures: int = 0
    daily_date: str = ""
    daily_runs: int = 0
    daily_tokens: int = 0

    def roll_daily(self, today_str: Optional[str] = None) -> None:
        today = today_str or date.today().isoformat()
        if self.daily_date != today:
            self.daily_date = today
            self.daily_runs = 0
            self.daily_tokens = 0


class AgentStateStore:
    """Thread-safe SQLite WAL store using one connection per thread."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = (
            Path(db_path)
            if db_path
            else (Path(__file__).resolve().parent.parent.parent / "memory" / "agent_states.db")
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            self._local.conn = conn
        return conn

    def close_thread_connection(self) -> None:
        conn: Optional[sqlite3.Connection] = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def _init_db(self) -> None:
        """Initialize tables with additive, idempotent migrations."""
        conn = self._conn()
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_states (
                name TEXT PRIMARY KEY,
                last_run REAL NOT NULL,
                last_result_summary TEXT NOT NULL,
                cursor TEXT NOT NULL,
                seen_ids_json TEXT NOT NULL,
                notes TEXT NOT NULL
            )
            """
        )
        # Additive column migrations for Step 2b runtime controls
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(agent_states)").fetchall()}
        migrations = (
            ("consecutive_failures", "INTEGER NOT NULL DEFAULT 0"),
            ("daily_date", "TEXT NOT NULL DEFAULT ''"),
            ("daily_runs", "INTEGER NOT NULL DEFAULT 0"),
            ("daily_tokens", "INTEGER NOT NULL DEFAULT 0"),
        )
        for col_name, col_def in migrations:
            if col_name not in cols:
                conn.execute(f"ALTER TABLE agent_states ADD COLUMN {col_name} {col_def}")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_name TEXT NOT NULL,
                started_at REAL NOT NULL,
                duration_ms REAL NOT NULL,
                steps INTEGER NOT NULL,
                outcome TEXT NOT NULL,
                summary TEXT NOT NULL,
                verdicts_json TEXT NOT NULL DEFAULT '[]',
                unattended INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_runs_name_ts ON agent_runs(agent_name, started_at DESC)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS agent_chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_name TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                ts REAL NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_chat_name_id ON agent_chat_history(agent_name, id DESC)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS task_executions (
                task_id TEXT PRIMARY KEY,
                agent_name TEXT NOT NULL,
                objective TEXT NOT NULL,
                state TEXT NOT NULL,
                final_status TEXT,
                current_step INTEGER NOT NULL DEFAULT 0,
                total_steps INTEGER NOT NULL DEFAULT 0,
                record_json TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_exec_agent_ts ON task_executions(agent_name, updated_at DESC)"
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute("INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('version', '4')")
        conn.commit()

    def load(self, name: str) -> AgentState:
        conn = self._conn()
        row = conn.execute("SELECT * FROM agent_states WHERE name = ?", (name,)).fetchone()
        if row is None:
            return AgentState(name=name)
        return AgentState(
            name=row["name"],
            last_run=float(row["last_run"]),
            last_result_summary=row["last_result_summary"],
            cursor=row["cursor"],
            seen_ids=list(json.loads(row["seen_ids_json"] or "[]")),
            notes=row["notes"],
            consecutive_failures=int(row["consecutive_failures"] or 0),
            daily_date=str(row["daily_date"] or ""),
            daily_runs=int(row["daily_runs"] or 0),
            daily_tokens=int(row["daily_tokens"] or 0),
        )

    def save(self, state: AgentState) -> None:
        bounded_seen = state.seen_ids[-MAX_SEEN_IDS:]
        bounded_notes = compress_notes(state.notes, MAX_NOTES_CHARS)
        conn = self._conn()
        conn.execute(
            """
            INSERT OR REPLACE INTO agent_states
            (name, last_run, last_result_summary, cursor, seen_ids_json, notes,
             consecutive_failures, daily_date, daily_runs, daily_tokens)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                state.name,
                state.last_run or time.time(),
                state.last_result_summary[:500],
                state.cursor,
                json.dumps(bounded_seen),
                bounded_notes,
                int(state.consecutive_failures),
                str(state.daily_date or ""),
                int(state.daily_runs),
                int(state.daily_tokens),
            ),
        )
        conn.commit()

    def delete_state(self, name: str) -> None:
        conn = self._conn()
        conn.execute("DELETE FROM agent_states WHERE name = ?", (name,))
        conn.execute("DELETE FROM agent_runs WHERE agent_name = ?", (name,))
        conn.execute("DELETE FROM agent_chat_history WHERE agent_name = ?", (name,))
        conn.execute("DELETE FROM task_executions WHERE agent_name = ?", (name,))
        conn.commit()

    def record_run(
        self,
        agent_name: str,
        *,
        duration_ms: float,
        steps: int,
        outcome: str,
        summary: str,
        verdicts: Optional[list[dict[str, Any]]] = None,
        unattended: bool = True,
        started_at: Optional[float] = None,
    ) -> None:
        ts = started_at if started_at is not None else time.time()
        conn = self._conn()
        conn.execute(
            """
            INSERT INTO agent_runs
            (agent_name, started_at, duration_ms, steps, outcome, summary, verdicts_json, unattended)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                agent_name,
                ts,
                float(duration_ms),
                int(steps),
                str(outcome)[:64],
                str(summary)[:500],
                json.dumps(verdicts or []),
                1 if unattended else 0,
            ),
        )
        conn.execute(
            """
            DELETE FROM agent_runs
            WHERE agent_name = ? AND id NOT IN (
                SELECT id FROM agent_runs WHERE agent_name = ? ORDER BY id DESC LIMIT ?
            )
            """,
            (agent_name, agent_name, MAX_RUNS_PER_AGENT),
        )
        conn.commit()

    def get_runs(self, agent_name: str, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._conn()
        rows = conn.execute(
            """
            SELECT id, agent_name, started_at, duration_ms, steps, outcome, summary, verdicts_json, unattended
            FROM agent_runs
            WHERE agent_name = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (agent_name, max(1, int(limit))),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "agent_name": r["agent_name"],
                "started_at": r["started_at"],
                "duration_ms": r["duration_ms"],
                "steps": r["steps"],
                "outcome": r["outcome"],
                "summary": r["summary"],
                "verdicts": json.loads(r["verdicts_json"] or "[]"),
                "unattended": bool(r["unattended"]),
            }
            for r in rows
        ]

    def append_chat(self, agent_name: str, role: str, content: str) -> None:
        clean_role = "assistant" if role == "assistant" else "user"
        clean_content = str(content or "")[:MAX_CHAT_MESSAGE_CHARS]
        conn = self._conn()
        conn.execute(
            """
            INSERT INTO agent_chat_history (agent_name, role, content, ts)
            VALUES (?, ?, ?, ?)
            """,
            (agent_name, clean_role, clean_content, time.time()),
        )
        conn.execute(
            """
            DELETE FROM agent_chat_history
            WHERE agent_name = ? AND id NOT IN (
                SELECT id FROM agent_chat_history WHERE agent_name = ? ORDER BY id DESC LIMIT ?
            )
            """,
            (agent_name, agent_name, MAX_CHAT_MESSAGES_PER_AGENT),
        )
        conn.commit()

    def get_chat_history(self, agent_name: str, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._conn()
        rows = conn.execute(
            """
            SELECT role, content, ts
            FROM agent_chat_history
            WHERE agent_name = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (agent_name, max(1, int(limit))),
        ).fetchall()
        return [{"role": r["role"], "content": r["content"], "ts": r["ts"]} for r in reversed(rows)]

    def clear_chat_history(self, agent_name: str) -> None:
        conn = self._conn()
        conn.execute("DELETE FROM agent_chat_history WHERE agent_name = ?", (agent_name,))
        conn.commit()

    def save_task_execution(self, record: dict[str, Any]) -> None:
        conn = self._conn()
        agent_name = str(record.get("agent_name") or "")
        conn.execute(
            """
            INSERT OR REPLACE INTO task_executions
            (task_id, agent_name, objective, state, final_status, current_step, total_steps, record_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(record.get("task_id") or ""),
                agent_name,
                str(record.get("objective") or "")[:500],
                str(record.get("state") or "IDLE"),
                record.get("final_status"),
                int(record.get("current_step") or 0),
                int(record.get("total_steps") or 0),
                json.dumps(record, default=str),
                float(record.get("updated_at") or time.time()),
            ),
        )
        conn.execute(
            """
            DELETE FROM task_executions
            WHERE agent_name = ? AND task_id NOT IN (
                SELECT task_id FROM task_executions WHERE agent_name = ? ORDER BY updated_at DESC LIMIT ?
            )
            """,
            (agent_name, agent_name, MAX_TASK_EXECUTIONS_PER_AGENT),
        )
        conn.commit()

    def get_task_executions(self, agent_name: str, limit: int = 10) -> list[dict[str, Any]]:
        conn = self._conn()
        rows = conn.execute(
            """
            SELECT record_json FROM task_executions
            WHERE agent_name = ?
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (agent_name, max(1, int(limit))),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                out.append(json.loads(r["record_json"]))
            except Exception:
                continue
        return out

    def get_latest_task_execution(self, agent_name: str) -> Optional[dict[str, Any]]:
        rows = self.get_task_executions(agent_name, limit=1)
        return rows[0] if rows else None
