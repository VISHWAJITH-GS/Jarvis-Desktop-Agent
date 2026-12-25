"""Tests for adapting OpenUltron (autopilot) capabilities and Steps 3-6 into JARVIS."""

from __future__ import annotations

import threading
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from actions import _pointer as ptr
from actions import computer_use_engine as engine
from actions import desktop_input
from actions import display_manager as displays
from actions import screen_text
from actions import windows_uia
from actions.action_verifier import ActionVerifier
from actions.display_manager import DisplayManager, MonitorInfo
from actions.target_resolver import get_target_resolver
from actions.ui_tree_manager import UIElementNode, UITreeManager
from actions.visual_grounding import VisualGroundingSubsystem
from core import gemini
from core.agent_orchestrator import AgentOrchestrator
from core.global_input import GlobalInputController
from core.risk_tiers import RiskTier, get_action_tier
from gui import cursor_render
from providers.engine_pipeline import _extract_all_tool_calls
from providers.schema import CORE_TOOLS


def test_screen_text_find_and_secret_guard():
    lines = [
        [["Save", 10, 20, 40, 16], ["As", 54, 20, 20, 16]],
        [["Enter", 10, 60, 45, 16], ["your", 60, 60, 35, 16], ["Password", 100, 60, 70, 16]],
    ]
    hits = screen_text.find(lines, 'the "Save" button')
    assert hits == [(30, 28, "Save As")]
    assert screen_text.asks_for_secret(lines) is True
    assert screen_text.asks_for_secret([[["Search", 0, 0, 40, 12]]]) is False


