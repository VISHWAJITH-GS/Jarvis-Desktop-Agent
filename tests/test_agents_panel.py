"""Tests for AgentsTabWidget and StepChecklistWidget."""

from __future__ import annotations

from PyQt6.QtWidgets import QApplication

from gui.agents_panel import AgentsTabWidget, StepChecklistWidget


def _qapp():
    app = QApplication.instance()
    return app if app is not None else QApplication([])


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
