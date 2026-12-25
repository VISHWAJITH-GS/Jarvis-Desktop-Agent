"""Regression tests for Step 1 (Stop bad input) and all Page 3 probes.

No hardware, real input, GUI calls, or model access.
"""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from actions import _pointer as ptr
from actions import computer_control as cc
from actions import computer_use_engine as engine
from actions import desktop_input
from actions import display_manager as displays
from actions import windows_uia
from actions.display_manager import DisplayManager, MonitorInfo
from actions.target_resolver import get_target_resolver
from core import action_loader

PRIMARY = MonitorInfo(1, 0, 0, 800, 600, is_primary=True, scale_factor=1.0)
FOCUS = (21, 100)


class FakeInput:
    def __init__(self, pos=(621, 317)):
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

    controller = ptr.PointerController()
    io = FakeInput()
    monkeypatch.setattr(ptr, "controller", controller)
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

    resolver = get_target_resolver()
    monkeypatch.setattr(resolver.visual_grounding, "ground_element", MagicMock(return_value=[]))

    fake_pg = MagicMock()
    fake_clip = MagicMock()
    monkeypatch.setattr(cc, "_PYAUTOGUI", True)
    monkeypatch.setattr(cc, "_PYPERCLIP", True)
    monkeypatch.setattr(cc, "pyautogui", fake_pg)
    monkeypatch.setattr(cc, "pyperclip", fake_clip)
    monkeypatch.setattr(windows_uia, "_PYAUTOGUI", True)
    monkeypatch.setattr(windows_uia, "_PYPERCLIP", True)
    monkeypatch.setattr(windows_uia, "pyautogui", fake_pg)
    monkeypatch.setattr(windows_uia, "pyperclip", fake_clip)

    import sys
    monkeypatch.setitem(sys.modules, "pyautogui", fake_pg)
    monkeypatch.setitem(sys.modules, "pyperclip", fake_clip)

    kb_events = []

    class FakeKeyboard:
        def send_unicode(self, text, *, check_fn=None, batch_chars=8):
            if check_fn:
                check_fn()
            kb_events.append(("unicode", text))
            total = sum(len(c) * 2 for c in desktop_input.encode_utf16_clusters(text))
            return True, total, total, None

        def send_key(self, key, modifiers=None, *, check_fn=None):
            if check_fn:
                check_fn()
            kb_events.append(("key", key, list(modifiers or [])))
            if modifiers:
                fake_pg.hotkey(*modifiers, key)
            else:
                fake_pg.press(key)

        def send_hotkey(self, keys, *, check_fn=None):
            if check_fn:
                check_fn()
            kb_events.append(("hotkey", list(keys)))
            fake_pg.hotkey(*keys)

        def paste_text(self, text, *, check_fn=None):
            if check_fn:
                check_fn()
            kb_events.append(("paste", text))
            fake_clip.copy(text)
            fake_pg.hotkey("ctrl", "v")

        def clear_field(self, *, check_fn=None):
            if check_fn:
                check_fn()
            kb_events.append(("clear",))
            fake_pg.hotkey("ctrl", "a")
            fake_pg.press("delete")

    prev_kb = desktop_input.set_keyboard_backend(FakeKeyboard())

    yield SimpleNamespace(dm=dm, io=io, pg=fake_pg, clip=fake_clip, resolver=resolver, kb_events=kb_events)
    desktop_input.set_keyboard_backend(prev_kb)
    controller.cancel()


def test_named_double_click_missing_target_records_zero_clicks_and_moves(env):
    res = engine.computer_use(
        {"action": "double_click_element", "name": "MissingFile"},
        structured_result=True,
    )
    assert not res.success
    assert res.error == "target_not_found"
    assert env.io.events == []
    assert env.io.pos == (621, 317)

    res2 = engine.get_computer_use_engine().double_click_element(name="MissingFile")
    assert not res2.success
    assert res2.error == "target_not_found"
    assert env.io.events == []


