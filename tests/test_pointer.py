"""No hardware, real input, GUI calls, or model access."""

import threading
import time
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from actions import _pointer as ptr
from actions import computer_control as cc
from actions import computer_use_engine as engine
from actions import display_manager as displays
from actions import screen_processor, windows_uia
from actions.display_manager import DisplayError, DisplayManager, MonitorInfo
from actions.target_resolver import get_target_resolver
from core import action_loader

PRIMARY = MonitorInfo(1, 0, 0, 300, 200, is_primary=True, scale_factor=1.25)
LEFT = MonitorInfo(2, -200, -80, 160, 200, scale_factor=1.5)
LAYOUT = [PRIMARY, LEFT]
FOCUS = (21, 100)
BUTTON = dict(
    name="Private",
    control_type="Button",
    automation_id="send",
    enabled=True,
    visible=True,
    runtime_id=(8, 9),
    bounding_rectangle=dict(left=32, top=42, right=38, bottom=48),
)


@pytest.fixture
def dm(monkeypatch):
    # Do not let singleton services retain a fake display after this test.
    monkeypatch.setattr("actions.target_resolver._DEFAULT_TARGET_RESOLVER", None)
    monkeypatch.setattr("actions.visual_grounding._DEFAULT_VISUAL_GROUNDING", None)
    monkeypatch.setattr("actions.screen_observer._DEFAULT_SCREEN_OBSERVER", None)
    monkeypatch.setattr(engine, "_DEFAULT_ENGINE", None)
    dm = DisplayManager()
    monkeypatch.setattr(dm, "get_monitors", lambda: LAYOUT)
    monkeypatch.setattr(dm, "focus", lambda: FOCUS)
    monkeypatch.setattr(displays, "_IS_WINDOWS", True)
    monkeypatch.setattr(displays, "_MSS_AVAILABLE", True)
    monkeypatch.setattr(displays, "physical_pixels", nullcontext)
    monkeypatch.setattr(displays, "_DEFAULT_DISPLAY_MANAGER", dm)
    fake = MagicMock()

    def grab(area):
        if isinstance(area, tuple):
            left, t, r, b = area
            w, h = r - left, b - t
        else:
            w, h = area["width"], area["height"]
        return SimpleNamespace(size=(w, h), bgra=bytes(w * h * 4), rgb=bytes(w * h * 3))

    fake.mss.return_value.__enter__.return_value.grab.side_effect = grab
    monkeypatch.setattr(displays, "mss", fake, raising=False)
    return dm


def test_transform_preview_crop_and_mixed_dpi(dm):
    shot = dm.capture_screenshot(2)
    assert shot.metadata()["monitors"][1]["dpi"] == 144
    assert shot.metadata()["monitors"][0]["dpi"] == 120
    crop = dm.crop_region(-120, 10, 101, 83, shot)
    preview = dm.generate_preview(crop, 40, 40)
    assert preview.native_size == (101, 83)
    assert (preview.width, preview.height) == (40, 32)
    assert (preview.origin_x, preview.origin_y) == (-170, -31)
    assert preview.image_to_desktop(1, 1) == (-168, -29)
    assert preview.image_to_desktop(39, 31) == (-72, 49)
    assert preview.desktop_to_image(-70, 51) == (39, 31)
    assert preview.image_box(dict(x=0, y=0, width=40, height=32)) == dict(x=-170, y=-31, width=101, height=83)
    assert dm.frame(preview.frame_id, LAYOUT, FOCUS, 2) is preview
    assert len({shot.frame_id, crop.frame_id, preview.frame_id}) == 3
    assert preview.captured_at == shot.captured_at
    second = dm.generate_preview(preview, 20, 20)
    assert second.image_to_desktop(10, 8) == (-120, 10)
    assert dm.sample((-120, 10), LEFT, frame=second)
    with pytest.raises(DisplayError):
        dm.crop_region(-120, 10, original=preview)


