"""Mail collector for personal and student Gmail accounts."""

from __future__ import annotations

import time
from typing import Any

from core.domain.briefing import BriefingItem, BriefingSection
from core.domain.result import ActionResult


def collect_mail(config: dict[str, Any]) -> ActionResult:
    t0 = time.monotonic()
    items: list[BriefingItem] = []
    try:
        from plugins import gmail_status
        res = gmail_status.run({})
        if "status=done" in str(res):
            items.append(
                BriefingItem(
                    item_id="mail_status_personal",
                    section="mail",
                    title="Personal Gmail connected",
                    summary=str(res)[:160],
                    urgency=35,
                    account="personal",
                )
            )
        sec = BriefingSection(name="mail", status="done", items=items, latency_ms=(time.monotonic() - t0) * 1000)
        return ActionResult(status="done", action="collect_mail", success=True, verified=True, data={"section": sec})
    except Exception as exc:
        sec = BriefingSection(name="mail", status="failed", error=str(exc), latency_ms=(time.monotonic() - t0) * 1000)
        return ActionResult(status="failed", action="collect_mail", success=False, error=str(exc), data={"section": sec})
