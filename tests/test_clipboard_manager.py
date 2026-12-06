"""Tests for actions/clipboard_manager.py and clipboard fast-intent patterns."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import actions.clipboard_manager as cm
from core.fast_intent import FastIntentMatcher


class _MockClipboard:
    def __init__(self, initial: str = "", fail_times: int = 0):
        self.value = initial
        self.fail_times = fail_times
        self.calls = 0

    def paste(self) -> str:
        self.calls += 1
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("OpenClipboard Failed: Access is denied")
        return self.value

    def copy(self, text: str) -> None:
        self.calls += 1
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("OpenClipboard Failed: Access is denied")
        self.value = text


def test_read_write_append_clear_round_trip():
    cm._RING_HISTORY.clear()
    mock_cb = _MockClipboard()
    with patch.object(cm, "_PYPERCLIP", True), patch.object(cm, "pyperclip", mock_cb):
        r_write = cm.clipboard_manager({"action": "write", "text": "hello"})
        assert r_write.status == "done"
        assert mock_cb.value == "hello"

        r_append = cm.clipboard_manager({"action": "append", "text": "world"})
        assert r_append.status == "done"
        assert mock_cb.value == "hello\nworld"

        r_read = cm.clipboard_manager({"action": "read"})
        assert r_read.status == "done"
        assert "hello\nworld" in r_read.data["text"]

        r_clear = cm.clipboard_manager({"action": "clear_clipboard"})
        assert r_clear.status == "done"
        assert mock_cb.value == ""


def test_empty_clipboard_and_missing_backend():
    mock_cb = _MockClipboard("")
    with patch.object(cm, "_PYPERCLIP", True), patch.object(cm, "pyperclip", mock_cb):
        r_empty = cm.clipboard_manager({"action": "read"})
        assert r_empty.status == "done"
        assert r_empty.data["type"] == "empty"

    with patch.object(cm, "_PYPERCLIP", False):
        r_unsup = cm.clipboard_manager({"action": "read"})
        assert r_unsup.status == "unsupported"


def test_secret_masking_on_read():
    secret = "sk-abcdefghijklmnopqrstuvwxyz123456"
    mock_cb = _MockClipboard(secret)
    with patch.object(cm, "_PYPERCLIP", True), patch.object(cm, "pyperclip", mock_cb):
        r = cm.clipboard_manager({"action": "read"})
        assert r.status == "done"
        assert r.data["is_secret"] is True
        assert secret not in r.message
        assert "secret" in r.message.lower()


def test_retry_on_busy_clipboard():
    mock_cb = _MockClipboard("ok", fail_times=2)
    with patch.object(cm, "_PYPERCLIP", True), patch.object(cm, "pyperclip", mock_cb):
        r = cm.clipboard_manager({"action": "read"})
        assert r.status == "done"
        assert r.data["text"] == "ok"


def test_ring_buffer_limit_20():
    cm._RING_HISTORY.clear()
    mock_cb = _MockClipboard()
    with patch.object(cm, "_PYPERCLIP", True), patch.object(cm, "pyperclip", mock_cb):
        for i in range(25):
            cm.clipboard_manager({"action": "write", "text": f"item-{i}"})
        assert len(cm._RING_HISTORY) == 20
        assert cm._RING_HISTORY[0] == "item-5"
        assert cm._RING_HISTORY[-1] == "item-24"


def test_undo_after_clear():
    cm._RING_HISTORY.clear()
    mock_cb = _MockClipboard("important text")
    undo_calls = []

    def fake_push_undo(desc, fn):
        undo_calls.append((desc, fn))

    with (
        patch.object(cm, "_PYPERCLIP", True),
        patch.object(cm, "pyperclip", mock_cb),
        patch.object(cm, "push_undo", fake_push_undo),
    ):
        r = cm.clipboard_manager({"action": "clear_clipboard"})
        assert r.status == "done"
        assert mock_cb.value == ""
        assert len(undo_calls) == 1
        # Execute undo callback
        undo_calls[0][1]()
        assert mock_cb.value == "important text"


def test_fast_intent_clipboard_patterns():
    m = FastIntentMatcher()
    assert m.match("read my clipboard").tool == "clipboard_manager"
    assert m.match("what's in my clipboard?").tool == "clipboard_manager"
    assert m.match("clear the clipboard").tool == "clipboard_manager"
    assert m.match("copy that").tool == "clipboard_manager"
    # Paste must NOT be fast-pathed
    assert m.match("paste into notepad") is None
