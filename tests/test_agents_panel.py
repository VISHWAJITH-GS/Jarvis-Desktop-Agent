"""Tests for AgentsTabWidget and StepChecklistWidget."""

from __future__ import annotations

from PyQt6.QtWidgets import QApplication

from gui.agents_panel import AgentsTabWidget, StepChecklistWidget


_APP_REF = None


def _qapp():
    global _APP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _APP_REF = app
    return app


def test_step_checklist_widget():
    _qapp()
    w = StepChecklistWidget()
    w.set_steps([
        {"title": "Add flag, spec loader, and state store", "status": "done"},
        {"title": "Implement shared agent runner loop", "status": "in_progress"},
        {"title": "Add voice/HUD control actions", "status": "pending"},
    ])
    assert w._layout.count() == 3


def test_agents_tab_widget_lists_starter_agents():
    _qapp()
    tab = AgentsTabWidget()
    assert tab._list_layout.count() >= 5  # 4 starter agents + stretch


def test_agents_tab_widget_views_and_tool_selector():
    _qapp()
    tab = AgentsTabWidget()
    assert tab._stack.count() == 4  # List, Detail, Template Picker, Custom Creator

    # Template pre-fills creator
    tab._open_creator({"id": "study", "desc": "Study notes", "tools": ["web_search"], "schedule": "manual", "tier": "fast"})
    assert tab._stack.currentIndex() == 3
    assert tab.name_input.text() == "study_custom"
    if "web_search" in tab._tool_checks:
        assert tab._tool_checks["web_search"].isChecked() is True

    # Clear tool selection
    tab._clear_tool_selection()
    assert all(not cb.isChecked() for cb in tab._tool_checks.values())

    # Open detail view for a starter agent
    tab._open_detail("email_triage", tab=0)
    assert tab._stack.currentIndex() == 1
    assert tab._detail_title.text() == "email_triage"
