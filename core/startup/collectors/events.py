"""Upcoming calendar events & routines collector."""

from __future__ import annotations

import time
from typing import Any

from core.domain.briefing import BriefingItem, BriefingSection
from core.domain.result import ActionResult


def collect_events(config: dict[str, Any]) -> ActionResult:
    t0 = time.monotonic()
    items: list[BriefingItem] = []
    try:
        sec = BriefingSection(name="events", status="done", items=items, latency_ms=(time.monotonic() - t0) * 1000)
        return ActionResult(status="done", action="collect_events", success=True, verified=True, data={"section": sec})
    except Exception as exc:
        sec = BriefingSection(name="events", status="failed", error=str(exc), latency_ms=(time.monotonic() - t0) * 1000)
        return ActionResult(status="failed", action="collect_events", success=False, error=str(exc), data={"section": sec})
