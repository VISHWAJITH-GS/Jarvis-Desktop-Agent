"""Quick test for read-only Google integration (Calendar, Tasks, Gmail)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from actions import gmail_tools, google_calendar, google_tasks
from core.outcome import ActionResult


def test_tool_metadata():
    for mod in (google_calendar, google_tasks, gmail_tools):
        tool = mod.TOOL
        assert tool["tier"] == "extra"
        assert tool["permission"] == "read_only"
        assert isinstance(tool["brief"], str) and len(tool["brief"]) > 0
        assert callable(tool["handler"])


def test_list_next_5_calendar_events_live_or_blocked():
    """Calls google_calendar(max_results=5); live if token.json exists, else blocked."""
    res = google_calendar.google_calendar({"action": "list_events", "max_results": 5})
    assert isinstance(res, ActionResult)
    token_path = Path(__file__).resolve().parent.parent / "token.json"
    if token_path.exists():
        assert res.status in ("done", "failed")
        print("\n[LIVE CALENDAR RESULT]\n" + res.message)
    else:
        assert res.status == "blocked"
        print("\n[CALENDAR BLOCKED - AUTH NEEDED]\n" + res.message)


def test_list_next_5_calendar_events_mocked():
    mock_service = MagicMock()
    mock_service.events.return_value.list.return_value.execute.return_value = {
        "items": [
            {
                "id": f"ev{i}",
                "summary": f"Test Event {i}",
                "start": {"dateTime": f"2026-12-0{i}T10:00:00Z"},
                "end": {"dateTime": f"2026-12-0{i}T11:00:00Z"},
                "status": "confirmed",
            }
            for i in range(1, 6)
        ]
    }
    with patch("actions.google_calendar.build_google_service", return_value=(mock_service, None)):
        res = google_calendar.google_calendar({"action": "list_events", "max_results": 5})

    assert res.status == "done"
    assert res.data["count"] == 5
    assert "Test Event 5" in res.message
