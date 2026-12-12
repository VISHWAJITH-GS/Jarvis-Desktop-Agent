"""Tests for the redesigned TasksDisplayWindow (0 tasks, 30+ tasks, long title, overdue)."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from PyQt6.QtWidgets import QApplication

from gui.display_windows import TasksDisplayWindow


def _app():
    return QApplication.instance() or QApplication([])


def _make_store(tasks_dict: dict):
    store = MagicMock()
    store.load.return_value = {"tasks": tasks_dict}
    return store


def test_todo_panel_empty():
    _app()
    with patch("plugins.productivity.get_store", return_value=_make_store({})):
        win = TasksDisplayWindow()
        assert win._cached_pending_count == 0
        assert win._cached_completed_count == 0
        assert win._count_lbl.text() == "0 pending · 0 done"
        win.close()


def test_todo_panel_30_plus_long_title_and_overdue():
    _app()
    now = datetime.now()
    tasks = {
        "t_overdue": {
            "id": "t_overdue",
            "title": "Submit overdue report",
            "status": "pending",
            "due": (now - timedelta(days=2)).isoformat(),
            "priority": "high",
            "notes": "Line 1\nLine 2\nLine 3 should be clamped",
        },
        "t_long": {
            "id": "t_long",
            "title": "A " * 80 + "very long task title that must wrap cleanly without overflowing",
            "status": "pending",
            "due": None,
            "priority": "normal",
        },
        "t_done": {
            "id": "t_done",
            "title": "Completed item",
            "status": "done",
            "completed_at": now.isoformat(),
        },
    }
    for i in range(30):
        tasks[f"t_{i}"] = {
            "id": f"t_{i}",
            "title": f"Task #{i}",
            "status": "pending",
            "due": (now + timedelta(hours=i + 1)).isoformat(),
            "priority": "low" if i % 2 == 0 else "normal",
        }

    with patch("plugins.productivity.get_store", return_value=_make_store(tasks)):
        win = TasksDisplayWindow()
        assert win._cached_pending_count == 32
        assert win._cached_completed_count == 1
        assert win._completed_expanded is False
        assert win._count_lbl.text() == "32 pending · 1 done"
        win.close()
