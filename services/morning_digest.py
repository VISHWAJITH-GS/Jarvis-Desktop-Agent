"""Scheduled Morning Digest synthesizer (adapted from OpenUltron MorningDigestAgent).

Collects structured snippets (calendar, messages, tasks, world/news) and uses
Gemini (with deterministic offline fallback) to produce a concise spoken digest,
persisted to memory/research/morning_digest_<date>.md.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

_SECTION_PROMPTS = {
    "messages": "MESSAGES — Prioritize provided messages or tasks needing action.",
    "calendar": "CALENDAR — Cover only provided upcoming events.",
    "health": "HEALTH — Describe only supported trends; omit raw measurements.",
    "world": "WORLD — Summarize only provided world items.",
    "music": "MUSIC — Summarize only provided listening information.",
}


def build_digest_prompt(
    sections: list[str],
    collected_data: dict[str, Any],
    *,
    honorific: str = "sir",
    timezone_name: str = "Local",
) -> str:
    now = datetime.now()
    sec_lines = "\n".join(
        f"- {_SECTION_PROMPTS.get(s.strip().casefold(), s.upper())}"
        for s in sections
        if s.strip()
    )
    payload_blocks = "\n\n".join(
        f"[{k.upper()}]\n{v}" for k, v in collected_data.items() if v
    )
    return (
        f"Today is {now.strftime('%A, %B %d, %Y')} at {now.strftime('%I:%M %p')} ({timezone_name}).\n"
        f"Address the user briefly as {honorific}.\n"
        "Produce a concise spoken briefing in decreasing order of importance using ONLY the facts below.\n"
        "No markdown, bullets, emojis, or fabricated items. Strict limit: 200 words.\n\n"
        f"SECTIONS:\n{sec_lines or '- General'}\n\n"
        f"COLLECTED DATA:\n{payload_blocks or 'No items collected.'}"
    )


def synthesize_morning_digest(
    collected_data: dict[str, Any],
    *,
    sections: Optional[list[str]] = None,
    honorific: str = "sir",
    gemini_fn: Optional[Callable[[str], str]] = None,
    out_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Generate and persist a morning digest briefing."""
    chosen_sections = sections or ["messages", "calendar", "world"]
    prompt = build_digest_prompt(chosen_sections, collected_data, honorific=honorific)

    summary = ""
    if gemini_fn is not None:
        try:
            summary = str(gemini_fn(prompt) or "").strip()
        except Exception:
            summary = ""
    else:
        try:
            from core.gemini import FAST
            from core.gemini import text as gemini_text

            summary = str(gemini_text(prompt, tier=FAST) or "").strip()
        except Exception:
            summary = ""

    if not summary:
        parts = [f"Good morning, {honorific}."]
        for sec in chosen_sections:
            val = collected_data.get(sec)
            if val:
                parts.append(f"{sec.title()}: {str(val).strip()[:280]}")
        if len(parts) == 1:
            parts.append("No new calendar, message, or world updates were collected.")
        summary = " ".join(parts)

    target_dir = out_dir or (Path(__file__).resolve().parent.parent / "memory" / "research")
    target_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d")
    artifact = target_dir / f"morning_digest_{stamp}.md"
    artifact.write_text(f"# Morning Digest ({stamp})\n\n{summary}\n", encoding="utf-8")

    return {"summary": summary, "path": str(artifact), "sections": chosen_sections}


def schedule_morning_digest(
    cron_expr: str = "0 8 * * *",
    tz: str = "",
) -> dict[str, Any]:
    """Register or return a cron-scheduled morning digest job in core.scheduler."""
    from core.scheduler import get_scheduler

    sched = get_scheduler()
    spec: dict[str, Any] = {"expr": cron_expr}
    if tz:
        spec["tz"] = tz
    return sched.create_job(
        name="morning_digest",
        schedule_type="cron",
        schedule_spec=spec,
        action_type="tool",
        action_payload={"tool": "student_briefing", "args": {"mode": "morning"}},
        missed_policy="skip",
        pre_approved=True,
    )


__all__ = ["build_digest_prompt", "schedule_morning_digest", "synthesize_morning_digest"]
