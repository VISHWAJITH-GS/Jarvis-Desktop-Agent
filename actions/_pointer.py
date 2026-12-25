"""Guarded physical pointer actions shared by the two desktop tools and UIA fallbacks."""

from __future__ import annotations

import logging
import math
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass

from actions import windows_uia
from actions.display_manager import DisplayError, display_at, get_display_manager, physical_pixels, rectangle
from core import outcome, platform_hooks

logger = logging.getLogger(__name__)
POINTER_ACTIONS = frozenset(
    {
        "move",
        "click",
        "left_click",
        "right_click",
        "double_click",
        "button_down",
        "button_up",
        "mouse_down",
        "mouse_up",
        "drag",
        "drag_and_drop",
        "scroll",
        "click_coordinates",
        "click_element",
        "double_click_element",
        "click_here",
        "click_cursor_position",
        "screen_click",
        "screen_find",
        "cancel_pointer",
    }
)
_BUTTONS = {"left": 1, "right": 2, "middle": 4}
_MODIFIERS = {"shift": 16, "ctrl": 17, "alt": 18}
_HOLD_SECONDS = 10
_INTERVAL = 1 / 60
_SNAP_TYPES = {"Button", "CheckBox", "RadioButton", "Hyperlink", "MenuItem", "TabItem", "ListItem"}


class WindowsInput:
    """Win32 observations are independent of PyAutoGUI's command return values."""

    def __init__(self):
        import win32api
        import win32gui

        from actions.computer_control import pyautogui

        self.api = win32api
        self.gui = win32gui
        self.pg = pyautogui
        self.pg.FAILSAFE = True

    def check_failsafe(self):
        try:
            self.pg.failSafeCheck()
        except self.pg.FailSafeException as exc:
            raise DisplayError("fail_safe") from exc

    def last_input(self):
        return self.api.GetLastInputInfo()

    def pressed(self, key):
        return bool(self.api.GetAsyncKeyState(key) & 0x8000)

    def busy(self):
        # Only a boolean is retained. No keyboard or mouse hooks, key history or typed text.
        return any(self.pressed(vk) for vk in range(1, 255))

    def window(self, point, focus):
        hwnd = self.gui.WindowFromPoint(point)
        root = self.gui.GetAncestor(hwnd, 2) if hwnd else None  # GA_ROOT
        if not root:
            raise DisplayError("window_unavailable")
        if root != focus[0]:
            raise DisplayError("target_not_foreground")
        return hwnd

    def move(self, point):
        self.pg.moveTo(*point, duration=0, _pause=False)

    def down(self, name):
        if name in _BUTTONS:
            self.pg.mouseDown(button=name, _pause=False)
        else:
            self.pg.keyDown(name, _pause=False)

    def release(self, name):
        # Cleanup must work even in a fail-safe corner. Send only an UP, without
        # repositioning, retrying a click, or ever disabling the PyAutoGUI fail-safe.
        if name in _BUTTONS:
            self.api.mouse_event({"left": 4, "right": 16, "middle": 64}[name], 0, 0, 0, 0)
        else:
            self.api.keybd_event(_MODIFIERS[name], 0, 2, 0)

    def wheel(self, direction, amount):
        # PyAutoGUI's Windows hscroll can use a vertical wheel event. Use the
        # actual Win32 WHEEL/HWHEEL flag at the verified physical cursor.
        flag = 0x0800 if direction in ("up", "down") else 0x1000
        delta = 120 * amount * (1 if direction in ("up", "right") else -1)
        self.api.mouse_event(flag, 0, 0, delta, 0)


@contextmanager
def _worker():
    if sys.platform != "win32":
        raise DisplayError("windows_input_unavailable")
    with physical_pixels():
        import pythoncom

        try:
            pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
        except pythoncom.com_error as exc:
            if exc.hresult != -2147417850:  # RPC_E_CHANGED_MODE: already initialized as STA
                raise
            yield
        else:
            try:
                yield
            finally:
                pythoncom.CoUninitialize()


def _identity(info, point):
    if not info:
        return None
    bounds = rectangle(info["bounding_rectangle"])
    left, t, r, b = bounds
    if not (left <= point[0] < r and t <= point[1] < b):
        raise DisplayError("target_mismatch")
    if not info.get("enabled") or not info.get("visible"):
        raise DisplayError("target_unavailable")
    return (info.get("name"), info.get("control_type"), info.get("automation_id"), info.get("runtime_id"), bounds)


