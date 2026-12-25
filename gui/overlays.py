from __future__ import annotations

import json
import math
import os
import platform
import random
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from PyQt6.QtCore import *
from PyQt6.QtGui import *
from PyQt6.QtWidgets import *

from gui.base import *
from gui.base import (
    _DEFAULT_H,
    _DEFAULT_W,
    _LEFT_W,
    _MIN_H,
    _MIN_W,
    _OS,
    _RIGHT_W,
    _WIN_HIDE,
    API_FILE,
    BASE_DIR,
    CONFIG_DIR,
    HAVE_VIDEO,
    QAudioOutput,
    QGraphicsVideoItem,
    QMediaPlayer,
    _base_dir,
    _cursor_for_edge,
    _detect_resize_edge,
    _FramelessWindowResizeMixin,
    _load_app_fonts,
    _metrics,
    _nvml_gpu_windows,
    _read_full_config,
    _ResizeEdge,
    _SysMetrics,
    get_uicon,
    keena_font,
)
from gui.theme import *
from gui.theme import _HUE_LINKED, _NO_SCROLLBAR_STYLE, _PALETTE_DEFAULTS, _RESIZE_MARGIN, _lerp_color


class ScreenGlowOverlay(QWidget):
    """
    Full-screen transparent overlay that illuminates glowing red edges
    emanating from both sides of the top-center Notch and meeting at bottom-center
    whenever JARVIS observes or captures the display.
    """

    def __init__(self, parent=None):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._glow_alpha = 0
        self._trace_progress = 0.0
        self._trace_start_t = 0.0
        self._trace_duration_s = 0.55
        self._notch_half_w = 90.0

        self._trace_timer = QTimer(self)
        self._trace_timer.setInterval(16)
        self._trace_timer.timeout.connect(self._on_trace_tick)

        self._fade_timer = QTimer(self)
        self._fade_timer.timeout.connect(self._on_fade_step)
        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.timeout.connect(self.hide_glow)

        self.reposition()

    def reposition(self, target_screen=None, notch_half_w: float | None = None):
        scr = target_screen or QApplication.primaryScreen()
        if scr is not None:
            self.setGeometry(scr.geometry())
        if notch_half_w is not None:
            self._notch_half_w = max(20.0, float(notch_half_w))

    def trigger_glow(self, duration_ms: int = 2500, target_screen=None, notch_half_w: float | None = None):
        """Trigger animated red edge beams from both sides of the Notch to bottom-center."""
        self.reposition(target_screen=target_screen, notch_half_w=notch_half_w)
        self._glow_alpha = 255
        self._trace_progress = 0.0
        self._trace_start_t = time.monotonic()
        self.show()
        self.raise_()
        self.update()
        self._fade_timer.stop()
        self._trace_timer.start()
        self._auto_hide_timer.start(max(600, int(duration_ms)))

    def hide_glow(self):
        self._trace_timer.stop()
        self._fade_timer.start(30)

    def _on_trace_tick(self):
        el = time.monotonic() - self._trace_start_t
        raw = min(1.0, max(0.0, el / max(0.1, self._trace_duration_s)))
        self._trace_progress = 1.0 - (1.0 - raw) ** 3
        if raw >= 1.0:
            self._trace_timer.stop()
        self.update()

    def _on_fade_step(self):
        self._glow_alpha = max(0, self._glow_alpha - 25)
        if self._glow_alpha <= 0:
            self._fade_timer.stop()
            self._trace_timer.stop()
            self.hide()
        self.update()

    @staticmethod
    def _slice_polyline(pts: list[tuple[float, float]], target_dist: float) -> list[tuple[float, float]]:
        if not pts:
            return []
        out = [pts[0]]
        rem = max(0.0, float(target_dist))
        for i in range(1, len(pts)):
            x0, y0 = pts[i - 1]
            x1, y1 = pts[i]
            seg = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
            if seg <= 1e-6:
                continue
            if rem >= seg:
                out.append((x1, y1))
                rem -= seg
            else:
                u = rem / seg
                out.append((x0 + (x1 - x0) * u, y0 + (y1 - y0) * u))
                break
        return out

    @staticmethod
    def _polyline_length(pts: list[tuple[float, float]]) -> float:
        tot = 0.0
        for i in range(1, len(pts)):
            dx = pts[i][0] - pts[i - 1][0]
            dy = pts[i][1] - pts[i - 1][1]
            tot += (dx * dx + dy * dy) ** 0.5
        return tot

    def paintEvent(self, event):
        if not self.isVisible() or self._glow_alpha <= 0:
            return

        painter = QPainter(self)
        if not painter.isActive():
            return
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            w = float(self.width())
            h = float(self.height())
            if w <= 20 or h <= 20:
                return
            alpha = self._glow_alpha
            cx = w * 0.5
            start_off = min(self._notch_half_w, w * 0.30)

            left_full = [
                (cx - start_off, 1.0),
                (1.0, 1.0),
                (1.0, h - 2.0),
                (cx, h - 2.0),
            ]
            right_full = [
                (cx + start_off, 1.0),
                (w - 2.0, 1.0),
                (w - 2.0, h - 2.0),
                (cx, h - 2.0),
            ]

            branch_len = self._polyline_length(left_full)
            prog = max(0.04, min(1.0, self._trace_progress if self._trace_progress > 0.0 else 1.0))
            traced_dist = branch_len * prog
            left_pts = self._slice_polyline(left_full, traced_dist)
            right_pts = self._slice_polyline(right_full, traced_dist)

            paths = []
            tips = []
            for pts in (left_pts, right_pts):
                if len(pts) >= 2:
                    pth = QPainterPath()
                    pth.moveTo(pts[0][0], pts[0][1])
                    for px, py in pts[1:]:
                        pth.lineTo(px, py)
                    paths.append(pth)
                    tips.append(pts[-1])

            layers = [
                (16.0, int(alpha * 0.10)),
                (10.0, int(alpha * 0.22)),
                (6.0, int(alpha * 0.45)),
                (3.0, int(alpha * 0.85)),
            ]
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for stroke, la in layers:
                pen = QPen(
                    QColor(255, 23, 68, min(255, la)),
                    stroke,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
                painter.setPen(pen)
                for pth in paths:
                    painter.drawPath(pth)

            for tx, ty in tips:
                rad = 26.0 if prog >= 0.94 else 18.0
                rg = QRadialGradient(tx, ty, rad)
                rg.setColorAt(0.0, QColor(255, 230, 235, min(255, alpha)))
                rg.setColorAt(0.35, QColor(255, 23, 68, min(255, int(alpha * 0.85))))
                rg.setColorAt(1.0, QColor(255, 23, 68, 0))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(rg)
                painter.drawEllipse(int(tx - rad), int(ty - rad), int(rad * 2), int(rad * 2))
        finally:
            if painter.isActive():
                painter.end()


class GuidedCursorOverlay(QWidget):
    """Non-focusing click-through overlay rendering Pilot-style cursor brackets, trail, and chip."""

    _BOX_W = 560
    _BOX_H = 240
    _TIP_X = 70
    _TIP_Y = 60

    def __init__(self, parent=None):
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.resize(self._BOX_W, self._BOX_H)

        self._state: dict = {
            "x": 0.0,
            "y": 0.0,
            "state": "idle",
            "verb": "",
            "label": "",
            "step": 0,
            "typed": "",
            "target": None,
            "click_t": 0.0,
            "target_t": 0.0,
        }
        self._trail: list[tuple[float, float]] = []
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide_cursor)

    def _dpr_for(self, x: float, y: float) -> float:
        try:
            from PyQt6.QtCore import QPoint
            from PyQt6.QtGui import QGuiApplication

            scr = QGuiApplication.screenAt(QPoint(round(x), round(y))) or QGuiApplication.primaryScreen()
            if scr is not None:
                dpr = float(scr.devicePixelRatio() or 1.0)
                return dpr if dpr > 0 else 1.0
        except Exception:
            pass
        return 1.0

    def update_state(self, state: dict) -> None:
        if not isinstance(state, dict):
            return
        raw_x = float(state.get("x", self._state["x"]))
        raw_y = float(state.get("y", self._state["y"]))
        # Physical Win32/UIA coordinates are scaled to logical Qt coordinates when physical=True
        scale = self._dpr_for(raw_x, raw_y) if state.get("physical", True) else 1.0
        x = raw_x / scale
        y = raw_y / scale
        norm_state = dict(state)
        norm_state["x"] = x
        norm_state["y"] = y
        if isinstance(norm_state.get("target"), (tuple, list)) and len(norm_state["target"]) == 4:
            t = norm_state["target"]
            norm_state["target"] = (t[0] / scale, t[1] / scale, t[2] / scale, t[3] / scale)
        if not self._trail or self._trail[-1] != (x, y):
            self._trail.append((x, y))
            if len(self._trail) > 14:
                self._trail = self._trail[-14:]
        if norm_state.get("target") and norm_state.get("target") != self._state.get("target"):
            self._state["target_t"] = time.time()
        self._state.update(norm_state)
        self.move(round(x - self._TIP_X), round(y - self._TIP_Y))
        if not self.isVisible():
            self.show()
        self.raise_()
        self.update()
        st = str(self._state.get("state") or "idle")
        if st in ("done", "stopped", "error"):
            self._hide_timer.start(2200)
        else:
            self._hide_timer.start(5000)

    def hide_cursor(self) -> None:
        self._hide_timer.stop()
        self._trail.clear()
        self.hide()

    def paintEvent(self, event):
        if not self.isVisible():
            return
        try:
            from PIL import Image

            from gui.cursor_render import draw_overlay
        except Exception:
            return
        now = time.time()
        x = float(self._state.get("x", 0.0))
        y = float(self._state.get("y", 0.0))
        ox = x - self._TIP_X
        oy = y - self._TIP_Y
        target = self._state.get("target")
        rel_target = None
        if target and len(target) == 4:
            rel_target = (target[0] - ox, target[1] - oy, target[2] - ox, target[3] - oy)
        click_t = float(self._state.get("click_t") or 0.0)
        ripple = (now - click_t) / 0.45 if click_t else -1.0
        if not (0.0 <= ripple <= 1.0):
            ripple = -1.0
        target_t = float(self._state.get("target_t") or now)
        lock = min(1.0, max(0.0, (now - target_t) / 0.25)) if rel_target else 0.0
        img = Image.new("RGBA", (self._BOX_W, self._BOX_H), (0, 0, 0, 0))
        draw_overlay(
            img,
            1.0,
            tip=(self._TIP_X, self._TIP_Y),
            state=str(self._state.get("state") or "idle"),
            t=now,
            trail=[(px - ox, py - oy) for px, py in self._trail[:-1]],
            target=rel_target,
            lock=lock,
            ripple=ripple,
            label=str(self._state.get("label") or ""),
            verb=str(self._state.get("verb") or ""),
            step=int(self._state.get("step") or 0),
            typed=str(self._state.get("typed") or ""),
        )
        raw = img.tobytes("raw", "RGBA")
        qimg = QImage(raw, self._BOX_W, self._BOX_H, QImage.Format.Format_RGBA8888)
        painter = QPainter(self)
        if not painter.isActive():
            return
        try:
            painter.drawImage(0, 0, qimg)
        finally:
            if painter.isActive():
                painter.end()


