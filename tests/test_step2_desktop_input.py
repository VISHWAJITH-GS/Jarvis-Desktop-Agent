"""Tests for Step 2 (Merge paths): shared validator, stop token, worker, and legacy aliases."""

from __future__ import annotations

import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from actions import _pointer as ptr
from actions import computer_control as cc
from actions import computer_use_engine as engine
from actions import desktop_input
from actions import display_manager as displays
from actions import windows_uia
from actions.display_manager import DisplayError, DisplayManager, MonitorInfo
from actions.target_resolver import get_target_resolver

PRIMARY = MonitorInfo(1, 0, 0, 800, 600, is_primary=True, scale_factor=1.0)
FOCUS = (21, 100)


class FakePointerInput:
    def __init__(self, pos=(100, 100)):
        self.pos = pos
        self.focus = FOCUS
        self.tick = 1
        self.keys = set()
        self.events = []

    def check_failsafe(self):
        return None

    def last_input(self):
        return self.tick

    def busy(self):
        return bool(self.keys)

    def pressed(self, key):
        return key in self.keys

    def window(self, point, focus):
        return 21

    def down(self, name):
        self.keys.add((ptr._BUTTONS | ptr._MODIFIERS)[name])
        self.events.append(("down", name))
        self.tick += 1

    def release(self, name):
        self.keys.discard((ptr._BUTTONS | ptr._MODIFIERS)[name])
        self.events.append(("up", name))
        self.tick += 1

    def move(self, point):
        self.pos = point
        self.events.append(("move", point))
        self.tick += 1

    def wheel(self, direction, amount):
        self.events.append(("wheel", direction, amount))


class FakeKeyboardBackend:
    def __init__(self):
        self.events = []
        self.short_write_after = None

    def send_unicode(self, text, *, check_fn=None, batch_chars=8):
        clusters = desktop_input.encode_utf16_clusters(text)
        total = sum(len(c) * 2 for c in clusters)
        if self.short_write_after is not None:
            if check_fn:
                check_fn()
            sent = min(self.short_write_after, total)
            self.events.append(("unicode_partial", text, sent, total))
            return False, sent, total, "short_write"
        for i in range(0, len(clusters), batch_chars):
            if check_fn:
                check_fn()
            chunk_text = text[i : i + batch_chars]
            self.events.append(("unicode", chunk_text))
        return True, total, total, None

    def send_key(self, key, modifiers=None, *, check_fn=None):
        if check_fn:
            check_fn()
        self.events.append(("key", key, list(modifiers or [])))

    def send_hotkey(self, keys, *, check_fn=None):
        if check_fn:
            check_fn()
        self.events.append(("hotkey", list(keys)))

    def paste_text(self, text, *, check_fn=None):
        if check_fn:
            check_fn()
        self.events.append(("paste", text))

    def clear_field(self, *, check_fn=None):
        if check_fn:
            check_fn()
        self.events.append(("clear",))


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr("actions.target_resolver._DEFAULT_TARGET_RESOLVER", None)
    monkeypatch.setattr("actions.visual_grounding._DEFAULT_VISUAL_GROUNDING", None)
    monkeypatch.setattr("actions.screen_observer._DEFAULT_SCREEN_OBSERVER", None)
    monkeypatch.setattr(engine, "_DEFAULT_ENGINE", None)

    dm = DisplayManager()
    monkeypatch.setattr(dm, "get_monitors", lambda: [PRIMARY])
    monkeypatch.setattr(dm, "focus", lambda: FOCUS)
    monkeypatch.setattr(displays, "_IS_WINDOWS", True)
    monkeypatch.setattr(displays, "_MSS_AVAILABLE", True)
    monkeypatch.setattr(displays, "physical_pixels", nullcontext)
    monkeypatch.setattr(displays, "_DEFAULT_DISPLAY_MANAGER", dm)

    ptr_ctrl = ptr.PointerController()
    io = FakePointerInput()
    kb = FakeKeyboardBackend()
    monkeypatch.setattr(ptr, "controller", ptr_ctrl)
    monkeypatch.setattr(ptr, "_worker", nullcontext)
    monkeypatch.setattr(ptr, "physical_pixels", nullcontext)
    monkeypatch.setattr(ptr, "WindowsInput", lambda: io)
    monkeypatch.setattr(dm, "get_cursor_position", lambda: io.pos)
    monkeypatch.setattr(dm, "focus", lambda: io.focus)
    monkeypatch.setattr(dm, "sample", lambda *a, **kw: b"same")
    monkeypatch.setattr(windows_uia, "find_element_at_point", lambda *args: None)
    monkeypatch.setattr(windows_uia, "is_available", lambda: False)
    monkeypatch.setattr(windows_uia, "_IS_WINDOWS", True)
    monkeypatch.setattr(windows_uia, "_PYWINAUTO_AVAILABLE", True)
    monkeypatch.setattr("core.confirm.has_active_pending", lambda: False)
    monkeypatch.setattr(ptr.Gesture, "wait", lambda self, sec: self.check())
    monkeypatch.setattr(desktop_input, "controller", desktop_input.DesktopInputController())

    prev_kb = desktop_input.set_keyboard_backend(kb)
    yield SimpleNamespace(dm=dm, io=io, kb=kb, resolver=get_target_resolver())
    desktop_input.set_keyboard_backend(prev_kb)
    ptr_ctrl.cancel()