def test_screen_text_ocr_handles_non_utf8_bytes(monkeypatch):
    import subprocess as _sp
    import sys as _sys

    orig_run = _sp.run

    def fake_ps_run(cmd, **kwargs):
        assert kwargs.get("errors") == "replace"
        return orig_run(
            [_sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\"[\\\"OK\\x99\\\", 10, 20, 30, 12]\"\\n')"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    monkeypatch.setattr(_sp, "run", fake_ps_run)
    img = Image.new("RGB", (50, 50), (255, 255, 255))
    # Should decode cleanly with replacement char instead of raising UnicodeDecodeError
    res = screen_text.ocr(img, scale=1)
    assert res is not None


def test_numbered_snapshot_12px_tolerance_and_duplicate_ambiguity(monkeypatch):
    mgr = UITreeManager()
    monkeypatch.setattr(mgr, "is_available", lambda: True)
    monkeypatch.setattr(windows_uia, "get_active_window", lambda: {"status": "success", "wrapper": MagicMock(), "handle": 11, "pid": 22, "title": "Editor"})

    def make_node(name, x, y, parent="Toolbar", is_password=False):
        return UIElementNode(
            name=name,
            control_type="Button",
            automation_id="",
            class_name="Button",
            bounding_rectangle={"left": x - 15, "top": y - 10, "right": x + 15, "bottom": y + 10, "width": 30, "height": 20},
            is_enabled=True,
            is_visible=True,
            is_offscreen=False,
            is_focused=False,
            parent_name=parent,
            parent_type="Pane",
            is_password=is_password,
        )

    seq = [
        [make_node("Save", 100, 100, "Toolbar"), make_node("Save", 300, 400, "ExportDialog")],
        [make_node("Save", 112, 100, "Toolbar"), make_node("Save", 300, 400, "ExportDialog")],
        [make_node("Save", 113, 100, "Toolbar"), make_node("Save", 300, 400, "ExportDialog")],
    ]

    def fake_inspect(*args, **kwargs):
        nodes = seq.pop(0)
        mgr._last_inspected_elements = nodes
        return {"status": "success", "total_found": len(nodes), "elements": [n.to_dict() for n in nodes]}

    monkeypatch.setattr(mgr, "inspect_ui_tree", fake_inspect)

    snap = mgr.snapshot_window(fresh=True)
    assert snap["snapshot_id"] == 1
    assert snap["elements"][0]["item_id"] == 1

    # 12px shift passes, 13px shift fails
    ok_node, _ = mgr.recheck_numbered_item(1, 1, tolerance_px=12)
    assert ok_node is not None and ok_node.center_point() == (112, 100)
    bad_node, reason = mgr.recheck_numbered_item(1, 1, tolerance_px=12)
    assert bad_node is None and "moved or disappeared" in reason

    # Duplicate labels without disambiguation refuse to guess first match
    monkeypatch.setattr(
        mgr,
        "inspect_ui_tree",
        lambda *a, **kw: (
            setattr(mgr, "_last_inspected_elements", [make_node("Save", 100, 100, "Toolbar"), make_node("Save", 300, 400, "ExportDialog")])
            or {"status": "success", "elements": []}
        ),
    )
    chosen, msg = mgr.resolve_target_element("Save")
    assert chosen is None and msg.startswith("ambiguous:")

    # Specifying parent resolves cleanly
    chosen_parent, _ = mgr.resolve_target_element("Save", parent_name="ExportDialog")
    assert chosen_parent is not None and chosen_parent.parent_name == "ExportDialog"


def test_visual_grounding_secret_refusal_local_ocr_and_som(monkeypatch):
    dm = DisplayManager()
    monkeypatch.setattr(dm, "get_monitors", lambda: [MonitorInfo(1, 0, 0, 400, 300, is_primary=True)])
    monkeypatch.setattr(dm, "focus", lambda: (1, 1))
    monkeypatch.setattr(displays, "_DEFAULT_DISPLAY_MANAGER", dm)

    import io
    img = Image.new("RGB", (400, 300), (20, 20, 20))
    img.putpixel((10, 10), (250, 250, 250))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    shot = displays.CapturedScreenshot(buf.getvalue(), "png", 400, 300, 0, 0, 0)
    monkeypatch.setattr(dm, "capture_screenshot", lambda *a, **kw: shot)
    monkeypatch.setattr(dm, "generate_preview", lambda orig, *a, **kw: orig)

    vg = VisualGroundingSubsystem()
    vg.display_manager = dm

    # 1. Password field blocks any remote Gemini call
    with (
        patch("actions.visual_grounding.get_ui_tree_manager") as mock_tree,
        patch.object(gemini, "text") as gem,
    ):
        mock_tree.return_value.has_password_field.return_value = True
        assert vg.ground_element("Submit") == []
        gem.assert_not_called()

    # 2. Local OCR resolves text without calling Gemini
    with (
        patch("actions.visual_grounding.get_ui_tree_manager") as mock_tree,
        patch.object(screen_text, "ocr", return_value=[[["Export", 50, 40, 60, 20]]]),
        patch.object(gemini, "text") as gem,
    ):
        mock_tree.return_value.has_password_field.return_value = False
        hits = vg.ground_element("Export")
        assert len(hits) == 1 and hits[0].center_point() == (80, 50)
        gem.assert_not_called()

    # 3. Set-of-Marks resolves numbered tag via Gemini
    node = UIElementNode(
        name="",
        control_type="Button",
        automation_id="icon_gear",
        class_name="Button",
        bounding_rectangle={"left": 100, "top": 80, "right": 140, "bottom": 120, "width": 40, "height": 40},
        is_enabled=True,
        is_visible=True,
        is_offscreen=False,
        is_focused=False,
    )
    with (
        patch("actions.visual_grounding.get_ui_tree_manager") as mock_tree,
        patch.object(screen_text, "ocr", return_value=None),
        patch.object(gemini, "text", return_value="1") as gem,
    ):
        mock_tree.return_value.has_password_field.return_value = False
        mock_tree.return_value.is_available.return_value = True
        mock_tree.return_value.snapshot_window.return_value = {"status": "success", "nodes": [node]}
        som_hits = vg.ground_element("settings gear icon")
        assert len(som_hits) == 1 and som_hits[0].center_point() == (120, 100)
        gem.assert_called_once()


def test_routing_schema_and_risk_alignment():
    assert "computer_use" in CORE_TOOLS

    # Aliased / reversed risky combos caught across tools
    for tool in ("computer_use", "computer_control", "windows_uia"):
        assert get_action_tier(tool, {"action": "hotkey", "keys": "f4+alt"}) == RiskTier.MEDIUM
        assert get_action_tier(tool, {"action": "hotkey", "keys": "control+w"}) == RiskTier.MEDIUM
        assert get_action_tier(tool, {"action": "press_key", "key": "del", "modifiers": ["shift"]}) == RiskTier.MEDIUM
        assert get_action_tier(tool, {"action": "click_element", "name": "Delete file"}) == RiskTier.MEDIUM
        assert get_action_tier(tool, {"action": "click_element", "name": "Search"}) == RiskTier.LOW

    # Text-call recovery preserves computer_use sub-actions
    calls = _extract_all_tool_calls(
        '{"action": "double_click_element", "name": "Report.pdf"}',
        {"windows_uia", "computer_use", "computer_control"},
    )
    assert len(calls) == 1 and calls[0].name == "computer_use"


def test_verifier_and_orchestrator_cancel_and_type_hook(monkeypatch):
    ver = ActionVerifier()
    monkeypatch.setattr(ver.display_manager, "get_active_window_info", lambda: {"title": "Notepad"})
    node = UIElementNode("Save", "Button", "save", "Button", {}, True, True, False, False, raw_wrapper=MagicMock())
    res = ver.verify_element_interaction(node, "click")
    assert res.verified is False and res.status == "unverified"

    reg = MagicMock()
    reg.has.return_value = False
    orch = AgentOrchestrator(registry=reg, log_fn=lambda m: None)
    with patch("core.platform_hooks.call_hook", return_value=SimpleNamespace(status="done", success=True, verified=True, message="ok", action="type_text")) as hook:
        ok, _ = orch.execute_step(
            {"action": "type_text", "parameters": {"text": "hello", "name": "Search", "press_enter": False}}
        )
        assert ok is True
        hook.assert_called_once_with(
            "type_text",
            text="hello",
            element_name=None,
            name="Search",
            description=None,
            press_enter=False,
        )

    orch.emergency_stop()
    assert orch._stop_event.is_set()
    orch.reset_emergency_stop()
    assert not orch._stop_event.is_set()


def test_guided_mode_arc_click_here_skip_secret_refusal_and_cursor_render(monkeypatch):
    assert cursor_render.flight((0, 0), (100, 50), 0) == (0, 0)
    assert cursor_render.flight((0, 0), (100, 50), 1) == (100, 50)
    for st in cursor_render.COLOUR:
        im = Image.new("RGBA", (560, 240), (0, 0, 0, 0))
        cursor_render.draw_overlay(
            im, 1.0, tip=(70, 60), state=st, t=0.3, trail=[(20, 20), (40, 40)],
            target=(50, 45, 120, 80), lock=0.6, ripple=0.4, label="Save", verb="click", step=2,
        )
        assert im.getbbox() is not None

    # Secret field refusal in desktop_input
    monkeypatch.setattr("core.confirm.has_active_pending", lambda: False)
    res = desktop_input.dispatch("type_text", {"name": "Password", "text": "hunter2"})
    assert not res.success and res.error == "secret_field_refused"

    # Guided mode emits cursor updates and skips glide for click_cursor_position; overlay failures never break input
    dm = DisplayManager()
    monkeypatch.setattr(dm, "get_monitors", lambda: [MonitorInfo(1, 0, 0, 800, 600, is_primary=True)])
    monkeypatch.setattr(dm, "focus", lambda: (21, 100))
    monkeypatch.setattr(displays, "_IS_WINDOWS", True)
    monkeypatch.setattr(displays, "_MSS_AVAILABLE", True)
    monkeypatch.setattr(displays, "physical_pixels", nullcontext)
    monkeypatch.setattr(displays, "_DEFAULT_DISPLAY_MANAGER", dm)

    class IO:
        pos = (10, 10)
        tick = 1
        keys = set()
        events = []

        def check_failsafe(self): return None
        def last_input(self): return self.tick
        def busy(self): return False
        def pressed(self, k): return k in self.keys
        def window(self, p, f): return 21
        def down(self, n): self.keys.add((ptr._BUTTONS | ptr._MODIFIERS)[n]); self.events.append(("down", n)); self.tick += 1
        def release(self, n): self.keys.discard((ptr._BUTTONS | ptr._MODIFIERS)[n]); self.events.append(("up", n)); self.tick += 1
        def move(self, p): self.pos = p; self.events.append(("move", p)); self.tick += 1
        def wheel(self, d, a): self.events.append(("wheel", d, a))

    io = IO()
    monkeypatch.setattr(ptr, "controller", ptr.PointerController())
    monkeypatch.setattr(ptr, "_worker", nullcontext)
    monkeypatch.setattr(ptr, "physical_pixels", nullcontext)
    monkeypatch.setattr(ptr, "WindowsInput", lambda: io)
    monkeypatch.setattr(dm, "get_cursor_position", lambda: io.pos)
    monkeypatch.setattr(windows_uia, "find_element_at_point", lambda *a: None)
    monkeypatch.setattr(windows_uia, "is_available", lambda: False)
    monkeypatch.setattr(ptr.Gesture, "wait", lambda self, sec: self.check())

    observed = []

    def flaky_observer(state):
        observed.append(state)
        if state and state.get("state") == "click":
            raise RuntimeError("overlay failure")

    desktop_input.set_guided_mode(True)
    desktop_input.set_cursor_observer(flaky_observer)
    try:
        r_click = ptr.pointer("click", {"x": 200, "y": 150})
        assert r_click.is_success()
        assert any(s.get("state") == "flying" for s in observed)
        assert any(s.get("state") == "done" for s in observed)

        observed.clear()
        io.events.clear()
        r_here = ptr.pointer("click_cursor_position", {})
        assert r_here.is_success()
        assert not any(e[0] == "move" for e in io.events)
        assert not any(s.get("state") == "flying" for s in observed)
    finally:
        desktop_input.set_cursor_observer(None)
        desktop_input.set_guided_mode(None)


def test_global_input_double_esc_independent_of_force_listening():
    force_cb = MagicMock()
    esc_cb = MagicMock()
    ctrl = GlobalInputController(on_force_listening=force_cb, on_double_esc=esc_cb)
    assert ctrl.on_force_listening is force_cb
    assert ctrl.on_double_esc is esc_cb
    ctrl.suppress_esc(0.5)
    assert ctrl._esc_quiet_until > 0


def test_autopilot_mode_toggle_and_brave_settings_targeting(monkeypatch):
    from actions.jarvis_control import jarvis_control
    from memory import config_manager

    saved = []
    monkeypatch.setattr(config_manager, "set_pointer_mode", lambda m: saved.append(m) or m)
    player = MagicMock()
    desktop_input.set_guided_mode(None)
    try:
        out_on = jarvis_control({"action": "enable_autopilot"}, player=player)
        assert "enabled" in out_on.lower()
        assert desktop_input.is_guided_mode() is True
        assert saved == ["guided"]
        player.show_guided_cursor.assert_called_once()

        out_status = jarvis_control({"action": "autopilot_status"}, player=player)
        assert "enabled" in out_status.lower()

        out_off = jarvis_control({"action": "disable_autopilot"}, player=player)
        assert "disabled" in out_off.lower()
        assert desktop_input.is_guided_mode() is False
        player.hide_guided_cursor.assert_called_once()
    finally:
        desktop_input.set_guided_mode(None)

    # Brave browser settings alias resolves 'Customize and control Brave' via UIA
    monkeypatch.setattr(windows_uia, "is_available", lambda: True)
    brave_btn = {
        "name": "Customize and control Brave",
        "control_type": "Button",
        "automation_id": "",
        "enabled": True,
        "visible": True,
        "bounding_rectangle": {"left": 760, "top": 40, "right": 790, "bottom": 70},
    }
    monkeypatch.setattr(
        windows_uia,
        "find_element",
        lambda q, **kw: {"status": "success", "match": brave_btn, "element": MagicMock()}
        if q == "Customize and control Brave"
        else {"status": "failed", "reason": "not found"},
    )
    monkeypatch.setattr(windows_uia, "find_named_button", lambda *a, **kw: {"status": "failed"})
    pt, info, _ = get_target_resolver().pointer_target("brave browser settings")
    assert pt == (775, 55) and info["name"] == "Customize and control Brave"

    # Empty SoM result falls through to full-screen Gemini visual search
    dm = DisplayManager()
    monkeypatch.setattr(dm, "get_monitors", lambda: [MonitorInfo(1, 0, 0, 400, 300, is_primary=True)])
    monkeypatch.setattr(dm, "focus", lambda: (1, 1))
    monkeypatch.setattr(displays, "_DEFAULT_DISPLAY_MANAGER", dm)
    shot = displays.CapturedScreenshot(b"fake", "png", 400, 300, 0, 0, 0)
    monkeypatch.setattr(dm, "capture_screenshot", lambda *a, **kw: shot)
    monkeypatch.setattr(dm, "generate_preview", lambda orig, *a, **kw: orig)

    vg = VisualGroundingSubsystem()
    vg.display_manager = dm
    with (
        patch("actions.visual_grounding.get_ui_tree_manager") as mock_tree,
        patch.object(vg, "som_ground_element", return_value=[]),
        patch.object(
            gemini,
            "text",
            return_value='[{"target":"Brave settings","control_type":"button","confidence":0.80,"approximate_bounds":{"x":360,"y":30,"width":20,"height":20}}]',
        ),
    ):
        mock_tree.return_value.has_password_field.return_value = False
        hits = vg.ground_element("brave browser settings")
        assert len(hits) == 1 and hits[0].center_point() == (370, 40)