@pytest.mark.parametrize("p", [(-1, 0), (500, 0), (1, 280), (180, 90), (True, 2), (0, 3.5), (None, 5), ("0", 15)])
def test_image_rejects_invalid_points(dm, p):
    with pytest.raises(DisplayError):
        dm.capture_screenshot().image_to_desktop(*p)


def test_missing_ambiguous_and_stale_metrics(dm):
    shot = dm.capture_screenshot()
    with pytest.raises(DisplayError):
        dm.capture_screenshot(-1)
    with pytest.raises(DisplayError):
        dm.capture_screenshot(10)
    for layout, focus, display in [
        ([], FOCUS, 0),
        (LAYOUT, (22, 100), 0),
        (LAYOUT, FOCUS, 2),
        ([replace(PRIMARY, scale_factor=1), LEFT], FOCUS, 0),
    ]:
        with pytest.raises(DisplayError):
            dm.frame(shot.frame_id, layout, focus, display)
    with patch.object(displays.time, "monotonic", return_value=shot.captured_at + 31):
        with pytest.raises(DisplayError, match="stale_frame"):
            dm.frame(shot.frame_id, LAYOUT, FOCUS)
    dm.capture_screenshot(1)
    with pytest.raises(DisplayError, match="stale_frame"):
        dm.frame(shot.frame_id, LAYOUT, FOCUS)
    with pytest.raises(DisplayError, match="ambiguous"):
        displays.display_at([PRIMARY, PRIMARY], 5, 5)
    with pytest.raises(DisplayError):
        replace(shot, scale_w=0)
    with patch.object(dm, "get_monitors", side_effect=OSError):
        assert not windows_uia.validate_coordinates(5, 5)[2]
    assert windows_uia.validate_coordinates(-190, 0)[2]
    assert not windows_uia.validate_coordinates(-20, 10)[2]
    assert not windows_uia.validate_coordinates(38, 45, BUTTON["bounding_rectangle"])[2]
    assert not windows_uia.validate_coordinates(5, 5, dict(x=6, y=1, width=1, height=7))[2]


@pytest.mark.parametrize("root,code", [(0, "window_unavailable"), (999, "target_not_foreground")])
def test_window_check_stops_before_motion(io, monkeypatch, root, code):
    backend = SimpleNamespace(gui=MagicMock())
    backend.gui.GetAncestor.return_value = root
    monkeypatch.setattr(io, "window", lambda point, focus: _windows_input.window(backend, point, focus))
    monkeypatch.setattr(get_target_resolver(), "pointer_target", lambda *a, **kw: ((35, 45), BUTTON, None))
    result = ptr.pointer("move", {"description": "Private"})
    assert result.error == code and not io.events


_windows_input = ptr.WindowsInput


def test_full_hd_live_cursor_frame(dm, monkeypatch):
    import io
    from PIL import Image

    layout = [replace(PRIMARY, width=1920, height=1080)]
    monkeypatch.setattr(dm, "get_monitors", lambda: layout)
    img, _, meta = screen_processor._capture_screen_frame()
    assert Image.open(io.BytesIO(img)).size == (1920, 1080)
    assert meta["scale_w"] == meta["scale_h"] == 1
    frame = dm.frame(meta["frame_id"], layout, FOCUS)
    assert frame.image_to_desktop(222, 185) == (222, 185)


def test_live_frame_and_grounding(dm, monkeypatch):
    from actions.visual_grounding import VisualGroundingSubsystem
    from core import gemini

    img, mime, meta = screen_processor._capture_screen_frame()
    assert (mime, meta["display_id"]) == ("image/jpeg", 1)
    assert dm.frame(meta["frame_id"], LAYOUT, FOCUS).image_bytes == img
    preview = dm.generate_preview(dm.capture_screenshot(2), 80, 100)
    ground = VisualGroundingSubsystem()
    with patch.object(
        gemini, "text", return_value='[{"confidence":0.97,"approximate_bounds":{"x":10,"y":12,"width":5,"height":4}}]'
    ) as call:
        (match,) = ground.ground_element("button", preview)
        assert match.frame_id == preview.frame_id
        assert match.center_point() == (-175, -52)
        assert call.call_args.args[0][0] == {"data": preview.image_bytes, "mime_type": "image/jpeg"}
        for bad in (
            None,
            "800,5",
            '[{"approximate_bounds":{}}]',
            '[{"confidence":1,"approximate_bounds":{"x":-1,"y":12,"width":5,"height":4}}]',
        ):
            call.return_value = bad
            assert not ground.ground_element("button", preview)


