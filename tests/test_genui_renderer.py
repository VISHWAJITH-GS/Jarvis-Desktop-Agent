"""tests/test_genui_renderer.py — Offscreen Qt renderer tests."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QRadioButton

from core.genui.schema import validate_spec
from core.genui.templates import quiz_spec
from gui.genui import GenUIWindow


def _app():
    return QApplication.instance() or QApplication([])


def test_renderer_quiz_scoring_and_plain_text():
    _app()
    spec = validate_spec(
        quiz_spec(
            [{"question": "<b>Bold?</b>", "options": ["Yes", "No"], "answer": "Yes"}],
            title="Test Quiz",
        )
    )
    win = GenUIWindow(spec, window_id="w_quiz")

    # Plain-text enforcement: <b>Bold?</b> must remain literal
    labels = win.findChildren(QLabel)
    assert any("<b>Bold?</b>" in lbl.text() for lbl in labels)

    # Select "Yes" and click Submit Quiz
    for rb in win.findChildren(QRadioButton):
        if rb.text() == "Yes":
            rb.setChecked(True)
    for btn in win.findChildren(QPushButton):
        if btn.text() == "Submit Quiz":
            btn.click()

    assert win.state["score"] == 1
    assert win.state["submitted"] is True
    win.close()
