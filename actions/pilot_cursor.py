"""JARVIS Pilot Cursor controller — drives both the real Windows mouse cursor and
GuidedCursorOverlay with smooth arc flight, target-lock brackets, and click ripples.
"""

from __future__ import annotations

import ctypes
import math
import sys
import time
from typing import Any, Optional

from actions import desktop_input
from actions.display_manager import physical_pixels
from gui.cursor_render import flight

Rect = tuple[float, float, float, float]

PILOT_CURSOR: dict[str, Any] = {
    "x": 0.0,
    "y": 0.0,
    "state": "idle",
    "verb": "",
    "label": "",
    "step": 0,
    "typed": "",
    "target": None,
    "target_t": 0.0,
    "click_t": 0.0,
    "physical": True,
}


def _cursor_pos() -> tuple[int, int]:
    if sys.platform != "win32":
        return (int(PILOT_CURSOR["x"]), int(PILOT_CURSOR["y"]))
    with physical_pixels():
        pt = (ctypes.c_long * 2)()
        ctypes.windll.user32.GetCursorPos(pt)
        return int(pt[0]), int(pt[1])


def _set_os_cursor(x: int, y: int) -> None:
    if sys.platform != "win32":
        return
    with physical_pixels():
        ctypes.windll.user32.SetCursorPos(int(x), int(y))


def _emit(**updates: Any) -> None:
    PILOT_CURSOR.update(updates)
    desktop_input.emit_cursor_state(dict(PILOT_CURSOR))


def takeover_cursor(label: str = "Pilot Active") -> None:
    """Visibly take over the cursor when Pilot mode is turned on."""
    try:
        desktop_input.set_guided_mode(True)
    except Exception:
        pass
    x, y = _cursor_pos()
    _emit(
        x=float(x),
        y=float(y),
        state="idle",
        verb="pilot",
        label=label[:40],
        step=0,
        typed="",
        target=None,
        target_t=0.0,
    )


def release_cursor() -> None:
    """Release Pilot cursor takeover and hide the floating cursor overlay."""
    try:
        desktop_input.set_guided_mode(False)
    except Exception:
        pass
    desktop_input.emit_cursor_state(None)


def show_thinking(label: str = "Looking...", step: int = 0) -> None:
    x, y = _cursor_pos()
    _emit(x=float(x), y=float(y), state="thinking", verb="think", label=label[:40], step=step, typed="", target=None)


def show_typing(text: str, step: int = 0) -> None:
    preview = text if len(text) <= 24 else text[:21] + "..."
    _emit(state="typing", verb="type", label="", typed=preview, step=step)


def finish_cursor(state: str = "done", label: str = "Done", step: int = 0) -> None:
    _emit(state=state, verb="", label=label[:48], step=step, typed="", target=None)


def hide_cursor() -> None:
    release_cursor()


def glide_to(
    tx: float,
    ty: float,
    *,
    target: Optional[Rect] = None,
    verb: str = "aim",
    label: str = "",
    step: int = 0,
    stop: Any = None,
    drive_os_cursor: bool = True,
) -> bool:
    """Smoothly fly BOTH the real OS cursor and JARVIS's floating cursor along an arc to *(tx, ty)*.

    Checks *stop.moved()* before each step so if the user manually grabs the mouse
    or presses Esc twice, Pilot aborts immediately mid-flight.
    """
    sx, sy = _cursor_pos()
    p0 = (float(sx), float(sy))
    p1 = (float(tx), float(ty))
    dist = math.dist(p0, p1)
    steps = max(8, min(28, int(dist / 35) + 10))
    dur_s = 0.20 + min(0.22, dist / 4500.0)

    if stop is not None and stop.cursor is None:
        stop.mark()

    _emit(
        x=p0[0],
        y=p0[1],
        state="flying",
        verb=verb,
        label=label[:40],
        step=step,
        typed="",
        target=target,
        target_t=time.time() if target else 0.0,
    )

    for i in range(1, steps + 1):
        if stop is not None and stop.moved():
            finish_cursor("stopped", "Stopped", step=step)
            return False
        px, py = flight(p0, p1, i / steps)
        if drive_os_cursor:
            _set_os_cursor(round(px), round(py))
            if stop is not None:
                stop.mark()
        _emit(x=px, y=py, state="flying")
        time.sleep(dur_s / steps)
    return True


def _physical_click_at(x: int, y: int, *, double: bool = False, right: bool = False) -> None:
    if sys.platform != "win32":
        return
    u32 = ctypes.windll.user32
    down, up = (0x0008, 0x0010) if right else (0x0002, 0x0004)
    with physical_pixels():
        u32.SetCursorPos(int(x), int(y))
        time.sleep(0.03)
        for _ in range(2 if double else 1):
            u32.mouse_event(down, 0, 0, 0, 0)
            u32.mouse_event(up, 0, 0, 0, 0)
            time.sleep(0.04)


def move_cursor_to(
    x: int,
    y: int,
    *,
    target: Optional[Rect] = None,
    verb: str = "move",
    label: str = "",
    step: int = 0,
    stop: Any = None,
    drive_os_cursor: bool = True,
) -> bool:
    """Take over and glide the cursor to *(x, y)* without clicking."""
    if not glide_to(
        float(x),
        float(y),
        target=target,
        verb=verb,
        label=label,
        step=step,
        stop=stop,
        drive_os_cursor=drive_os_cursor,
    ):
        return False
    _emit(x=float(x), y=float(y), state="idle", verb=verb, label=label[:40], step=step, target=target)
    return True


def click_with_cursor(
    x: int,
    y: int,
    *,
    target: Optional[Rect] = None,
    double: bool = False,
    right: bool = False,
    verb: str = "click",
    label: str = "",
    step: int = 0,
    stop: Any = None,
    perform_os_click: bool = True,
) -> bool:
    """Fly the cursor to *(x, y)*, lock brackets onto *target*, ripple, and click."""
    if not glide_to(
        float(x),
        float(y),
        target=target,
        verb=verb,
        label=label,
        step=step,
        stop=stop,
        drive_os_cursor=perform_os_click,
    ):
        return False
    if stop is not None and stop.moved():
        finish_cursor("stopped", "Stopped", step=step)
        return False

    _emit(
        x=float(x),
        y=float(y),
        state="click",
        verb=verb,
        label=label[:40],
        step=step,
        click_t=time.time(),
        target=target,
    )
    if perform_os_click:
        _physical_click_at(int(x), int(y), double=double, right=right)
    if stop is not None:
        stop.mark()
    return True


__all__ = [
    "PILOT_CURSOR",
    "click_with_cursor",
    "finish_cursor",
    "glide_to",
    "hide_cursor",
    "move_cursor_to",
    "release_cursor",
    "show_thinking",
    "show_typing",
    "takeover_cursor",
]
