"""
actions/display_manager.py — Full Desktop Perception & Multi-Monitor Display Subsystem.

Provides:
  1. Multi-monitor enumeration with DPI, physical origins, and negative coordinate support.
  2. Full desktop & per-monitor screenshot capture using MSS (preserving native resolution).
  3. Optimized preview generation for Gemini multimodal inspection without loss of original.
  4. High-resolution localized crop extraction around points of interest or cursor.
  5. Bidirectional coordinate transformation between physical desktop space, full-res screenshots,
     preview dimensions, and crops.
  6. Mouse cursor position retrieval and active window bounding rectangle tracking.
"""

from __future__ import annotations

import io
import math
import platform
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

_IS_WINDOWS = platform.system() == "Windows"

# Imports
try:
    import mss
    import mss.tools

    _MSS_AVAILABLE = True
except ImportError:
    _MSS_AVAILABLE = False

try:
    from PIL import Image

    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False

if _IS_WINDOWS:
    import ctypes

    try:
        import win32api
        import win32gui
        import win32process

        _WIN32_AVAILABLE = True
    except ImportError:
        _WIN32_AVAILABLE = False
else:
    _WIN32_AVAILABLE = False


FRAME_TTL = 30.0


class DisplayError(ValueError):
    """A safe, non-content-bearing reason to reject a coordinate or capture."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@contextmanager
def physical_pixels():
    """Use physical pixels only on the calling worker. Never change Qt's DPI mode."""
    if not _IS_WINDOWS:
        yield
        return
    set_context = ctypes.WinDLL("user32").SetThreadDpiAwarenessContext
    set_context.argtypes = [ctypes.c_void_p]
    set_context.restype = ctypes.c_void_p
    previous = set_context(-4)  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    if not previous:
        raise DisplayError("metrics_unavailable")
    try:
        yield
    finally:
        if not set_context(previous):
            raise DisplayError("dpi_restore_failed")


def pixels(*values):
    if not all(type(v) is int for v in values):
        raise DisplayError("invalid_coordinates")


@dataclass(frozen=True)
class MonitorInfo:
    index: int
    left: int
    top: int
    width: int
    height: int
    right: int = 0
    bottom: int = 0
    is_primary: bool = False
    name: str = ""
    scale_factor: float = 1.0

    def __post_init__(self):
        pixels(self.index, self.left, self.top, self.width, self.height)
        if (
            min(self.index, self.width, self.height) <= 0
            or not math.isfinite(self.scale_factor)
            or self.scale_factor <= 0
        ):
            raise DisplayError("invalid_metrics")
        object.__setattr__(self, "right", self.left + self.width)
        object.__setattr__(self, "bottom", self.top + self.height)

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
            "right": self.right,
            "bottom": self.bottom,
            "is_primary": self.is_primary,
            "name": self.name,
            "scale_factor": self.scale_factor,
            "dpi": round(96 * self.scale_factor),
        }


def display_at(monitors, x, y) -> MonitorInfo:
    pixels(x, y)
    if not monitors:
        raise DisplayError("metrics_unavailable")
    matches = [m for m in monitors if m.contains(x, y)]
    if len(matches) != 1:
        raise DisplayError("ambiguous_display" if matches else "out_of_bounds")
    return matches[0]


def rectangle(box):
    """Both UIA edge rectangles and visual xywh boxes have exclusive right/bottom."""
    try:
        if "left" in box:
            left, t, r, b = (box[k] for k in ("left", "top", "right", "bottom"))
        else:
            left, t, w, h = (box[k] for k in ("x", "y", "width", "height"))
            pixels(w, h)
            r, b = left + w, t + h
        pixels(left, t, r, b)
        if r > left and b > t:
            return left, t, r, b
    except (KeyError, TypeError):
        pass
    raise DisplayError("invalid_bounds")