def test_legacy_keyboard_aliases_share_one_backend(env):
    assert "status=done" in cc.computer_control({"action": "press", "key": "Return"})
    assert "status=done" in cc.computer_control({"action": "key_press", "key": "esc"})
    assert engine.computer_use({"action": "press_key", "key": "del", "modifiers": ["Control"]}, structured_result=True).success
    assert "status=done" in cc.computer_control({"action": "key_combination", "keys": "Control+Shift+Esc"})
    assert "status=done" in cc.computer_control({"action": "shortcut", "keys": ["ctrl", "F"]})
    assert "status=done" in windows_uia.windows_uia({"action": "ui_hotkey", "keys": "ctrl+c"})

    assert "status=done" in cc.computer_control({"action": "type", "text": "வணக்கம் ₹ 😀"})
    assert "status=done" in cc.computer_control({"action": "smart_type", "text": "draft"})
    assert "status=done" in cc.computer_control({"action": "paste", "text": "pasted"})
    assert "status=done" in cc.computer_control({"action": "clear_field"})
    assert engine.computer_use({"action": "type_text", "text": "inline"}, structured_result=True).success

    assert env.kb.events == [
        ("key", "enter", []),
        ("key", "escape", []),
        ("key", "delete", ["ctrl"]),
        ("hotkey", ["ctrl", "shift", "escape"]),
        ("hotkey", ["ctrl", "f"]),
        ("hotkey", ["ctrl", "c"]),
        ("unicode", "வணக்கம் "),
        ("unicode", "₹ 😀"),
        ("clear",),
        ("unicode", "draft"),
        ("paste", "pasted"),
        ("clear",),
        ("unicode", "inline"),
    ]


def test_legacy_pointer_and_uia_aliases_preserve_exact_coordinates(env, monkeypatch):
    assert "status=done" in cc.computer_control({"action": "click", "x": 123, "y": 234})
    assert env.io.pos == (123, 234)
    assert "status=done" in engine.computer_use({"action": "click_coordinates", "x": 311, "y": 212}, structured_result=True).message
    assert env.io.pos == (311, 212)

    assert "status=done" in cc.computer_control({"action": "mouse_down", "x": 150, "y": 160})
    assert "status=done" in cc.computer_control({"action": "mouse_up"})
    assert not env.io.keys

    import itertools
    counter = itertools.count()
    monkeypatch.setattr(env.dm, "sample", lambda *a, **kw: str(next(counter)).encode())
    assert "status=done" in cc.computer_control({"action": "scroll_window", "direction": "right", "amount": 4})
    assert "status=done" in windows_uia.windows_uia({"action": "scroll_window", "direction": "left", "amount": 3})
    assert ("wheel", "right", 4) in env.io.events
    assert ("wheel", "left", 3) in env.io.events

    clicked = []
    monkeypatch.setattr(
        windows_uia,
        "click_element",
        lambda target, control_type=None, window=None: clicked.append(target) or {"status": "done", "method": "InvokePattern"},
    )
    assert "status=done" in cc.computer_control({"action": "uia_click", "name": "Save"})
    assert "status=done" in windows_uia.windows_uia({"action": "ui_click", "name": "Export"})
    assert clicked == ["Save", "Export"]


def test_utf16_surrogate_pairs_and_short_write_never_replay(env):
    clusters = desktop_input.encode_utf16_clusters("Aவ₹😀")
    assert clusters == [[0x0041], [0x0BB5], [0x20B9], [0xD83D, 0xDE00]]

    env.kb.short_write_after = 2
    res = desktop_input.dispatch("type_text", {"text": "hello"}, source="computer_use")
    assert res.status == "unverified"
    assert res.data["code"] == "short_write"
    assert res.data["sent"] == 2
    assert len(env.kb.events) == 1


