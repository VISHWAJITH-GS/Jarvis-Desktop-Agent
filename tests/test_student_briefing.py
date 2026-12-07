"""Unit tests for Student Startup Briefing."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from core.domain.briefing import BriefingItem, BriefingSection
from core.domain.result import ActionResult
from core.risk_tiers import RiskTier, get_action_tier
from core.startup.student_briefing import BriefingDedupStore, run_student_briefing


def test_ordering_partial_failure_timeout_and_dedup(tmp_path: Path):
    dedup = BriefingDedupStore(db_path=tmp_path / "dedup.db")

    def fake_assessments(cfg):
        sec = BriefingSection(
            name="assessments",
            status="done",
            items=[
                BriefingItem(item_id="a1", section="assessments", title="OS Lab", urgency=0),
                BriefingItem(item_id="a2", section="assessments", title="DBMS Quiz", urgency=20),
            ],
        )
        return ActionResult(status="done", action="collect_assessments", success=True, verified=True, data={"section": sec})

    def fake_mail_slow(cfg):
        time.sleep(1.0)
        return ActionResult(status="done", action="collect_mail", success=True, verified=True)

    def fake_events_fail(cfg):
        return ActionResult(status="failed", action="collect_events", success=False, verified=False, error="calendar error")

    def fake_news(cfg):
        sec = BriefingSection(
            name="news",
            status="done",
            items=[BriefingItem(item_id="n1", section="news", title="AI News", urgency=60)],
        )
        return ActionResult(status="done", action="collect_news", success=True, verified=True, data={"section": sec})

    cols = {
        "assessments": fake_assessments,
        "mail": fake_mail_slow,
        "events": fake_events_fail,
        "news": fake_news,
    }
    cfg = {"sections": ["assessments", "events", "mail", "news"], "timeout_s": 0.4, "max_items_per_section": 3}

    report = asyncio.run(run_student_briefing(config=cfg, collectors=cols, dedup_store=dedup))
    assert "events" in report.skipped_sections
    assert "mail" in report.skipped_sections
    ordered = report.all_items_ordered()
    assert [i.item_id for i in ordered] == ["a1", "a2", "n1"]

    # Second run: a2 and n1 are deduplicated, a1 (urgency <= 10) is re-announced
    report2 = asyncio.run(run_student_briefing(config=cfg, collectors=cols, dedup_store=dedup))
    ordered2 = report2.all_items_ordered()
    assert [i.item_id for i in ordered2] == ["a1"]


def test_student_briefing_is_read_only():
    assert get_action_tier("student_briefing", {}) == RiskTier.LOW
