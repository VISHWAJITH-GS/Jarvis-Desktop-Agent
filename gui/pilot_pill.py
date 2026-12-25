"""Pilot mode status pill (OpenUltron PIL capsule renderer hosted in a click-through PyQt6 overlay)."""

from __future__ import annotations

import functools
import math
import sys
import time
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

KEY = (1, 2, 3)
W, H = 440, 44
SS = 3
ACCENT = {
    "busy": (255, 59, 59),
    "done": (46, 229, 157),
    "halt": (255, 176, 46),
}


@functools.cache
def _font(name: str, size: int, variation: str = "") -> ImageFont.FreeTypeFont:
    try:
        f = ImageFont.truetype(name, size)
        if variation:
            f.set_variation_by_name(variation)
        return f
    except OSError:
        return ImageFont.load_default(size)


def mood(status: str) -> str:
    if status in ("done",):
        return "done"
    if status in ("stopped", "error") or status.startswith("waiting"):
        return "halt"
    return "busy"


def _mix(a: tuple[int, ...], b: tuple[int, ...], t: float) -> tuple[int, ...]:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b, strict=False))


def render(status: str, step: int, secs: float, tick: int, scale: float = 1.0) -> Image.Image:
    """Render one supersampled RGBA-keyed frame of the Pilot status pill."""
    s = SS * scale
    w, h = round(W * s), round(H * s)
    acc = ACCENT[mood(status)]
    working = mood(status) == "busy" and status not in ("ready", "")
    img = Image.new("RGB", (w, h), KEY)

    grad = Image.new("RGB", (1, h))
    for y in range(h):
        grad.putpixel((0, y), _mix((22, 25, 31), (9, 10, 14), y / max(1, h)))
    mask = Image.new("L", (w, h), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=255)
    img.paste(grad.resize((w, h)), (0, 0), mask)

    d = ImageDraw.Draw(img)
    u = s
    rim = _mix((40, 44, 52), acc, 0.85 if working else 0.55)
    d.rounded_rectangle(
        (u * 0.5, u * 0.5, w - u * 1.5, h - u * 1.5),
        radius=h // 2,
        outline=rim,
        width=round(u * 1.2),
    )

    cx, cy, r = 24 * u, h / 2, 11 * u
    spin = (tick * 9) % 360 if working else 0
    for q in range(4):
        a = spin + q * 90 + 15
        d.arc((cx - r, cy - r, cx + r, cy + r), a, a + 60, fill=acc, width=round(u * 1.6))
    for q in range(4):
        ang = math.radians(q * 90 + 45)
        x1, y1 = cx + math.cos(ang) * r * 0.55, cy + math.sin(ang) * r * 0.55
        x2, y2 = cx + math.cos(ang) * r * 0.85, cy + math.sin(ang) * r * 0.85
        d.line((x1, y1, x2, y2), fill=_mix(acc, (9, 10, 14), 0.35), width=round(u))
    pulse = 0.5 + 0.5 * math.sin(tick * (0.9 if working else 0.3))
    core = r * (0.2 + 0.08 * pulse)
    d.ellipse((cx - core, cy - core, cx + core, cy + core), fill=acc)

    x = 44 * u
    title = _font("bahnschrift.ttf", round(15 * s), "SemiBold Condensed")
    for ch in "PILOT":
        d.text((x, cy), ch, font=title, fill=(242, 244, 248), anchor="lm")
        x += d.textlength(ch, font=title) + 2.2 * u
    x += 9 * u
    d.line((x, cy - 9 * u, x, cy + 9 * u), fill=(44, 48, 58), width=round(u))
    x += 11 * u

    mono = _font("CascadiaMono.ttf", round(12 * s))
    small = _font("CascadiaMono.ttf", round(9 * s))
    right = w - 20 * u
    if secs > 0:
        d.text((right, cy), f"{secs:4.1f}s", font=mono, fill=(139, 147, 161), anchor="rm")
        right -= d.textlength(f"{secs:4.1f}s", font=mono) + 10 * u
    if working:
        label = "ESC×2"
        bw = d.textlength(label, font=small) + 10 * u
        d.rounded_rectangle(
            (right - bw, cy - 8 * u, right, cy + 8 * u),
            radius=round(4 * u),
            outline=(52, 56, 66),
            width=round(u),
        )
        d.text((right - bw / 2, cy), label, font=small, fill=(110, 118, 131), anchor="mm")
        right -= bw + 10 * u

    if step:
        num = f"{step:02d}"
        d.text((x, cy), num, font=mono, fill=acc, anchor="lm")
        x += d.textlength(num, font=mono) + 8 * u
    text = status or "ready"
    while text and d.textlength(text, font=mono) > right - x:
        text = text[:-2] + "…"
    d.text((x, cy), text, font=mono, fill=(199, 206, 217), anchor="lm")

    if working:
        span, y = w * 0.22, h - 3.2 * u
        head = (tick * 0.045 % 1.3 - 0.15) * w
        for i in range(24):
            t = i / 23
            x0 = head - span * (1 - t)
            seg = (x0, y, x0 + span / 23 + 1, y + 1.4 * u)
            if h / 2 < seg[0] < w - h / 2:
                d.rectangle(seg, fill=_mix((9, 10, 14), acc, t**2))

    return img.resize((round(W * scale), round(H * scale)), Image.LANCZOS)