class FakeInput:
    def __init__(self):
        self.pos = (10, 10)
        self.events = []
        self.keys = set()
        self.tick = 0
        self.failsafe = False
        self.on_move = lambda: None
        self.focus = FOCUS

    def check_failsafe(self):
        if self.failsafe:
            raise DisplayError("fail_safe")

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
        self.on_move()
        self.tick += 1

    def wheel(self, direction, amount):
        self.events.append(("wheel", direction, amount))


@pytest.fixture
def io(dm, monkeypatch):
    controller = ptr.PointerController()
    io = FakeInput()
    monkeypatch.setattr(ptr, "controller", controller)
    monkeypatch.setattr(ptr, "_worker", nullcontext)
    monkeypatch.setattr(ptr, "physical_pixels", nullcontext)
    monkeypatch.setattr(ptr, "WindowsInput", lambda: io)
    monkeypatch.setattr(dm, "get_cursor_position", lambda: io.pos)
    monkeypatch.setattr(dm, "focus", lambda: io.focus)
    sample = dm.sample

    def sample_after_click(point, monitor, radius=12, frame=None):
        if radius == 160:
            return bytes(io.events.count(("up", "left")))
        return sample(point, monitor, radius=radius, frame=frame)

    monkeypatch.setattr(dm, "sample", sample_after_click)
    monkeypatch.setattr(windows_uia, "find_element_at_point", lambda *args: None)
    monkeypatch.setattr(windows_uia, "is_available", lambda: False)
    monkeypatch.setattr("core.confirm.has_active_pending", lambda: False)
    monkeypatch.setattr(ptr.Gesture, "wait", lambda self, sec: self.check())
    resolver = get_target_resolver()
    monkeypatch.setattr(resolver.visual_grounding, "ground_element", MagicMock(return_value=[]))
    yield io
    controller.cancel()


def test_schema_and_both_tool_routes(io):
    for mod in (cc, engine):
        (decl,) = action_loader._extract_tools_ast(Path(mod.__file__))
        properties = decl["parameters"]["properties"]
        assert {
            "frame_id",
            "coordinate_space",
            "duration",
            "button",
            "x1",
            "y1",
            "x2",
            "y2",
            "amount",
            "exact",
        } <= properties.keys()
        assert "button_up" in properties["action"]["description"]
    assert "status=done" in cc.computer_control(dict(action="move", x=30, y=35, duration=0.1))
    assert len(io.events) > 2 and all(e[0] == "move" for e in io.events)
    assert io.pos == (30, 35)
    assert "status=done" in engine.computer_use(dict(action="click_coordinates", x=33, y=42, button="right"))
    assert io.events[-2:] == [("down", "right"), ("up", "right")]
    assert "status=done" in engine.computer_use(dict(action="drag_and_drop", start_x=3, start_y=9, end_x=90, end_y=99))
    assert io.events[-1] == ("up", "left") and io.pos == (90, 99)
    assert engine.get_computer_use_engine().click_cursor_position().is_success()


