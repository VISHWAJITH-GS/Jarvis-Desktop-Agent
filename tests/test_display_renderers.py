"""Tests for structured display domain, parser, and offscreen Qt renderers."""

from __future__ import annotations

import os
import pytest

from core.domain.display import DisplayPayload, Link
from ui.display_parse import parse_search_text, sniff

SAMPLE_SEARCH = """\
1. Persistent Launches Forward Deployed Engineering Program Integrated with... [Guru Focus]
Persistent Launches Forward Deployed Engineering Program Integrated with Microsoft Foundry to Accele...
https://www.gurufocus.com/news/9231916/persistent-launches-forward-deployed-engineering-program-integrated-with-microsoft-foundry-to-accelerate-enterprise-agentic-ai-adoption
2. As AI agents scale, Thoughtworks Technology Radar highlights the need for... [Bakercityherald.com]
Baker City Herald | Local News, Sports & Community in Baker County, OR
https://pr.bakercityherald.com/article/As-AI-agents-scale-Thoughtworks-Technology-Radar-highlights-the-need-for-stronger-controls/6aeb110acd0777acc0a673be
3. Wrapped URL Item [Example]
Some interesting snippet here
https://example.com/very/long/path/
that-wrapped-across-lines
4. Another Result [TechDaily · 2026-12-06]
Another Result
https://techdaily.example.org/story
5. Fifth Item [SourceFive]
Short summary for fifth item.
https://sourcefive.example.net/post
"""


def test_parse_search_text_extracts_5_links_and_rejoins_wrapped_urls():
    payload = parse_search_text(SAMPLE_SEARCH, title="SEARCH - TECH, ENGINEERING & AI")
    assert payload is not None
    assert payload.kind == "news"
    assert len(payload.items) == 5
    assert payload.items[0].source == "Guru Focus"
    assert payload.items[0].url.startswith("https://www.gurufocus.com/")
    assert payload.items[2].url == "https://example.com/very/long/path/that-wrapped-across-lines"
    # Item 4 snippet repeated the title, so it should be dropped
    assert payload.items[3].snippet == ""
    assert payload.items[3].published == "2026-12-06"


def test_sniff_classifies_code_search_and_text_and_never_raises():
    code_payload = sniff("```python\ndef hello():\n    return 42\n```", title="Snippet")
    assert code_payload.kind == "code"
    assert code_payload.language == "python"

    search_payload = sniff(SAMPLE_SEARCH, title="Web Search")
    assert search_payload.kind == "search"

    text_payload = sniff("Just a plain sentence.", title="Note")
    assert text_payload.kind == "text"

    # Garbage inputs must never raise
    assert sniff(None, title="None").kind == "text"  # type: ignore[arg-type]
    assert sniff("", title="").kind == "text"


def test_offscreen_renderers_and_fallback(monkeypatch, tmp_path):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from gui.display_renderers import RENDERERS, build_content_widget

    app = QApplication.instance() or QApplication([])
    assert app is not None

    img = tmp_path / "sample.png"
    from PyQt6.QtGui import QPixmap

    pm = QPixmap(32, 32)
    pm.fill()
    pm.save(str(img))

    payloads = [
        DisplayPayload(kind="search", title="Search", items=[Link("Title", "https://example.com", "Src", "Snippet")]),
        DisplayPayload(kind="code", title="Code", items=["print('hi')"], language="python"),
        DisplayPayload(kind="table", title="Table", columns=["Name", "Score"], items=[["A", "10"], ["B", "2"]]),
        DisplayPayload(kind="images", title="Images", items=[str(img), str(tmp_path / "missing.png")]),
        DisplayPayload(kind="text", title="Text", raw="Hello https://example.com"),
    ]
    for p in payloads:
        w = build_content_widget(p)
        assert w is not None

    # Force a renderer to raise and verify fallback to render_text
    def _boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setitem(RENDERERS, "table", _boom)
    fallback_w = build_content_widget(DisplayPayload(kind="table", title="Broken", raw="fallback text"))
    assert fallback_w is not None


def test_normalize_text_decodes_escaped_and_preserves_clean():
    from ui.display_parse import normalize_text

    escaped = 'String s = \\"hi\\";\\nreturn;'
    assert normalize_text(escaped) == 'String s = "hi";\nreturn;'

    clean = 'String s = "hi";\nreturn;'
    assert normalize_text(clean) == clean


def test_reflow_braces_java_and_never_reflows_python():
    from ui.display_parse import reflow_braces

    collapsed = (
        'public class PalindromeCheck { public static boolean isPalindrome(String str) { '
        'String clean = str.replaceAll("[^a-zA-Z0-9]", "").toLowerCase(); int length = clean.length(); '
        'for (int i = 0; i < length / 2; i++) { if (clean.charAt(i) != clean.charAt(length - 1 - i)) { '
        'return false; } } return true; } public static void main(String[] args) { '
        'String test = "A man, a plan, a canal: Panama"; '
        'System.out.println("\\"" + test + "\\" is a palindrome? " + isPalindrome(test)); } }'
    )
    reflowed = reflow_braces(collapsed, "java")
    assert reflowed.count("\n") >= 10
    assert "    public static boolean isPalindrome" in reflowed
    assert "".join(reflowed.split()) == "".join(collapsed.split())

    py_code = "def f(x): return x + 1\n"
    assert reflow_braces(py_code, "python") == py_code


def test_extract_blocks_mixed_and_unfenced():
    from ui.display_parse import extract_blocks

    mixed = "Here is part 1:\n```python\nx = 1\n```\nAnd part 2:\n```java\nint y = 2;\n```"
    blocks = extract_blocks(mixed)
    assert [b[0] for b in blocks] == ["prose", "code", "prose", "code"]
    assert blocks[1][1] == "python"
    assert blocks[3][1] == "java"

    unfenced = "public class A { public static void main(String[] args) { int x = 1; } }"
    ublocks = extract_blocks(unfenced, title="Java Palindrome Code")
    assert len(ublocks) == 1
    assert ublocks[0][0] == "code"
    assert ublocks[0][1] == "java"


def test_code_card_gutter_copy_and_prose_max_width():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtGui import QGuiApplication
    from PyQt6.QtWidgets import QApplication, QPushButton, QTextBrowser
    from gui.display_renderers import _CodeEditor, build_content_widget

    app = QApplication.instance() or QApplication([])
    assert app is not None

    raw_code = "public class A {\n    int x = 1;\n}"
    w = build_content_widget(DisplayPayload(kind="code", title="Java", items=[raw_code], language="java", raw=raw_code))
    assert w.findChild(_CodeEditor) is not None
    copy_btns = [b for b in w.findChildren(QPushButton) if b.text() == "Copy"]
    assert copy_btns
    copy_btns[0].click()
    assert QGuiApplication.clipboard().text() == raw_code

    pw = build_content_widget(DisplayPayload(kind="text", title="Essay", items=[("prose", "Hello world.")], raw="Hello world."))
    browser = pw.findChild(QTextBrowser)
    assert browser is not None
    assert browser.maximumWidth() == 680
