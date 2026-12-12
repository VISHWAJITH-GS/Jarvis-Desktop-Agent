"""News collector wrapping the existing fetch_news_sync platform hook."""

from __future__ import annotations

import time
from typing import Any

from core.domain.briefing import BriefingItem, BriefingSection
from core.domain.result import ActionResult


def collect_news(config: dict[str, Any]) -> ActionResult:
    t0 = time.monotonic()
    try:
        from core import platform_hooks
        fetch_news = platform_hooks.get_hook("fetch_news_sync")
        items: list[BriefingItem] = []
        if fetch_news:
            raw = fetch_news("technology engineering AI news")
            if isinstance(raw, str) and raw.strip():
                items.append(
                    BriefingItem(
                        item_id="news_tech",
                        section="news",
                        title="Tech, Engineering & AI News",
                        summary=raw.strip()[:220],
                        urgency=60,
                    )
                )
        sec = BriefingSection(name="news", status="done", items=items, latency_ms=(time.monotonic() - t0) * 1000)
        return ActionResult(status="done", action="collect_news", success=True, verified=True, data={"section": sec})
    except Exception as exc:
        sec = BriefingSection(name="news", status="failed", error=str(exc), latency_ms=(time.monotonic() - t0) * 1000)
        return ActionResult(status="failed", action="collect_news", success=False, error=str(exc), data={"section": sec})