@pytest.mark.parametrize(
    "action,params",
    [
        ("move", {}),
        ("click", {}),
        ("click", dict(x=10)),
        ("click_coordinates", dict(x=2.5, y=3)),
        ("click", dict(x=True, y=5)),
        ("click", dict(x=-10, y=10)),
        ("move", dict(x=1, y=3, duration=float("nan"))),
        ("move", dict(x=1, y=3, duration=-1)),
        ("drag", dict(x1=20, y1=50, x2=50)),
        ("drag", dict(x1=10, y1=20, x2=-120, y2=10)),
        ("button_up", {}),
        ("scroll", dict(amount=-3)),
        ("scroll", dict(direction="side")),
        ("scroll", dict(x=35)),
        ("click", dict(x=5, y=4, coordinate_space="image")),
        ("click", dict(x=2, y=3, coordinate_space="desktop", frame_id="foo")),
        ("move", dict(x=1, y=2, frame_id="old")),
        ("right_click", dict(x=5, y=6, button="bad")),
        ("click", dict(x=3, y=4, clicks=0)),
    ],
)
def test_refusals_do_not_inject(io, action, params):
    result = ptr.pointer(action, params)
    assert not result.success and result.data["code"] and "retry=false" in result.message
    assert not io.events


def test_image_route_and_drag(io, dm):
    preview = dm.generate_preview(dm.capture_screenshot(2), 80, 100)
    params = dict(frame_id=preview.frame_id, display_id=2, x=25, y=30)
    assert ptr.pointer("click", params).is_success()
    assert io.pos == (-150, -20)
    assert not any(-40 <= event[1][0] < 0 for event in io.events if event[0] == "move")
    assert ptr.pointer("drag", dict(frame_id=preview.frame_id, x1=10, y1=20, x2=40, y2=60)).is_success()
    assert io.pos == (-120, 40)