def test_type_with_name_maps_target_and_verifies_identity(env, monkeypatch):
    search_info = {
        "name": "Search",
        "control_type": "Edit",
        "automation_id": "SearchBox",
        "enabled": True,
        "visible": True,
        "runtime_id": (1, 2, 3),
        "bounding_rectangle": {"left": 100, "top": 100, "right": 200, "bottom": 130},
    }
    monkeypatch.setattr(windows_uia, "is_available", lambda: True)
    monkeypatch.setattr(
        windows_uia,
        "find_element",
        lambda name, **kw: {"status": "success", "match": search_info, "element": MagicMock()}
        if name == "Search"
        else {"status": "failed", "reason": "not found"},
    )
    fake_wrapper = MagicMock()
    fake_wrapper.element_info = SimpleNamespace(
        name="Search",
        control_type="Edit",
        automation_id="SearchBox",
        class_name="Edit",
        handle=21,
        process_id=99,
        element=SimpleNamespace(CurrentHasKeyboardFocus=True),
    )
    fake_wrapper.window_text.return_value = "Search"
    fake_wrapper.rectangle.return_value = SimpleNamespace(left=100, top=100, right=200, bottom=130, width=lambda: 100, height=lambda: 30)
    fake_wrapper.is_enabled.return_value = True
    fake_wrapper.is_visible.return_value = True
    fake_wrapper.is_offscreen.return_value = False
    fake_wrapper.parent.return_value = None

    monkeypatch.setattr(
        windows_uia,
        "find_element_at_point",
        lambda x, y: {"element": fake_wrapper, "info": search_info} if (x, y) == (150, 115) else None,
    )

    samples = iter([b"before", b"after"])
    monkeypatch.setattr(env.dm, "sample", lambda *a, **kw: next(samples, b"after"))
    env.clip.paste.return_value = "prior"

    res = engine.computer_use(
        {"action": "type_text", "name": "Search", "text": "hello"},
        structured_result=True,
    )
    assert res.success
    assert ("move", (150, 115)) in env.io.events
    assert ("down", "left") in env.io.events
    assert ("unicode", "hello") in env.kb_events
    env.clip.copy.assert_not_called()
    env.pg.hotkey.assert_not_called()
    env.pg.press.assert_not_called()


def test_type_conflicting_target_aliases_rejected_before_input(env):
    res = engine.computer_use(
        {"action": "type_text", "name": "Search", "element_name": "Other", "text": "hello"},
        structured_result=True,
    )
    assert not res.success
    assert res.error == "invalid_target"
    assert env.io.events == []
    env.clip.copy.assert_not_called()
    env.pg.hotkey.assert_not_called()
    env.pg.press.assert_not_called()


def test_type_with_missing_element_name_or_name_never_pastes_or_types(env, monkeypatch):
    monkeypatch.setattr(windows_uia, "is_available", lambda: True)
    monkeypatch.setattr(windows_uia, "find_element", lambda *a, **kw: {"status": "failed", "reason": "not found"})

    for payload in (
        {"action": "type_text", "element_name": "MissingBox", "text": "hello"},
        {"action": "type_text", "name": "MissingBox", "text": "hello"},
    ):
        res = engine.computer_use(payload, structured_result=True)
        assert not res.success
        assert env.io.events == []
        env.clip.copy.assert_not_called()
        env.pg.hotkey.assert_not_called()
        env.pg.press.assert_not_called()
        env.pg.write.assert_not_called()

    uia_res = windows_uia.windows_uia({"action": "type_text", "element_name": "MissingBox", "text": "hello"})
    assert "status=failed" in uia_res
    env.clip.copy.assert_not_called()
    env.pg.hotkey.assert_not_called()
    env.pg.press.assert_not_called()
    env.pg.write.assert_not_called()


def test_uia_focus_error_without_value_pattern_stops_before_clearing(env, monkeypatch):
    elem = MagicMock()
    elem.is_enabled.return_value = True
    elem.set_focus.side_effect = RuntimeError("focus denied")
    elem.iface_value = None

    monkeypatch.setattr(windows_uia, "is_available", lambda: True)
    monkeypatch.setattr(
        windows_uia,
        "find_element",
        lambda *a, **kw: {"status": "success", "element": elem, "match": {"name": "Search"}},
    )

    res = windows_uia.type_text("hello", element_or_name="Search", clear_first=True)
    assert res["status"] == "failed"
    assert "focus" in res["reason"].lower()
    env.pg.hotkey.assert_not_called()
    env.pg.press.assert_not_called()
    env.pg.write.assert_not_called()
    env.clip.copy.assert_not_called()


