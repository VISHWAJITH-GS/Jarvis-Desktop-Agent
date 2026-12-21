"""
gui/notch_widgets.py — Reusable custom-painted PyQt6 widgets for JARVIS Notch Panel.

All colors come dynamically from gui.notch_theme.notch_palette() (derived from C).
No OpenGL, no hardcoded colors, safe on Qt main thread only.
"""

from __future__ import annotations

import math
import time
from collections import deque
from datetime import date, timedelta
from typing import Callable, Iterable, Optional

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QWidget,
)

from gui.notch_theme import get_notch_icon, notch_palette


class JarvisMarkButton(QPushButton):
    """Top-left JARVIS rounded tile drawing a mini Arc Reactor + live state dot."""

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._state_col = QColor(notch_palette().accent)
        self._dot_col = QColor(notch_palette().accent)
        self._dot_alpha = 1.0
        self._phase = 0.0
        self._muted = False
        sz = round(26 * self._sc)
        self.setFixedSize(sz, sz)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Open full JARVIS HUD")

    def set_voice_visual(self, dot_color: QColor, alpha: float = 1.0, phase: float = 0.0, muted: bool = False) -> None:
        new_rgba = dot_color.rgba()
        new_alpha = max(0.15, min(1.0, float(alpha)))
        new_phase = float(phase)
        new_muted = bool(muted)
        if (
            new_rgba == self._dot_col.rgba()
            and abs(new_alpha - self._dot_alpha) < 0.015
            and abs(new_phase - self._phase) < 0.025
            and new_muted == self._muted
        ):
            return
        self._dot_col = QColor(dot_color)
        self._dot_alpha = new_alpha
        self._phase = new_phase
        self._muted = new_muted
        if self.isVisible():
            self.update()

    def paintEvent(self, event) -> None:
        w, h = float(self.width()), float(self.height())
        if w <= 4 or h <= 4:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = notch_palette()
            sc = self._sc
            rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
            r = 7.5 * sc

            # Soft dark-tinted tile with accent rim
            tile_bg = QColor(pal.card_hover if self.underMouse() else pal.text)
            if self.underMouse():
                tile_bg = QColor(pal.accent_ghost)
                border_col = QColor(pal.accent)
            else:
                tile_bg = QColor(pal.card)
                border_col = QColor(pal.shell_border)

            p.setBrush(tile_bg)
            p.setPen(QPen(border_col, 1.1))
            p.drawRoundedRect(rect, r, r)

            cx, cy = w * 0.5, h * 0.5
            center = QPointF(cx, cy)

            # Subtle core glow driven by active voice state
            glow_r = 10.5 * sc
            grad = QRadialGradient(center, glow_r)
            c_glow = QColor(self._dot_col)
            c_glow.setAlpha(int(110 * self._dot_alpha))
            grad.setColorAt(0.0, c_glow)
            grad.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawEllipse(center, glow_r, glow_r)

            # Outer segmented arc-reactor ring
            outer_r = 8.2 * sc
            arc_rect = QRectF(cx - outer_r, cy - outer_r, 2 * outer_r, 2 * outer_r)
            p.setBrush(Qt.BrushStyle.NoBrush)
            ring_col = QColor(self._dot_col)
            ring_col.setAlpha(int(215 * self._dot_alpha))
            p.setPen(QPen(ring_col, 1.5 * sc, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            base_deg = int((self._phase * 22.0) % 360)
            for k in range(3):
                a0 = (base_deg + k * 120) * 16
                p.drawArc(arc_rect, a0, 72 * 16)

            # Inner reactor circle
            inner_r = 4.5 * sc
            p.setPen(QPen(QColor(pal.text), 1.1 * sc))
            p.drawEllipse(center, inner_r, inner_r)

            # Live pulsing state core dot
            dot_r = (2.5 + 0.5 * math.sin(self._phase * 3.0)) * sc
            core_col = QColor(self._dot_col)
            core_col.setAlpha(int(255 * self._dot_alpha))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(core_col)
            p.drawEllipse(center, dot_r, dot_r)

            if self._muted:
                p.setPen(QPen(QColor(pal.red), 1.5 * sc, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(cx - 5.5 * sc, cy + 5.5 * sc), QPointF(cx + 5.5 * sc, cy - 5.5 * sc))
        finally:
            if p.isActive():
                p.end()


class BatteryChip(QWidget):
    """Header chip showing battery percent, drawn battery cell, and charging bolt."""

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._percent: Optional[float] = None
        self._charging = False
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(round(62 * self._sc), round(22 * self._sc))

    def set_battery(self, percent: Optional[float], charging: bool = False) -> None:
        norm_pct = None if percent is None else max(0.0, min(100.0, float(percent)))
        norm_chg = bool(charging)
        if norm_pct == self._percent and norm_chg == self._charging:
            return
        self._percent = norm_pct
        self._charging = norm_chg
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = notch_palette()
            sc = self._sc
            h = float(self.height())
            w = float(self.width())

            txt = "AC" if self._percent is None else f"{self._percent:.0f}%"
            p.setFont(QFont("Montserrat", max(7, round(8.5 * sc)), QFont.Weight.DemiBold))
            p.setPen(pal.text)
            p.drawText(QRectF(0, 0, w - 26 * sc, h), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, txt)

            # Battery icon silhouette at right
            bw, bh = 18.0 * sc, 10.5 * sc
            bx = w - bw - 3.5 * sc
            by = (h - bh) * 0.5
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(pal.text_dim, 1.15 * sc))
            p.drawRoundedRect(QRectF(bx, by, bw, bh), 2.4 * sc, 2.4 * sc)
            # Battery terminal nub
            p.setBrush(pal.text_dim)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(QRectF(bx + bw + 1.0 * sc, by + 3.0 * sc, 1.8 * sc, bh - 6.0 * sc), 0.9 * sc, 0.9 * sc)

            pct = 1.0 if self._percent is None else (self._percent / 100.0)
            fill_w = max(2.0 * sc, (bw - 3.2 * sc) * pct)
            fill_col = pal.red if (self._percent is not None and self._percent < 20.0 and not self._charging) else pal.green
            p.setBrush(fill_col)
            p.drawRoundedRect(QRectF(bx + 1.6 * sc, by + 1.6 * sc, fill_w, bh - 3.2 * sc), 1.3 * sc, 1.3 * sc)

            if self._charging or self._percent is None:
                # Tiny white/dark lightning bolt centered over fill
                bolt_x = bx + bw * 0.5
                bolt_y = by + bh * 0.5
                bolt = (
                    QPointF(bolt_x + 0.6 * sc, bolt_y - 3.4 * sc),
                    QPointF(bolt_x - 2.0 * sc, bolt_y + 0.3 * sc),
                    QPointF(bolt_x + 0.0 * sc, bolt_y + 0.3 * sc),
                    QPointF(bolt_x - 0.8 * sc, bolt_y + 3.4 * sc),
                    QPointF(bolt_x + 2.0 * sc, bolt_y - 0.3 * sc),
                    QPointF(bolt_x + 0.0 * sc, bolt_y - 0.3 * sc),
                )
                p.setBrush(pal.pill_active_fg)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawPolygon(*bolt)
        finally:
            if p.isActive():
                p.end()


class RingGauge(QWidget):
    """Circular progress ring with centered value/subtitle and optional label below."""

    def __init__(
        self,
        label: str = "",
        initial: str = "--%",
        scale: float = 1.0,
        stroke_px: float = 4.2,
        sub_text: str = "",
        value_font_px: float = 9.0,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._label = label
        self._center_text = initial
        self._sub_text = sub_text
        self._fraction = 0.0
        self._sc = max(0.5, float(scale))
        self._stroke_px = stroke_px
        self._value_font_px = value_font_px
        self._accent_override: Optional[str] = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def set_value(
        self,
        fraction: float,
        center_text: str,
        label: Optional[str] = None,
        sub_text: Optional[str] = None,
        accent: Optional[str] = None,
    ) -> None:
        new_frac = max(0.0, min(1.0, float(fraction)))
        new_center = str(center_text)
        new_label = self._label if label is None else str(label)
        new_sub = self._sub_text if sub_text is None else str(sub_text)
        if (
            abs(new_frac - self._fraction) < 0.002
            and new_center == self._center_text
            and new_label == self._label
            and new_sub == self._sub_text
            and accent == self._accent_override
        ):
            return
        self._fraction = new_frac
        self._center_text = new_center
        self._label = new_label
        self._sub_text = new_sub
        self._accent_override = accent
        self.update()

    def text(self) -> str:
        return f"{self._label}\n{self._center_text}" if self._label else self._center_text

    def paintEvent(self, event) -> None:
        w, h = float(self.width()), float(self.height())
        if w <= 4 or h <= 4:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = notch_palette()
            sc = self._sc
            label_h = 15.0 * sc if self._label else 0.0
            pad = self._stroke_px * sc * 0.75 + 2.0 * sc
            avail = min(w - pad * 2.0, h - label_h - pad * 2.0)
            diameter = max(18.0 * sc, avail)
            cx = w * 0.5
            cy = (h - label_h) * 0.5
            r = diameter * 0.5
            arc_rect = QRectF(cx - r, cy - r, diameter, diameter)

            stroke = max(2.2, self._stroke_px * sc)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(pal.track, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawEllipse(arc_rect)

            if self._fraction > 0.004:
                arc_col = QColor(self._accent_override) if self._accent_override else QColor(pal.accent)
                p.setPen(QPen(arc_col, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                span_deg = -int(round(self._fraction * 360.0 * 16.0))
                p.drawArc(arc_rect, 90 * 16, span_deg)

            p.setPen(pal.text)
            p.setFont(QFont("Montserrat", max(6, round(self._value_font_px * sc)), QFont.Weight.Bold))
            if self._sub_text:
                main_rect = QRectF(arc_rect.left(), cy - 15.0 * sc, arc_rect.width(), 22.0 * sc)
                p.drawText(main_rect, Qt.AlignmentFlag.AlignCenter, self._center_text)
                p.setPen(pal.text_dim)
                p.setFont(QFont("Montserrat", max(6, round(8.2 * sc)), QFont.Weight.Normal))
                sub_rect = QRectF(arc_rect.left(), cy + 8.0 * sc, arc_rect.width(), 16.0 * sc)
                p.drawText(sub_rect, Qt.AlignmentFlag.AlignCenter, self._sub_text)
            else:
                p.drawText(arc_rect, Qt.AlignmentFlag.AlignCenter, self._center_text)

            if label_h > 0:
                p.setPen(pal.text_dim)
                p.setFont(QFont("Montserrat", max(6, round(7.2 * sc)), QFont.Weight.DemiBold))
                lbl_rect = QRectF(0.0, h - label_h, w, label_h)
                p.drawText(lbl_rect, Qt.AlignmentFlag.AlignCenter, self._label)
        finally:
            if p.isActive():
                p.end()


class MiniWeekBarChart(QWidget):
    """7-day vertical bar chart matching Home Screen Time card and Week view."""

    def __init__(self, scale: float = 1.0, show_labels: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._show_labels = show_labels
        self._bars: list[dict] = [{"label": d, "seconds": 0.0, "is_today": i == 6} for i, d in enumerate(("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"))]
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def set_data(self, week_items: list[dict]) -> None:
        if week_items:
            self._bars = list(week_items[-7:])
            self.update()

    def paintEvent(self, event) -> None:
        w, h = float(self.width()), float(self.height())
        if w <= 8 or h <= 8 or not self._bars:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = notch_palette()
            sc = self._sc
            n = len(self._bars)
            lbl_h = 14.0 * sc if self._show_labels else 0.0
            chart_h = max(8.0 * sc, h - lbl_h - 2.0 * sc)
            slot_w = w / n
            bar_w = max(4.0 * sc, min(slot_w * 0.48, 16.0 * sc if self._show_labels else 10.5 * sc))
            max_val = max([float(b.get("seconds", 0.0)) for b in self._bars] + [60.0])

            for i, item in enumerate(self._bars):
                val = max(0.0, float(item.get("seconds", 0.0)))
                ratio = max(0.18, min(1.0, val / max_val)) if val > 0 else 0.22
                bh = max(4.5 * sc, chart_h * ratio)
                bx = i * slot_w + (slot_w - bar_w) * 0.5
                by = chart_h - bh
                is_today = bool(item.get("is_today"))
                col = pal.accent if is_today else pal.track
                p.setBrush(col)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawRoundedRect(QRectF(bx, by, bar_w, bh), bar_w * 0.45, bar_w * 0.45)

                if self._show_labels:
                    p.setPen(pal.text if is_today else pal.text_dim)
                    p.setFont(QFont("Montserrat", max(6, round(7.0 * sc)), QFont.Weight.DemiBold if is_today else QFont.Weight.Normal))
                    lrect = QRectF(i * slot_w, chart_h + 2.0 * sc, slot_w, lbl_h)
                    p.drawText(lrect, Qt.AlignmentFlag.AlignCenter, str(item.get("label", ""))[:3])
        finally:
            if p.isActive():
                p.end()


class SparklineGraph(QWidget):
    """Smooth live sparkline curve with gradient fill under curve."""

    def __init__(self, max_points: int = 24, max_scale: float = 100.0, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._max_scale = float(max_scale)
        self._pts: deque[float] = deque([0.0] * 10, maxlen=max_points)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def push(self, value: float) -> None:
        self._pts.append(max(0.0, float(value)))
        self.update()

    def set_points(self, values: Iterable[float]) -> None:
        self._pts.clear()
        for v in values:
            self._pts.append(max(0.0, float(v)))
        while len(self._pts) < 4:
            self._pts.appendleft(0.0)
        self.update()

    def paintEvent(self, event) -> None:
        w, h = float(self.width()), float(self.height())
        if w <= 6 or h <= 6 or len(self._pts) < 2:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = notch_palette()
            sc = self._sc
            vals = list(self._pts)
            peak = max(self._max_scale, max(vals) * 1.15) if self._max_scale <= 0 else max(self._max_scale, max(vals))
            peak = max(1e-3, peak)

            pad_y = 2.0 * sc
            usable_h = max(4.0, h - pad_y * 2.0)
            n = len(vals)
            step_x = w / max(1, n - 1)

            line_path = QPainterPath()
            fill_path = QPainterPath()
            coords: list[QPointF] = []
            for i, v in enumerate(vals):
                px = i * step_x
                py = pad_y + usable_h * (1.0 - max(0.0, min(1.0, v / peak)))
                coords.append(QPointF(px, py))

            line_path.moveTo(coords[0])
            fill_path.moveTo(coords[0].x(), h)
            fill_path.lineTo(coords[0])
            for i in range(1, len(coords)):
                prev = coords[i - 1]
                cur = coords[i]
                mid_x = (prev.x() + cur.x()) * 0.5
                line_path.cubicTo(mid_x, prev.y(), mid_x, cur.y(), cur.x(), cur.y())
                fill_path.cubicTo(mid_x, prev.y(), mid_x, cur.y(), cur.x(), cur.y())
            fill_path.lineTo(coords[-1].x(), h)
            fill_path.closeSubpath()

            grad = QLinearGradient(0.0, 0.0, 0.0, h)
            top_col = QColor(pal.accent)
            top_col.setAlpha(68)
            bot_col = QColor(pal.accent)
            bot_col.setAlpha(0)
            grad.setColorAt(0.0, top_col)
            grad.setColorAt(1.0, bot_col)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawPath(fill_path)

            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(pal.accent, 1.7 * sc, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            p.drawPath(line_path)
        finally:
            if p.isActive():
                p.end()


class HorizontalProgressBar(QWidget):
    """Slim rounded progress bar using dynamic theme accent or green."""

    def __init__(self, scale: float = 1.0, use_green: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._fraction = 0.0
        self._use_green = use_green
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(round(7 * self._sc))

    def set_value(self, fraction: float, use_green: Optional[bool] = None) -> None:
        new_frac = max(0.0, min(1.0, float(fraction)))
        new_green = self._use_green if use_green is None else bool(use_green)
        if abs(new_frac - self._fraction) < 0.003 and new_green == self._use_green:
            return
        self._fraction = new_frac
        self._use_green = new_green
        self.update()

    def paintEvent(self, event) -> None:
        w, h = float(self.width()), float(self.height())
        if w <= 4 or h <= 2:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = notch_palette()
            r = h * 0.5
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(pal.track)
            p.drawRoundedRect(QRectF(0.0, 0.0, w, h), r, r)
            if self._fraction > 0.005:
                fw = max(h, w * self._fraction)
                p.setBrush(pal.green if self._use_green else pal.accent)
                p.drawRoundedRect(QRectF(0.0, 0.0, fw, h), r, r)
        finally:
            if p.isActive():
                p.end()


class SegmentedPill(QWidget):
    """Rounded segmented switcher matching Calendar (Agenda|Month|Reminders) & Screen Time (Apps|Week)."""

    changed = pyqtSignal(str)

    def __init__(self, items: list[tuple[str, str]], scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._items = items
        self._current = items[0][0] if items else ""
        self._btns: dict[str, QPushButton] = {}
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(round(3 * self._sc), round(2 * self._sc), round(3 * self._sc), round(2 * self._sc))
        lay.setSpacing(round(2 * self._sc))

        for key, label in items:
            b = QPushButton(label)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(round(22 * self._sc))
            b.setFont(QFont("Montserrat", max(7, round(8.0 * self._sc)), QFont.Weight.DemiBold))
            b.clicked.connect(lambda _=False, k=key: self.set_current(k, emit_signal=True))
            self._btns[key] = b
            lay.addWidget(b)

        self.setFixedHeight(round(28 * self._sc))
        self.retheme()

    def current(self) -> str:
        return self._current

    def set_current(self, key: str, emit_signal: bool = False) -> None:
        if key not in self._btns or key == self._current:
            if emit_signal and key == self._current:
                return
            if key not in self._btns:
                return
        self._current = key
        self.retheme()
        if emit_signal:
            self.changed.emit(key)

    def retheme(self) -> None:
        pal = notch_palette()
        rad = round(13 * self._sc)
        self.setStyleSheet(
            f"SegmentedPill {{ background: {pal.pill_bg_css}; border: 1px solid {pal.card_border_css}; border-radius: {rad}px; }}"
        )
        btn_rad = round(11 * self._sc)
        for key, b in self._btns.items():
            active = key == self._current
            if active:
                b.setStyleSheet(
                    f"QPushButton {{ background: {pal.pill_active_css}; color: {pal.pill_active_fg_hex}; "
                    f"border: none; border-radius: {btn_rad}px; padding: 0 {round(12 * self._sc)}px; }}"
                )
            else:
                b.setStyleSheet(
                    f"QPushButton {{ background: transparent; color: {pal.text_dim_hex}; "
                    f"border: none; border-radius: {btn_rad}px; padding: 0 {round(12 * self._sc)}px; }}"
                    f"QPushButton:hover {{ color: {pal.text_hex}; }}"
                )


class DockBar(QWidget):
    """Bottom capsule dock with icon tabs + vertical divider + '+' button."""

    tab_clicked = pyqtSignal(str)
    plus_clicked = pyqtSignal()
    shutdown_clicked = pyqtSignal()

    TAB_META = {
        "home": ("home", "Home"),
        "system": ("system", "System"),
        "notes": ("note", "Notes"),
        "timers": ("timers", "Timers"),
        "calendar": ("calendar", "Calendar"),
        "clock": ("clock", "Clock"),
        "links": ("links", "Links"),
        "screen_time": ("screen_time", "Screen Time"),
        "media": ("media", "Media"),
    }

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._tabs: list[str] = list(self.TAB_META.keys())
        self._active = "home"
        self._btns: dict[str, QPushButton] = {}
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(round(40 * self._sc))

        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(round(8 * self._sc), round(4 * self._sc), round(8 * self._sc), round(4 * self._sc))
        self._lay.setSpacing(round(6 * self._sc))
        self._lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._plus_btn = QPushButton()
        self._plus_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._plus_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._plus_btn.setToolTip("Customize / add dock tabs")
        self._plus_btn.clicked.connect(self.plus_clicked.emit)

        self._shutdown_btn = QPushButton()
        self._shutdown_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._shutdown_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._shutdown_btn.setToolTip("Shutdown JARVIS")
        self._shutdown_btn.clicked.connect(self.shutdown_clicked.emit)

        self._div = QFrame()
        self._div.setFixedWidth(1)
        self._div.setFixedHeight(round(20 * self._sc))

        self.set_tabs(self._tabs, self._active)

    def set_tabs(self, tabs: list[str], active: Optional[str] = None) -> None:
        self._tabs = [t for t in tabs if t in self.TAB_META] or ["home"]
        if active and active in self._tabs:
            self._active = active
        elif self._active not in self._tabs:
            self._active = self._tabs[0]

        while self._lay.count():
            item = self._lay.takeAt(0)
            w = item.widget()
            if w and w not in (self._plus_btn, self._shutdown_btn, self._div):
                w.deleteLater()
        self._btns.clear()

        sc = self._sc
        bsz = round(31 * sc)
        for tid in self._tabs:
            _, title = self.TAB_META[tid]
            b = QPushButton()
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(title)
            b.setFixedSize(bsz, bsz)
            b.clicked.connect(lambda _=False, tab=tid: self.tab_clicked.emit(tab))
            self._btns[tid] = b
            self._lay.addWidget(b)

        self._lay.addWidget(self._div)
        self._plus_btn.setFixedSize(bsz, bsz)
        self._lay.addWidget(self._plus_btn)
        self._shutdown_btn.setFixedSize(bsz, bsz)
        self._lay.addWidget(self._shutdown_btn)
        self._last_pal_sig: tuple | None = None
        self.retheme()

    def _style_tab_btn(self, tid: str, b: QPushButton, pal, isz: int, pill_r: int) -> None:
        icon_name, _ = self.TAB_META[tid]
        active = tid == self._active
        fg = pal.pill_active_fg_hex if active else pal.text_dim_hex
        b.setIcon(get_notch_icon(icon_name, fg, size=isz, stroke=2.0 if active else 1.75))
        b.setIconSize(QSize(isz, isz))
        if active:
            b.setStyleSheet(
                f"QPushButton {{ background: {pal.pill_active_css}; border: none; border-radius: {pill_r}px; }}"
            )
        else:
            b.setStyleSheet(
                f"QPushButton {{ background: transparent; border: none; border-radius: {pill_r}px; }}"
                f"QPushButton:hover {{ background: {pal.card_hover_css}; }}"
            )

    def set_active(self, tab_id: str) -> None:
        if tab_id not in self._btns or tab_id == self._active:
            return
        prev = self._active
        self._active = tab_id
        pal = notch_palette()
        pal_sig = (pal.accent_hex, pal.text_dim_hex, pal.card_hover_css, pal.pill_active_fg_hex, pal.red_hex)
        if self._last_pal_sig != pal_sig:
            self.retheme()
            return
        isz = round(16 * self._sc)
        pill_r = round(10 * self._sc)
        if prev in self._btns:
            self._style_tab_btn(prev, self._btns[prev], pal, isz, pill_r)
        self._style_tab_btn(tab_id, self._btns[tab_id], pal, isz, pill_r)

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        isz = round(16 * sc)
        pill_r = round(10 * sc)
        self._last_pal_sig = (pal.accent_hex, pal.text_dim_hex, pal.card_hover_css, pal.pill_active_fg_hex, pal.red_hex)
        for tid, b in self._btns.items():
            self._style_tab_btn(tid, b, pal, isz, pill_r)

        self._div.setStyleSheet(f"background: {pal.divider_css}; border: none;")
        self._plus_btn.setIcon(get_notch_icon("plus", pal.text_dim_hex, size=isz, stroke=1.9))
        self._plus_btn.setIconSize(QSize(isz, isz))
        self._plus_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; border-radius: {pill_r}px; }}"
            f"QPushButton:hover {{ background: {pal.card_hover_css}; }}"
        )
        self._shutdown_btn.setIcon(get_notch_icon("power", pal.red_hex, size=isz, stroke=2.0))
        self._shutdown_btn.setIconSize(QSize(isz, isz))
        self._shutdown_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; border-radius: {pill_r}px; }}"
            f"QPushButton:hover {{ background: rgba(255, 68, 68, 45); }}"
        )
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = notch_palette()
            r = round(16 * self._sc)
            p.setBrush(pal.dock_bg)
            p.setPen(QPen(pal.card_border, 1.0))
            p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0), r, r)
        finally:
            if p.isActive():
                p.end()


class DayStripWidget(QWidget):
    """7-day calendar strip matching Calendar.png with date circles and event dots."""

    day_selected = pyqtSignal(object)  # datetime.date

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._selected = date.today()
        self._week_start = self._selected - timedelta(days=(self._selected.weekday() + 1) % 7)
        self._counts: dict[str, int] = {}
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(round(56 * self._sc))

    def set_state(self, selected_day: date, counts: dict[str, int]) -> None:
        self._selected = selected_day
        self._week_start = selected_day - timedelta(days=(selected_day.weekday() + 1) % 7)
        self._counts = dict(counts)
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.width() > 0:
            idx = max(0, min(6, int(event.position().x() / (self.width() / 7.0))))
            self.day_selected.emit(self._week_start + timedelta(days=idx))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        w, h = float(self.width()), float(self.height())
        if w <= 14 or h <= 14:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = notch_palette()
            sc = self._sc
            col_w = w / 7.0
            today = date.today()

            for i in range(7):
                d = self._week_start + timedelta(days=i)
                x0 = i * col_w
                cx = x0 + col_w * 0.5
                is_sel = d == self._selected
                is_today = d == today

                if is_sel:
                    tile = QRectF(x0 + 4.0 * sc, 1.0 * sc, col_w - 8.0 * sc, h - 2.0 * sc)
                    p.setBrush(pal.card_hover)
                    p.setPen(QPen(pal.card_border, 1.0))
                    p.drawRoundedRect(tile, 10.0 * sc, 10.0 * sc)

                # Day name
                p.setPen(pal.text if is_sel else pal.text_dim)
                p.setFont(QFont("Montserrat", max(6, round(7.2 * sc)), QFont.Weight.DemiBold if is_sel else QFont.Weight.Normal))
                p.drawText(QRectF(x0, 4.0 * sc, col_w, 13.0 * sc), Qt.AlignmentFlag.AlignCenter, d.strftime("%a"))

                # Date number circle
                cy = 28.0 * sc
                cr = 10.5 * sc
                if is_sel:
                    p.setBrush(pal.pill_active)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawEllipse(QPointF(cx, cy), cr, cr)
                    p.setPen(pal.pill_active_fg)
                elif is_today:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(pal.accent, 1.2 * sc))
                    p.drawEllipse(QPointF(cx, cy), cr, cr)
                    p.setPen(pal.accent)
                else:
                    p.setPen(pal.text_med)

                p.setFont(QFont("Montserrat", max(7, round(8.5 * sc)), QFont.Weight.Bold if (is_sel or is_today) else QFont.Weight.Medium))
                p.drawText(QRectF(cx - cr, cy - cr, 2 * cr, 2 * cr), Qt.AlignmentFlag.AlignCenter, str(d.day))

                # Event dots below
                cnt = min(3, int(self._counts.get(d.isoformat(), 0)))
                if cnt > 0:
                    dot_y = h - 7.0 * sc
                    dot_r = 1.9 * sc
                    gap = 5.2 * sc
                    start_x = cx - ((cnt - 1) * gap) * 0.5
                    p.setPen(Qt.PenStyle.NoPen)
                    for k in range(cnt):
                        p.setBrush(pal.accent if k == 0 else pal.text_dim)
                        p.drawEllipse(QPointF(start_x + k * gap, dot_y), dot_r, dot_r)
        finally:
            if p.isActive():
                p.end()


class MonthGridWidget(QWidget):
    """Compact 7x6 month calendar grid with selected date circle and event dots."""

    day_selected = pyqtSignal(object)  # datetime.date

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._month_date = date.today().replace(day=1)
        self._selected = date.today()
        self._counts: dict[str, int] = {}
        self._cells: list[date] = []
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_state(self, month_date: date, selected_day: date, counts: dict[str, int]) -> None:
        self._month_date = month_date.replace(day=1)
        self._selected = selected_day
        self._counts = dict(counts)
        first = self._month_date
        offset = (first.weekday() + 1) % 7  # Sunday start
        start = first - timedelta(days=offset)
        self._cells = [start + timedelta(days=i) for i in range(42)]
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and len(self._cells) == 42:
            sc = self._sc
            hdr_h = 16.0 * sc
            if event.position().y() >= hdr_h and self.width() > 0 and self.height() > hdr_h:
                col = max(0, min(6, int(event.position().x() / (self.width() / 7.0))))
                row = max(0, min(5, int((event.position().y() - hdr_h) / ((self.height() - hdr_h) / 6.0))))
                self.day_selected.emit(self._cells[row * 7 + col])
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        w, h = float(self.width()), float(self.height())
        if w <= 20 or h <= 20 or len(self._cells) != 42:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = notch_palette()
            sc = self._sc
            hdr_h = 16.0 * sc
            col_w = w / 7.0
            row_h = (h - hdr_h) / 6.0
            today = date.today()

            p.setFont(QFont("Montserrat", max(6, round(7.0 * sc)), QFont.Weight.DemiBold))
            p.setPen(pal.text_dim)
            for i, nm in enumerate(("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")):
                p.drawText(QRectF(i * col_w, 0.0, col_w, hdr_h), Qt.AlignmentFlag.AlignCenter, nm)

            for idx, d in enumerate(self._cells):
                r = idx // 7
                c = idx % 7
                cx = c * col_w + col_w * 0.5
                cy = hdr_h + r * row_h + row_h * 0.45
                cr = min(col_w, row_h) * 0.36
                in_month = d.month == self._month_date.month
                is_sel = d == self._selected
                is_today = d == today

                if is_sel:
                    p.setBrush(pal.pill_active)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.drawEllipse(QPointF(cx, cy), cr, cr)
                    p.setPen(pal.pill_active_fg)
                elif is_today:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(pal.accent, 1.1 * sc))
                    p.drawEllipse(QPointF(cx, cy), cr, cr)
                    p.setPen(pal.accent)
                else:
                    col = QColor(pal.text if in_month else pal.text_dim)
                    if not in_month:
                        col.setAlpha(95)
                    p.setPen(col)

                p.setFont(QFont("Montserrat", max(6, round(7.6 * sc)), QFont.Weight.Bold if is_sel else QFont.Weight.Normal))
                p.drawText(QRectF(cx - cr, cy - cr, 2 * cr, 2 * cr), Qt.AlignmentFlag.AlignCenter, str(d.day))

                cnt = min(2, int(self._counts.get(d.isoformat(), 0)))
                if cnt > 0:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(pal.accent)
                    p.drawEllipse(QPointF(cx, cy + cr + 2.3 * sc), 1.5 * sc, 1.5 * sc)
        finally:
            if p.isActive():
                p.end()