@dataclass(frozen=True)
class Target:
    point: tuple[int, int]
    window: int
    identity: tuple | None


def _option(value, low, high, code):
    if type(value) not in (int, float) or not low <= value <= high:
        raise DisplayError(code)
    return value


def _arc_point(p0, p1, t):
    """Smooth ease-in-out arc from OpenUltron's cursor_render.flight (pure math)."""
    e = 0.5 - 0.5 * math.cos(math.pi * max(0.0, min(1.0, t)))
    lift = min(140.0, math.dist(p0, p1) / 4.0)
    return (
        p0[0] + (p1[0] - p0[0]) * e,
        p0[1] + (p1[1] - p0[1]) * e - lift * math.sin(math.pi * e),
    )


def _route(start, end, monitors, duration, *, arc=False):
    """Plan before pressing. Skip gaps on approach, never drag through a gap."""
    count = max(1, math.ceil(duration / _INTERVAL))
    for step in range(1, count + 1):
        t = step / count
        if arc:
            rx, ry = _arc_point(start, end, t)
            point = end if step == count else (round(rx), round(ry))
        else:
            s = t * t * (3 - 2 * t)
            point = end if step == count else tuple(round(a + (b - a) * s) for a, b in zip(start, end))
        if any(m.contains(*point) for m in monitors):
            display_at(monitors, *point)
            yield duration * t, point


def _check_drag_path(start, end, monitors):
    # Check every pixel along the major axis, including gaps narrower than a motion step.
    distance = max(abs(a - b) for a, b in zip(start, end))
    if not distance:
        raise DisplayError("empty_drag")
    for i in range(1, distance):
        display_at(monitors, *(round(a + (b - a) * i / distance) for a, b in zip(start, end)))