def test_uia_value_pattern_empty_or_unreadable_readback_is_unverified(env, monkeypatch):
    elem = MagicMock()
    elem.is_enabled.return_value = True
    elem.iface_value = MagicMock()
    elem.iface_value.CurrentValue = ""

    monkeypatch.setattr(windows_uia, "is_available", lambda: True)
    monkeypatch.setattr(
        windows_uia,
        "find_element",
        lambda *a, **kw: {"status": "success", "element": elem, "match": {"name": "Search"}},
    )

    res = windows_uia.type_text("hello", element_or_name="Search")
    assert res["verified"] is False
    assert res["status"] == "unverified"

    tool_res = windows_uia.windows_uia({"action": "type_text", "name": "Search", "text": "hello"})
    assert "status=unverified" in tool_res
    assert "status=done" not in tool_res

    elem.iface_value.CurrentValue = "hello"
    ok_res = windows_uia.type_text("hello", element_or_name="Search")
    assert ok_res["status"] == "done"
    assert ok_res["verified"] is True


def test_scroll_left_right_distinct_axes_and_capped_steps(env, monkeypatch):
    import itertools

    counter = itertools.count()
    monkeypatch.setattr(env.dm, "sample", lambda *a, **kw: str(next(counter)).encode())

    assert engine.computer_use({"action": "scroll", "direction": "left", "amount": 3}, structured_result=True).success
    assert engine.computer_use({"action": "scroll", "direction": "right", "amount": 3}, structured_result=True).success
    assert engine.computer_use({"action": "scroll", "direction": "left", "amount": 300}, structured_result=True).success

    assert env.io.events == [
        ("wheel", "left", 3),
        ("wheel", "right", 3),
        ("wheel", "left", 20),
    ]

    env.io.events.clear()
    monkeypatch.setattr(windows_uia, "is_available", lambda: True)
    uia_left = windows_uia.scroll("left", 3)
    uia_cap = windows_uia.scroll("right", 300)
    assert uia_left["status"] == "done"
    assert uia_cap["status"] == "done"
    assert env.io.events == [("wheel", "left", 3), ("wheel", "right", 20)]

    assert windows_uia.scroll("sideways", 3)["status"] == "failed"
    assert windows_uia.scroll("left", 0)["status"] == "failed"


def test_missing_key_and_drag_endpoints_rejected_before_device_access(env):
    for res in (
        engine.computer_use({"action": "press_key"}, structured_result=True),
        engine.computer_use({"action": "press_key", "key": "  "}, structured_result=True),
    ):
        assert not res.success
        assert res.error == "missing_key"

    assert "status=failed" in cc.computer_control({"action": "press_key"})
    assert "status=failed" in cc.computer_control({"action": "hotkey"})

    for payload in (
        {"action": "drag_and_drop"},
        {"action": "drag", "x1": 10, "y1": 20},
        {"action": "drag_and_drop", "start_x": 10, "start_y": 20, "end_x": 50},
    ):
        res = engine.computer_use(payload, structured_result=True)
        assert not res.success
        assert res.error == "missing_coordinates"

    assert "status=failed" in cc.computer_control({"action": "drag"})
    assert env.io.events == []
    env.pg.press.assert_not_called()
    env.pg.hotkey.assert_not_called()


def test_tool_schemas_expose_actual_parameters():
    (cu_decl,) = action_loader._extract_tools_ast(Path(engine.__file__))
    cu_props = cu_decl["parameters"]["properties"]
    assert {"name", "element_name", "press_enter", "clear_first", "title", "query", "max_depth", "limit", "offset", "arguments"} <= cu_props.keys()

    (uia_decl,) = action_loader._extract_tools_ast(Path(windows_uia.__file__))
    uia_props = uia_decl["parameters"]["properties"]
    assert {"name", "element_name", "description", "clear_first", "key", "max_depth", "limit"} <= uia_props.keys()
