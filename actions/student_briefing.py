"""
actions/student_briefing.py — On-demand Student Startup Briefing tool.
"""

from __future__ import annotations

import asyncio
from typing import Any

from core import outcome


def student_briefing(parameters: dict = None, player=None, **kwargs) -> str:
    """Run the Student Startup Briefing on demand (READ_ONLY)."""
    params = parameters or {}
    section = str(params.get("section") or "").strip().lower()

    from core.startup.student_briefing import run_student_briefing
    from memory.config_manager import get_startup_briefing_config

    cfg = get_startup_briefing_config()
    if section:
        cfg["sections"] = [section]

    # Run in a dedicated event loop on this worker thread (never share voice loop)
    report = asyncio.run(run_student_briefing(config=cfg))

    if player is not None and hasattr(player, "show_content"):
        lines = []
        for sec in report.sections:
            lines.append(f"## {sec.name.upper()} ({sec.status})")
            if sec.error:
                lines.append(f"- Note: {sec.error}")
            for it in sec.items:
                lines.append(f"- **{it.title}**: {it.summary}")
        player.show_content("Student Startup Briefing", "\n".join(lines))

    return outcome.done(
        "student_briefing",
        summary=report.spoken_summary,
        skipped=report.skipped_sections,
    )


TOOL = {
    "name": "student_briefing",
    "tier": "core",
    "permission": "READ_ONLY",
    "description": "Run the Student Startup Briefing (assessments, events, mail, news) on demand.",
    "brief": "Student Startup Briefing: assessments, calendar events, mail, and news.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "section": {
                "type": "STRING",
                "enum": ["assessments", "events", "mail", "news"],
                "description": "Optional single section to check.",
            }
        },
        "required": [],
    },
    "handler": student_briefing,
}
