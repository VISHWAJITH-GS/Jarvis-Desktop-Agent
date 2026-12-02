"""
actions/google_calendar.py — Read-only Google Calendar integration for JARVIS.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List

from actions._google_auth import build_google_service
from core.outcome import ActionResult
from memory.config_manager import redact_secret

logger = logging.getLogger("google_calendar")


def _format_event(ev: Dict[str, Any]) -> Dict[str, Any]:
    start = ev.get("start") or {}
    end = ev.get("end") or {}
    return {
        "id": ev.get("id", ""),
        "summary": ev.get("summary") or "(No title)",
        "start": start.get("dateTime") or start.get("date") or "",
        "end": end.get("dateTime") or end.get("date") or "",
        "location": ev.get("location") or "",
        "status": ev.get("status") or "",
    }


def google_calendar(parameters: dict | None = None, **kwargs) -> ActionResult:
    """List upcoming Google Calendar events (read-only)."""
    p = parameters or {}
    action = str(p.get("action") or "list_events").strip().lower()
    if action != "list_events":
        return ActionResult.blocked(
            "google_calendar",
            f"Only read-only 'list_events' is supported right now (got '{action}').",
        )

    try:
        max_results = max(1, min(int(p.get("max_results", 5)), 50))
    except (TypeError, ValueError):
        max_results = 5

    calendar_id = str(p.get("calendar_id") or "primary").strip() or "primary"
    time_min = str(p.get("time_min") or "").strip()
    if not time_min:
        time_min = datetime.now(timezone.utc).isoformat()

    service, err = build_google_service("calendar", "v3")
    if err or service is None:
        return ActionResult.blocked("google_calendar", err or "Google Calendar is not authorized.")

    try:
        resp = (
            service.events()
            .list(
                calendarId=calendar_id,
                timeMin=time_min,
                maxResults=max_results,
                singleEvents=True,
                orderBy="startTime",
            )
            .execute()
        )
        raw_items: List[Dict[str, Any]] = resp.get("items") or []
        events = [_format_event(ev) for ev in raw_items]

        if not events:
            return ActionResult.done(
                "google_calendar",
                "No upcoming calendar events found.",
                data={"calendar_id": calendar_id, "count": 0, "events": []},
            )

        lines = [f"Next {len(events)} calendar event(s):"]
        for idx, ev in enumerate(events, 1):
            loc = f" @ {ev['location']}" if ev["location"] else ""
            lines.append(f"[{idx}] {ev['start']} — {ev['summary']}{loc}")

        return ActionResult.done(
            "google_calendar",
            "\n".join(lines),
            data={"calendar_id": calendar_id, "count": len(events), "events": events},
        )
    except Exception as exc:
        safe_err = redact_secret(str(exc))
        logger.error("Google Calendar list_events failed: %s", safe_err)
        return ActionResult.failed(
            "google_calendar",
            f"Failed to list Google Calendar events: {safe_err}",
            error=safe_err,
        )


TOOL = {
    "name": "google_calendar",
    "permission": "read_only",
    "tier": "extra",
    "brief": "Read upcoming events from Google Calendar.",
    "description": "Read-only Google Calendar tool to list upcoming events.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["list_events"],
                "description": "Read-only action to perform (default: list_events).",
            },
            "max_results": {
                "type": "INTEGER",
                "description": "Maximum number of upcoming events to return (1-50, default: 5).",
            },
            "calendar_id": {
                "type": "STRING",
                "description": "Calendar ID (default: 'primary').",
            },
            "time_min": {
                "type": "STRING",
                "description": "RFC3339 lower bound timestamp (default: now).",
            },
        },
    },
    "handler": google_calendar,
}
