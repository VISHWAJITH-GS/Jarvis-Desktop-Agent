"""Headless Qt tests for interactive display rendering (Problem 1)."""

from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel, QTableWidget, QTextBrowser, QTextEdit

from core.domain.display import DisplayPayload
from gui.display_renderers import build_content_widget


_APP_REF: QApplication | None = None


def _app() -> QApplication:
    global _APP_REF
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    _APP_REF = app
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
    from gui.display_windows import JarvisDisplayWindow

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


def test_format_readable_markdown_structures_webpage_and_prose():
    from ui.display_parse import format_readable_markdown

    raw_dump = (
        "Title: Keo Library by QIXARC | AI Skills, Prompts & MCP Servers Source: https://keolibrary.store/\n"
        "Content: Keo Library is an open library for AI skills and prompts. [ What's inside ] "
        "It organizes reusable AI agent skills for coding, research, and automation workflows. "
        "Every entry lists its creator and license clearly. Users can browse prompts paired with real examples. "
        "Automation workflows connect tools step by step without extra setup."
    )
    formatted = format_readable_markdown(raw_dump)
    assert "## **Keo Library by QIXARC | AI Skills, Prompts & MCP Servers**" in formatted
    assert "- **Source:** https://keolibrary.store/" in formatted
    assert "### **Overview**" in formatted
    assert "### **What's inside**" in formatted
    # Separated into multiple spaced paragraphs (no giant dense paragraph)
    assert "\n\n" in formatted
    for block in formatted.split("\n\n"):
        if not block.startswith("#") and not block.startswith("-"):
            assert len(block.split()) <= 50

    nested_md = (
        "## Overview\n"
        "First concept stays brief.\n"
        "- Primary item\n"
        "  - Indented child item\n"
    )
    formatted_nested = format_readable_markdown(nested_md)
    assert "## **Overview**" in formatted_nested
    assert "  - Indented child item" in formatted_nested


def test_read_webpage_extracts_structured_markdown():
    from unittest.mock import MagicMock, patch
    from actions import web_search

    dummy_html = (
        "<html><head><title>Keo Library</title></head><body>"
        "<nav>Skip to content Menu</nav>"
        "<h1>Welcome to Keo</h1>"
        "<p>Discover AI agent skills, prompts, and workflows cleanly.</p>"
        "<h2>Highlights</h2>"
        "<ul><li>Reusable AI skills</li><li>Automated workflows</li></ul>"
        "</body></html>"
    )
    mock_resp = MagicMock()
    mock_resp.headers.get.return_value = "text/html; charset=utf-8"
    mock_resp.read.return_value = dummy_html.encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        text = web_search._read_webpage("https://keolibrary.store/")

    assert "## **Keo Library**" in text
    assert "**Source:** https://keolibrary.store/" in text
    assert "## **Welcome to Keo**" in text
    assert "## **Highlights**" in text
    assert "- Reusable AI skills" in text
    assert "- Automated workflows" in text
    assert "Skip to content" not in text
    assert "<nav>" not in text and "<p>" not in text


def test_responsive_prose_browser_adapts_layout_to_display_size():
    app = _app()
    from gui.display_windows import JarvisDisplayWindow

    long_md = (
        "## **Section One**\n\n"
        "First short concept explaining how the system starts.\n\n"
        "Second concept explaining background resource limits.\n\n"
        "### **Key Items**\n\n"
        "- **Scheduler:** Sleeps until due timestamp.\n"
        "  - Uses zero polling overhead.\n"
        "- **Storage:** Persists JSON in SQLite.\n"
    )
    win = JarvisDisplayWindow(1, "DISPLAY 1", "text", long_md, title="RESPONSIVE_TEST")
    win.resize(480, 420)
    win.show()
    app.processEvents()
    browser = win.findChildren(QTextBrowser)[0]
    narrow_font = browser.font().pixelSize()
    narrow_margins = browser.viewportMargins()

    win.resize(1600, 900)
    app.processEvents()
    wide_font = browser.font().pixelSize()
    wide_margins = browser.viewportMargins()

    assert browser.maximumWidth() > 1600
    assert browser.width() > 1400
    assert wide_font >= narrow_font
    assert wide_margins.left() > narrow_margins.left()
    assert wide_margins.right() > narrow_margins.right()
    win.close()


def test_roadmap_routes_to_structured_text_and_close_all_sees_open_displays():
    app = _app()
    from actions.display_window import display_window
    from actions.jarvis_control import jarvis_control
    from gui import display_registry
    from gui.facade import JarvisUI

    display_registry.clear()
    ui = JarvisUI(start_minimized=True)
    host = ui._win
    try:
        # 1. Roadmap/learning plan passed to show_plan with Markdown routes cleanly to rich text (NOT empty task console)
        res = display_window(
            {
                "action": "show_plan",
                "title": "AI Engineer Learning Roadmap",
                "text": "## Foundations\n\nBuild Python and API fundamentals.\n\n- Linear Algebra\n- Embeddings\n  - Vector search\n",
            },
            player=ui,
        )
        assert "AI Engineer Learning Roadmap" in res
        app.processEvents()

        # Verify display is populated with readable QTextBrowser content (not empty task boxes)
        assert len(host._displays) == 1
        win = next(iter(host._displays.values()))
        assert win.content_type == "text"
        browsers = win.findChildren(QTextBrowser)
        assert len(browsers) == 1
        plain = browsers[0].toPlainText()
        assert "Foundations" in plain and "Linear Algebra" in plain and "Vector search" in plain

        # 2. Also open a real task dict via open_display("task", ...) and verify it populates (never blank)
        d_task = ui.open_display(
            "task",
            {"folder": "faculty_grader", "request": "Grade assignments", "status": "planning", "steps": [(0.0, "Parse PDF")]},
            title="Live Agent Task",
        )
        app.processEvents()
        task_win = host._displays[d_task]
        assert "Grade assignments" in task_win._lbl_goal_req.text()

        # 3. Verify both displays are visible to jarvis_control list_displays & close_all_displays
        listed = jarvis_control({"action": "list_displays"}, player=ui)
        assert "Display" in listed
        assert "AI Engineer Learning Roadmap" in listed

        closed = jarvis_control({"action": "close_all_displays"}, player=ui)
        assert "closed all" in closed.lower()
        app.processEvents()
        assert len(host._displays) == 0
        assert len(display_registry.list_displays()) == 0
    finally:
        display_registry.clear()
        host.shutdown_application()
        app.processEvents()
