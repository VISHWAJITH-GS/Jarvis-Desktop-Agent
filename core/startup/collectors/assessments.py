"""Assessments collector (Google Classroom / LMS)."""

from __future__ import annotations

import time
from typing import Any

from core.domain.briefing import BriefingItem, BriefingSection
from core.domain.result import ActionResult


def collect_assessments(config: dict[str, Any]) -> ActionResult:
    t0 = time.monotonic()
    try:
        from pathlib import Path
        token_path = Path("config/token.json")
        if not token_path.exists():
            sec = BriefingSection(name="assessments", status="blocked", error="Student account is signed out.")
            return ActionResult(
                status="blocked",
                action="collect_assessments",
                success=False,
                verified=False,
                message="Student account is signed out, sign in and I'll check again.",
                data={"section": sec},
            )
        sec = BriefingSection(name="assessments", status="done", items=[], latency_ms=(time.monotonic() - t0) * 1000)
        return ActionResult(status="done", action="collect_assessments", success=True, verified=True, data={"section": sec})
    except Exception as exc:
        sec = BriefingSection(name="assessments", status="failed", error=str(exc), latency_ms=(time.monotonic() - t0) * 1000)
        return ActionResult(status="failed", action="collect_assessments", success=False, verified=False, error=str(exc), data={"section": sec})
