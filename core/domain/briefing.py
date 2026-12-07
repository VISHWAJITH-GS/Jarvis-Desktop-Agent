"""
core/domain/briefing.py — Pure stdlib-only domain models for Student Startup Briefing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BriefingItem:
    """Single item in a briefing section (assessment, event, mail, or news)."""

    item_id: str
    section: str  # "assessments" | "events" | "mail" | "news"
    title: str
    summary: str = ""
    source: str = ""
    urgency: int = 50  # lower = more urgent (0=overdue, 10=due today, 20=important, 50=normal)
    due_at: str = ""
    account: str = ""
    important: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class BriefingSection:
    """A section of the briefing with status and items."""

    name: str
    status: str = "done"  # done | unverified | failed | blocked | unsupported
    items: list[BriefingItem] = field(default_factory=list)
    error: str = ""
    latency_ms: float = 0.0


@dataclass
class BriefingReport:
    """Aggregated urgency-ordered briefing report."""

    sections: list[BriefingSection] = field(default_factory=list)
    spoken_summary: str = ""
    skipped_sections: list[str] = field(default_factory=list)
    generated_at: float = 0.0

    def all_items_ordered(self) -> list[BriefingItem]:
        """Return all items ordered by urgency ascending."""
        items: list[BriefingItem] = []
        for sec in self.sections:
            items.extend(sec.items)
        return sorted(items, key=lambda x: x.urgency)
