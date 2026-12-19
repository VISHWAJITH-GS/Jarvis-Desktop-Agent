"""Headless Qt tests for interactive display rendering (Problem 1)."""

from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel, QTableWidget, QTextBrowser, QTextEdit

from core.domain.display import DisplayPayload
from gui.display_renderers import build_content_widget


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_empty_payload_shows_visible_placeholder():
    _app()
    payload = DisplayPayload(kind="text", title="Framework Comparison", raw="", items=[])
    w = build_content_widget(payload)
    w.show()
    assert w.isVisible()

    # Must contain a visible placeholder message, never a blank pane
    texts: list[str] = []
    for child in [w, *w.findChildren(QLabel), *w.findChildren(QTextEdit), *w.findChildren(QTextBrowser)]:
        if hasattr(child, "text"):
            texts.append(child.text())
        elif hasattr(child, "toPlainText"):
            texts.append(child.toPlainText())
    combined = " ".join(texts).lower()
    assert "no content" in combined


def test_table_payload_renders_visible_rows():
    _app()
    payload = DisplayPayload(
        kind="table",
        title="Framework Comparison",
        headers=["Framework", "Language", "Speed"],
        items=[
            ["React", "JS/TS", "Fast"],
            ["Vue", "JS/TS", "Fast"],
            ["Svelte", "JS/TS", "Very Fast"],
        ],
        raw="",
    )
    w = build_content_widget(payload)
    w.show()
    assert w.isVisible()

    tables = w.findChildren(QTableWidget)
    assert len(tables) == 1
    tbl = tables[0]
    assert tbl.rowCount() == 3
    assert tbl.columnCount() == 3
    assert tbl.item(0, 0).text() == "React"
    assert tbl.item(2, 0).text() == "Svelte"


def test_prose_and_display_window_fill_maximized_width():
    app = _app()
    from PyQt6.QtGui import QTextLength, QTextTable
    from gui.telemetry_and_displays import JarvisDisplayWindow

    md_table = "| Day | P1 (09:00 AM) | P2 (09:50 AM) | P3 (11:00 AM) |\n|---|---|---|---|\n| Mon | IEA (24AMPE0) | HAI (24AM630) | DLCV (24AM620) |"
    win = JarvisDisplayWindow(1, "DISPLAY 1", "text", md_table, title="TIMETABLE")
    win.resize(1600, 900)
    win.show()
    app.processEvents()

    browsers = win.findChildren(QTextBrowser)
    assert len(browsers) == 1
    assert browsers[0].maximumWidth() > 1600
    assert browsers[0].width() > 1400
    tables = [f for f in browsers[0].document().rootFrame().childFrames() if isinstance(f, QTextTable)]
    assert len(tables) == 1
    assert tables[0].format().width().type() == QTextLength.Type.PercentageLength
    assert tables[0].format().width().rawValue() == 100.0
    win.close()