@dataclass(frozen=True)
class CapturedScreenshot:
    image_bytes: bytes
    format: str  # "png" | "jpeg"
    width: int
    height: int
    origin_x: int  # Desktop X coordinate corresponding to image (0, 0)
    origin_y: int  # Desktop Y coordinate corresponding to image (0, 0)
    monitor_index: int  # 0 for all monitors combined
    timestamp: float = field(default_factory=time.time)
    scale_w: float = 1.0  # preview scale factor if downscaled
    scale_h: float = 1.0

    frame_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    captured_at: float = field(default_factory=time.monotonic)
    monitors: tuple[MonitorInfo, ...] = ()
    focus: tuple[int, int] | None = None
    native_size: tuple[int, int] | None = None

    def __post_init__(self):
        pixels(self.width, self.height, self.origin_x, self.origin_y, self.monitor_index)
        if (
            min(self.width, self.height) < 1
            or self.monitor_index < 0
            or not all(math.isfinite(s) and 0 < s <= 1 for s in (self.scale_w, self.scale_h))
        ):
            raise DisplayError("invalid_frame")
        if self.native_size is None:
            object.__setattr__(
                self, "native_size", (round(self.width / self.scale_w), round(self.height / self.scale_h))
            )
        w, h = self.native_size
        pixels(w, h)
        if w <= 0 or h <= 0 or (self.width / w, self.height / h) != (self.scale_w, self.scale_h):
            raise DisplayError("invalid_scale")

    def metadata(self) -> dict:
        return dict(
            frame_id=self.frame_id,
            display_id=self.monitor_index,
            width=self.width,
            height=self.height,
            origin_x=self.origin_x,
            origin_y=self.origin_y,
            scale_w=self.scale_w,
            scale_h=self.scale_h,
            native_size=self.native_size,
            timestamp=self.timestamp,
            monitors=[m.to_dict() for m in self.monitors],
        )

    def _check_display(self, x, y):
        if self.monitors:
            monitor = display_at(self.monitors, x, y)
            if self.monitor_index and monitor.index != self.monitor_index:
                raise DisplayError("display_mismatch")

    def desktop_to_image(self, x: int, y: int) -> Tuple[int, int]:
        pixels(x, y)
        w, h = self.native_size
        dx, dy = x - self.origin_x, y - self.origin_y
        if not (0 <= dx < w and 0 <= dy < h):
            raise DisplayError("out_of_bounds")
        self._check_display(x, y)
        return dx * self.width // w, dy * self.height // h

    def image_to_desktop(self, ix: int, iy: int) -> Tuple[int, int]:
        pixels(ix, iy)
        if not (0 <= ix < self.width and 0 <= iy < self.height):
            raise DisplayError("out_of_bounds")
        w, h = self.native_size
        # Floor the non-negative offset before adding a possibly negative origin.
        x, y = self.origin_x + ix * w // self.width, self.origin_y + iy * h // self.height
        self._check_display(x, y)
        return x, y

    def image_box(self, box):
        left, t, r, b = rectangle(box)
        x, y = self.image_to_desktop(left, t)
        self.image_to_desktop(r - 1, b - 1)
        w, h = self.native_size
        return dict(
            x=x, y=y, width=self.origin_x + r * w // self.width - x, height=self.origin_y + b * h // self.height - y
        )


