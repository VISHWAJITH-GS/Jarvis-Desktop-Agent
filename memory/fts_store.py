"""Phase 4 SQLite WAL + FTS5 (porter unicode61) memory store with RRF and injection quarantine."""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

_SECRET_RE = re.compile(r"(AIza[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z]{20,}|Bearer\s+[0-9A-Za-z._-]+|-----BEGIN PRIVATE KEY-----)")
_INJECTION_RE = re.compile(r"(ignore previous instructions|system prompt:|forget safety rules)", re.I)


def redact_secrets(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", text or "")


def is_injection_quarantined(text: str) -> bool:
    return bool(_INJECTION_RE.search(text or ""))


def should_retrieve(query: str) -> bool:
    """<1ms retrieval gate: skip trivial greetings/commands."""
    q = (query or "").strip().lower()
    if len(q) < 4:
        return False
    if q in ("hi", "hello", "hey", "thanks", "thank you", "ok", "okay", "stop", "yes", "no"):
        return False
    return True


def rrf_fuse(bm25_ids: list[int], cosine_ids: list[int], k: int = 60) -> list[int]:
    scores: dict[int, float] = {}
    for rank, doc_id in enumerate(bm25_ids):
        scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank + 1)
    for rank, doc_id in enumerate(cosine_ids):
        scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (k + rank + 1)
    return [doc_id for doc_id, _ in sorted(scores.items(), key=lambda kv: kv[1], reverse=True)]


def pack_reference_data(items: list[str], char_budget: int = 1500) -> str:
    packed: list[str] = []
    used = 0
    for item in items:
        clean = redact_secrets(item.strip())
        if not clean:
            continue
        if used + len(clean) + 1 > char_budget:
            break
        packed.append(clean)
        used += len(clean) + 1
    if not packed:
        return ""
    return "<reference_data>\n" + "\n".join(packed) + "\n</reference_data>"


class FTS5MemoryStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS facts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    superseded_by INTEGER,
                    quarantined INTEGER NOT NULL DEFAULT 0,
                    created_ts REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
                    key, value, content='facts', content_rowid='id', tokenize='porter unicode61'
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(
                    summary, tokenize='porter unicode61'
                )
                """
            )
            conn.commit()

    def upsert_fact(self, key: str, value: str) -> int:
        quarantined = 1 if is_injection_quarantined(value) else 0
        clean_val = redact_secrets(value)
        now = time.time()
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute(
                "INSERT INTO facts (key, value, superseded_by, quarantined, created_ts) VALUES (?, ?, NULL, ?, ?)",
                (key, clean_val, quarantined, now),
            )
            new_id = int(cur.lastrowid)
            conn.execute("UPDATE facts SET superseded_by = ? WHERE key = ? AND id != ? AND superseded_by IS NULL", (new_id, key, new_id))
            if not quarantined:
                conn.execute("INSERT INTO facts_fts (rowid, key, value) VALUES (?, ?, ?)", (new_id, key, clean_val))
            conn.commit()
            return new_id

    def add_episode(self, summary: str) -> None:
        if is_injection_quarantined(summary):
            return
        clean = redact_secrets(summary)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("INSERT INTO episodes_fts (summary) VALUES (?)", (clean,))
            conn.commit()

    def search_facts(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        if not should_retrieve(query):
            return []
        tokens = [re.sub(r"[^a-zA-Z0-9_]", "", t) for t in query.split()]
        fts_q = " OR ".join(t for t in tokens if t)
        if not fts_q:
            return []
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT f.id, f.key, f.value
                FROM facts_fts
                JOIN facts f ON f.id = facts_fts.rowid
                WHERE facts_fts MATCH ? AND f.superseded_by IS NULL AND f.quarantined = 0
                ORDER BY bm25(facts_fts)
                LIMIT ?
                """,
                (fts_q, limit),
            ).fetchall()
            return [dict(r) for r in rows]