def test_stop_token_cancels_before_and_during_typing_and_confirmation_blocks(env, monkeypatch):
    cancel = threading.Event()
    cancel.set()
    res = desktop_input.dispatch("type_text", {"text": "blocked"}, cancel_event=cancel, source="computer_use")
    assert not res.success
    assert res.error == "cancelled"
    assert env.kb.events == []

    # Cancel mid-stream between batches
    run_cancel = threading.Event()
    orig_send = env.kb.send_unicode

    def cancelling_send(text, *, check_fn=None, batch_chars=8):
        def wrapped_check():
            if check_fn:
                check_fn()
            if env.kb.events:
                run_cancel.set()
                if check_fn:
                    check_fn()
        return orig_send(text, check_fn=wrapped_check, batch_chars=4)

    monkeypatch.setattr(env.kb, "send_unicode", cancelling_send)
    mid_res = desktop_input.dispatch("type_text", {"text": "abcdefghij"}, cancel_event=run_cancel, source="computer_use")
    assert mid_res.status == "unverified"
    assert mid_res.data["code"] == "cancelled"
    assert env.kb.events == [("unicode", "abcd")]

    # Confirmation pending blocks synthetic keyboard input
    monkeypatch.setattr("core.confirm.has_active_pending", lambda: True)
    conf_res = desktop_input.dispatch("press_key", {"key": "enter"}, source="computer_use")
    assert not conf_res.success
    assert conf_res.error == "confirmation_pending"


def test_modifier_cleanup_in_reverse_order_and_clipboard_restore_ownership():
    from actions import computer_control as cc_mod

    fake_pg = MagicMock()
    fake_clip = MagicMock()
    backend = desktop_input.WindowsKeyboardBackend()
    orig_pg = cc_mod.pyautogui
    orig_clip = cc_mod.pyperclip
    orig_has_pg = cc_mod._PYAUTOGUI
    orig_has_clip = cc_mod._PYPERCLIP
    try:
        cc_mod.pyautogui = fake_pg
        cc_mod.pyperclip = fake_clip
        cc_mod._PYAUTOGUI = True
        cc_mod._PYPERCLIP = True

        fake_pg.press.side_effect = RuntimeError("injected press error")
        with pytest.raises(RuntimeError):
            backend.send_key("f", modifiers=["ctrl", "shift"])
        assert [c.args for c in fake_pg.keyDown.call_args_list] == [("ctrl",), ("shift",)]
        assert [c.args for c in fake_pg.keyUp.call_args_list] == [("shift",), ("ctrl",)]

        # Clipboard restored only when still owned
        fake_clip.paste.side_effect = ["user_prior", "our_text"]
        backend.paste_text("our_text")
        assert fake_clip.copy.call_args_list[-1].args == ("user_prior",)

        fake_clip.copy.reset_mock()
        fake_clip.paste.side_effect = ["user_prior", "changed_by_user"]
        backend.paste_text("our_text")
        assert [c.args for c in fake_clip.copy.call_args_list] == [("our_text",)]
    finally:
        cc_mod.pyautogui = orig_pg
        cc_mod.pyperclip = orig_clip
        cc_mod._PYAUTOGUI = orig_has_pg
        cc_mod._PYPERCLIP = orig_has_clip


def test_worker_serializes_concurrent_calls(env, monkeypatch):
    order = []
    entered = threading.Event()
    proceed = threading.Event()
    orig_send = env.kb.send_unicode

    def slow_send(text, *, check_fn=None, batch_chars=8):
        order.append(f"start:{text}")
        if text == "first":
            entered.set()
            assert proceed.wait(timeout=2.0)
        res = orig_send(text, check_fn=check_fn, batch_chars=batch_chars)
        order.append(f"end:{text}")
        return res

    monkeypatch.setattr(env.kb, "send_unicode", slow_send)

    t1 = threading.Thread(target=lambda: desktop_input.dispatch("type_text", {"text": "first"}))
    t2 = threading.Thread(target=lambda: desktop_input.dispatch("type_text", {"text": "second"}))
    t1.start()
    assert entered.wait(timeout=2.0)
    t2.start()
    time.sleep(0.05)
    assert order == ["start:first"]
    proceed.set()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)
    assert order == ["start:first", "end:first", "start:second", "end:second"]