def render_rgba(status: str, step: int, secs: float, tick: int, scale: float = 1.0) -> Image.Image:
    """Return RGBA image with KEY pixels made fully transparent for PyQt6 display."""
    rgb = render(status, step, secs, tick, scale).convert("RGBA")
    px = rgb.getdata()
    rgb.putdata([(r, g, b, 0) if (r, g, b) == KEY else (r, g, b, 255) for (r, g, b, _) in px])
    return rgb


_PILL_HOST: Optional[object] = None
_PILL_BRIDGE: Optional[object] = None


def init_pilot_pill_host() -> Optional[object]:
    """Initialize the Qt signal bridge on the Qt main thread (safe no-op offscreen)."""
    global _PILL_HOST, _PILL_BRIDGE
    if _PILL_BRIDGE is not None:
        return _PILL_BRIDGE
    try:
        from PyQt6.QtCore import QObject, Qt, QThread, QTimer, pyqtSignal
        from PyQt6.QtGui import QImage, QPixmap
        from PyQt6.QtWidgets import QApplication, QLabel, QWidget

        app = QApplication.instance()
        if app is None or app.platformName() == "offscreen":
            return None
        # Strict Qt thread safety: never construct QWidgets/QTimers on worker threads.
        if QThread.currentThread() != app.thread():
            return None

        class _PilotPillWidget(QWidget):
            def __init__(self) -> None:
                super().__init__(None)
                self.setWindowFlags(
                    Qt.WindowType.FramelessWindowHint
                    | Qt.WindowType.WindowStaysOnTopHint
                    | Qt.WindowType.Tool
                    | Qt.WindowType.WindowTransparentForInput
                )
                self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
                self._label = QLabel(self)
                self._label.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
                self._status = "ready"
                self._step = 0
                self._since = 0.0
                self._tick = 0
                self._timer = QTimer(self)
                self._timer.timeout.connect(self._redraw)
                self._position_top_center()

            def _position_top_center(self) -> None:
                screen = QApplication.primaryScreen()
                if screen is not None:
                    geo = screen.availableGeometry()
                    self.setGeometry(geo.x() + (geo.width() - W) // 2, geo.y() + 12, W, H)
                else:
                    self.resize(W, H)
                self._label.setGeometry(0, 0, W, H)

            def _apply_win32_exstyle(self) -> None:
                if sys.platform != "win32":
                    return
                try:
                    import ctypes

                    hwnd = int(self.winId())
                    GWL_EXSTYLE = -20
                    WS_EX_TRANSPARENT = 0x00000020
                    WS_EX_NOACTIVATE = 0x08000000
                    WS_EX_TOOLWINDOW = 0x00000080
                    cur = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                    ctypes.windll.user32.SetWindowLongW(
                        hwnd,
                        GWL_EXSTYLE,
                        cur | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
                    )
                except Exception:
                    pass

            def _redraw(self) -> None:
                self._tick += 1
                elapsed = (time.monotonic() - self._since) if self._since > 0 else 0.0
                rgba = render_rgba(self._status, self._step, elapsed, self._tick, 1.0)
                data = rgba.tobytes("raw", "RGBA")
                qimg = QImage(data, rgba.width, rgba.height, QImage.Format.Format_RGBA8888)
                self._label.setPixmap(QPixmap.fromImage(qimg))

            def apply_update(self, status: str, step: int, elapsed: float, visible: bool) -> None:
                if not visible:
                    self._timer.stop()
                    self.hide()
                    return
                self._status = status
                self._step = step
                if elapsed > 0:
                    self._since = time.monotonic() - elapsed
                elif status == "ready":
                    self._since = 0.0
                self._position_top_center()
                self._redraw()
                if not self.isVisible():
                    self.show()
                    self._apply_win32_exstyle()
                if not self._timer.isActive():
                    self._timer.start(70)

        class _PillBridge(QObject):
            update_sig = pyqtSignal(str, int, float, bool)

            def __init__(self) -> None:
                super().__init__(app)
                self.widget: Optional[_PilotPillWidget] = None
                self.update_sig.connect(self._on_update)

            def _on_update(self, status: str, step: int, elapsed: float, visible: bool) -> None:
                if self.widget is None:
                    if not visible:
                        return
                    self.widget = _PilotPillWidget()
                    global _PILL_HOST
                    _PILL_HOST = self.widget
                self.widget.apply_update(status, step, elapsed, visible)

        _PILL_BRIDGE = _PillBridge()
        return _PILL_BRIDGE
    except Exception:
        return None


def _ensure_pill_host():
    return _PILL_BRIDGE or init_pilot_pill_host()


def update_pilot_pill(status: str, step: int = 0, elapsed: float = 0.0) -> None:
    bridge = _ensure_pill_host()
    if bridge is not None:
        bridge.update_sig.emit(str(status), int(step), float(elapsed), True)


def hide_pilot_pill() -> None:
    if _PILL_BRIDGE is not None:
        _PILL_BRIDGE.update_sig.emit("", 0, 0.0, False)


def toggle_pilot_pill() -> bool:
    bridge = _ensure_pill_host()
    if bridge is None:
        return False
    w = getattr(bridge, "widget", None)
    if w is not None and w.isVisible():
        hide_pilot_pill()
        return False
    update_pilot_pill("ready", 0, 0.0)
    return True


__all__ = [
    "ACCENT",
    "H",
    "KEY",
    "SS",
    "W",
    "hide_pilot_pill",
    "init_pilot_pill_host",
    "mood",
    "render",
    "render_rgba",
    "toggle_pilot_pill",
    "update_pilot_pill",
]