class Gesture:
    def __init__(self, backend, dm, cancel, external):
        self.io = backend
        self.dm = dm
        self.cancel = cancel
        self.external = external
        self.held = []
        self.sent = False
        self.deadline = None
        self.frame = None
        self.tick = self.io.last_input()
        self.position = dm.get_cursor_position()
        self.focus = dm.focus()
        self.monitors = tuple(dm.get_monitors())
        display_at(self.monitors, *self.position)
        self.io.check_failsafe()
        if self.io.busy():
            raise DisplayError("user_input")
        self.check()

    def check(self, *, layout=False):
        if self.cancel.is_set() or (self.external is not None and self.external.is_set()):
            raise DisplayError("cancelled")
        if self.deadline and time.monotonic() >= self.deadline:
            raise DisplayError("hold_timeout")
        self.io.check_failsafe()
        if self.io.last_input() != self.tick or self.dm.get_cursor_position() != self.position:
            raise DisplayError("user_input")
        if self.dm.focus() != self.focus:
            raise DisplayError("focus_changed")
        if layout and tuple(self.dm.get_monitors()) != self.monitors:
            raise DisplayError("layout_changed")
        if self.frame:
            self.dm.frame(self.frame.frame_id, self.monitors, self.focus)
        for name in self.held:
            if not self.io.pressed(_BUTTONS.get(name) or _MODIFIERS[name]):
                raise DisplayError("input_lost")

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while (remaining := end - time.monotonic()) > 0:
            self.cancel.wait(min(remaining, _INTERVAL))
            self.check()

    def move(self, end, duration, *, arc=False, label="", verb="", target_box=None):
        self.check(layout=True)
        if self.position == end:
            return
        if self.held:
            _check_drag_path(self.position, end, self.monitors)
        from actions.desktop_input import emit_cursor_state

        start = time.monotonic()
        for elapsed, point in _route(self.position, end, self.monitors, duration, arc=arc):
            self.wait(start + elapsed - time.monotonic())
            self.check()
            if point != self.position:
                self.io.move(point)
                self.tick = self.io.last_input()
                self.position = point
                if self.dm.get_cursor_position() != point:
                    raise DisplayError("landing_failed")
                if arc:
                    emit_cursor_state(
                        {
                            "x": point[0],
                            "y": point[1],
                            "state": "flying",
                            "verb": verb,
                            "label": label,
                            "target": target_box,
                        }
                    )
        self.check(layout=True)
        if self.position != end:
            raise DisplayError("landing_failed")

    def down(self, name):
        self.check()
        self.sent = True
        self.held.append(name)  # release even if the backend raises after sending input
        self.io.down(name)
        if not self.io.pressed(_BUTTONS.get(name) or _MODIFIERS[name]):
            time.sleep(0.01)
        self.tick = self.io.last_input()
        self.check()

    def release(self, name):
        self.io.release(name)
        self.tick = self.io.last_input()
        if self.io.pressed(_BUTTONS.get(name) or _MODIFIERS[name]):
            # Windows may still be dispatching the up event to installed accessibility hooks.
            time.sleep(0.01)
            if self.io.pressed(_BUTTONS.get(name) or _MODIFIERS[name]):
                raise DisplayError("release_failed")
        self.held.remove(name)

    def cleanup(self):
        for name in reversed(self.held.copy()):
            try:
                self.release(name)
            except Exception:
                logger.error("Pointer cleanup could not verify release")
        if self.held:
            raise DisplayError("release_failed")

    def target(self, point, expected=None):
        monitor = display_at(self.monitors, *point)
        window = self.io.window(point, self.focus)
        hit = windows_uia.find_element_at_point(*point)
        identity = _identity(hit["info"], point) if hit else None
        if expected is not None and identity != _identity(expected, point):
            raise DisplayError("target_mismatch")
        if self.frame:
            self.dm.sample(point, monitor, frame=self.frame)
        self.check(layout=True)
        if window != self.io.window(point, self.focus):
            raise DisplayError("target_changed")
        return Target(point, window, identity)

    def recheck(self, target):
        if self.position != target.point or self.target(target.point) != target:
            raise DisplayError("target_changed")
        from core.confirm import has_active_pending

        if has_active_pending():
            raise DisplayError("confirmation_pending")
        self.check()

    def resolve(self, action, p, data):
        drag = action in ("drag", "drag_and_drop")
        end = None
        self.check(layout=True)
        self.frame = None
        if "display_id" in p and type(p["display_id"]) is not int:
            raise DisplayError("display_mismatch")
        if any(
            k in p
            for k in ("scale", "scale_w", "scale_h", "origin_x", "origin_y", "image_width", "image_height", "dpi")
        ):
            raise DisplayError("ambiguous_frame")
        space = p.get("coordinate_space", "image" if "frame_id" in p else "desktop")
        if space == "image" and "frame_id" in p:
            self.frame = self.dm.frame(p["frame_id"], self.monitors, self.focus, p.get("display_id"))
            data["frame_id"] = self.frame.frame_id
        elif space != "desktop" or "frame_id" in p or "display_id" in p:
            raise DisplayError("ambiguous_frame")

        def mapped(x, y):
            point = self.frame.image_to_desktop(x, y) if self.frame else (x, y)
            display_at(self.monitors, *point)
            return point

        name = p.get("name") or p.get("description") or p.get("target") or p.get("item") or p.get("text")
        expected = None
        method = "exact"
        if self.held and (name or p.get("control_type") or p.get("automation_id")):
            raise DisplayError("button_held")
        if name and action in ("click_here", "click_cursor_position", "button_up"):
            raise DisplayError("ambiguous_target")
        if not drag and any(k in p for k in ("x1", "y1", "x2", "y2", "start_x", "start_y", "end_x", "end_y")):
            raise DisplayError("ambiguous_coordinates")
        if drag:
            if "x" in p or "y" in p or name:
                raise DisplayError("ambiguous_coordinates")
            keys = ("x1", "y1", "x2", "y2")
            aliases = ("start_x", "start_y", "end_x", "end_y")
            if any(k in p for k in aliases):
                if any(k in p for k in keys):
                    raise DisplayError("ambiguous_coordinates")
                keys = aliases
            x1, y1, x2, y2 = (p.get(k) for k in keys)
            if any(v is None for v in (x1, y1, x2, y2)):
                raise DisplayError("missing_coordinates")
            point, end = mapped(x1, y1), mapped(x2, y2)
            _check_drag_path(point, end, self.monitors)
        elif "x" in p or "y" in p:
            point = mapped(p.get("x"), p.get("y"))
            if action in ("click_here", "click_cursor_position", "screen_find"):
                raise DisplayError("ambiguous_coordinates")
            if name or p.get("control_type") or p.get("automation_id"):
                hit = windows_uia.find_element_at_point(*point)
                expected = hit["info"] if hit else None
                if (
                    not expected
                    or (name and expected.get("name", "").strip().casefold() != name.strip().casefold())
                    or (p.get("automation_id") and p["automation_id"] != expected.get("automation_id"))
                    or (p.get("control_type") and p["control_type"] != expected.get("control_type"))
                ):
                    raise DisplayError("target_mismatch")
                identity = _identity(expected, point)
                if "_uia_identity" in p and identity != p["_uia_identity"]:
                    raise DisplayError("target_changed")
                left, t, r, b = identity[-1]
                if (
                    not p.get("exact")
                    and (name or p.get("automation_id"))
                    and expected.get("control_type") in _SNAP_TYPES
                    and action
                    in ("click", "left_click", "double_click", "right_click", "screen_click", "click_element")
                ):
                    center = ((left + r) // 2, (t + b) // 2)
                    if display_at(self.monitors, *point) != display_at(self.monitors, *center):
                        raise DisplayError("target_mismatch")
                    point = center
                    if self.frame:
                        self.frame.desktop_to_image(*point)
                    method = "uia"
        elif self.frame:
            raise DisplayError("missing_coordinates")
        elif action in ("click_here", "click_cursor_position", "button_up") or (action == "scroll" and not name):
            point = self.position
        elif name and action != "click_coordinates":
            from actions.target_resolver import get_target_resolver

            point, expected, visual = get_target_resolver().pointer_target(
                name, p.get("control_type"), p.get("automation_id"), visual=not p.get("uia_only", False)
            )
            method = "uia" if expected else "visual"
            if visual:
                frame_id = visual.frame_id
                self.frame = self.dm.frame(frame_id, self.monitors, self.focus)
                data["frame_id"] = frame_id
                data["requested"] = visual.raw_preview_bounds or {}
                self.frame.desktop_to_image(*point)
        else:
            raise DisplayError("missing_coordinates")

        data.update(target=method, display=display_at(self.monitors, *point).index)
        if not data["requested"]:
            data["requested"] = {"x": point[0], "y": point[1]}
        if end:
            data.update(start=point, end=end)
        return point, end, expected

    def verify_change(self, point, before, code):
        # Only local pixels are compared. An input transition alone cannot verify
        # a named action or a wheel scroll at the end of a document.
        monitor = display_at(self.monitors, *point)
        for _ in range(5):
            self.wait(0.06)
            if before != self.dm.sample(point, monitor, radius=160):
                return
        raise DisplayError(code)

    def scroll(self, point, direction, amount):
        monitor = display_at(self.monitors, *point)
        before = self.dm.sample(point, monitor, radius=160)
        self.check()
        self.sent = True
        self.io.wheel(direction, amount)
        self.tick = self.io.last_input()
        self.verify_change(point, before, "scroll_unverified")

    def execute(self, action, p, data):
        drag = action in ("drag", "drag_and_drop")
        button = p.get("button", "right" if action == "right_click" else "left")
        clicks = p.get("clicks", 2 if action in ("double_click", "double_click_element") else 1)
        duration = _option(p.get("duration", 0.5 if drag else 0.3), 0.05, 5, "invalid_duration")
        modifiers = p.get("modifiers", [])
        if type(p.get("uia_only", False)) is not bool:
            raise DisplayError("invalid_uia_only")
        if type(p.get("exact", False)) is not bool:
            raise DisplayError("invalid_exact")
        if action in ("double_click", "double_click_element") and clicks != 2:
            raise DisplayError("invalid_clicks")
        if action == "right_click" and button != "right" or action == "left_click" and button != "left":
            raise DisplayError("invalid_button")
        if button not in _BUTTONS or type(clicks) is not int or clicks not in (1, 2):
            raise DisplayError("invalid_button")
        if (
            not isinstance(modifiers, (list, tuple))
            or any(k not in _MODIFIERS for k in modifiers)
            or len(set(modifiers)) != len(modifiers)
            or (modifiers and action in ("move", "button_down", "button_up"))
        ):
            raise DisplayError("invalid_modifiers")
        if self.held and (action not in ("move", "button_up") or (action == "button_up" and button not in self.held)):
            raise DisplayError("button_held")
        if action == "button_up" and not self.held:
            raise DisplayError("button_not_held")
        if action == "scroll":
            direction, amount = p.get("direction", "down"), p.get("amount", 3)
            if direction not in ("up", "down", "left", "right") or type(amount) is not int or not 1 <= amount <= 300:
                raise DisplayError("invalid_scroll")
            amount = min(amount, 20)

        point, end, expected = self.resolve(action, p, data)
        data["button"] = button
        data["verification"] = "input_state"
        if action == "button_up":
            if point != self.position:
                raise DisplayError("target_mismatch")
            self.check(layout=True)
            self.release(button)
            self.check()
            return
        if action == "move" and not expected and data["target"] == "exact":
            if self.frame:
                self.dm.sample(point, display_at(self.monitors, *point), frame=self.frame)
            self.move(point, duration)
            return
        target = self.target(point, expected)
        if target.identity:
            data["bounds"] = target.identity[-1]
        if action == "screen_find":
            data.update(x=point[0], y=point[1])
            return
        if drag:
            destination = self.target(end)
        from actions.desktop_input import emit_cursor_state, is_guided_mode

        guided = (p.get("guided") if isinstance(p.get("guided"), bool) else is_guided_mode()) and action not in (
            "click_here",
            "click_cursor_position",
        )
        tbox = None
        if target.identity and target.identity[-1]:
            l, t_, r, b = target.identity[-1]
            tbox = (l, t_, r, b)
        label = str(p.get("name") or p.get("description") or "")[:40]
        if guided and tbox:
            emit_cursor_state(
                {"x": self.position[0], "y": self.position[1], "state": "flying", "verb": action, "label": label, "target": tbox}
            )
        self.move(point, 0.2 if drag else duration, arc=guided, label=label, verb=action, target_box=tbox)
        self.recheck(target)
        if action == "move":
            if guided:
                emit_cursor_state({"x": point[0], "y": point[1], "state": "done", "verb": "move", "label": label, "target": tbox})
            return
        if action == "button_down":
            self.down(button)
            self.deadline = time.monotonic() + _HOLD_SECONDS
        else:
            for key in modifiers:
                self.down(key)
            if drag:
                self.down(button)
                self.move(end, duration, arc=guided, label=label, verb="drag")
                self.recheck(destination)
                self.release(button)
            elif action == "scroll":
                self.scroll(point, direction, amount)
                data["verification"] = "screen_change"
            else:
                data["clicks"] = clicks
                before = None
                if data["target"] in ("uia", "visual"):
                    before = self.dm.sample(point, display_at(self.monitors, *point), radius=160)
                if guided:
                    emit_cursor_state({"x": point[0], "y": point[1], "state": "click", "verb": action, "label": label, "target": tbox, "click_t": time.time()})
                for index in range(clicks):
                    if index:
                        self.wait(0.06)
                        self.recheck(target)
                    self.down(button)
                    self.wait(0.025)
                    self.release(button)
                if before is not None:
                    self.verify_change(point, before, "click_unverified")
                    data["verification"] = "screen_change"
            self.cleanup()
        if guided:
            emit_cursor_state({"x": self.position[0], "y": self.position[1], "state": "done", "verb": action, "label": label, "target": tbox})
        self.check(layout=True)


class PointerController:
    """One input owner. A successful split down transfers ownership to a timed watchdog."""

    def __init__(self):
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.active = None

    def cancel(self):
        self.stop.set()

    def _watch(self, gesture):
        while True:
            self.stop.wait(_INTERVAL)
            with self.lock:
                if self.active is not gesture:
                    return
                try:
                    with physical_pixels():
                        gesture.check(layout=True)
                except Exception as exc:
                    reason = exc.code if isinstance(exc, DisplayError) else "backend_error"
                    try:
                        gesture.cleanup()
                    except DisplayError:
                        reason = "release_failed"
                    finally:
                        self.active = None
                    logger.warning("Pointer hold ended result=%s", reason)
                    return

    def run(self, action, p, cancel_event=None):
        if action == "cancel_pointer":
            self.cancel()
            return outcome.ActionResult.done(action, outcome.done(action, cancel_requested=self.stop.is_set()))
        action = {"mouse_down": "button_down", "mouse_up": "button_up"}.get(action, action)
        requested = {
            k: p[k]
            for k in ("x", "y", "x1", "y1", "x2", "y2", "start_x", "start_y", "end_x", "end_y")
            if type(p.get(k)) is int
        }
        data = {"requested": requested, "target": "unresolved"}
        start = time.monotonic()
        code = None
        gesture = None
        transfer_hold = False
        acquired = self.lock.acquire(blocking=False)
        try:
            if not acquired:
                raise DisplayError("pointer_busy")
            gesture = self.active
            if not gesture:
                self.stop.clear()
            if action not in POINTER_ACTIONS:
                raise DisplayError("invalid_action")
            if action in (
                "click",
                "left_click",
                "right_click",
                "double_click",
                "move",
                "click_coordinates",
                "click_element",
                "double_click_element",
                "screen_click",
                "screen_find",
            ) and not any(p.get(k) is not None for k in ("x", "y", "name", "description", "target", "text", "item")):
                raise DisplayError("missing_coordinates")
            if cancel_event is not None and cancel_event.is_set():
                raise DisplayError("cancelled")
            with _worker():
                if not gesture:
                    gesture = Gesture(WindowsInput(), get_display_manager(), self.stop, cancel_event)
                elif gesture.external is not cancel_event:
                    raise DisplayError("button_held")
                gesture.execute(action, p, data)
                if action != "screen_find":
                    data["executed"] = gesture.position
                    data["x"], data["y"] = gesture.position
                if gesture.held and self.active is None:
                    self.active = gesture
                    threading.Thread(target=self._watch, args=(gesture,), name="pointer-release", daemon=True).start()
            transfer_hold = bool(gesture.held)
        except DisplayError as exc:
            code = exc.code
        except Exception as exc:
            code = "fail_safe" if type(exc).__name__ == "FailSafeException" else "backend_error"
        finally:
            if acquired:
                try:
                    if gesture and not transfer_hold:
                        self.active = None
                        gesture.cleanup()
                    if code and gesture:
                        data["executed"] = gesture.dm.get_cursor_position()
                except DisplayError as exc:
                    code = exc.code
                except Exception:
                    code = code or "backend_error"
                finally:
                    self.lock.release()

        logger.info(
            "Pointer action=%s frame=%s display=%s requested=%s executed=%s target=%s bounds=%s result=%s",
            action,
            data.get("frame_id"),
            data.get("display"),
            data["requested"],
            data.get("executed"),
            data["target"],
            data.get("bounds"),
            code or "done",
        )
        elapsed = (time.monotonic() - start) * 1000
        if code:
            data.update(code=code, retry=False)
            reason = {
                "missing_coordinates": "No target coordinates or element specified",
                "window_unavailable": "Windows could not identify the window at the proposed point",
                "target_not_foreground": (
                    "The proposed point is outside the active window or covered by another window. "
                    "Check focus and locate the target again"
                ),
                "out_of_bounds": "Coordinates out of bounds or in a monitor gap",
            }.get(code, code.replace("_", " "))
            if action == "move" and code == "stale_frame":
                reason = "The screenshot is no longer valid. Discard its coordinates. A new move by description alone uses a fresh lookup"
            # Once input was attempted never invite an automatic retry, even if the
            # application changed focus before the release could be verified.
            if gesture and gesture.sent:
                message = outcome.unverified(action, reason, code=code, retry=False)
                return outcome.ActionResult(
                    status=outcome.STATUS_UNVERIFIED,
                    action=action,
                    success=False,
                    verified=False,
                    message=message,
                    error=code,
                    data=data,
                    duration_ms=elapsed,
                )
            return outcome.ActionResult.failed(
                action,
                code,
                message=outcome.failed(action, reason, code=code, retry=False),
                data=data,
                duration_ms=elapsed,
            )
        message = outcome.done(
            action, target=data["target"], coordinates=data.get("executed"), verified=data["verification"]
        )
        if action == "screen_find":
            message = f"{data['x']},{data['y']}"
        elif action == "move" and data["target"] == "exact":
            message += " Only cursor coordinates were verified. Do not claim a named target was reached."
        elif action == "move" and data["target"] == "visual":
            message += " Reached an estimated visual center. The control identity is unverified. Do not claim a confirmed hover."
        return outcome.ActionResult.done(action, message, data=data, duration_ms=elapsed)


controller = PointerController()
platform_hooks.register_hook("cancel_pointer", controller.cancel)


def pointer(action, parameters, cancel_event=None):
    return controller.run(action, parameters, cancel_event)
