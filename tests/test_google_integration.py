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


def test_google_tasks_create_task_validated():
    mock_service = MagicMock()
    mock_service.tasks.return_value.insert.return_value.execute.return_value = {
        "id": "task_123",
        "title": "Submit report",
        "status": "needsAction",
        "due": "2026-12-15T00:00:00.000Z",
        "notes": "Q4 summary",
    }
    with patch("actions.google_tasks.build_google_service", return_value=(mock_service, None)) as mock_build:
        res = google_tasks.google_tasks(
            {
                "action": "create_task",
                "title": "Submit report",
                "due_date": "2026-12-15",
                "notes": "Q4 summary",
            }
        )

    mock_build.assert_called_once()
    mock_service.tasks.return_value.insert.assert_called_once_with(
        tasklist="@default",
        body={"title": "Submit report", "due": "2026-12-15T00:00:00.000Z", "notes": "Q4 summary"},
    )
    assert res.status == "done"
    assert res.data["id"] == "task_123"
    assert res.data["due"] == "2026-12-15T00:00:00.000Z"


def test_google_tasks_create_task_validation_and_errors():
    # Missing title
    res_empty = google_tasks.google_tasks({"action": "create_task", "title": "   "})
    assert res_empty.status == "failed"

    # Invalid due date
    res_bad_due = google_tasks.google_tasks({"action": "create_task", "title": "Call Alex", "due_date": "not-a-date"})
    assert res_bad_due.status == "failed"

    # Unverified when API returns no ID
    mock_service = MagicMock()
    mock_service.tasks.return_value.insert.return_value.execute.return_value = {"title": "Call Alex"}
    with patch("actions.google_tasks.build_google_service", return_value=(mock_service, None)):
        res_unver = google_tasks.google_tasks({"action": "create_task", "title": "Call Alex"})
    assert res_unver.status == "unverified"

    # Blocked when OAuth credentials missing
    with patch("actions.google_tasks.build_google_service", return_value=(None, "Not authorized")):
        res_blk = google_tasks.google_tasks({"action": "create_task", "title": "Call Alex"})
    assert res_blk.status == "blocked"

    # Blocked cleanly when token.json has insufficient scopes (403)
    mock_service.tasks.return_value.insert.return_value.execute.side_effect = RuntimeError(
        "HttpError 403: Request had insufficient authentication scopes (insufficientPermissions)"
    )
    with patch("actions.google_tasks.build_google_service", return_value=(mock_service, None)):
        res_scope = google_tasks.google_tasks({"action": "create_task", "title": "Call Alex"})
    assert res_scope.status == "blocked"
    assert "google_auth.py" in res_scope.message

    # Failed cleanly on generic API error (no ActionResult.failed TypeError)
    mock_service.tasks.return_value.insert.return_value.execute.side_effect = RuntimeError("Backend 500")
    with patch("actions.google_tasks.build_google_service", return_value=(mock_service, None)):
        res_fail = google_tasks.google_tasks({"action": "create_task", "title": "Call Alex"})
    assert res_fail.status == "failed"
    assert "Backend 500" in res_fail.message
