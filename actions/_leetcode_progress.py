"""
actions/_leetcode_progress.py — Thread-safe SQLite WAL progress & spaced-repetition store.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional

DEFAULT_DB_PATH = Path("memory/leetcode_progress.db")


class LeetCodeProgressStore:
    """Persists problem attempts, spaced-repetition schedules, and study sessions."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS problems (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT UNIQUE NOT NULL,
                    platform TEXT NOT NULL DEFAULT 'LeetCode',
                    difficulty TEXT NOT NULL DEFAULT 'Medium',
                    topics TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'solved',
                    attempts INTEGER NOT NULL DEFAULT 1,
                    hint_level_max INTEGER NOT NULL DEFAULT 0,
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    next_review REAL NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT ''
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    date TEXT PRIMARY KEY,
                    minutes INTEGER NOT NULL DEFAULT 0,
                    solved_count INTEGER NOT NULL DEFAULT 0
                )
            """)

    @staticmethod
    def _compute_next_review(outcome: str, attempts: int, now: float) -> float:
        if outcome == "solved":
            return 0.0
        # Spaced repetition: 2 days -> 7 days -> 21 days
        days = 2 if attempts <= 1 else (7 if attempts == 2 else 21)
        return now + days * 86400.0

    def log_result(
        self,
        title: str,
        platform: str = "LeetCode",
        difficulty: str = "Medium",
        topics: Optional[list[str]] = None,
        outcome: str = "solved",
        time_minutes: int = 0,
        notes: str = "",
        hint_level: int = 0,
    ) -> dict[str, Any]:
        now = time.time()
        topics_json = json.dumps(topics or [])
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM problems WHERE title = ?", (title,)).fetchone()
            if row is None:
                next_rev = self._compute_next_review(outcome, 1, now)
                conn.execute(
                    """
                    INSERT INTO problems
                    (title, platform, difficulty, topics, status, attempts, hint_level_max, first_seen, last_seen, next_review, notes)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
                    """,
                    (title, platform, difficulty, topics_json, outcome, hint_level, now, now, next_rev, notes),
                )
            else:
                attempts = int(row["attempts"]) + 1
                max_hint = max(int(row["hint_level_max"]), hint_level)
                next_rev = self._compute_next_review(outcome, attempts, now)
                conn.execute(
                    """
                    UPDATE problems
                    SET platform=?, difficulty=?, topics=?, status=?, attempts=?, hint_level_max=?,
                        last_seen=?, next_review=?, notes=?
                    WHERE title=?
                    """,
                    (platform, difficulty, topics_json, outcome, attempts, max_hint, now, next_rev, notes, title),
                )

            today = time.strftime("%Y-%m-%d", time.localtime(now))
            solved_inc = 1 if outcome == "solved" else 0
            conn.execute(
                """
                INSERT INTO sessions (date, minutes, solved_count)
                VALUES (?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    minutes = minutes + excluded.minutes,
                    solved_count = solved_count + excluded.solved_count
                """,
                (today, int(time_minutes or 0), solved_inc),
            )
        return {"title": title, "status": outcome, "next_review": next_rev}

    def get_due_revisions(self, now: Optional[float] = None) -> list[dict[str, Any]]:
        ts = now if now is not None else time.time()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM problems WHERE next_review > 0 AND next_review <= ? ORDER BY next_review ASC",
                (ts,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_stats(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM problems").fetchall()
            by_diff = {"Easy": 0, "Medium": 0, "Hard": 0}
            solved_total = 0
            topic_counts: dict[str, int] = {}
            for r in rows:
                if r["status"] == "solved":
                    solved_total += 1
                    d = r["difficulty"]
                    if d in by_diff:
                        by_diff[d] += 1
                try:
                    for t in json.loads(r["topics"] or "[]"):
                        topic_counts[t] = topic_counts.get(t, 0) + 1
                except Exception:
                    pass
            due = len(self.get_due_revisions())
            return {
                "total_logged": len(rows),
                "solved_total": solved_total,
                "target_total": 280,
                "by_difficulty": by_diff,
                "topic_counts": topic_counts,
                "due_revisions": due,
            }
