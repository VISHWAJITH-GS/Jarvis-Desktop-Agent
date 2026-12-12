"""
core/startup/student_briefing.py — Concurrent Student Startup Briefing orchestrator.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from core.domain.briefing import BriefingItem, BriefingReport, BriefingSection
from core.domain.result import ActionResult
from core.startup.collectors.assessments import collect_assessments
from core.startup.collectors.events import collect_events
from core.startup.collectors.mail import collect_mail
from core.startup.collectors.news import collect_news

DEFAULT_DEDUP_DB = Path("memory/student_briefing_dedup.db")

_COLLECTORS: dict[str, Callable[[dict[str, Any]], ActionResult]] = {
    "assessments": collect_assessments,
    "events": collect_events,
    "mail": collect_mail,
    "news": collect_news,
}


class BriefingDedupStore:
    """SQLite WAL store tracking announced briefing item IDs."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_DEDUP_DB
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._lock, self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS announced (item_id TEXT PRIMARY KEY, announced_at REAL NOT NULL)"
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def filter_new(self, items: list[BriefingItem]) -> list[BriefingItem]:
        if not items:
            return []
        with self._lock, self._connect() as conn:
            out: list[BriefingItem] = []
            now = time.time()
            for it in items:
                if it.urgency <= 10:  # Always re-announce overdue / due-today items
                    out.append(it)
                    continue
                row = conn.execute("SELECT 1 FROM announced WHERE item_id = ?", (it.item_id,)).fetchone()
                if row is None:
                    out.append(it)
                    conn.execute("INSERT OR REPLACE INTO announced (item_id, announced_at) VALUES (?, ?)", (it.item_id, now))
            return out


async def run_student_briefing(
    config: Optional[dict[str, Any]] = None,
    collectors: Optional[dict[str, Callable[[dict[str, Any]], ActionResult]]] = None,
    dedup_store: Optional[BriefingDedupStore] = None,
) -> BriefingReport:
    """Run enabled collectors concurrently with hard per-collector timeouts."""
    if config is None:
        from memory.config_manager import get_startup_briefing_config
        config = get_startup_briefing_config()

    timeout_s = float(config.get("timeout_s", 12.0))
    max_per_sec = int(config.get("max_items_per_section", 3))
    wanted = list(config.get("sections", ["assessments", "events", "mail", "news"]))
    col_map = collectors or _COLLECTORS
    dedup = dedup_store or BriefingDedupStore()

    loop = asyncio.get_running_loop()

    async def _run_one(name: str) -> BriefingSection:
        fn = col_map.get(name)
        if fn is None:
            return BriefingSection(name=name, status="unsupported", error=f"Unknown section '{name}'")
        t0 = time.monotonic()
        try:
            res = await asyncio.wait_for(loop.run_in_executor(None, fn, config), timeout=timeout_s)
            sec = (res.data or {}).get("section") if isinstance(res.data, dict) else None
            if isinstance(sec, BriefingSection):
                sec.status = res.status
                sec.items = dedup.filter_new(sec.items)
                if not sec.error and res.error:
                    sec.error = res.error
                return sec
            return BriefingSection(name=name, status=res.status, error=res.error or "", latency_ms=(time.monotonic() - t0) * 1000)
        except asyncio.TimeoutError:
            return BriefingSection(name=name, status="failed", error=f"Timed out after {timeout_s}s", latency_ms=(time.monotonic() - t0) * 1000)
        except Exception as exc:
            return BriefingSection(name=name, status="failed", error=str(exc), latency_ms=(time.monotonic() - t0) * 1000)

    sections = await asyncio.gather(*(_run_one(s) for s in wanted))
    skipped = [s.name for s in sections if s.status in ("failed", "blocked", "unsupported")]

    speech_parts: list[str] = []
    for sec in sections:
        if sec.items:
            top = sorted(sec.items, key=lambda x: x.urgency)[:max_per_sec]
            titles = ", ".join(it.title for it in top)
            extra = len(sec.items) - len(top)
            suffix = f" and {extra} more" if extra > 0 else ""
            speech_parts.append(f"{sec.name}: {titles}{suffix}.")
    if skipped:
        speech_parts.append(f"Skipped: {', '.join(skipped)}.")

    return BriefingReport(
        sections=list(sections),
        spoken_summary=" ".join(speech_parts) or "All clear, sir. No urgent items.",
        skipped_sections=skipped,
        generated_at=time.time(),
    )