class SetupOverlay(QWidget):
    done = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            SetupOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)

        detected = {"darwin": "mac", "windows": "windows"}.get(_OS.lower(), "linux")
        self._sel_os = detected

        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 22, 30, 22)
        layout.setSpacing(8)

        def _lbl(txt, font_size=9, bold=False, color=C.PRI, align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt)
            w.setAlignment(align)
            w.setFont(QFont("Montserrat", font_size, QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        layout.addWidget(_lbl("◈  INITIALISATION REQUIRED", 13, True))
        layout.addWidget(_lbl("Configure J.A.R.V.I.S. before first boot.", 9, color=C.PRI_DIM))
        layout.addSpacing(6)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};")
        layout.addWidget(sep)
        layout.addSpacing(4)

        layout.addWidget(_lbl("GEMINI API KEY", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._key_input = QLineEdit()
        self._key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_input.setPlaceholderText("AIza…")
        self._key_input.setFont(QFont("Montserrat", 10))
        self._key_input.setFixedHeight(32)
        self._key_input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        layout.addWidget(self._key_input)
        layout.addSpacing(12)

        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER};")
        layout.addWidget(sep2)
        layout.addSpacing(4)

        layout.addWidget(_lbl("OPERATING SYSTEM", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        det_name = {"windows": "Windows", "mac": "macOS", "linux": "Linux"}[detected]
        layout.addWidget(_lbl(f"Auto-detected: {det_name}", 8, color=C.ACC2, align=Qt.AlignmentFlag.AlignLeft))

        os_row = QHBoxLayout()
        os_row.setSpacing(6)
        self._os_btns: dict[str, QPushButton] = {}
        for key, label in [("windows", "⊞  Windows"), ("mac", "  macOS"), ("linux", "🐧  Linux")]:
            btn = QPushButton(label)
            btn.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
            btn.setFixedHeight(32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, k=key: self._sel(k))
            os_row.addWidget(btn)
            self._os_btns[key] = btn
        layout.addLayout(os_row)
        self._sel(detected)
        layout.addSpacing(12)

        init_btn = QPushButton("▸  INITIALISE SYSTEMS")
        init_btn.setFont(QFont("Montserrat", 10, QFont.Weight.Bold))
        init_btn.setFixedHeight(36)
        init_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        init_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{
                background: {C.PRI_GHO}; border: 1px solid {C.PRI};
            }}
        """)
        init_btn.clicked.connect(self._submit)
        layout.addWidget(init_btn)

    def _sel(self, key: str):
        self._sel_os = key
        pal = {"windows": (C.PRI, "#001a22"), "mac": (C.ACC2, "#1a1400"), "linux": (C.GREEN, "#001a0d")}
        for k, btn in self._os_btns.items():
            if k == key:
                fg, bg = pal[k]
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: {fg}; color: {bg};
                        border: none; border-radius: 3px; font-weight: bold;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: #000d12; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px;
                    }}
                    QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
                """)

    def _submit(self):
        key = self._key_input.text().strip()
        if not key:
            self._key_input.setStyleSheet(self._key_input.styleSheet() + f" QLineEdit {{ border: 1px solid {C.RED}; }}")
            return
        self.done.emit(key, self._sel_os)


class HueWheel(QWidget):
    """
    Circular colour picker. The user drags the handle (small white circle)
    around the wheel to choose from ALL hues. The filled circle in the centre
    is a live preview of the selected colour.
    """

    hue_picked = pyqtSignal(str)  # while dragging (live)
    hue_committed = pyqtSignal(str)  # when the handle is released

    _RING = 16  # ring thickness (px)

    def __init__(self, initial_hex: str = DEFAULT_UI_COLOR, parent=None):
        super().__init__(parent)
        self.setFixedSize(148, 148)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hue = 0.53
        self._drag = False
        self.set_color(initial_hex)

    # ── API ──────────────────────────────────────────────────────────────────
    def color(self) -> str:
        return QColor.fromHsvF(self._hue, 1.0, 1.0).name()

    def set_color(self, hex_str: str):
        c = QColor((hex_str or "").strip())
        if c.isValid() and c.hsvHueF() >= 0:
            self._hue = c.hsvHueF()
            self.update()

    # ── geometry helpers ─────────────────────────────────────────────────────
    def _ring_rect(self) -> QRectF:
        m = self._RING / 2 + 3
        return QRectF(self.rect()).adjusted(m, m, -m, -m)

    def _hue_from_pos(self, pos: QPointF) -> float:
        c = QRectF(self.rect()).center()
        dx = pos.x() - c.x()
        dy = c.y() - pos.y()  # screen y goes down — flip to math axis
        ang = math.atan2(dy, dx)  # [-π, π], counter-clockwise
        return (ang / (2 * math.pi)) % 1.0

    # ── drawing ──────────────────────────────────────────────────────────────
    def paintEvent(self, _):
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self._ring_rect()
        center = rect.center()

        grad = QConicalGradient(center, 0)
        for i in range(0, 361, 20):
            grad.setColorAt(i / 360.0, QColor.fromHsvF((i % 360) / 360.0, 1.0, 1.0))
        p.setPen(QPen(QBrush(grad), self._RING))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(rect)

        # centre preview circle
        preview = QColor.fromHsvF(self._hue, 1.0, 1.0)
        inner = rect.adjusted(30, 30, -30, -30)
        p.setPen(QPen(qcol(C.BORDER_B), 1))
        p.setBrush(QBrush(preview))
        p.drawEllipse(inner)

        # draggable handle
        r = rect.width() / 2
        ang = self._hue * 2 * math.pi
        hx = center.x() + r * math.cos(ang)
        hy = center.y() - r * math.sin(ang)
        p.setPen(QPen(QColor("#00060a"), 2))
        p.setBrush(QBrush(QColor("#ffffff")))
        p.drawEllipse(QPointF(hx, hy), 7.5, 7.5)
        p.end()

    # ── fare ─────────────────────────────────────────────────────────────────
    def mousePressEvent(self, e):
        self._drag = True
        self._hue = self._hue_from_pos(e.position())
        self.update()
        self.hue_picked.emit(self.color())

    def mouseMoveEvent(self, e):
        if self._drag:
            self._hue = self._hue_from_pos(e.position())
            self.update()
            self.hue_picked.emit(self.color())

    def mouseReleaseEvent(self, e):
        if self._drag:
            self._drag = False
            self.hue_committed.emit(self.color())


class CustomizeOverlay(QWidget):
    """Floating overlay — change assistant name, user name, UI colour, voice, and mini style."""

    saved = pyqtSignal(str, str, str, str)  # assistant_name, user_name, ui_color, voice
    mini_style_selected = pyqtSignal(str)  # "notch" | "orb"
    _OW, _OH = 400, 560

    def __init__(self, assistant_name="JARVIS", user_name="", ui_color=DEFAULT_UI_COLOR, voice="", mini_style="", parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            CustomizeOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 12, 22, 12)
        lay.setSpacing(5)

        def _lbl(txt, fs=9, bold=False, color=C.PRI, align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt)
            w.setAlignment(align)
            w.setFont(QFont("Montserrat", fs, QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        _fs = (
            f"QLineEdit {{ background: #000d12; color: {C.TEXT}; "
            f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
            f"QLineEdit:focus {{ border: 1px solid {C.PRI}; }}"
        )

        lay.addWidget(_lbl("⚙  CUSTOMISE ASSISTANT", 12, True))
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        lay.addWidget(_lbl("ASSISTANT NAME", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._name_input = QLineEdit(assistant_name)
        self._name_input.setFont(QFont("Montserrat", 10))
        self._name_input.setFixedHeight(32)
        self._name_input.setStyleSheet(_fs)
        lay.addWidget(self._name_input)

        lay.addSpacing(4)
        lay.addWidget(
            _lbl(
                "YOUR NAME  (leave blank for default sir / efendim)",
                8,
                color=C.TEXT_DIM,
                align=Qt.AlignmentFlag.AlignLeft,
            )
        )
        self._user_input = QLineEdit(user_name)
        self._user_input.setPlaceholderText("e.g.  Tony   (leave blank for auto)")
        self._user_input.setFont(QFont("Montserrat", 10))
        self._user_input.setFixedHeight(32)
        self._user_input.setStyleSheet(_fs)
        lay.addWidget(self._user_input)

        # ── Assistant voice — Gemini prebuilt voices ─────────────────────────
        # Names are language-neutral proper nouns, so the row reads the same in
        # every locale. Selecting one and applying rebuilds the Live session.
        from memory.config_manager import AVAILABLE_VOICES, DEFAULT_VOICE

        lay.addSpacing(4)
        lay.addWidget(_lbl("ASSISTANT VOICE", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._sel_voice = voice or DEFAULT_VOICE
        if self._sel_voice not in AVAILABLE_VOICES:
            self._sel_voice = DEFAULT_VOICE
        self._voice_btns: dict[str, QPushButton] = {}
        voice_row = QHBoxLayout()
        voice_row.setSpacing(4)
        for _v in AVAILABLE_VOICES:
            b = QPushButton(_v)
            b.setCheckable(True)
            b.setFixedHeight(28)
            b.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, name=_v: self._on_voice_pick(name))
            self._voice_btns[_v] = b
            voice_row.addWidget(b)
        lay.addLayout(voice_row)
        self._refresh_voice_btns()

        # ── Minimized style — Notch / Orb ────────────────────────────────────
        from memory.config_manager import DEFAULT_MINI_STYLE, MINI_STYLES, get_mini_style

        lay.addSpacing(2)
        lay.addWidget(_lbl("MINIMIZED STYLE", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        cur_ms = (mini_style or get_mini_style() or DEFAULT_MINI_STYLE).strip().lower()
        self._sel_mini_style = cur_ms if cur_ms in MINI_STYLES else DEFAULT_MINI_STYLE
        self._mini_style_btns: dict[str, QPushButton] = {}
        ms_row = QHBoxLayout()
        ms_row.setSpacing(6)
        for _ms in ("notch", "orb"):
            b = QPushButton(_ms.upper())
            b.setCheckable(True)
            b.setFixedHeight(26)
            b.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, style=_ms: self._on_mini_style_pick(style))
            self._mini_style_btns[_ms] = b
            ms_row.addWidget(b)
        lay.addLayout(ms_row)
        self._refresh_mini_style_btns()

        # ── UI colour — colour wheel ─────────────────────────────────────────
        lay.addSpacing(2)
        clr_hdr = QHBoxLayout()
        clr_hdr.addWidget(_lbl("UI COLOUR  —  drag the handle", 8, color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        clr_hdr.addStretch()
        df_btn = QPushButton("DEFAULT")
        df_btn.setFixedSize(64, 20)
        df_btn.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        df_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        df_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        df_btn.clicked.connect(lambda: self._set_color(DEFAULT_UI_COLOR))
        clr_hdr.addWidget(df_btn)
        lay.addLayout(clr_hdr)

        self._initial_color = (ui_color or DEFAULT_UI_COLOR).strip().lower()
        self._sel_color = self._initial_color
        self.on_preview = None  # callable(hex) — live preview; MainWindow wires it

        self._wheel = HueWheel(self._sel_color)
        self._wheel.setFixedSize(124, 124)
        wheel_row = QHBoxLayout()
        wheel_row.addStretch()
        wheel_row.addWidget(self._wheel)
        wheel_row.addStretch()
        lay.addLayout(wheel_row)
        self._wheel.hue_picked.connect(self._on_wheel_pick)
        self._wheel.hue_committed.connect(self._on_wheel_commit)

        self._hex_input = QLineEdit(self._sel_color)
        self._hex_input.setPlaceholderText("#00d4ff   (custom hex colour)")
        self._hex_input.setFont(QFont("Montserrat", 10))
        self._hex_input.setFixedHeight(28)
        self._hex_input.setStyleSheet(_fs)
        self._hex_input.textEdited.connect(self._on_hex_edited)
        lay.addWidget(self._hex_input)

        lay.addSpacing(6)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        save_btn = QPushButton("▸  APPLY CHANGES")
        save_btn.setFixedHeight(34)
        save_btn.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        save_btn.clicked.connect(self._save)
        btn_row.addWidget(save_btn)

        cancel_btn = QPushButton("CANCEL")
        cancel_btn.setFixedHeight(34)
        cancel_btn.setFont(QFont("Montserrat", 9))
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        cancel_btn.clicked.connect(self._cancel)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)

    # ── voice selection ──────────────────────────────────────────────────────
    def _on_voice_pick(self, name: str):
        self._sel_voice = name
        self._refresh_voice_btns()

    def _refresh_voice_btns(self):
        """Highlight the selected voice pill; dim the rest."""
        for name, b in self._voice_btns.items():
            on = name == self._sel_voice
            b.setChecked(on)
            if on:
                b.setStyleSheet(f"""
                    QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI};
                        border: 1px solid {C.PRI}; border-radius: 3px; }}
                """)
            else:
                b.setStyleSheet(f"""
                    QPushButton {{ background: transparent; color: {C.TEXT_MED};
                        border: 1px solid {C.BORDER}; border-radius: 3px; }}
                    QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
                """)

    def _on_mini_style_pick(self, style: str):
        self._sel_mini_style = style
        self._refresh_mini_style_btns()

    def _refresh_mini_style_btns(self):
        """Highlight the selected minimized style pill; dim the rest."""
        for name, b in self._mini_style_btns.items():
            on = name == self._sel_mini_style
            b.setChecked(on)
            if on:
                b.setStyleSheet(f"""
                    QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI};
                        border: 1px solid {C.PRI}; border-radius: 3px; }}
                """)
            else:
                b.setStyleSheet(f"""
                    QPushButton {{ background: transparent; color: {C.TEXT_MED};
                        border: 1px solid {C.BORDER}; border-radius: 3px; }}
                    QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
                """)

    # ── colour flow ──────────────────────────────────────────────────────────
    def _set_color(self, hx: str, update_wheel: bool = True, preview: bool = True):
        """Updates the selected colour; hex box + wheel stay in sync, theme is live-previewed."""
        self._sel_color = hx.strip().lower()
        self._hex_input.blockSignals(True)
        self._hex_input.setText(self._sel_color)
        self._hex_input.blockSignals(False)
        if update_wheel:
            self._wheel.set_color(self._sel_color)
        if preview and self.on_preview:
            self.on_preview(self._sel_color)

    def _on_wheel_pick(self, hx: str):
        # While dragging: update the hex box, don't apply the theme yet
        self._sel_color = hx
        self._hex_input.blockSignals(True)
        self._hex_input.setText(hx)
        self._hex_input.blockSignals(False)

    def _on_wheel_commit(self, hx: str):
        # Handle released → live-preview the whole interface
        self._set_color(hx, update_wheel=False)

    def _on_hex_edited(self, text: str):
        t = text.strip().lower()
        if t.startswith("#") and len(t) == 7:
            try:
                int(t[1:], 16)
            except ValueError:
                return
            self._set_color(t, update_wheel=True, preview=True)

    def _cancel(self):
        # If a preview was applied, revert to the colour from launch
        if self.on_preview and self._sel_color != self._initial_color:
            self.on_preview(self._initial_color)
        self.hide()

    def _save(self):
        name = self._name_input.text().strip() or "JARVIS"
        user = self._user_input.text().strip()
        self.mini_style_selected.emit(self._sel_mini_style)
        self.saved.emit(name, user, self._sel_color or DEFAULT_UI_COLOR, self._sel_voice)
        self.hide()


class PluginManagerOverlay(QWidget):
    """Floating overlay — lists discovered plugins with per-plugin ON/OFF toggles."""

    _OW = 420

    def __init__(self, plugins: list[dict], parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            PluginManagerOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(6)

        hdr = QLabel("🧩  PLUGIN MANAGER")
        hdr.setFont(QFont("Montserrat", 12, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        if not plugins:
            empty = QLabel("No plugins found in /plugins.")
            empty.setFont(QFont("Montserrat", 8))
            empty.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(empty)

        for p in plugins:
            lay.addLayout(self._build_row(p))

        lay.addSpacing(4)
        close_btn = QPushButton("CLOSE")
        close_btn.setFixedHeight(30)
        close_btn.setFont(QFont("Montserrat", 9))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        close_btn.clicked.connect(self.hide)
        lay.addWidget(close_btn)
        self.adjustSize()

    def _build_row(self, p: dict) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)

        label_text = p["name"] if p["valid"] else f"{p['name']}  (⚠ {p['file']})"
        lbl = QLabel(label_text)
        lbl.setFont(QFont("Montserrat", 8))
        lbl.setStyleSheet(f"color: {C.TEXT if p['valid'] else C.TEXT_DIM}; background: transparent;")
        lbl.setToolTip(p["description"] if p["valid"] else p["error"])
        lbl.setWordWrap(False)
        row.addWidget(lbl, stretch=1)

        btn = QPushButton()
        btn.setFixedSize(72, 24)
        btn.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        if not p["valid"]:
            btn.setText("BROKEN")
            btn.setEnabled(False)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
            """)
        else:
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._style_toggle(btn, p["enabled"])
            btn.clicked.connect(lambda _, name=p["name"], b=btn: self._toggle(name, b))
        row.addWidget(btn)
        return row

    def _style_toggle(self, btn: QPushButton, enabled: bool):
        if enabled:
            btn.setText("ON")
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            btn.setText("OFF")
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
            """)

    def _toggle(self, name: str, btn: QPushButton):
        from memory.config_manager import get_plugin_enabled, save_plugin_enabled

        new_val = not get_plugin_enabled(name)
        save_plugin_enabled(name, new_val)
        self._style_toggle(btn, new_val)


class _HudOverlay(QWidget):
    """Base for the floating panels placed by hand over the HUD.

    They are children of the central widget but sit in no layout, so Qt never
    invalidates the region they occupy when they hide or shrink: the HUD keeps
    painting around them and their last frame stays on screen as a ghost. Any
    overlay positioned with _centre_overlay needs this."""

    def hideEvent(self, e):
        p = self.parentWidget()
        if p is not None:
            # Repaint exactly what we were covering, before we stop covering it.
            p.update(self.geometry())
        super().hideEvent(e)

    def closeEvent(self, e):
        p = self.parentWidget()
        if p is not None:
            p.update(self.geometry())
        super().closeEvent(e)


class ConfirmBanner(_HudOverlay):
    """The gate in front of an action that cannot be taken back.

    The old confirmation was a tool parameter the model filled in itself, which
    means it confirmed its own shutdown requests. This is the interface asking,
    and the answer travels from a human finger to core/confirm.py without the
    model in the loop. Nothing blocks while it is up: the assistant keeps
    talking, so this costs no latency — unlike the old gate, which spent two
    tool round trips on every power command."""

    answered = pyqtSignal(bool)
    _OW = 450

    def __init__(self, title: str, detail: str, tier: str = "MEDIUM", parent=None):
        super().__init__(parent)
        self.tier = str(tier or "MEDIUM").strip().upper()
        self.is_high = "HIGH" in self.tier
        self._remaining = 60

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        border_col = "#FF3344" if self.is_high else C.ACC
        bg_col = "rgba(20, 2, 4, 250)" if self.is_high else "rgba(14, 3, 0, 250)"
        self.setStyleSheet(f"""
            ConfirmBanner {{
                background: {bg_col};
                border: 1px solid {border_col};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(8)

        # Header with tier and countdown
        hdr_row = QHBoxLayout()
        hdr_text = "⚠  HIGH RISK: VOICE + BUTTON CONFIRMATION REQUIRED" if self.is_high else "⚠  CONFIRM"
        hdr = QLabel(hdr_text)
        hdr.setFont(QFont("Montserrat", 9 if self.is_high else 11, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {border_col}; background: transparent;")
        hdr_row.addWidget(hdr, stretch=1)

        self._countdown = QLabel("60s")
        self._countdown.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        self._countdown.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        hdr_row.addWidget(self._countdown)
        lay.addLayout(hdr_row)

        ttl = QLabel(title)
        ttl.setWordWrap(True)
        ttl.setFont(QFont("Montserrat", 10, QFont.Weight.Bold))
        ttl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        lay.addWidget(ttl)

        if detail:
            dtl = QLabel(detail)
            dtl.setWordWrap(True)
            dtl.setFont(QFont("Montserrat", 8))
            dtl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            lay.addWidget(dtl)

        # High tier dual-confirmation status chips
        if self.is_high:
            chip_row = QHBoxLayout()
            chip_row.setSpacing(12)
            self._voice_chip = QLabel("🎤 Voice: Pending")
            self._voice_chip.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent; font-size: 11px;")
            chip_row.addWidget(self._voice_chip)

            self._button_chip = QLabel("👆 Button: Pending")
            self._button_chip.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent; font-size: 11px;")
            chip_row.addWidget(self._button_chip)
            chip_row.addStretch(1)
            lay.addLayout(chip_row)

        row = QHBoxLayout()
        row.setSpacing(8)

        yes = QPushButton("CONFIRM")
        yes.setIcon(get_uicon("shield-exclamation", color=border_col, size=15))
        yes.setFixedHeight(32)
        yes.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        yes.setCursor(Qt.CursorShape.PointingHandCursor)
        yes.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {border_col};
                border: 1px solid {border_col}; border-radius: 3px; }}
            QPushButton:hover {{ background: rgba(255,107,0,40); }}
        """)
        yes.clicked.connect(lambda: self.answered.emit(True))
        row.addWidget(yes)

        no = QPushButton("CANCEL")
        no.setIcon(get_uicon("cross", color=C.TEXT_MED, size=13))
        no.setFixedHeight(32)
        no.setFont(QFont("Montserrat", 9))
        no.setCursor(Qt.CursorShape.PointingHandCursor)
        no.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        no.clicked.connect(lambda: self.answered.emit(False))
        row.addWidget(no)
        lay.addLayout(row)

        # Default focus on CANCEL: if someone hits Enter without reading, the
        # safe answer wins.
        no.setDefault(True)
        no.setFocus()

        # 60-second expiry countdown timer
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start()

    def _on_tick(self):
        self._remaining -= 1
        if self._remaining <= 0:
            if hasattr(self, "_timer"):
                self._timer.stop()
            self.answered.emit(False)
        else:
            if hasattr(self, "_countdown"):
                self._countdown.setText(f"{self._remaining}s")

    def mousePressEvent(self, e):
        # Exclude synthetic / injected input events for security
        if not e.spontaneous():
            e.ignore()
            return
        super().mousePressEvent(e)

    def set_voice_confirmed(self, confirmed: bool = True):
        if hasattr(self, "_voice_chip"):
            if confirmed:
                self._voice_chip.setText("🎤 Voice: Confirmed ✓")
                self._voice_chip.setStyleSheet("color: #00FF66; background: transparent; font-size: 11px; font-weight: bold;")
            else:
                self._voice_chip.setText("🎤 Voice: Pending")
                self._voice_chip.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent; font-size: 11px;")

    def set_button_confirmed(self, confirmed: bool = True):
        if hasattr(self, "_button_chip"):
            if confirmed:
                self._button_chip.setText("👆 Button: Confirmed ✓")
                self._button_chip.setStyleSheet("color: #00FF66; background: transparent; font-size: 11px; font-weight: bold;")
            else:
                self._button_chip.setText("👆 Button: Pending")
                self._button_chip.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent; font-size: 11px;")

    def hideEvent(self, e):
        if hasattr(self, "_timer") and self._timer.isActive():
            self._timer.stop()
        super().hideEvent(e)

    def closeEvent(self, e):
        if hasattr(self, "_timer") and self._timer.isActive():
            self._timer.stop()
        super().closeEvent(e)



class AudioDeviceOverlay(_HudOverlay):
    """Choose which microphone JARVIS listens to and which speakers it uses.

    Both audio streams used to open with no `device=` at all, so they always
    took the OS default — which on Windows moves by itself the moment a headset
    is plugged in. 'JARVIS can't hear me' is usually 'JARVIS is listening to the
    webcam'."""

    picked = pyqtSignal()  # emitted after Apply, when something changed

    # THESE EXIST BECAUSE QTimer.singleShot FROM A WORKER THREAD NEVER FIRES.
    #
    # The first version posted results back with `QTimer.singleShot(0, fn)` from
    # inside the audio thread. A QTimer belongs to the thread that creates it,
    # and that thread has no event loop — so the timer was created, never ran,
    # and the panel sat on "Speak now…" for ever while the recording finished
    # silently behind it. Reported as "I saw no sign of anything at all", which
    # is precisely what it looked like.
    #
    # A signal is the thread-safe way across: Qt queues it onto the receiving
    # object's thread, which for a widget is the GUI thread. Both carry only
    # plain values — never a widget — because the widgets belong to the GUI
    # thread and the worker must not touch them even to pass them along.
    _level_seen = pyqtSignal(int)  # 0-100, while recording
    _test_result = pyqtSignal(str, bool)  # sentence, was it good

    _OW = 460

    def __init__(self, parent=None):
        super().__init__(parent)
        from core.audio_devices import DEFAULT_LABEL, list_devices
        from memory.config_manager import get_input_device, get_output_device

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            AudioDeviceOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(6)

        hdr = QLabel("🎧  AUDIO DEVICES")
        hdr.setFont(QFont("Montserrat", 12, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        _combo_css = (
            f"QComboBox {{ background: #000d12; color: {C.TEXT}; "
            f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
            f"QComboBox:hover {{ border-color: {C.BORDER_B}; }}"
            f"QComboBox QAbstractItemView {{ background: #000d12; color: {C.TEXT}; "
            f"selection-background-color: {C.PRI_GHO}; border: 1px solid {C.BORDER}; }}"
        )

        _test_css = (
            f"QPushButton {{ background: transparent; color: {C.TEXT_DIM}; "
            f"border: 1px solid {C.BORDER}; border-radius: 3px; }}"
            f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI_DIM}; }}"
            f"QPushButton:disabled {{ color: {C.BORDER}; }}"
        )

        def _row(label: str, kind: str, current: str) -> QComboBox:
            cap = QLabel(label)
            cap.setFont(QFont("Montserrat", 8))
            cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(cap)

            box = QComboBox()
            box.setFont(QFont("Montserrat", 9))
            box.setFixedHeight(30)
            box.setStyleSheet(_combo_css)
            # The list is served from a cache warmed on a background thread at
            # startup, so opening this panel never blocks the Qt thread on the
            # host audio API.
            box.addItem(DEFAULT_LABEL, "")
            # Re-scan device list so hotplugged Bluetooth devices appear immediately
            for name in list_devices(kind, refresh=True):
                box.addItem(name, name)
            idx = box.findData(current) if current else 0
            box.setCurrentIndex(idx if idx >= 0 else 0)
            if current and idx < 0:
                # Saved device is not plugged in right now. Show it rather than
                # silently resetting the user's choice to default.
                box.addItem(f"{current}  (not connected)", current)
                box.setCurrentIndex(box.count() - 1)

            # THE ONE CHECK THE STARTUP PROBE CANNOT MAKE.
            #
            # core/audio_devices decides at launch whether a device opens and
            # whether it moves audio, and it does that with silence. A muted
            # microphone, a level slider at zero and a privacy shutter all pass
            # every one of those tests and still deliver a flat line — the only
            # thing that separates them from a working microphone is a person
            # speaking into it.
            #
            # So the button is here, beside the dropdown, in the panel somebody
            # opens when JARVIS cannot hear them. It replaces a loose
            # `ses_testi.py` in the project root that nobody would ever find.
            btn_row = QHBoxLayout()
            btn_row.setSpacing(6)
            btn_row.addWidget(box, 1)
            test = QPushButton("TEST")
            test.setFixedSize(64, 30)
            test.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
            test.setCursor(Qt.CursorShape.PointingHandCursor)
            test.setStyleSheet(_test_css)
            btn_row.addWidget(test)
            lay.addLayout(btn_row)

            # A meter, because a static label is indistinguishable from a hang.
            # Three seconds of "Speak now" with nothing moving was reported as
            # "I saw no sign of anything" — correctly, since nothing on screen
            # responded to the user's voice.
            meter = QProgressBar()
            meter.setRange(0, 100)
            meter.setValue(0)
            meter.setTextVisible(False)
            meter.setFixedHeight(6)
            meter.setStyleSheet(
                f"QProgressBar {{ background: #000d12; border: 1px solid {C.BORDER}; "
                f"border-radius: 3px; }}"
                f"QProgressBar::chunk {{ background: {C.PRI}; border-radius: 2px; }}"
            )
            meter.hide()
            lay.addWidget(meter)

            result = QLabel("")
            result.setWordWrap(True)
            result.setFont(QFont("Montserrat", 7))
            result.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addWidget(result)

            test.clicked.connect(
                lambda _=False, k=kind, b=box, t=test, r=result, m=meter: self._run_test(k, b, t, r, m)
            )
            return box

        # Which row is being tested right now. One at a time — the button is
        # disabled for the duration — so a single slot is enough, and it keeps
        # widgets off the signal payload.
        self._active = None  # (button, label, meter)
        self._level_seen.connect(self._on_level)
        self._test_result.connect(self._on_result)

        self._in_box = _row("MICROPHONE — what JARVIS hears you with", "input", get_input_device())
        lay.addSpacing(4)
        self._out_box = _row("SPEAKERS — what JARVIS talks through", "output", get_output_device())

        # ── Bluetooth Audio Profile & Quality Advisory ───────────────────────
        self._profile_lbl = QLabel("")
        self._profile_lbl.setWordWrap(True)
        self._profile_lbl.setFont(QFont("Montserrat", 7))
        lay.addSpacing(2)
        lay.addWidget(self._profile_lbl)
        self._in_box.currentIndexChanged.connect(lambda _i: self._update_profile_info())
        self._out_box.currentIndexChanged.connect(lambda _i: self._update_profile_info())
        self._update_profile_info()

        # ── Bluetooth Options & Audio Routing Controls ───────────────────────
        from memory.config_manager import (
            ROUTING_MODE_AUTO_HYBRID,
            ROUTING_MODE_BLUETOOTH_ONLY,
            ROUTING_MODE_BUILTIN_ONLY,
            get_allow_bluetooth_mic,
            get_audio_input_mode,
            get_audio_routing_mode,
            save_audio_routing_mode,
        )

        rcap = QLabel("AUDIO ROUTING ARCHITECTURE")
        rcap.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        rcap.setStyleSheet(f"color: {C.PRI}; background: transparent; margin-top: 4px;")
        lay.addWidget(rcap)

        self._routing_box = QComboBox()
        self._routing_box.setFont(QFont("Montserrat", 8))
        self._routing_box.setFixedHeight(28)
        self._routing_box.setStyleSheet(_combo_css)
        self._routing_box.addItem("Automatic Hybrid (OPPO Earbuds + Laptop Wake Mic)", ROUTING_MODE_AUTO_HYBRID)
        self._routing_box.addItem("Laptop Microphone Only (Preserves Stereo Always)", ROUTING_MODE_BUILTIN_ONLY)
        self._routing_box.addItem("OPPO Microphone Only (Continuous Hands-Free)", ROUTING_MODE_BLUETOOTH_ONLY)

        curr_mode = get_audio_routing_mode()
        idx_r = self._routing_box.findData(curr_mode)
        self._routing_box.setCurrentIndex(idx_r if idx_r >= 0 else 0)
        self._routing_box.currentIndexChanged.connect(lambda _i: self._update_profile_info())
        lay.addWidget(self._routing_box)

        hint = QLabel(
            "💡 Hybrid mode: Sleeps using laptop microphone so OPPO Buds 2 stay in high-fidelity A2DP stereo music. On wake word, dynamically switches to OPPO mic for conversation, then automatically restores stereo."
        )
        hint.setWordWrap(True)
        hint.setFont(QFont("Montserrat", 7))
        hint.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; margin-top: 2px;")
        lay.addWidget(hint)

        # ── Output volume, beside the output device ──────────────────────────
        #
        # Choosing "Realtek(R) Audio" here and finding it far too quiet used to
        # mean leaving this panel, opening the system sound settings, finding
        # the same endpoint again and moving a slider there. The volume belongs
        # next to the device it applies to.
        _vol_now = None
        try:
            from core.audio_devices import get_output_volume

            # The SELECTED output, not the system default. Somebody puts the
            # assistant on their speakers and keeps everything else in their
            # headphones; a slider labelled with one device that moves the
            # other is worse than no slider at all.
            _vol_now = get_output_volume(self._out_box.currentData() or "")
        except Exception:
            pass

        if _vol_now is not None:
            vcap = QLabel("OUTPUT VOLUME")
            vcap.setFont(QFont("Montserrat", 8))
            vcap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            lay.addSpacing(4)
            lay.addWidget(vcap)

            vrow = QHBoxLayout()
            vrow.setSpacing(8)
            self._vol = QSlider(Qt.Orientation.Horizontal)
            self._vol.setRange(0, 100)
            self._vol.setValue(int(_vol_now))
            self._vol.setFixedHeight(22)
            self._vol.setStyleSheet(
                f"QSlider::groove:horizontal {{ background: #000d12; height: 4px; "
                f"border: 1px solid {C.BORDER}; border-radius: 2px; }}"
                f"QSlider::sub-page:horizontal {{ background: {C.PRI_DIM}; "
                f"border-radius: 2px; }}"
                f"QSlider::handle:horizontal {{ background: {C.PRI}; width: 10px; "
                f"margin: -5px 0; border-radius: 5px; }}"
            )
            self._vol_lbl = QLabel(f"{int(_vol_now)}%")
            self._vol_lbl.setFont(QFont("Montserrat", 8))
            self._vol_lbl.setFixedWidth(40)
            self._vol_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
            vrow.addWidget(self._vol, 1)
            vrow.addWidget(self._vol_lbl)
            lay.addLayout(vrow)

            # valueChanged fires for every pixel of a drag, and each one is a
            # COM call into the audio endpoint. sliderReleased fires once, when
            # the user has decided — the label still follows the handle so the
            # number moves while they drag.
            self._vol.valueChanged.connect(lambda v: self._vol_lbl.setText(f"{v}%"))
            self._vol.sliderReleased.connect(self._apply_volume)
            self._out_box.currentIndexChanged.connect(lambda _i: self._volume_follows_device())

        note = QLabel("Applying reconnects the session. Your conversation is kept.")
        note.setWordWrap(True)
        note.setFont(QFont("Montserrat", 7))
        note.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        lay.addSpacing(6)
        lay.addWidget(note)

        row = QHBoxLayout()
        row.setSpacing(8)
        ok = QPushButton("▸  APPLY")
        ok.setFixedHeight(32)
        ok.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        ok.setCursor(Qt.CursorShape.PointingHandCursor)
        ok.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px; }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
        """)
        ok.clicked.connect(self._apply)
        row.addWidget(ok)

        cancel = QPushButton("CLOSE")
        cancel.setFixedHeight(32)
        cancel.setFont(QFont("Montserrat", 9))
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        cancel.clicked.connect(self.hide)
        row.addWidget(cancel)
        lay.addLayout(row)

    def _apply_volume(self):
        """Set the system output volume from the slider, off the Qt thread.

        The Windows path goes through COM, which can block for tens of
        milliseconds; that is not long enough to see but is long enough to
        stutter a drag, and there is no reason to make the interface wait for
        it.
        """

        value = self._vol.value()
        device = self._out_box.currentData() or ""

        def _work():
            from core import audio_devices

            if not audio_devices.set_output_volume(value, device):
                print(f"[Audio] the volume of '{device}' could not be set to {value}%")

        threading.Thread(target=_work, daemon=True, name="audio-volume").start()

    def _volume_follows_device(self):
        """Re-read the slider when the chosen output changes.

        Each device keeps its own level, so leaving the handle where it was
        would show the previous device's volume against the new device's name —
        and the next drag would then jump it there.
        """
        if not hasattr(self, "_vol"):
            return
        try:
            from core.audio_devices import get_output_volume

            now = get_output_volume(self._out_box.currentData() or "")
        except Exception:
            now = None
        if now is None:
            return
        self._vol.blockSignals(True)
        self._vol.setValue(int(now))
        self._vol.blockSignals(False)
        self._vol_lbl.setText(f"{int(now)}%")

    def _run_test(self, kind, box, button, label, meter=None):
        """Record or play for real, off the Qt thread.

        Both calls block for seconds — recording waits for the user to speak,
        the tone waits for itself — and doing that on the Qt thread freezes the
        HUD, which is the mistake Mark LV already paid for once with a 2.1
        second wake-word import in the settings drawer.

        Results come back by signal, not by timer. See the note on
        `_level_seen` above for why that distinction is the whole feature.
        """

        name = box.currentData() or ""
        self._active = (button, label, meter)
        button.setEnabled(False)
        label.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        label.setText("Speak now…" if kind == "input" else "Playing a tone…")
        if meter is not None and kind == "input":
            meter.setValue(0)
            meter.show()

        def _work():
            from core import audio_devices

            try:
                if kind == "input":
                    res = audio_devices.measure_input(name, on_level=lambda f: self._level_seen.emit(int(f * 100)))
                    text = f"peak {res['peak']}  —  {res['verdict']}"
                else:
                    res = audio_devices.play_tone(name)
                    text = res["verdict"]
                good = bool(res.get("ok", False))
            except Exception as e:
                text, good = f"The test itself failed: {e}", False
            self._test_result.emit(text, good)

        threading.Thread(target=_work, daemon=True, name=f"audio-test-{kind}").start()

    def _on_level(self, value: int):
        """A live level, already on the GUI thread thanks to the signal."""
        if self._active and self._active[2] is not None:
            self._active[2].setValue(max(0, min(100, value)))

    def _on_result(self, text: str, good: bool):
        if not self._active:
            return
        button, label, meter = self._active
        self._active = None
        button.setEnabled(True)
        if meter is not None:
            meter.setValue(0)
            meter.hide()
        label.setStyleSheet(f"color: {C.PRI if good else C.TEXT_DIM}; background: transparent;")
        label.setText(text)

    def _update_profile_info(self):
        in_name = self._in_box.currentData() or ""
        out_name = self._out_box.currentData() or ""
        try:
            from core.audio_devices import is_bluetooth_device

            in_bt = is_bluetooth_device(in_name)
            out_bt = is_bluetooth_device(out_name)
        except Exception:
            in_bt = False
            out_bt = False

        rmode = self._routing_box.currentData() if hasattr(self, "_routing_box") else ""
        if rmode == "auto_hybrid":
            self._profile_lbl.setStyleSheet(
                f"color: {C.GREEN}; background: #001a14; border: 1px solid {C.GREEN_D}; border-radius: 3px; padding: 4px;"
            )
            self._profile_lbl.setText(
                "✓ Automatic Hybrid active: While JARVIS sleeps, wake-word detection listens on your laptop mic so "
                "OPPO Buds 2 play high-fidelity A2DP stereo music. On wake word, it switches to the OPPO mic for Gemini Live, "
                "then releases it to restore stereo music."
            )
            self._profile_lbl.show()
        elif rmode == "built_in_only" or (not in_bt and out_bt):
            self._profile_lbl.setStyleSheet(
                f"color: {C.PRI}; background: #001a18; border: 1px solid {C.PRI_DIM}; border-radius: 3px; padding: 4px;"
            )
            self._profile_lbl.setText(
                "✓ Laptop microphone active: OPPO Buds 2 remain in continuous high-fidelity A2DP stereo playback."
            )
            self._profile_lbl.show()
        elif in_bt:
            self._profile_lbl.setStyleSheet(
                "color: #ffaa33; background: #201500; border: 1px solid #664400; border-radius: 3px; padding: 4px;"
            )
            self._profile_lbl.setText(
                "⚠️ Bluetooth mic active: Windows keeps earphones in Hands-Free (HFP) call mode. "
                "Playback is mono and music may sound muffled. Switch to Automatic Hybrid to restore stereo."
            )
            self._profile_lbl.show()
        else:
            self._profile_lbl.hide()

    def _apply(self):
        from core.audio_devices import is_bluetooth_device
        from memory.config_manager import (
            save_allow_bluetooth_mic,
            save_audio_input_mode,
            save_bt_mic_policy,
            save_input_device,
            save_input_device_explicit,
            save_output_device,
        )

        new_in = self._in_box.currentData() or ""
        new_out = self._out_box.currentData() or ""
        save_input_device(new_in)
        save_output_device(new_out)
        save_input_device_explicit(bool(new_in and is_bluetooth_device(new_in)))
        if hasattr(self, "_bt_policy_box"):
            save_bt_mic_policy(self._bt_policy_box.currentData() or "auto")
        if hasattr(self, "_routing_box"):
            new_mode = self._routing_box.currentData() or "auto_hybrid"
            save_audio_routing_mode(new_mode)
            parent_win = self.window()
            if hasattr(parent_win, "on_routing_mode_change") and parent_win.on_routing_mode_change:
                try:
                    parent_win.on_routing_mode_change(new_mode)
                except Exception:
                    pass
        self.hide()
        # Always emit picked so the session reconnects and streams re-bind directly to hardware
        self.picked.emit()


class MemoryOverlay(_HudOverlay):
    """Everything JARVIS has stored about you, and when it learned it.

    Memory used to be a 2200-character store that deleted its oldest entries
    when full and mentioned it only on stdout. The cap is gone; this panel is
    the other half of that change — a memory you cannot inspect is a memory you
    cannot trust, and 'delete' has to be something the person can do."""

    _OW = 520

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            MemoryOverlay {{
                background: rgba(0, 6, 10, 246);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._OW)

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(20, 16, 20, 16)
        self._lay.setSpacing(5)
        self._rebuild()

    def _clear_layout(self):
        """Take every item out of the layout and detach it from the widget tree
        in this call.

        deleteLater() on its own is not enough: it queues destruction for the
        next event-loop pass, and until then the old rows are still children of
        this widget and still paint — which is what drew half of the previous
        panel over the new one. setParent(None) removes them from the tree now;
        deleteLater() then frees them safely."""
        while self._lay.count():
            item = self._lay.takeAt(0)
            w = item.widget()
            if w is not None:
                # hide() stops it painting in this frame; deleteLater() frees it
                # safely afterwards. setParent(None) would also stop the paint,
                # but it turns the widget into a top-level window for the moment
                # between the two calls, which is not something to leave lying
                # around inside a click handler.
                w.hide()
                w.deleteLater()
                continue
            sub = item.layout()
            if sub is not None:
                while sub.count():
                    si = sub.takeAt(0)
                    sw = si.widget()
                    if sw is not None:
                        sw.hide()
                        sw.deleteLater()
                sub.deleteLater()

    def _settle(self, before):
        """Size the panel to its content, re-centre it, and repaint what the old
        size covered.

        The re-size has to happen here rather than at the end of _rebuild
        because Qt has not polished the freshly-created children at that point,
        so the size hint it would read is the empty-layout one. Measured: a
        first adjustSize() returned 32 px for a panel whose content needed 155,
        and a second call — after the same widgets had been through the event
        loop — returned 155. So this runs twice: once now, once on the next
        turn, from _rebuild.

        The re-centre and the repaint are needed because the overlay is placed
        by hand and is in no layout: shrinking it leaves it off-centre and
        leaves its former pixels on screen, since nothing tells the parent that
        region changed. The repaint has to cover the union of the old and new
        rectangles."""
        self._lay.invalidate()
        self._lay.activate()
        self.updateGeometry()
        self.adjustSize()

        p = self.parentWidget()
        if p is None:
            self.update()
            return
        self.move(max(0, (p.width() - self.width()) // 2), max(0, (p.height() - self.height()) // 2))
        p.update(before.united(self.geometry()))
        self.update()

    def _rebuild(self):
        before = self.geometry()
        self._clear_layout()

        from memory.memory_manager import all_entries_for_ui

        hdr = QLabel("🧠  WHAT JARVIS REMEMBERS")
        hdr.setFont(QFont("Montserrat", 12, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._lay.addWidget(hdr)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        self._lay.addWidget(sep)

        rows = all_entries_for_ui()

        cap = QLabel(
            f"{len(rows)} stored facts — newest first. "
            f"Nothing here is sent anywhere; it lives in "
            f"memory/long_term.json on this machine."
        )
        cap.setWordWrap(True)
        cap.setFont(QFont("Montserrat", 7))
        cap.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._lay.addWidget(cap)

        if not rows:
            empty = QLabel("Nothing stored yet.")
            empty.setFont(QFont("Montserrat", 9))
            empty.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            self._lay.addWidget(empty)
        else:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setFixedHeight(min(420, 34 * len(rows) + 10))
            scroll.setStyleSheet(
                f"QScrollArea {{ border: 1px solid {C.BORDER}; border-radius: 3px; background: transparent; }}"
            )
            inner = QWidget()
            ilay = QVBoxLayout(inner)
            ilay.setContentsMargins(6, 6, 6, 6)
            ilay.setSpacing(3)

            for r in rows:
                line = QHBoxLayout()
                line.setSpacing(6)
                txt = QLabel(
                    f"<b>{r['key'].replace('_', ' ')}</b> <span style='color:{C.TEXT_MED}'>— {r['value']}</span>"
                )
                txt.setWordWrap(True)
                txt.setFont(QFont("Montserrat", 8))
                txt.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
                line.addWidget(txt, 1)

                meta = QLabel(f"{r['category'][:4]} · {r['updated'] or '—'}")
                meta.setFont(QFont("Montserrat", 7))
                meta.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
                line.addWidget(meta)

                rm = QPushButton("✕")
                rm.setFixedSize(20, 20)
                rm.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
                rm.setCursor(Qt.CursorShape.PointingHandCursor)
                rm.setToolTip("Forget this")
                rm.setStyleSheet(f"""
                    QPushButton {{ background: transparent; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px; }}
                    QPushButton:hover {{ color: {C.RED}; border-color: {C.RED}; }}
                """)
                rm.clicked.connect(lambda _=False, c=r["category"], k=r["key"]: self._forget(c, k))
                line.addWidget(rm)

                holder = QWidget()
                holder.setLayout(line)
                ilay.addWidget(holder)

            ilay.addStretch()
            scroll.setWidget(inner)
            self._lay.addWidget(scroll)

        close = QPushButton("CLOSE")
        close.setFixedHeight(30)
        close.setFont(QFont("Montserrat", 9))
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setStyleSheet(f"""
            QPushButton {{ background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px; }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        close.clicked.connect(self.hide)
        self._lay.addWidget(close)

        self._settle(before)
        # …and again once Qt has polished the new children, because the size
        # hint is not final until then. Harmless when the first pass already
        # got it right: _settle is idempotent.
        QTimer.singleShot(0, lambda g=before: self._settle(g))

    def _forget(self, category: str, key: str):
        from memory.memory_manager import forget

        forget(key, category)
        # Rebuild on the NEXT event-loop turn, not inside this click handler.
        # The rebuild destroys the very ✕ button that emitted this signal, and
        # Qt is entitled to touch the sender after a slot returns; tearing it
        # down mid-emission is how a widget ends up half-alive on screen.
        QTimer.singleShot(0, self._rebuild)


class LocalModelPickerOverlay(_HudOverlay):
    """Ask which local model to run and load into GPU VRAM before listening begins."""

    model_selected = pyqtSignal(str)
    switch_to_gemini = pyqtSignal()
    _OW = 480

    def __init__(self, can_switch_to_gemini: bool = False, parent=None):
        super().__init__(parent)
        self.can_switch_to_gemini = can_switch_to_gemini
        self._selected_model = ""
        self._model_cards: dict[str, QPushButton] = {}

        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet("""
            LocalModelPickerOverlay {
                background: rgba(12, 9, 3, 252);
                border: 1px solid #f4b942;
                border-radius: 8px;
            }
        """)
        self.setFixedWidth(self._OW)

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(20, 16, 20, 16)
        self._lay.setSpacing(10)
        self._rebuild()

    def _rebuild(self) -> None:
        while self._lay.count():
            item = self._lay.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
            l = item.layout()
            if l:
                while l.count():
                    c = l.takeAt(0).widget()
                    if c:
                        c.deleteLater()

        from memory import config_manager
        current_cfg = config_manager.get_provider_config("openai_compat@ollama")
        active_model = str(current_cfg.get("model") or "").strip()
        models = config_manager.get_ollama_models_details()

        if not self._selected_model:
            rec_model = next((m["name"] for m in models if m.get("recommended")), None)
            self._selected_model = active_model or rec_model or (models[0]["name"] if models else "qwen3:8b")

        # Header
        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(8)
        hdr = QLabel("🧠  CHOOSE LOCAL BRAIN MODEL")
        hdr.setFont(QFont("Montserrat", 11, QFont.Weight.Bold))
        hdr.setStyleSheet("color: #f4b942; background: transparent;")
        hdr_row.addWidget(hdr, stretch=1)
        self._lay.addLayout(hdr_row)

        sub = QLabel(
            "Select which Ollama model to load into GPU memory.\n"
            "The model runs first to warm up VRAM, and then listening begins."
        )
        sub.setWordWrap(True)
        sub.setFont(QFont("Montserrat", 8))
        sub.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent; line-height: 1.3;")
        self._lay.addWidget(sub)

        # Model cards
        self._model_cards = {}
        if not models:
            warn_box = QWidget()
            warn_box.setStyleSheet(f"background: {C.PANEL}; border: 1px dashed {C.ACC}; border-radius: 5px; padding: 10px;")
            w_lay = QVBoxLayout(warn_box)
            w_txt = QLabel("⚠ No models detected on http://127.0.0.1:11434.\nMake sure Ollama is running and has models installed.")
            w_txt.setFont(QFont("Montserrat", 8))
            w_txt.setStyleSheet("color: #ff9999; background: transparent;")
            w_lay.addWidget(w_txt)
            self._lay.addWidget(warn_box)

            ref_btn = QPushButton("↻ REFRESH OLLAMA")
            ref_btn.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
            ref_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            ref_btn.setStyleSheet(f"""
                QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI}; border: 1px solid {C.PRI_DIM}; border-radius: 4px; padding: 6px; }}
                QPushButton:hover {{ background: {C.BORDER}; }}
            """)
            ref_btn.clicked.connect(self._rebuild)
            self._lay.addWidget(ref_btn)
        else:
            cards_container = QWidget()
            cards_container.setStyleSheet("background: transparent;")
            c_lay = QVBoxLayout(cards_container)
            c_lay.setContentsMargins(0, 4, 0, 4)
            c_lay.setSpacing(6)

            for m in models:
                m_name = m["name"]
                is_sel = (m_name == self._selected_model)
                is_active = (m_name == active_model)
                is_rec = m.get("recommended", False)
                caps = m.get("capabilities", "General")
                has_tools = ("Tools" in caps)

                tag_parts = []
                if is_active:
                    tag_parts.append("[CURRENT]")
                if is_rec:
                    tag_parts.append("[RECOMMENDED]")
                if not has_tools:
                    tag_parts.append("[PROMPT TOOLS]")

                desc = f"{m.get('params', '')} • {m.get('size', '')} VRAM • {caps}"

                btn = QPushButton()
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.setCheckable(True)
                btn.setChecked(is_sel)
                btn.setText(f"{m_name} {' '.join(tag_parts)}\n{desc}")
                btn.setFont(QFont("Montserrat", 8))
                btn.clicked.connect(lambda _=False, name=m_name: self._select_card(name))
                self._model_cards[m_name] = btn
                c_lay.addWidget(btn)

            self._lay.addWidget(cards_container)
            self._note_lbl = QLabel()
            self._note_lbl.setFont(QFont("Montserrat", 7))
            self._note_lbl.setWordWrap(True)
            self._note_lbl.setStyleSheet("color: #ffb86c; background: transparent; padding: 2px 4px;")
            self._lay.addWidget(self._note_lbl)
            self._update_card_styles()

        # Action buttons
        btn_box = QVBoxLayout()
        btn_box.setSpacing(6)

        run_btn = QPushButton("▶  RUN MODEL & START LOCAL BRAIN")
        run_btn.setFixedHeight(34)
        run_btn.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        run_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        run_btn.setStyleSheet("""
            QPushButton {{
                background: #1a1200; color: #f4b942;
                border: 1px solid #f4b942; border-radius: 4px;
            }}
            QPushButton:hover {{ background: #2a1c00; border-color: #ffd166; color: #ffffff; }}
        """)
        run_btn.clicked.connect(self._on_run_clicked)
        btn_box.addWidget(run_btn)

        row = QHBoxLayout()
        row.setSpacing(8)

        if self.can_switch_to_gemini:
            gem_btn = QPushButton("☁  SWITCH TO GEMINI LIVE")
            gem_btn.setFixedHeight(30)
            gem_btn.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
            gem_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            gem_btn.setStyleSheet(f"""
                QPushButton {{
                    background: {C.PRI_GHO}; color: {C.PRI};
                    border: 1px solid {C.PRI_DIM}; border-radius: 4px;
                }}
                QPushButton:hover {{ background: {C.BORDER}; color: #ffffff; }}
            """)
            gem_btn.clicked.connect(self._on_switch_gemini_clicked)
            row.addWidget(gem_btn, 1)

        cancel = QPushButton("CANCEL")
        cancel.setFixedHeight(30)
        cancel.setFont(QFont("Montserrat", 8))
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 4px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        cancel.clicked.connect(self.hide)
        row.addWidget(cancel, 1)
        btn_box.addLayout(row)

        self._lay.addLayout(btn_box)

    def _select_card(self, model_name: str) -> None:
        self._selected_model = model_name
        self._update_card_styles()

    def _update_card_styles(self) -> None:
        for m_name, btn in self._model_cards.items():
            is_sel = (m_name == self._selected_model)
            btn.setChecked(is_sel)
            if is_sel:
                btn.setStyleSheet("""
                    QPushButton {
                        background: #2a1c00; color: #ffffff;
                        border: 1px solid #ffd166; border-radius: 5px;
                        text-align: left; padding: 8px 12px; font-weight: bold;
                    }
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: {C.PANEL}; color: {C.TEXT};
                        border: 1px solid {C.BORDER}; border-radius: 5px;
                        text-align: left; padding: 8px 12px;
                    }}
                    QPushButton:hover {{ border-color: #f4b942; background: rgba(244, 185, 66, 0.08); }}
                """)
        if hasattr(self, "_note_lbl"):
            m_low = (self._selected_model or "").lower()
            if any(k in m_low for k in ("gemma", "phi-2", "tiny")):
                self._note_lbl.setText("⚡ Lightweight model (1B): Uses prompt-based tool calling for fast small tasks (opening/closing apps, songs, volume). For multi-step workflows & deep reasoning, choose qwen3:8b or qwen3.5:4b.")
                self._note_lbl.setStyleSheet("color: #f4b942; background: rgba(244, 185, 66, 0.1); border: 1px solid #f4b942; border-radius: 4px; padding: 6px 8px;")
                self._note_lbl.show()
            else:
                self._note_lbl.setText("✔ Tool-capable model: Supports full JARVIS computer control, opening apps, and system actions.")
                self._note_lbl.setStyleSheet("color: #50fa7b; background: rgba(80, 250, 123, 0.1); border: 1px solid #50fa7b; border-radius: 4px; padding: 6px 8px;")
                self._note_lbl.show()

    def _on_run_clicked(self) -> None:
        if self._selected_model:
            self.model_selected.emit(self._selected_model)
        self.hide()

    def _on_switch_gemini_clicked(self) -> None:
        self.switch_to_gemini.emit()
        self.hide()