class DisplayManager:
    """One current native capture and its explicitly identified image variants."""

    def __init__(self):
        self._lock = threading.Lock()
        self._capture_lock = threading.Lock()
        self._last_original: Optional[CapturedScreenshot] = None
        self._frames: dict[str, CapturedScreenshot] = {}

    def get_monitors(self) -> List[MonitorInfo]:
        try:
            with physical_pixels():
                if _IS_WINDOWS:
                    monitors = []
                    for i, (handle, _, _) in enumerate(win32api.EnumDisplayMonitors(), 1):
                        info = win32api.GetMonitorInfo(handle)
                        left, t, r, b = info["Monitor"]
                        dx, dy = ctypes.c_uint(), ctypes.c_uint()
                        status = ctypes.windll.shcore.GetDpiForMonitor(
                            ctypes.c_void_p(int(handle)), 0, ctypes.byref(dx), ctypes.byref(dy)
                        )
                        if status or not dx.value or dx.value != dy.value:
                            raise DisplayError("dpi_unavailable")
                        monitors.append(
                            MonitorInfo(
                                i,
                                left,
                                t,
                                r - left,
                                b - t,
                                is_primary=bool(info["Flags"] & 1),
                                name=info["Device"],
                                scale_factor=dx.value / 96,
                            )
                        )
                else:
                    with mss.mss() as sct:
                        monitors = [
                            MonitorInfo(
                                i, m["left"], m["top"], m["width"], m["height"], is_primary=m["left"] == m["top"] == 0
                            )
                            for i, m in enumerate(sct.monitors[1:], 1)
                        ]
                if sum(m.is_primary for m in monitors) != 1:
                    raise DisplayError("metrics_unavailable")
                return monitors
        except DisplayError:
            raise
        except Exception as exc:
            raise DisplayError("metrics_unavailable") from exc

    def get_virtual_bounds(self, monitors=None) -> Dict[str, int]:
        monitors = self.get_monitors() if monitors is None else monitors
        if not monitors:
            raise DisplayError("metrics_unavailable")
        left, top = min(m.left for m in monitors), min(m.top for m in monitors)
        right, bottom = max(m.right for m in monitors), max(m.bottom for m in monitors)
        return dict(left=left, top=top, width=right - left, height=bottom - top, right=right, bottom=bottom)

    def get_primary_scale_factor(self) -> float:
        return next(m.scale_factor for m in self.get_monitors() if m.is_primary)

    def get_cursor_position(self) -> Tuple[int, int]:
        if not _WIN32_AVAILABLE:
            raise DisplayError("cursor_unavailable")
        with physical_pixels():
            return win32api.GetCursorPos()

    def focus(self):
        if not _WIN32_AVAILABLE:
            raise DisplayError("focus_unavailable")
        handle = win32gui.GetForegroundWindow()
        if not handle:
            raise DisplayError("focus_unavailable")
        pid = win32process.GetWindowThreadProcessId(handle)[1]
        if not pid:
            raise DisplayError("focus_unavailable")
        return handle, pid

    def get_active_window_info(self) -> dict:
        """Get title, process name, handle, and bounding box of active window."""
        if not (_IS_WINDOWS and _WIN32_AVAILABLE):
            return {"title": "", "handle": 0, "rect": None, "process_name": ""}

        try:
            hwnd = win32gui.GetForegroundWindow()
            if not hwnd or not win32gui.IsWindow(hwnd):
                return {"title": "", "handle": 0, "rect": None, "process_name": ""}

            title = win32gui.GetWindowText(hwnd).strip()
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            with physical_pixels():
                rect = win32gui.GetWindowRect(hwnd)  # (left, top, right, bottom)
            proc_name = ""
            try:
                import psutil

                proc_name = psutil.Process(pid).name()
            except Exception:
                pass

            bounds = {
                "left": rect[0],
                "top": rect[1],
                "right": rect[2],
                "bottom": rect[3],
                "width": rect[2] - rect[0],
                "height": rect[3] - rect[1],
            }

            return {
                "title": title,
                "handle": hwnd,
                "pid": pid,
                "process_name": proc_name,
                "bounds": bounds,
            }
        except Exception as e:
            return {"title": "", "handle": 0, "rect": None, "process_name": "", "error": str(e)}

    def capture_screenshot(
        self,
        monitor_index: int = 0,
        region: Optional[Dict[str, int]] = None,
    ) -> CapturedScreenshot:
        """
        Capture native full-resolution screenshot without permanent downscaling.
        monitor_index=0 captures the entire virtual desktop (all monitors).
        """
        if not _MSS_AVAILABLE:
            raise RuntimeError("MSS is not installed. Run: pip install mss")
        if not _PIL_AVAILABLE:
            raise RuntimeError("PIL (Pillow) is not installed. Run: pip install pillow")

        pixels(monitor_index)
        with self._capture_lock, physical_pixels(), mss.mss() as sct:
            monitors = tuple(self.get_monitors())
            if monitor_index:
                match = [m for m in monitors if m.index == monitor_index]
                if len(match) != 1:
                    raise DisplayError("display_mismatch")
                bounds = match[0].to_dict()
            else:
                bounds = self.get_virtual_bounds(monitors)
            area = {k: (region if region is not None else bounds)[k] for k in ("left", "top", "width", "height")}
            pixels(*area.values())
            x, y, w, h = area.values()
            if (
                min(w, h) <= 0
                or x < bounds["left"]
                or y < bounds["top"]
                or x + w > bounds["right"]
                or y + h > bounds["bottom"]
            ):
                raise DisplayError("out_of_bounds")
            focus = self.focus() if _IS_WINDOWS else None
            # Do not block a gesture's cancellation or cleanup on PNG compression.
            with self._lock:
                self._frames.clear()
                self._last_original = None
            started = time.monotonic()
            shot = sct.grab(area)
            if (
                tuple(shot.size) != (w, h)
                or tuple(self.get_monitors()) != monitors
                or (focus and focus != self.focus())
            ):
                raise DisplayError("capture_changed")
            img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            captured = CapturedScreenshot(
                buf.getvalue(), "png", w, h, x, y, monitor_index, monitors=monitors, focus=focus, captured_at=started
            )
            with self._lock:
                self._last_original = captured
                self._frames = {captured.frame_id: captured}
            return captured

    def frame(self, frame_id, monitors, focus, display_id=None) -> CapturedScreenshot:
        with self._lock:
            shot = self._frames.get(frame_id) if isinstance(frame_id, str) else None
            if not shot or not 0 <= time.monotonic() - shot.captured_at <= FRAME_TTL:
                raise DisplayError("stale_frame")
            if not shot.monitors or tuple(monitors) != shot.monitors or focus != shot.focus:
                raise DisplayError("stale_frame")
            if display_id is not None and (type(display_id) is not int or display_id != shot.monitor_index):
                raise DisplayError("display_mismatch")
            return shot

    def _derived(self, original, **kwargs):
        # Resizing/cropping must not refresh the timestamp or revive a superseded capture.
        image = CapturedScreenshot(
            **kwargs,
            monitor_index=original.monitor_index,
            timestamp=original.timestamp,
            captured_at=original.captured_at,
            monitors=original.monitors,
            focus=original.focus,
        )
        with self._lock:
            if self._frames.get(original.frame_id) is original:
                if len(self._frames) >= 16:
                    # Keep the native frame for local pixel verification.
                    del self._frames[list(self._frames)[1]]
                self._frames[image.frame_id] = image
        return image

    def sample(self, point, monitor, radius=12, frame=None):
        """Compare in-memory native pixels only. Never encode or log verification samples."""
        x, y = point
        left, t = max(monitor.left, x - radius), max(monitor.top, y - radius)
        r, b = min(monitor.right, x + radius + 1), min(monitor.bottom, y + radius + 1)
        if frame:
            with self._lock:
                orig = self._last_original
                if self._frames.get(frame.frame_id) is not frame or orig is None:
                    raise DisplayError("stale_frame")
            left, t = max(left, orig.origin_x), max(t, orig.origin_y)
            r, b = min(r, orig.origin_x + orig.width), min(b, orig.origin_y + orig.height)
            with Image.open(io.BytesIO(orig.image_bytes)) as img:
                old = img.crop(
                    (left - orig.origin_x, t - orig.origin_y, r - orig.origin_x, b - orig.origin_y)
                ).tobytes()
        with physical_pixels(), mss.mss() as sct:
            current = sct.grab((left, t, r, b)).rgb
        if frame and old != current:
            raise DisplayError("target_changed")
        return current

    def generate_preview(
        self,
        original: Optional[CapturedScreenshot] = None,
        max_width: int = 1920,
        max_height: int = 1080,
        quality: int = 85,
    ) -> CapturedScreenshot:
        """
        Generate an optimized preview for Gemini multimodal inference while preserving coordinate mapping.
        """
        if not _PIL_AVAILABLE:
            raise RuntimeError("Pillow is required for preview generation.")

        pixels(max_width, max_height)
        if min(max_width, max_height) <= 0:
            raise DisplayError("invalid_frame")
        orig = original or self._last_original or self.capture_screenshot()
        pil_img = Image.open(io.BytesIO(orig.image_bytes)).convert("RGB")

        orig_w, orig_h = pil_img.width, pil_img.height

        # Calculate aspect ratio scaling
        scale = min(max_width / orig_w, max_height / orig_h, 1.0)
        target_w = max(1, int(orig_w * scale))
        target_h = max(1, int(orig_h * scale))

        if scale < 1.0:
            resized_img = pil_img.resize((target_w, target_h), Image.Resampling.BILINEAR)
        else:
            resized_img = pil_img

        buf = io.BytesIO()
        resized_img.save(buf, format="JPEG", quality=quality)
        preview_bytes = buf.getvalue()

        if (orig_w, orig_h) != (orig.width, orig.height):
            raise DisplayError("invalid_frame")
        return self._derived(
            orig,
            image_bytes=preview_bytes,
            format="jpeg",
            width=target_w,
            height=target_h,
            origin_x=orig.origin_x,
            origin_y=orig.origin_y,
            native_size=orig.native_size,
            scale_w=target_w / orig.native_size[0],
            scale_h=target_h / orig.native_size[1],
        )

    def crop_region(
        self,
        center_x: int,
        center_y: int,
        width: int = 400,
        height: int = 300,
        original: Optional[CapturedScreenshot] = None,
    ) -> CapturedScreenshot:
        """
        Generate a high-resolution localized crop around a specific desktop coordinate (e.g. around cursor).
        """
        if not _PIL_AVAILABLE:
            raise RuntimeError("Pillow is required for image cropping.")

        orig = original or self._last_original or self.capture_screenshot()
        pil_img = Image.open(io.BytesIO(orig.image_bytes)).convert("RGB")

        pixels(width, height)
        if min(width, height) < 1 or pil_img.size != orig.native_size:
            raise DisplayError("native_crop_required")
        ix, iy = orig.desktop_to_image(center_x, center_y)
        crop_left = max(0, ix - width // 2)
        crop_top = max(0, iy - height // 2)
        crop_right = min(pil_img.width, crop_left + width)
        crop_bottom = min(pil_img.height, crop_top + height)

        cropped_img = pil_img.crop((crop_left, crop_top, crop_right, crop_bottom))

        buf = io.BytesIO()
        cropped_img.save(buf, format="PNG")

        return self._derived(
            orig,
            image_bytes=buf.getvalue(),
            format="png",
            width=cropped_img.width,
            height=cropped_img.height,
            origin_x=orig.origin_x + crop_left,
            origin_y=orig.origin_y + crop_top,
        )


_DEFAULT_DISPLAY_MANAGER = DisplayManager()


def get_display_manager() -> DisplayManager:
    return _DEFAULT_DISPLAY_MANAGER