def test_uia_identity_small_targets_exact_and_privacy(io, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(windows_uia, "find_element_at_point", lambda *a: {"info": BUTTON})
    monkeypatch.setattr(windows_uia, "is_available", lambda: True)
    monkeypatch.setattr(windows_uia, "find_element", lambda *a, **k: dict(status="success", match=BUTTON))
    assert ptr.pointer("screen_click", dict(description="Private")).is_success()
    assert io.pos == (35, 45)
    assert ptr.pointer("click", dict(x=33, y=44)).is_success() and io.pos == (33, 44)
    assert ptr.pointer("click", dict(x=33, y=44, name="Private")).is_success() and io.pos == (35, 45)
    assert ptr.pointer("click", dict(x=33, y=44, name="Private", exact=True)).is_success() and io.pos == (33, 44)
    assert not ptr.pointer("click", dict(x=33, y=44, name="Other")).success
    assert "Private" not in caplog.text and "Other" not in caplog.text
    assert "requested=" in caplog.text and "executed=" in caplog.text
    assert not get_target_resolver().visual_grounding.ground_element.called


@pytest.mark.parametrize("count", [1, 2])
def test_nested_button_voice_hover(io, monkeypatch, count):
    window = MagicMock()
    child = MagicMock()
    child.window_text.return_value = "Commit"
    neighbor = MagicMock()
    neighbor.window_text.return_value = "Commit All"
    window.descendants.return_value = [neighbor] + [child] * count
    info = dict(BUTTON, name="Commit")
    monkeypatch.setattr(windows_uia, "is_available", lambda: True)
    monkeypatch.setattr(windows_uia, "find_element", lambda *a, **kw: {"status": "failed"})
    monkeypatch.setattr(windows_uia, "get_active_window", lambda: {"wrapper": window})
    monkeypatch.setattr(windows_uia, "_collect_element_info", lambda elem: info)
    monkeypatch.setattr(windows_uia, "find_element_at_point", lambda *a: {"info": info})
    result = ptr.pointer("move", {"description": "the Commit button"})
    window.descendants.assert_called_once_with(control_type="Button")
    assert not get_target_resolver().visual_grounding.ground_element.called
    if count == 1:
        assert result.is_success() and io.pos == (35, 45)
        assert all(event[0] == "move" for event in io.events)
    else:
        assert result.error == "ambiguous_target" and not io.events


def test_named_click_no_observable_change(io, dm, monkeypatch):
    monkeypatch.setattr(windows_uia, "find_element_at_point", lambda *args: {"info": BUTTON})
    monkeypatch.setattr(dm, "sample", lambda *args, **kwargs: b"same")
    result = ptr.pointer("click", dict(x=34, y=44, name="Private"))
    assert result.status == "unverified" and result.error == "click_unverified"
    assert io.events.count(("down", "left")) == 1


def test_recheck_after_hover_and_ambiguity(io, monkeypatch):
    monkeypatch.setattr(windows_uia, "is_available", lambda: True)
    monkeypatch.setattr(windows_uia, "find_element", lambda *a, **k: dict(status="ambiguous"))
    assert ptr.pointer("click", dict(name="Private")).error == "ambiguous_target"
    assert not get_target_resolver().visual_grounding.ground_element.called
    monkeypatch.setattr(
        windows_uia,
        "find_element_at_point",
        MagicMock(side_effect=[{"info": BUTTON}, {"info": dict(BUTTON, runtime_id=(2,))}]),
    )
    assert ptr.pointer("click", dict(x=34, y=44)).error == "target_changed"
    assert all(event[0] == "move" for event in io.events)


@pytest.mark.parametrize("label,offset,accepted", [("Plus", 12, True), ("Split", 12, False), ("Plus", 110, False)])
def test_visual_icon_refinement(io, dm, monkeypatch, label, offset, accepted):
    import json
    from actions.visual_grounding import VisualGroundingSubsystem
    from core import gemini

    monkeypatch.setattr(get_target_resolver(), "visual_grounding", VisualGroundingSubsystem())

    def box(name, x, y):
        return json.dumps([dict(target=name, control_type="icon", confidence=0.96,
                                approximate_bounds=dict(x=x-5, y=y-5, width=10, height=10))])

    # Virtual origin (-200,-80), coarse center (100,100), crop origin (-92,-44).
    with patch.object(gemini, "text", side_effect=[box("Plus", 300, 180), box(label, 192+offset, 144)]) as model:
        result = ptr.pointer("move", {"description": "terminal plus icon"})
    assert model.call_count == 2
    assert model.call_args.args[0][0]["mime_type"] == "image/png"
    if accepted:
        assert result.is_success() and io.pos == (112, 100)
        assert all(event[0] == "move" for event in io.events)
    else:
        assert result.error == "target_not_found" and not io.events


def test_voice_move_uses_fresh_visual_lookup_without_click(io, dm):
    from actions.visual_grounding import GroundedTarget

    expired = dm.capture_screenshot(1)
    query = "first green square"
    model = get_target_resolver().visual_grounding.ground_element

    def locate(description, **kwargs):
        assert description == query
        frame = dm.generate_preview(dm.capture_screenshot(1))
        return [GroundedTarget(query, "shape", "", dict(x=40, y=44, width=8, height=8), 0.98, frame_id=frame.frame_id)]

    model.side_effect = locate
    with patch.object(displays.time, "monotonic", return_value=expired.captured_at + 30.29):
        failure = cc.computer_control(dict(action="move", frame_id=expired.frame_id, x=80, y=75))
    assert "stale_frame" in failure and "description alone" in failure
    assert not io.events and not model.called
    result = cc.computer_control(dict(action="move", description=query))
    assert "status=done" in result and io.pos == (44, 48)
    assert all(event[0] == "move" for event in io.events)


def test_visual_fallback_and_changed_pixels(io, dm):
    from actions.visual_grounding import GroundedTarget

    model = get_target_resolver().visual_grounding.ground_element
    shot = dm.capture_screenshot(1)
    target = GroundedTarget("private", "icon", "", dict(x=20, y=30, width=8, height=6), 0.94, frame_id=shot.frame_id)
    model.return_value = [target, target]
    assert ptr.pointer("screen_click", dict(name="icon")).error == "ambiguous_target"
    model.return_value = [target]
    assert ptr.pointer("screen_click", dict(name="icon")).is_success()
    assert io.pos == (24, 33)
    io.events.clear()
    with patch.object(dm, "sample", side_effect=DisplayError("target_changed")):
        assert ptr.pointer("screen_click", dict(name="icon")).error == "target_changed"
    assert not io.events


@pytest.mark.parametrize("reason", ["focus_changed", "cancelled", "fail_safe", "user_input", "landing_failed"])
def test_mid_drag_interrupt_releases_everything(io, reason):
    cancel = threading.Event()

    def interrupt():
        if 1 not in io.keys:
            return
        if reason == "focus_changed":
            io.focus = (33, 202)
        elif reason == "cancelled":
            cancel.set()
        elif reason == "fail_safe":
            io.failsafe = True
        elif reason == "user_input":
            io.last_input = MagicMock(side_effect=range(100, 500))
        else:
            io.pos = (10, 10)

    io.on_move = interrupt
    result = ptr.pointer("drag", dict(x1=15, y1=15, x2=200, y2=60, modifiers=["ctrl"]), cancel)
    assert not result.success and result.data["code"] == reason
    assert io.events[-2:] == [("up", "left"), ("up", "ctrl")]
    assert not io.keys


def test_click_failure_and_takeover_not_retried(io):
    io.on_move = lambda: setattr(io, "focus", (22, 14))
    result = ptr.pointer("click", dict(x=33, y=40))
    assert result.error == "focus_changed" and not any(e[0] == "down" for e in io.events)
    io.on_move = lambda: None

    def broken(name):
        io.keys.add(1)
        raise RuntimeError("private")

    io.down = broken
    result = ptr.pointer("click", dict(x=33, y=40))
    assert result.status == "unverified" and not io.keys and "private" not in result.message
    assert "retry=false" in result.message


def test_split_and_cancel_release(io):
    assert ptr.pointer("button_down", dict(x=20, y=30)).is_success()
    assert io.keys == {1}
    assert ptr.pointer("move", dict(x=60, y=30)).is_success()
    assert ptr.pointer("button_up", {}).is_success() and not io.keys
    assert ptr.pointer("button_down", dict(x=20, y=40)).is_success()
    ptr.pointer("cancel_pointer", {})
    deadline = time.monotonic() + 1
    while io.keys and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not io.keys


def test_scroll_needs_observable_change(io, dm):
    assert ptr.pointer("scroll", dict(direction="left", amount=3)).status == "unverified"
    assert ("wheel", "left", 3) in io.events
    with patch.object(dm, "sample", side_effect=[b"before", b"after"]):
        assert ptr.pointer("scroll", dict(x=34, y=75, direction="up", amount=2)).is_success()


def test_no_replan_on_interrupt(io):
    from core.agent_orchestrator import AgentOrchestrator

    registry = MagicMock()
    registry.execute.return_value = ptr.pointer("click", {"x": 0, "y": 240})
    orch = AgentOrchestrator(registry=registry, log_fn=lambda msg: None)
    with (
        patch.object(orch, "observe_screen", return_value={}),
        patch.object(
            orch, "plan_task", return_value=[dict(action="click_element", parameters={"name": "Private"})]
        ) as plan,
    ):
        assert "retry=false" in orch.run_autonomous_task("test")
        plan.assert_called_once()
        registry.execute.assert_called_once()


def test_registry_keeps_errors_and_cancellation(io):
    from core.permissions import _call_handler_safe

    cancel = threading.Event()
    cancel.set()
    for handler in (cc.computer_control, engine.computer_use):
        result = _call_handler_safe(handler, {"action": "move", "x": 23, "y": 2}, {"cancel_event": cancel})
        assert result.error == "cancelled" and result.data["retry"] is False
    assert not io.events


def test_worker_does_not_retry_and_passes_cancel_event(io):
    import asyncio

    from core.dispatcher import BackgroundWorkflowDispatcher, WorkflowStep, WorkflowTask
    from core.permissions import _call_handler_safe

    worker = BackgroundWorkflowDispatcher()
    step = WorkflowStep(1, "pointer", action="computer_control", params={"action": "click", "x": 22, "y": 23})
    task = WorkflowTask("job", "test", [step])
    worker.tasks[task.task_id] = task

    def execute(name, params, ctx):
        assert ctx["cancel_event"] is task.cancel_event
        ctx["cancel_event"].set()
        return _call_handler_safe(cc.computer_control, params, ctx)

    with patch("core.action_loader.get_default_registry") as registry:
        registry.return_value.execute.side_effect = execute
        with pytest.raises(RuntimeError, match="cancelled"):
            asyncio.run(worker._run_step_action("Worker-1", task, step))
        assert step.retries_left == 0
        registry.return_value.execute.assert_called_once()
    assert not io.events


def test_real_adapter_uses_fail_safe_and_up_only(monkeypatch):
    import sys

    pg, api = MagicMock(), MagicMock()
    monkeypatch.setattr(cc, "pyautogui", pg)
    monkeypatch.setitem(sys.modules, "win32api", api)
    monkeypatch.setitem(sys.modules, "win32gui", MagicMock())
    backend = ptr.WindowsInput()
    assert pg.FAILSAFE is True
    backend.move((-5, 10))
    pg.moveTo.assert_called_once_with(-5, 10, duration=0, _pause=False)
    pg.click.assert_not_called()
    pg.FailSafeException = RuntimeError
    pg.failSafeCheck.side_effect = RuntimeError()
    with pytest.raises(DisplayError, match="fail_safe"):
        backend.check_failsafe()
    backend.release("right")
    backend.release("ctrl")
    api.mouse_event.assert_called_once_with(16, 0, 0, 0, 0)
    api.keybd_event.assert_called_once_with(17, 0, 2, 0)
    assert pg.FAILSAFE is True


def test_watchdog_expires_without_another_call(io, monkeypatch):
    monkeypatch.setattr(ptr, "_HOLD_SECONDS", 0.06)
    assert ptr.pointer("button_down", dict(x=14, y=19)).is_success()
    end = time.monotonic() + 1
    while io.keys and time.monotonic() < end:
        time.sleep(0.01)
    assert io.keys == set() and io.events[-1] == ("up", "left")


def test_focus_failure_between_double_clicks_and_release_error(io):
    release = io.release

    def interrupt(name):
        release(name)
        io.focus = (22, 22)

    io.release = interrupt
    result = ptr.pointer("double_click", dict(x=30, y=35))
    assert result.error == "focus_changed" and io.events.count(("down", "left")) == 1
    io.release = lambda name: None
    result = ptr.pointer("click", dict(x=30, y=35, modifiers=["alt"]))
    assert result.error == "release_failed" and not result.verified


def test_held_keys_confirmation_and_noop_move(io, monkeypatch):
    io.keys.add(17)
    assert ptr.pointer("click", dict(x=30, y=35)).error == "user_input"
    io.keys.clear()
    assert ptr.pointer("move", dict(x=10, y=10)).is_success() and not io.events
    monkeypatch.setattr("core.confirm.has_active_pending", lambda: True)
    assert ptr.pointer("click", dict(x=30, y=35)).error == "confirmation_pending"
    assert all(e[0] == "move" for e in io.events)


def test_actual_sample_rejects_changed_pixels(io, dm):
    shot = dm.capture_screenshot(1)
    fake = displays.mss.mss.return_value.__enter__.return_value.grab
    fake.side_effect = lambda box: SimpleNamespace(rgb=b"changed")
    assert ptr.pointer("click", dict(frame_id=shot.frame_id, x=25, y=30)).error == "target_changed"
    assert not io.events


def test_canvas_unchanged_and_bad_center_refused(io, monkeypatch):
    canvas = dict(BUTTON, control_type="Custom", bounding_rectangle=dict(left=0, top=0, right=200, bottom=164))
    monkeypatch.setattr(windows_uia, "find_element_at_point", lambda *a: {"info": canvas})
    assert ptr.pointer("click", dict(x=11, y=65, name="Private")).is_success() and io.pos == (11, 65)
    io.events.clear()
    canvas.update(control_type="Button", bounding_rectangle=dict(left=10, top=52, right=890, bottom=83))
    assert ptr.pointer("click", dict(x=11, y=65, name="Private")).error == "out_of_bounds"
    assert not io.events


def test_planner_outage_never_clicks_to_move(io):
    from core.agent_orchestrator import AgentOrchestrator

    registry = MagicMock()
    registry.get_tool_declarations.return_value = []
    with patch("core.gemini.as_json", return_value=None):
        assert not AgentOrchestrator(registry=registry).plan_task("move to button", {})
    assert not io.events


def test_schema_dispatch_and_frame_metadata(io, dm, tmp_path, monkeypatch):
    import json

    from actions import computer_use_engine
    from core import permissions

    payload = {"action": "capture_desktop", "monitor_index": 2}
    tool = computer_use_engine.ComputerUseEngine()
    monkeypatch.setattr(computer_use_engine, "get_computer_use_engine", lambda: tool)
    output = engine.computer_use(payload)
    frame = json.loads(output[output.index("{") :])["preview_frame"]
    assert frame["display_id"] == 2
    monkeypatch.setattr(permissions, "_get_audit_db_path", lambda: tmp_path / "audit.db")
    args = dict(action="click", name="Private", description="Not for logging", x=32, y=42)
    entry = permissions.log_action_audit("computer_control", args, "normal", "done", True)
    assert "Private" not in entry["parameters"] and "Not for logging" not in entry["parameters"]
    data = permissions._call_handler_safe(
        cc.computer_control, dict(action="move", frame_id=frame["frame_id"], x=20, y=10), {}
    )
    assert data.is_success() and data.data["executed"] == (-180, -70)


def test_motion_timing_and_gap_geometry():
    route = list(ptr._route((0, 10), (180, 10), [PRIMARY], 0.3))
    assert len(route) == 18 and route[-1] == (0.3, (180, 10))
    assert route[0][1][0] < 10
    assert route[8][1] == (90, 10)
    assert all(a[0] < b[0] for a, b in zip(route, route[1:]))
    with pytest.raises(DisplayError, match="out_of_bounds"):
        ptr._check_drag_path((-150, 10), (100, 10), [PRIMARY, replace(LEFT, width=199)])


def test_fail_safe_corner_and_no_input_after_layout_change(io, dm, monkeypatch):
    io.failsafe = True
    assert ptr.pointer("move", dict(x=15, y=40)).error == "fail_safe"
    assert not io.events
    io.failsafe = False
    io.on_move = lambda: monkeypatch.setattr(dm, "get_monitors", lambda: [PRIMARY])
    assert ptr.pointer("click", dict(x=25, y=35)).error == "layout_changed"
    assert not any(e[0] == "down" for e in io.events)


def test_missing_metrics_and_capture_layout_change(io, dm, monkeypatch):
    monkeypatch.setattr(dm, "get_monitors", lambda: [])
    assert ptr.pointer("click", dict(x=30, y=35)).error == "metrics_unavailable"
    assert not io.events
    monkeypatch.setattr(dm, "get_monitors", MagicMock(side_effect=[LAYOUT, [PRIMARY]]))
    with pytest.raises(DisplayError, match="capture_changed"):
        dm.capture_screenshot()


def test_uia_only_and_click_here_never_send_screen(io):
    assert ptr.pointer("click", {"name": "probe", "uia_only": True}).error == "target_not_found"
    assert ptr.pointer("click_here", {}).is_success()
    assert not get_target_resolver().visual_grounding.ground_element.called
    assert io.events == [("down", "left"), ("up", "left")]
