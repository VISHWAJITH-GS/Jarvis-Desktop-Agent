"""
gui/telemetry_widgets.py - Modern Glassmorphic PyQt6 Telemetry Components for JARVIS

Redesigned Telemetry Dashboard:
1. StatCard: Glassmorphism dark card container (rgba(255,255,255,0.04), 14-16px radius, subtle border & glow).
2. RadialGauge: Custom QPainter circular gauge with smooth load-based color interpolation,
   glowing arc, easing QPropertyAnimation, bold centered %, and detail text.
3. DriveBar: Slim progress bar for storage partitions with free space text and load coloring.
4. BatteryWidget: Proportional battery-shaped icon with neon charging bolt and AC/battery chips.
5. SystemVitalsWidget: Responsive grid card housing CPU, RAM, GPU, VRAM radial gauges, storage, and battery.
6. GlowLineChart / RollingLoadChartWidget: Visual centerpiece 60-second line chart with Catmull-Rom
   spline smoothing, glowing multi-series lines (CPU, Memory, GPU), vertical fading gradient fill,
   faint gridlines, latest glowing dots with values, and interactive hover crosshair & tooltip.
7. ProcessTable / ProcessRadarWidget: Clean table of top consumers (no radar), inline RAM & CPU magnitude
   bars, sortable by RAM/CPU descending, instance grouping, monospace numbers, and zero-flicker in-place updates.
8. SpeedStat / NetLinkWaveformWidget: Two large stat blocks for Download (↓) and Upload (↑) with big bold
   numbers, auto-scaled units, arrow icons, connection name, and high-activity color pulse (no graph).
9. ActionsHistoryWidget: Compact glass list with success/fail icon, action description, and duration chip.
10. MasterTelemetryPanel: Unified command-center layout combining System Vitals, Load Line Chart,
    Processes table, Internet speed stats, and Actions history with responsive scaling.
"""

from __future__ import annotations

import collections
import datetime
import math
import time
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import (
    QEasingCurve,
    QModelIndex,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from gui.theme import C
from gui.base import keena_font
from core.telemetry_service import TelemetryEventBus, get_event_bus


# ─────────────────────────────────────────────────────────────────────────────
# Design System, Palette & Temperature Thresholds (JARVIS Red Identity)
# ─────────────────────────────────────────────────────────────────────────────

BG_COLOR = "#0a0508"
CARD_BG = "rgba(255, 255, 255, 0.03)"
CARD_BORDER = "rgba(255, 40, 70, 0.35)"
CARD_BORDER_COLOR = QColor(255, 40, 70, 90)
CARD_BG_COLOR = QColor(20, 8, 12, 220)
CARD_RADIUS = 14

# Brand Red Palette
ACCENT_RED_BRAND = QColor("#ff2d55")   # Primary brand red
ACCENT_RED_DARK = QColor("#7f1d2d")    # Dark red for gradients
ACCENT_YELLOW = QColor("#fbbf24")      # Memory chart series & WARM state
ACCENT_BLUE = QColor("#3b82f6")        # GPU chart series
ACCENT_GREEN = QColor("#22c55e")       # COOL temperature & success
ACCENT_RED = QColor("#ef4444")         # HOT temperature & critical warning

TEXT_PRIMARY = "#f8fafc"
TEXT_MUTED = "#ff2d55"
TEXT_DIM = "#c48b97"

# Editable temperature thresholds (°C) with hysteresis (°C)
TEMP_THRESHOLDS: Dict[str, Any] = {
    "cpu": {"warm": 60.0, "hot": 80.0, "hysteresis": 2.0},
    "gpu": {"warm": 60.0, "hot": 78.0, "hysteresis": 2.0},
    "colors": {
        "cool": QColor("#22c55e"),
        "warm": QColor("#fbbf24"),
        "hot": QColor("#ef4444"),
    },
}


def sans_font(px_size: float | int, bold: bool = False, letter_spacing: float = 0.0) -> QFont:
    """Clean geometric sans font using exact pixel sizes (minimum 12 px)."""
    f = QFont("Segoe UI")
    f.setPixelSize(max(12, int(round(px_size))))
    f.setBold(bold)
    if letter_spacing > 0.0:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, letter_spacing)
    return f


def mono_font(px_size: float | int, bold: bool = False) -> QFont:
    """Clean monospace font using exact pixel sizes (minimum 12 px)."""
    f = QFont("Consolas")
    f.setPixelSize(max(12, int(round(px_size))))
    f.setBold(bold)
    return f


def load_color(pct: float) -> QColor:
    """
    Smoothly interpolate across JARVIS red gradient based on load percentage:
      0% -> Dark Red (#7f1d2d)
      100% -> Bright Red (#ff2d55)
    """
    t = max(0.0, min(1.0, float(pct) / 100.0))
    r = int(ACCENT_RED_DARK.red() + t * (ACCENT_RED_BRAND.red() - ACCENT_RED_DARK.red()))
    g = int(ACCENT_RED_DARK.green() + t * (ACCENT_RED_BRAND.green() - ACCENT_RED_DARK.green()))
    b = int(ACCENT_RED_DARK.blue() + t * (ACCENT_RED_BRAND.blue() - ACCENT_RED_DARK.blue()))
    return QColor(r, g, b)


# ─────────────────────────────────────────────────────────────────────────────
# 1. Base Glassmorphic Container: StatCard
# ─────────────────────────────────────────────────────────────────────────────

class StatCard(QFrame):
    """
    Dark glassmorphic container with JARVIS red border.
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setStyleSheet(f"""
            QFrame {{
                background-color: {CARD_BG};
                border: 1px solid {CARD_BORDER};
                border-radius: {CARD_RADIUS}px;
            }}
        """)


# ─────────────────────────────────────────────────────────────────────────────
# 2. Circular Radial Gauge Widget
# ─────────────────────────────────────────────────────────────────────────────

class RadialGauge(QWidget):
    """
    Circular (radial) gauge with smooth QPainter rendering:
    - Large bold percentage in the center (30 px)
    - Uppercase title at the top (15 px bold)
    - Sub-label underneath (14 px: MHz, GB)
    - Temperature readout (20 px bold) + COOL/WARM/HOT chip (12 px) on CPU & GPU cards
    - Smooth QPropertyAnimation for both value arc and temperature-driven card color
    """

    def __init__(
        self,
        title: str = "METRIC",
        sub_text: str = "--",
        parent: Optional[QWidget] = None,
        show_temp_chip: bool = False,
        temp_role: Optional[str] = None,
    ):
        super().__init__(parent)
        self._title = title.upper()
        self._sub_text = sub_text
        self._target_value = 0.0
        self._anim_value = 0.0
        self._is_na = False
        self._show_temp_chip = show_temp_chip
        self._temp_role = temp_role or (title.lower() if title.lower() in ("cpu", "gpu") and show_temp_chip else None)
        self._temp_c = -1.0
        self._temp_state = "neutral"  # "neutral" | "cool" | "warm" | "hot"
        self._mini_bars: List[float] = []

        self._card_color = QColor(ACCENT_RED_BRAND)
        self.setMinimumSize(155, 225 if show_temp_chip else 185)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setStyleSheet("background: transparent;")

        # Property animation for smooth value transitions
        self._anim = QPropertyAnimation(self, b"animated_value", self)
        self._anim.setDuration(350)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        # Property animation for smooth temperature card color transitions
        self._color_anim = QPropertyAnimation(self, b"card_color", self)
        self._color_anim.setDuration(450)
        self._color_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    @pyqtProperty(float)
    def animated_value(self) -> float:
        return self._anim_value

    @animated_value.setter
    def animated_value(self, val: float):
        self._anim_value = max(0.0, min(100.0, float(val)))
        self.update()

    @pyqtProperty(QColor)
    def card_color(self) -> QColor:
        return self._card_color

    @card_color.setter
    def card_color(self, col: QColor):
        self._card_color = QColor(col)
        if hasattr(self, "_glow_fx") and self._glow_fx is not None:
            self._glow_fx.setColor(QColor(self._card_color.red(), self._card_color.green(), self._card_color.blue(), 80))
        self.update()

    def set_value(self, val: float, sub_text: Optional[str] = None, is_na: bool = False):
        self._is_na = is_na
        if sub_text is not None:
            self._sub_text = sub_text

        if is_na or val < 0:
            self._is_na = True
            self._target_value = 0.0
            self._anim.stop()
            self._anim_value = 0.0
            self.update()
            return

        self._is_na = False
        new_target = max(0.0, min(100.0, float(val)))
        if abs(new_target - self._target_value) > 0.1:
            self._target_value = new_target
            self._anim.stop()
            self._anim.setStartValue(self._anim_value)
            self._anim.setEndValue(self._target_value)
            self._anim.start()
        else:
            self.update()

    def _resolve_temp_state(self, temp_c: float) -> str:
        if temp_c < 0 or self._temp_role not in TEMP_THRESHOLDS:
            return "neutral"
        cfg = TEMP_THRESHOLDS[self._temp_role]
        warm_t = float(cfg["warm"])
        hot_t = float(cfg["hot"])
        hyst = float(cfg.get("hysteresis", 2.0))
        cur = self._temp_state

        if cur == "hot":
            if temp_c < (hot_t - hyst):
                return "cool" if temp_c < (warm_t - hyst) else "warm"
            return "hot"
        elif cur == "warm":
            if temp_c >= hot_t:
                return "hot"
            if temp_c < (warm_t - hyst):
                return "cool"
            return "warm"
        else:  # "cool" or "neutral"
            if temp_c >= hot_t:
                return "hot"
            if temp_c >= warm_t:
                return "warm"
            return "cool"

    def set_temp(self, temp_c: float):
        self._temp_c = float(temp_c)
        new_state = self._resolve_temp_state(self._temp_c)
        if new_state != self._temp_state:
            self._temp_state = new_state
            if new_state in TEMP_THRESHOLDS["colors"]:
                target_col = QColor(TEMP_THRESHOLDS["colors"][new_state])
            else:
                target_col = QColor(ACCENT_RED_BRAND)
            self._color_anim.stop()
            self._color_anim.setStartValue(self._card_color)
            self._color_anim.setEndValue(target_col)
            self._color_anim.start()
        else:
            self.update()

    def set_mini_bars(self, bars: List[float]):
        self._mini_bars = list(bars)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w = self.width()
        h = self.height()

        # Card background & border (temperature-driven on CPU/GPU, neutral red on RAM/VRAM)
        card_rect = QRectF(0, 0, w, h)
        is_temp_active = self._show_temp_chip and self._temp_state in ("cool", "warm", "hot")
        if is_temp_active:
            c = self._card_color
            # Blend ~10% of state color into dark base (#0a0508)
            bg_col = QColor(
                int(10 * 0.90 + c.red() * 0.10),
                int(5 * 0.90 + c.green() * 0.10),
                int(8 * 0.90 + c.blue() * 0.10),
                235,
            )
            border_pen = QPen(c, 1.5)
            title_col = c
        else:
            bg_col = CARD_BG_COLOR
            border_pen = QPen(CARD_BORDER_COLOR, 1.0)
            title_col = ACCENT_RED_BRAND

        painter.setBrush(QBrush(bg_col))
        painter.setPen(border_pen)
        painter.drawRoundedRect(card_rect.adjusted(1.0, 1.0, -1.0, -1.0), CARD_RADIUS, CARD_RADIUS)

        # 1. Gauge Title (15 px bold)
        painter.setFont(sans_font(15, bold=True, letter_spacing=1.2))
        painter.setPen(title_col)
        painter.drawText(QRectF(12, 12, w - 24, 20), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, self._title)

        # 2. Radial Arc Dimensions
        cx = w / 2.0
        cy = 82.0
        radius = min(46.0, (w - 36) / 2.0)
        track_width = 6.5
        arc_rect = QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0)

        start_angle = 210 * 16
        total_span = -240 * 16

        # Background track arc
        track_pen = QPen(QColor(255, 255, 255, 20), track_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        painter.setPen(track_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(arc_rect, start_angle, total_span)

        if not self._is_na and self._anim_value > 0.0:
            val_col = self._card_color if is_temp_active else load_color(self._anim_value)
            value_span = int(total_span * (self._anim_value / 100.0))

            # Soft glow under-arc
            glow_col = QColor(val_col.red(), val_col.green(), val_col.blue(), 45)
            glow_pen = QPen(glow_col, track_width + 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(glow_pen)
            painter.drawArc(arc_rect, start_angle, value_span)

            # Crisp foreground arc
            val_pen = QPen(val_col, track_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            painter.setPen(val_pen)
            painter.drawArc(arc_rect, start_angle, value_span)

        # 3. Big Value Text in Center (30 px bold)
        painter.setFont(mono_font(30, bold=True))
        if self._is_na:
            painter.setPen(QColor(TEXT_DIM))
            val_text = "N/A"
        else:
            painter.setPen(QColor(TEXT_PRIMARY))
            val_text = f"{int(round(self._anim_value))}%"
        painter.drawText(QRectF(cx - 54, cy - 20, 108, 40), Qt.AlignmentFlag.AlignCenter, val_text)

        # 4. Detail Sub-Text underneath center (14 px)
        painter.setFont(sans_font(14, bold=False))
        painter.setPen(QColor(TEXT_DIM))
        sub_y = cy + radius - 2.0
        painter.drawText(QRectF(8, sub_y, w - 16, 20), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, self._sub_text)

        # 5. Temperature Readout (20 px bold) + State Chip (12 px) on CPU & GPU
        bottom_y = sub_y + 24.0
        if self._show_temp_chip:
            if self._temp_c > 0:
                temp_str = f"{int(round(self._temp_c))} °C"
                c_col = self._card_color if is_temp_active else ACCENT_RED_BRAND
                c_lbl = self._temp_state.upper() if self._temp_state in ("cool", "warm", "hot") else "TEMP"
            else:
                temp_str = "N/A"
                c_col = ACCENT_RED_BRAND
                c_lbl = "NO SENSOR"

            painter.setFont(mono_font(20, bold=True))
            painter.setPen(QColor(TEXT_PRIMARY) if self._temp_c > 0 else QColor(TEXT_DIM))
            painter.drawText(QRectF(8, bottom_y, w - 16, 24), Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, temp_str)

            # State chip below temperature
            chip_y = bottom_y + 26.0
            painter.setFont(sans_font(12, bold=True))
            pill_w = 82 if self._temp_c > 0 else 96
            pill_h = 20
            pill_x = cx - (pill_w / 2.0)
            pill_rect = QRectF(pill_x, chip_y, pill_w, pill_h)
            painter.setBrush(QBrush(QColor(c_col.red(), c_col.green(), c_col.blue(), 32)))
            painter.setPen(QPen(QColor(c_col.red(), c_col.green(), c_col.blue(), 130), 1))
            painter.drawRoundedRect(pill_rect, 4, 4)
            painter.setPen(c_col)
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, c_lbl)


# ─────────────────────────────────────────────────────────────────────────────
# 3. Storage Drive Bar Widget
# ─────────────────────────────────────────────────────────────────────────────

class DriveBar(QWidget):
    """
    Slim horizontal progress bar for storage drives with JARVIS red gradient,
    mount label on the left (14 px), and free space formatted on the right (14 px).
    """

    def __init__(self, mount_label: str = "C:", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._mount = mount_label
        self._free_str = "-- GB free"
        self._pct = 0.0
        self.setFixedHeight(34)
        self.setStyleSheet("background: transparent;")

    def set_data(self, mount_label: str, pct: float, free_str: str):
        self._mount = mount_label
        self._pct = max(0.0, min(100.0, float(pct)))
        self._free_str = free_str
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w = self.width()

        # Labels row: Left Drive name, Right free space (14 px)
        painter.setFont(sans_font(14, bold=True))
        painter.setPen(QColor(TEXT_PRIMARY))
        painter.drawText(QRectF(0, 0, w * 0.45, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"DRIVE {self._mount}")

        painter.setFont(mono_font(14))
        painter.setPen(QColor(TEXT_DIM))
        painter.drawText(QRectF(0, 0, w, 20), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{self._free_str} ({int(self._pct)}%)")

        # Slim progress track
        bar_y = 24.0
        bar_h = 6.0
        bar_w = float(w)

        # Track background
        painter.setBrush(QBrush(QColor(255, 45, 85, 25)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(0, bar_y, bar_w, bar_h), 3.0, 3.0)

        # Filled progress chunk with red gradient
        if self._pct > 0.0:
            fill_w = max(6.0, (self._pct / 100.0) * bar_w)
            grad = QLinearGradient(0, 0, fill_w, 0)
            grad.setColorAt(0.0, ACCENT_RED_DARK)
            grad.setColorAt(1.0, ACCENT_RED_BRAND)
            painter.setBrush(QBrush(grad))
            painter.drawRoundedRect(QRectF(0, bar_y, fill_w, bar_h), 3.0, 3.0)


# ─────────────────────────────────────────────────────────────────────────────
# 4. Battery / Power State Widget
# ─────────────────────────────────────────────────────────────────────────────

class BatteryWidget(QWidget):
    """
    Battery-shaped icon that fills proportionally, with a lightning bolt
    when plugged in, 22 px bold percentage, and 13 px AC/battery status chip.
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._pct = 100.0
        self._plugged = True
        self._is_na = False
        self.setFixedHeight(40)
        self.setStyleSheet("background: transparent;")

    def set_battery(self, pct: Optional[float], plugged: Optional[bool]):
        if pct is None:
            self._is_na = True
            self._pct = 0.0
            self._plugged = True
        else:
            self._is_na = False
            self._pct = max(0.0, min(100.0, float(pct)))
            self._plugged = bool(plugged)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        # 1. Proportional Battery Icon
        b_x = 0.0
        b_y = 8.0
        b_w = 34.0
        b_h = 20.0

        # Battery outer casing
        painter.setPen(QPen(QColor(255, 45, 85, 130), 1.4))
        painter.setBrush(QBrush(QColor(20, 8, 12, 200)))
        painter.drawRoundedRect(QRectF(b_x, b_y, b_w, b_h), 3.5, 3.5)

        # Battery positive terminal bump
        painter.setBrush(QBrush(QColor(255, 45, 85, 130)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(b_x + b_w + 1.5, b_y + 6.0, 3.0, 8.0), 1, 1)

        # Fill level inside battery
        if not self._is_na and self._pct > 0.0:
            inner_w = (b_w - 4.0) * (self._pct / 100.0)
            bcol = ACCENT_RED_BRAND if self._plugged else (ACCENT_YELLOW if self._pct > 20 else ACCENT_RED)
            painter.setBrush(QBrush(bcol))
            painter.drawRoundedRect(QRectF(b_x + 2.0, b_y + 2.0, inner_w, b_h - 4.0), 2.0, 2.0)

        # Lightning bolt when plugged in
        if self._plugged:
            bolt_path = QPainterPath()
            lx = b_x + (b_w / 2.0)
            ly = b_y + 3.0
            bolt_path.moveTo(lx + 1.5, ly)
            bolt_path.lineTo(lx - 3.5, ly + 7.5)
            bolt_path.lineTo(lx, ly + 7.5)
            bolt_path.lineTo(lx - 1.5, ly + 14.0)
            bolt_path.lineTo(lx + 3.5, ly + 6.5)
            bolt_path.lineTo(lx, ly + 6.5)
            bolt_path.closeSubpath()
            painter.setBrush(QBrush(QColor("#ffffff")))
            painter.setPen(QPen(QColor("#000000"), 0.5))
            painter.drawPath(bolt_path)

        # 2. Battery Percentage (22 px bold)
        painter.setFont(mono_font(22, bold=True))
        painter.setPen(QColor(TEXT_PRIMARY))
        pct_text = "N/A" if self._is_na else f"{int(self._pct)}%"
        painter.drawText(QRectF(46, 2, 68, 34), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, pct_text)

        # 3. Status chip (13 px bold)
        chip_x = 118
        chip_w = 104
        chip_h = 24
        chip_rect = QRectF(chip_x, 7, chip_w, chip_h)
        if self._plugged:
            c_text = "AC POWER"
            c_col = ACCENT_RED_BRAND
        else:
            c_text = "ON BATTERY"
            c_col = ACCENT_YELLOW

        painter.setBrush(QBrush(QColor(c_col.red(), c_col.green(), c_col.blue(), 28)))
        painter.setPen(QPen(QColor(c_col.red(), c_col.green(), c_col.blue(), 110), 1))
        painter.drawRoundedRect(chip_rect, 4, 4)
        painter.setFont(sans_font(13, bold=True))
        painter.setPen(c_col)
        painter.drawText(chip_rect, Qt.AlignmentFlag.AlignCenter, c_text)


# ─────────────────────────────────────────────────────────────────────────────
# 5. System Vitals Widget (Composing Gauges, Drives, and Power)
# ─────────────────────────────────────────────────────────────────────────────

class SystemVitalsWidget(QWidget):
    """
    Renders CPU, RAM, GPU, VRAM with circular radial gauges,
    storage partitions with slim drive progress bars, and proportional battery.
    Maintains compatibility aliases for external callers and tests.
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self._disk_bars: Dict[str, DriveBar] = {}
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # ── 1. Top Row: 4 Radial Gauges in a Responsive Grid ──
        self.gauges_grid = QGridLayout()
        self.gauges_grid.setContentsMargins(0, 0, 0, 0)
        self.gauges_grid.setSpacing(14)

        # CPU Radial Gauge
        self.gauge_cpu = RadialGauge(title="CPU", sub_text="0 MHz", show_temp_chip=False)
        self.gauges_grid.addWidget(self.gauge_cpu, 0, 0)

        # RAM Radial Gauge
        self.gauge_ram = RadialGauge(title="RAM", sub_text="0.0 / 0.0 GB")
        self.gauges_grid.addWidget(self.gauge_ram, 0, 1)

        # GPU Radial Gauge
        self.gauge_gpu = RadialGauge(title="GPU", sub_text="GPU", show_temp_chip=False)
        self.gauges_grid.addWidget(self.gauge_gpu, 0, 2)

        # Dedicated VRAM Radial Gauge (neutral red theme)
        self.gauge_vram = RadialGauge(title="VRAM", sub_text="0.0 / 0.0 GB")
        self.gauges_grid.addWidget(self.gauge_vram, 0, 3)

        root.addLayout(self.gauges_grid)

        # ── 2. Bottom Row: Storage Drives + Internet Speed (swapped with Battery) ──
        sub_row = QHBoxLayout()
        sub_row.setContentsMargins(0, 0, 0, 0)
        sub_row.setSpacing(14)

        # Storage Drives Card
        self.card_storage = StatCard()
        v_st = QVBoxLayout(self.card_storage)
        v_st.setContentsMargins(18, 16, 18, 16)
        v_st.setSpacing(10)

        lbl_st_title = QLabel("STORAGE DRIVES")
        lbl_st_title.setFont(sans_font(14, bold=True, letter_spacing=1.2))
        lbl_st_title.setStyleSheet(f"color: {TEXT_MUTED}; background: transparent; border: none;")
        v_st.addWidget(lbl_st_title)

        self.drives_container = QVBoxLayout()
        self.drives_container.setSpacing(5)
        v_st.addLayout(self.drives_container)
        v_st.addStretch()
        sub_row.addWidget(self.card_storage, stretch=3)

        # Internet Speed Card (placed in vitals sub_row)
        self.net_widget = SpeedStat()
        sub_row.addWidget(self.net_widget, stretch=2)

        # Battery widget reference (rendered in MasterTelemetryPanel's bottom-right card)
        self.battery_widget: Optional[BatteryWidget] = None

        root.addLayout(sub_row)

        # ── Compatibility surrogate labels/bars for legacy callers and unit tests ──
        self.lbl_cpu_val = QLabel("0.0 %")
        self.lbl_cpu_freq = QLabel("0 MHz")
        self.lbl_ram_val = QLabel("0.0 / 0.0 GB")
        self.lbl_gpu_val = QLabel("0 %")
        self.lbl_gpu_temp = QLabel("-- °C")
        self.lbl_vram_val = QLabel("0.0 / 0.0 GB")
        self.lbl_bat_val = QLabel("N/A")

        self.bar_cpu = QProgressBar()
        self.bar_cpu.setRange(0, 100)
        self.bar_ram = QProgressBar()
        self.bar_ram.setRange(0, 100)
        self.bar_gpu = QProgressBar()
        self.bar_gpu.setRange(0, 100)
        self.bar_vram = QProgressBar()
        self.bar_vram.setRange(0, 100)
        self.bar_bat = QProgressBar()
        self.bar_bat.setRange(0, 100)

    def update_vitals(self, snap: Dict[str, Any]):
        # 1. CPU
        if "cpu_pct" in snap:
            cpu_p = min(100.0, max(0.0, float(snap.get("cpu_pct", 0.0))))
            cpu_freq = snap.get("cpu_freq_mhz", 0.0)
            cpu_percore = snap.get("cpu_percore", [])
            freq_str = f"{int(cpu_freq)} MHz" if cpu_freq > 0 else self.gauge_cpu._sub_text

            self.gauge_cpu.set_value(cpu_p, sub_text=freq_str)

            self.lbl_cpu_val.setText(f"{cpu_p:.1f} %")
            if cpu_freq > 0:
                self.lbl_cpu_freq.setText(freq_str)
            self.bar_cpu.setValue(int(cpu_p))

        # 2. RAM
        if "mem_pct" in snap:
            mem_used = snap.get("mem_used_gb", 0.0)
            mem_tot = snap.get("mem_total_gb", 0.0)
            mem_p = snap.get("mem_pct", 0.0)
            if mem_tot > 0:
                mem_str = f"{mem_used:.1f} / {mem_tot:.1f} GB"
            else:
                mem_str = self.gauge_ram._sub_text

            self.gauge_ram.set_value(mem_p, sub_text=mem_str)
            self.lbl_ram_val.setText(f"{mem_str} ({int(mem_p)}%)")
            self.bar_ram.setValue(int(mem_p))

        # 3. GPU
        if "gpu_pct" in snap:
            gpu_p = min(100.0, max(-1.0, float(snap.get("gpu_pct", -1.0))))
            if gpu_p >= 0:
                gpu_sub = str(snap.get("gpu_name") or "ACTIVE")
                if len(gpu_sub) > 18:
                    gpu_sub = gpu_sub[:16] + ".."
                self.gauge_gpu.set_value(gpu_p, sub_text=gpu_sub)
                self.lbl_gpu_val.setText(f"{int(gpu_p)} %")
                self.lbl_gpu_temp.setText("")
                self.bar_gpu.setValue(int(gpu_p))
            else:
                self.gauge_gpu.set_value(0, sub_text="N/A", is_na=True)
                self.lbl_gpu_val.setText("N/A")
                self.lbl_gpu_temp.setText("")
                self.bar_gpu.setValue(0)

        # 4. Dedicated VRAM
        if "gpu_vram_pct" in snap or "gpu_vram_used_gb" in snap:
            v_used = snap.get("gpu_vram_used_gb", -1.0)
            v_tot = snap.get("gpu_vram_total_gb", -1.0)
            v_pct = snap.get("gpu_vram_pct", -1.0)
            if v_used >= 0 and v_tot > 0:
                v_str = f"{v_used:.1f} / {v_tot:.1f} GB"
                self.gauge_vram.set_value(v_pct, sub_text=v_str)
                self.lbl_vram_val.setText(f"{v_str} ({int(v_pct)}%)")
                self.bar_vram.setValue(int(v_pct))
            else:
                self.gauge_vram.set_value(0, sub_text="N/A", is_na=True)
                self.lbl_vram_val.setText("N/A")
                self.bar_vram.setValue(0)

        # 5. Storage Partitions
        if "disks" in snap:
            disks = snap.get("disks", [])
            for d in disks:
                mnt = d.get("mount", "")
                lbl_name = d.get("label", mnt)
                fmt = d.get("formatted", "")
                pct = d.get("pct", 0.0)

                if mnt not in self._disk_bars:
                    d_bar = DriveBar(lbl_name)
                    self.drives_container.addWidget(d_bar)
                    self._disk_bars[mnt] = d_bar

                self._disk_bars[mnt].set_data(lbl_name, pct, fmt)

        # 6. Battery & Power
        if "battery_pct" in snap:
            bat_p = snap.get("battery_pct")
            bat_plug = snap.get("battery_plugged", True)
            if self.battery_widget is not None:
                self.battery_widget.set_battery(bat_p, bat_plug)
            if bat_p is not None:
                self.lbl_bat_val.setText(snap.get("battery_formatted", "N/A"))
                self.bar_bat.setValue(int(bat_p))
            else:
                self.lbl_bat_val.setText("N/A")
                self.bar_bat.setValue(0)


# ─────────────────────────────────────────────────────────────────────────────
# 6. Load, Last 60 Seconds: Visual Centerpiece Line Chart
# ─────────────────────────────────────────────────────────────────────────────

class GlowLineChart(QWidget):
    """
    Wide, smooth, anti-aliased multi-series line chart:
    - Catmull-Rom spline smoothing (smooth curves, never stepped)
    - Three series: CPU (#ff2d55), Memory (#fbbf24), GPU (#3b82f6)
    - Soft glowing lines with subtle fading vertical gradient fill
    - Faint horizontal gridlines at 25%, 50%, 75%, 100% with subtle labels
    - 60s -> now time axis
    - Glowing dot at the latest point of each line with current value label
    - Hover crosshair with interactive glass tooltip showing all 3 values
    - Top legend chips matching line colors
    - Fluid real-time scrolling
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setMinimumHeight(225)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setStyleSheet("background: transparent;")
        self.setMouseTracking(True)

        self._history: List[Tuple[float, float, float, float]] = []  # (t, cpu, mem, gpu)
        self._latest_cpu = 0.0
        self._latest_mem = 0.0
        self._latest_gpu = 0.0

        # Mouse hover crosshair state
        self._hover_pt: Optional[QPointF] = None
        self._hover_idx: int = -1

    def update_history(self, samples: List[Tuple[float, float, float, float]]):
        self._history = list(samples)
        if self._history:
            _, self._latest_cpu, self._latest_mem, self._latest_gpu = self._history[-1]
        self.update()

    def mouseMoveEvent(self, event):
        self._hover_pt = event.position()
        self.update()

    def leaveEvent(self, event):
        self._hover_pt = None
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w = self.width()
        h = self.height()

        # 1. Dark Glass Card Background with red border
        card_rect = QRectF(0, 0, w, h)
        painter.setBrush(QBrush(CARD_BG_COLOR))
        painter.setPen(QPen(CARD_BORDER_COLOR, 1))
        painter.drawRoundedRect(card_rect.adjusted(0.5, 0.5, -0.5, -0.5), CARD_RADIUS, CARD_RADIUS)

        # 2. Header & Live Legend Chips (14 px title, 13 px chips)
        painter.setFont(sans_font(14, bold=True, letter_spacing=1.2))
        painter.setPen(QColor(TEXT_MUTED))
        painter.drawText(18, 26, "LOAD, LAST 60 SECONDS")

        # Draw Live Legend Chips on Top-Right: CPU (Red), MEM (Yellow), GPU (Blue)
        chip_x = max(210, w - 315)
        chip_y = 11
        self._draw_legend_chip(painter, chip_x, chip_y, "CPU", f"{int(self._latest_cpu)}%", ACCENT_RED_BRAND)
        chip_x += 102
        self._draw_legend_chip(painter, chip_x, chip_y, "MEM", f"{int(self._latest_mem)}%", ACCENT_YELLOW)
        chip_x += 102
        self._draw_legend_chip(painter, chip_x, chip_y, "GPU", f"{int(self._latest_gpu)}%", ACCENT_BLUE)

        # 3. Plot Area Geometry
        top_y = 44.0
        bot_y = h - 28.0
        left_x = 44.0
        right_x = w - 24.0
        plot_w = right_x - left_x
        plot_h = bot_y - top_y

        if plot_w <= 20 or plot_h <= 20:
            return

        # 4. Faint Horizontal Gridlines & Y-Axis Labels (12 px)
        painter.setFont(mono_font(12))
        painter.setPen(QColor(TEXT_DIM))
        grid_pen = QPen(QColor(255, 45, 85, 22), 1, Qt.PenStyle.DashLine)

        for pct in (0.25, 0.50, 0.75, 1.0):
            gy = bot_y - (plot_h * pct)
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(left_x, gy), QPointF(right_x, gy))
            painter.setPen(QColor(TEXT_DIM))
            painter.drawText(QRectF(4, gy - 8, 34, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{int(pct * 100)}")

        # 5. Time Axis (-60s, -45s, -30s, -15s, NOW) (12 px)
        painter.setFont(sans_font(12))
        painter.setPen(QColor(TEXT_DIM))
        time_labels = [("-60s", 0.0), ("-45s", 0.25), ("-30s", 0.50), ("-15s", 0.75), ("NOW", 1.0)]
        for lbl, frac in time_labels:
            tx = left_x + (frac * plot_w)
            align = Qt.AlignmentFlag.AlignLeft if frac == 0 else (Qt.AlignmentFlag.AlignRight if frac == 1.0 else Qt.AlignmentFlag.AlignHCenter)
            painter.drawText(QRectF(tx - 22, bot_y + 5, 44, 18), align | Qt.AlignmentFlag.AlignTop, lbl)

        if len(self._history) < 2:
            return

        # 6. Map History Points to Chart Geometry
        n = len(self._history)
        step_x = plot_w / max(1, 60 - 1)
        start_x = right_x - (n - 1) * step_x

        cpu_pts: List[QPointF] = []
        mem_pts: List[QPointF] = []
        gpu_pts: List[QPointF] = []

        for i, item in enumerate(self._history):
            px = start_x + (i * step_x)
            cpu_val = max(0.0, min(100.0, float(item[1])))
            mem_val = max(0.0, min(100.0, float(item[2])))
            gpu_val = max(0.0, min(100.0, float(item[3])))

            cpu_pts.append(QPointF(px, bot_y - (cpu_val / 100.0 * plot_h)))
            mem_pts.append(QPointF(px, bot_y - (mem_val / 100.0 * plot_h)))
            gpu_pts.append(QPointF(px, bot_y - (gpu_val / 100.0 * plot_h)))

        # 7. Draw Series with Catmull-Rom Spline Smoothing + Vertical Gradient Fill
        # Series order: GPU (blue), Memory (yellow), CPU (red)
        self._draw_spline_series(painter, gpu_pts, ACCENT_BLUE, bot_y, top_y, f"{int(self._latest_gpu)}%")
        self._draw_spline_series(painter, mem_pts, ACCENT_YELLOW, bot_y, top_y, f"{int(self._latest_mem)}%")
        self._draw_spline_series(painter, cpu_pts, ACCENT_RED_BRAND, bot_y, top_y, f"{int(self._latest_cpu)}%")

        # 8. Interactive Hover Crosshair & Tooltip
        if self._hover_pt and left_x <= self._hover_pt.x() <= right_x and top_y <= self._hover_pt.y() <= bot_y:
            hx = self._hover_pt.x()
            nearest_idx = min(n - 1, max(0, int(round((hx - start_x) / max(0.1, step_x)))))
            if 0 <= nearest_idx < n:
                snap_x = cpu_pts[nearest_idx].x()

                cross_pen = QPen(QColor(255, 255, 255, 60), 1, Qt.PenStyle.DashLine)
                painter.setPen(cross_pen)
                painter.drawLine(QPointF(snap_x, top_y), QPointF(snap_x, bot_y))

                for pt, col in [(cpu_pts[nearest_idx], ACCENT_RED_BRAND), (mem_pts[nearest_idx], ACCENT_YELLOW), (gpu_pts[nearest_idx], ACCENT_BLUE)]:
                    painter.setBrush(QBrush(col))
                    painter.setPen(QPen(QColor("#ffffff"), 1.2))
                    painter.drawEllipse(pt, 4.0, 4.0)

                item = self._history[nearest_idx]
                c_val = int(item[1])
                m_val = int(item[2])
                g_val = int(item[3])

                tip_w = 112.0
                tip_h = 84.0
                tip_x = snap_x + 12.0
                if tip_x + tip_w > right_x:
                    tip_x = snap_x - tip_w - 12.0
                tip_y = max(top_y, min(bot_y - tip_h, self._hover_pt.y() - (tip_h / 2.0)))

                tip_rect = QRectF(tip_x, tip_y, tip_w, tip_h)
                painter.setBrush(QBrush(QColor(14, 6, 9, 240)))
                painter.setPen(QPen(QColor(255, 40, 70, 120), 1))
                painter.drawRoundedRect(tip_rect, 6, 6)

                painter.setFont(mono_font(12))
                painter.setPen(QColor(TEXT_DIM))
                secs_ago = int((n - 1 - nearest_idx) * (60.0 / max(1, n - 1)))
                painter.drawText(QRectF(tip_x + 8, tip_y + 6, tip_w - 16, 16), Qt.AlignmentFlag.AlignLeft, f"-{secs_ago}s ago")

                painter.setPen(ACCENT_RED_BRAND)
                painter.drawText(QRectF(tip_x + 8, tip_y + 24, tip_w - 16, 16), Qt.AlignmentFlag.AlignLeft, f"CPU: {c_val}%")

                painter.setPen(ACCENT_YELLOW)
                painter.drawText(QRectF(tip_x + 8, tip_y + 42, tip_w - 16, 16), Qt.AlignmentFlag.AlignLeft, f"MEM: {m_val}%")

                painter.setPen(ACCENT_BLUE)
                painter.drawText(QRectF(tip_x + 8, tip_y + 60, tip_w - 16, 16), Qt.AlignmentFlag.AlignLeft, f"GPU: {g_val}%")

    def _draw_legend_chip(self, painter: QPainter, x: float, y: float, label: str, val: str, color: QColor):
        chip_rect = QRectF(x, y, 94, 24)
        painter.setBrush(QBrush(QColor(color.red(), color.green(), color.blue(), 22)))
        painter.setPen(QPen(QColor(color.red(), color.green(), color.blue(), 90), 1))
        painter.drawRoundedRect(chip_rect, 5, 5)

        painter.setBrush(QBrush(color))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(x + 10, y + 12), 3.5, 3.5)

        painter.setFont(sans_font(13, bold=True))
        painter.setPen(color)
        painter.drawText(QRectF(x + 18, y, 72, 24), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, f"{label} {val}")

    def _draw_spline_series(
        self,
        painter: QPainter,
        pts: List[QPointF],
        color: QColor,
        bot_y: float,
        top_y: float,
        latest_label: str,
    ):
        if len(pts) < 2:
            return

        # 1. Build Catmull-Rom smooth spline path
        path = QPainterPath()
        path.moveTo(pts[0])

        for i in range(len(pts) - 1):
            p0 = pts[i - 1] if i > 0 else pts[i]
            p1 = pts[i]
            p2 = pts[i + 1]
            p3 = pts[i + 2] if i + 2 < len(pts) else p2

            # Catmull-Rom to Cubic Bezier control points
            c1 = QPointF(p1.x() + (p2.x() - p0.x()) / 6.0, p1.y() + (p2.y() - p0.y()) / 6.0)
            c2 = QPointF(p2.x() - (p3.x() - p1.x()) / 6.0, p2.y() - (p3.y() - p1.y()) / 6.0)
            path.cubicTo(c1, c2, p2)

        # 2. Draw Subtle Vertical Gradient Fill fading to transparent
        fill_path = QPainterPath(path)
        fill_path.lineTo(pts[-1].x(), bot_y)
        fill_path.lineTo(pts[0].x(), bot_y)
        fill_path.closeSubpath()

        grad = QLinearGradient(0, top_y, 0, bot_y)
        grad.setColorAt(0.0, QColor(color.red(), color.green(), color.blue(), 30))
        grad.setColorAt(0.8, QColor(color.red(), color.green(), color.blue(), 5))
        grad.setColorAt(1.0, QColor(color.red(), color.green(), color.blue(), 0))
        painter.setBrush(QBrush(grad))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPath(fill_path)

        # 3. Soft Glowing Line (wide translucent stroke behind)
        glow_pen = QPen(QColor(color.red(), color.green(), color.blue(), 45), 6.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(glow_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

        # 4. Crisp Foreground Line (2.8 px)
        line_pen = QPen(color, 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(line_pen)
        painter.drawPath(path)

        # 5. Glowing Dot at Latest Point with Live Value Label
        last_pt = pts[-1]
        # Halo
        painter.setBrush(QBrush(QColor(color.red(), color.green(), color.blue(), 50)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(last_pt, 6.0, 6.0)

        # Center dot
        painter.setBrush(QBrush(color))
        painter.drawEllipse(last_pt, 3.0, 3.0)


# Backward compatibility alias
RollingLoadChartWidget = GlowLineChart


# ─────────────────────────────────────────────────────────────────────────────
# 7. Process Table Widget (Real QTableWidget with Inline Red Gradient Bars)
# ─────────────────────────────────────────────────────────────────────────────

class _ProcessCellDelegate(QStyledItemDelegate):
    """Paints an inline red-gradient magnitude bar behind/under Memory and CPU % cells."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Draw selection / hover / zebra background
        super().paint(painter, option, index)

        col = index.column()
        if col in (1, 2):
            frac = index.data(Qt.ItemDataRole.UserRole)
            if isinstance(frac, (int, float)) and frac > 0:
                pct = max(0.0, min(100.0, float(frac)))
                r = option.rect
                bar_h = 4.0
                bar_y = float(r.bottom() - 5)
                bar_x = float(r.left() + 8)
                max_w = max(10.0, float(r.width() - 16))
                fill_w = max(4.0, (pct / 100.0) * max_w)

                # Track
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(QColor(255, 45, 85, 22)))
                painter.drawRoundedRect(QRectF(bar_x, bar_y, max_w, bar_h), 2.0, 2.0)

                # Red gradient intensity proportional to usage
                grad = QLinearGradient(bar_x, 0, bar_x + fill_w, 0)
                grad.setColorAt(0.0, ACCENT_RED_DARK)
                grad.setColorAt(1.0, ACCENT_RED if (col == 2 and pct > 50.0) else ACCENT_RED_BRAND)
                painter.setBrush(QBrush(grad))
                painter.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, bar_h), 2.0, 2.0)

        painter.restore()


class ProcessTable(QWidget):
    """
    Real QTableWidget of top consumers:
    - Single continuous header row: PROCESS | MEMORY | CPU %
    - PROCESS stretches, MEMORY and CPU % have fixed widths
    - Right-aligned monospace numbers (14 px) with inline red-gradient bars
    - Fixed 36 px rows, zebra striping, gridlines, hover & selection highlights
    - Clickable headers + synced RAM/CPU sort toggle chips
    - In-place cell updates without clearing or rebuilding rows
    - Highlights CPU > 50% in bright red and bold
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self._sort_by = "ram"  # "ram" or "cpu"
        self._sort_desc = True
        self._raw_procs: List[Dict[str, Any]] = []
        self._max_rows = 8
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        card = StatCard()
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(18, 16, 18, 16)
        c_lay.setSpacing(12)

        # Card Header with synced sort toggles
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(8)

        title = QLabel("TOP PROCESS CONSUMERS")
        title.setFont(sans_font(14, bold=True, letter_spacing=1.2))
        title.setStyleSheet(f"color: {TEXT_MUTED}; background: transparent; border: none;")
        hdr.addWidget(title)
        hdr.addStretch()

        self.btn_sort_ram = QPushButton("RAM ↓")
        self.btn_sort_ram.setFont(mono_font(12, bold=True))
        self.btn_sort_ram.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sort_ram.clicked.connect(lambda: self._set_sort("ram"))
        hdr.addWidget(self.btn_sort_ram)

        self.btn_sort_cpu = QPushButton("CPU ↓")
        self.btn_sort_cpu.setFont(mono_font(12, bold=True))
        self.btn_sort_cpu.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_sort_cpu.clicked.connect(lambda: self._set_sort("cpu"))
        hdr.addWidget(self.btn_sort_cpu)

        c_lay.addLayout(hdr)

        # Real QTableWidget
        self.table = QTableWidget(self._max_rows, 3, card)
        self.table.setHorizontalHeaderLabels(["PROCESS", "MEMORY", "CPU %"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setShowGrid(True)
        self.table.setAlternatingRowColors(True)
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setItemDelegate(_ProcessCellDelegate(self.table))

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(1, 140)
        self.table.setColumnWidth(2, 110)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.sectionClicked.connect(self._on_header_clicked)

        for r in range(self._max_rows):
            self.table.setRowHeight(r, 36)

        self.table.setFixedHeight(36 * self._max_rows + 34)
        self.table.setStyleSheet("""
            QTableWidget {
                background-color: rgba(12, 4, 7, 180);
                alternate-background-color: rgba(255, 45, 85, 0.04);
                color: #f8fafc;
                gridline-color: rgba(255, 45, 85, 0.15);
                border: 1px solid rgba(255, 40, 70, 0.30);
                border-radius: 8px;
                selection-background-color: rgba(255, 45, 85, 0.22);
                selection-color: #ffffff;
            }
            QTableWidget::item {
                padding: 4px 10px 8px 10px;
                border-bottom: 1px solid rgba(255, 45, 85, 0.15);
            }
            QTableWidget::item:hover {
                background-color: rgba(255, 45, 85, 0.12);
            }
            QHeaderView::section {
                background-color: #1c080e;
                color: #ff2d55;
                font-family: 'Segoe UI';
                font-size: 13px;
                font-weight: bold;
                padding: 6px 10px;
                border: none;
                border-bottom: 2px solid rgba(255, 45, 85, 0.55);
            }
        """)

        # Pre-allocate 8x3 items for zero-flicker in-place updates
        self.proc_rows = []
        body_sans = sans_font(14, bold=True)
        body_mono = mono_font(14, bold=True)
        for r in range(self._max_rows):
            it_name = QTableWidgetItem("--")
            it_name.setFont(body_sans)
            it_name.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

            it_ram = QTableWidgetItem("--")
            it_ram.setFont(body_mono)
            it_ram.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            it_cpu = QTableWidgetItem("--")
            it_cpu.setFont(body_mono)
            it_cpu.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            self.table.setItem(r, 0, it_name)
            self.table.setItem(r, 1, it_ram)
            self.table.setItem(r, 2, it_cpu)
            self.proc_rows.append((it_name, it_ram, it_cpu))

        c_lay.addWidget(self.table)
        root.addWidget(card)

        self._sync_sort_ui()

    def _on_header_clicked(self, logical_idx: int):
        if logical_idx == 1:
            self._set_sort("ram")
        elif logical_idx == 2:
            self._set_sort("cpu")

    def _set_sort(self, mode: str):
        if self._sort_by == mode:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_by = mode
            self._sort_desc = True
        self._sync_sort_ui()
        self._refresh_table()

    def _sync_sort_ui(self):
        arrow = "↓" if self._sort_desc else "↑"
        self.btn_sort_ram.setText(f"RAM {arrow}" if self._sort_by == "ram" else "RAM")
        self.btn_sort_cpu.setText(f"CPU {arrow}" if self._sort_by == "cpu" else "CPU")

        col_idx = 1 if self._sort_by == "ram" else 2
        order = Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder
        self.table.horizontalHeader().setSortIndicator(col_idx, order)
        self._update_sort_btn_styles()

    def _update_sort_btn_styles(self):
        active_style = """
            QPushButton {
                color: #ffffff;
                background: rgba(255, 45, 85, 0.25);
                border: 1px solid #ff2d55;
                border-radius: 4px;
                padding: 3px 10px;
            }
        """
        inactive_style = f"""
            QPushButton {{
                color: {TEXT_DIM};
                background: rgba(255, 255, 255, 0.03);
                border: 1px solid rgba(255, 40, 70, 0.25);
                border-radius: 4px;
                padding: 3px 10px;
            }}
            QPushButton:hover {{
                background: rgba(255, 45, 85, 0.14);
                color: #ffffff;
            }}
        """
        self.btn_sort_ram.setStyleSheet(active_style if self._sort_by == "ram" else inactive_style)
        self.btn_sort_cpu.setStyleSheet(active_style if self._sort_by == "cpu" else inactive_style)

    def update_processes(self, procs: List[Dict[str, Any]]):
        self._raw_procs = list(procs)
        self._refresh_table()

    def _refresh_table(self):
        if not self._raw_procs:
            for it_name, it_ram, it_cpu in self.proc_rows:
                it_name.setText("--")
                it_ram.setText("--")
                it_ram.setData(Qt.ItemDataRole.UserRole, 0)
                it_cpu.setText("--")
                it_cpu.setData(Qt.ItemDataRole.UserRole, 0)
            return

        if self._sort_by == "cpu":
            sorted_procs = sorted(self._raw_procs, key=lambda x: x.get("cpu_pct", 0.0), reverse=self._sort_desc)
        else:
            sorted_procs = sorted(self._raw_procs, key=lambda x: x.get("ram_bytes", 0), reverse=self._sort_desc)

        max_ram = max(1.0, max((p.get("ram_bytes", 0) for p in sorted_procs), default=1.0))

        for idx in range(self._max_rows):
            it_name, it_ram, it_cpu = self.proc_rows[idx]
            if idx < len(sorted_procs):
                p = sorted_procs[idx]
                name = p.get("name", "unknown")
                cnt = p.get("count", 1)
                cnt_str = f" ×{cnt}" if cnt > 1 else ""
                it_name.setText(f"{name}{cnt_str}")
                it_name.setToolTip(f"{name} ({cnt} instance{'s' if cnt > 1 else ''})")

                ram_str = p.get("ram_formatted", "--")
                ram_frac = min(100, int((p.get("ram_bytes", 0) / max_ram) * 100))
                it_ram.setText(ram_str)
                it_ram.setData(Qt.ItemDataRole.UserRole, ram_frac)
                it_ram.setForeground(QBrush(QColor(TEXT_PRIMARY)))

                cpu_val = min(100.0, max(0.0, float(p.get("cpu_pct", 0.0))))
                it_cpu.setText(f"{cpu_val:.1f}%")
                it_cpu.setData(Qt.ItemDataRole.UserRole, min(100.0, cpu_val))
                if cpu_val > 50.0:
                    it_cpu.setForeground(QBrush(ACCENT_RED))
                    f_bold = mono_font(14, bold=True)
                    it_cpu.setFont(f_bold)
                else:
                    it_cpu.setForeground(QBrush(QColor(TEXT_PRIMARY)))
                    it_cpu.setFont(mono_font(14, bold=False))
            else:
                it_name.setText("--")
                it_ram.setText("--")
                it_ram.setData(Qt.ItemDataRole.UserRole, 0)
                it_cpu.setText("--")
                it_cpu.setData(Qt.ItemDataRole.UserRole, 0)


# Backward compatibility alias
ProcessRadarWidget = ProcessTable


# ─────────────────────────────────────────────────────────────────────────────
# 8. Internet Speed Widget (Numbers only, no graph)
# ─────────────────────────────────────────────────────────────────────────────

class SpeedStat(QWidget):
    """
    Two large stat blocks: Download (↓) and Upload (↑)
    with big bold numbers, auto-scaled units (kb/s, Mb/s, MB/s),
    small direction arrows, connection name, and high-activity pulse. No graph.
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self._pulse_alpha = 0
        self._is_active = False

        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        card = StatCard()
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(18, 16, 18, 16)
        c_lay.setSpacing(10)

        # Card Title
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        title = QLabel("INTERNET SPEED")
        title.setFont(sans_font(14, bold=True, letter_spacing=1.2))
        title.setStyleSheet(f"color: {TEXT_MUTED}; background: transparent; border: none;")
        hdr.addWidget(title)
        hdr.addStretch()

        self.lbl_conn = QLabel("WI-FI / ETHERNET")
        self.lbl_conn.setFont(sans_font(12, bold=True))
        self.lbl_conn.setStyleSheet(f"color: {TEXT_DIM}; background: transparent; border: none;")
        hdr.addWidget(self.lbl_conn)
        c_lay.addLayout(hdr)

        # 2 Large Stat Blocks (Download & Upload)
        stats_row = QHBoxLayout()
        stats_row.setContentsMargins(0, 4, 0, 4)
        stats_row.setSpacing(12)

        # Block 1: Download
        b_dl = QFrame()
        b_dl.setStyleSheet("background: rgba(255, 255, 255, 0.03); border-radius: 10px; border: 1px solid rgba(255, 40, 70, 0.25);")
        v_dl = QVBoxLayout(b_dl)
        v_dl.setContentsMargins(14, 12, 14, 12)
        v_dl.setSpacing(4)

        lbl_dl_tag = QLabel("↓ DOWNLOAD")
        lbl_dl_tag.setFont(sans_font(13, bold=True))
        lbl_dl_tag.setStyleSheet(f"color: {ACCENT_RED_BRAND.name()}; background: transparent; border: none;")
        v_dl.addWidget(lbl_dl_tag)

        h_dl_val = QHBoxLayout()
        h_dl_val.setContentsMargins(0, 0, 0, 0)
        h_dl_val.setSpacing(6)
        self.lbl_dl_num = QLabel("0.0")
        self.lbl_dl_num.setFont(mono_font(40, bold=True))
        self.lbl_dl_num.setStyleSheet(f"color: {TEXT_PRIMARY}; background: transparent; border: none;")
        h_dl_val.addWidget(self.lbl_dl_num)

        self.lbl_dl_unit = QLabel("kb/s")
        self.lbl_dl_unit.setFont(sans_font(16, bold=True))
        self.lbl_dl_unit.setStyleSheet(f"color: {ACCENT_RED_BRAND.name()}; background: transparent; border: none; padding-bottom: 6px;")
        h_dl_val.addWidget(self.lbl_dl_unit, alignment=Qt.AlignmentFlag.AlignBottom)
        h_dl_val.addStretch()
        v_dl.addLayout(h_dl_val)
        stats_row.addWidget(b_dl, stretch=1)

        # Block 2: Upload
        b_ul = QFrame()
        b_ul.setStyleSheet("background: rgba(255, 255, 255, 0.03); border-radius: 10px; border: 1px solid rgba(255, 40, 70, 0.25);")
        v_ul = QVBoxLayout(b_ul)
        v_ul.setContentsMargins(14, 12, 14, 12)
        v_ul.setSpacing(4)

        lbl_ul_tag = QLabel("↑ UPLOAD")
        lbl_ul_tag.setFont(sans_font(13, bold=True))
        lbl_ul_tag.setStyleSheet(f"color: {ACCENT_RED_BRAND.name()}; background: transparent; border: none;")
        v_ul.addWidget(lbl_ul_tag)

        h_ul_val = QHBoxLayout()
        h_ul_val.setContentsMargins(0, 0, 0, 0)
        h_ul_val.setSpacing(6)
        self.lbl_ul_num = QLabel("0.0")
        self.lbl_ul_num.setFont(mono_font(40, bold=True))
        self.lbl_ul_num.setStyleSheet(f"color: {TEXT_PRIMARY}; background: transparent; border: none;")
        h_ul_val.addWidget(self.lbl_ul_num)

        self.lbl_ul_unit = QLabel("kb/s")
        self.lbl_ul_unit.setFont(sans_font(16, bold=True))
        self.lbl_ul_unit.setStyleSheet(f"color: {ACCENT_RED_BRAND.name()}; background: transparent; border: none; padding-bottom: 6px;")
        h_ul_val.addWidget(self.lbl_ul_unit, alignment=Qt.AlignmentFlag.AlignBottom)
        h_ul_val.addStretch()
        v_ul.addLayout(h_ul_val)
        stats_row.addWidget(b_ul, stretch=1)

        c_lay.addLayout(stats_row)
        root.addWidget(card)

    def update_net(self, net_info: Dict[str, Any]):
        dl_num = str(net_info.get("dl_num", "0.0"))
        dl_unit = str(net_info.get("dl_unit", "kb/s"))
        ul_num = str(net_info.get("ul_num", "0.0"))
        ul_unit = str(net_info.get("ul_unit", "kb/s"))

        # Fallback parsing if string formatted was provided
        if "dl_formatted" in net_info and ("dl_num" not in net_info):
            parts = net_info["dl_formatted"].replace("↓", "").strip().split()
            if len(parts) >= 2:
                dl_num, dl_unit = parts[0], parts[1]
        if "ul_formatted" in net_info and ("ul_num" not in net_info):
            parts = net_info["ul_formatted"].replace("↑", "").strip().split()
            if len(parts) >= 2:
                ul_num, ul_unit = parts[0], parts[1]

        self.lbl_dl_num.setText(dl_num)
        self.lbl_dl_unit.setText(dl_unit)
        self.lbl_ul_num.setText(ul_num)
        self.lbl_ul_unit.setText(ul_unit)

        conn = net_info.get("conn_name")
        if conn:
            self.lbl_conn.setText(str(conn).upper())

        # Check for high throughput burst
        dl_bps = net_info.get("dl_rate_bps", 0.0)
        ul_bps = net_info.get("ul_rate_bps", 0.0)
        if dl_bps > 500 * 1024.0 or ul_bps > 200 * 1024.0:
            self.lbl_dl_num.setStyleSheet(f"color: {ACCENT_RED_BRAND.name()}; background: transparent; border: none;")
        else:
            self.lbl_dl_num.setStyleSheet(f"color: {TEXT_PRIMARY}; background: transparent; border: none;")


# Backward compatibility alias
NetLinkWaveformWidget = SpeedStat


# ─────────────────────────────────────────────────────────────────────────────
# 9. Actions History Widget (Kept as is, restyled)
# ─────────────────────────────────────────────────────────────────────────────

class ActionsHistoryWidget(QWidget):
    """
    Live list of executed tool calls with completion checkmark, badge,
    duration chip, and dark glass card style.
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self._max_actions = 12
        self._actions_count = 0
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        card = StatCard()
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(18, 16, 18, 16)
        c_lay.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        title = QLabel("ACTIONS HISTORY")
        title.setFont(sans_font(14, bold=True, letter_spacing=1.2))
        title.setStyleSheet(f"color: {TEXT_MUTED}; background: transparent; border: none;")
        hdr.addWidget(title)
        hdr.addStretch()

        self.lbl_counter = QLabel("0 EXECUTED")
        self.lbl_counter.setFont(mono_font(13, bold=True))
        self.lbl_counter.setStyleSheet(f"color: {ACCENT_RED_BRAND.name()}; background: transparent; border: none;")
        hdr.addWidget(self.lbl_counter)
        c_lay.addLayout(hdr)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFixedHeight(175)
        self.scroll.setStyleSheet("""
            QScrollArea { background: transparent; border: none; }
            QScrollBar:vertical {
                background: transparent;
                width: 4px;
                margin: 0px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 0.15);
                min-height: 16px;
                border-radius: 2px;
            }
        """)

        self.list_container = QWidget()
        self.list_container.setStyleSheet("background: transparent;")
        self.list_lay = QVBoxLayout(self.list_container)
        self.list_lay.setContentsMargins(0, 0, 0, 0)
        self.list_lay.setSpacing(4)
        self.list_lay.addStretch()

        self.scroll.setWidget(self.list_container)
        c_lay.addWidget(self.scroll)
        root.addWidget(card)

    def add_action(self, action: Dict[str, Any]):
        self._actions_count += 1
        self.lbl_counter.setText(f"{self._actions_count} EXECUTED")

        check = action.get("checkmark", "✓")
        lbl = action.get("label", "")
        cat = action.get("category", "TO")
        dur = action.get("duration_ms", 1)
        succ = action.get("success", True)

        row = QFrame()
        row.setFixedHeight(32)
        row.setStyleSheet("""
            QFrame {
                background: rgba(255, 255, 255, 0.02);
                border: 1px solid rgba(255, 40, 70, 0.16);
                border-radius: 5px;
            }
            QFrame:hover {
                background: rgba(255, 45, 85, 0.08);
            }
        """)
        h = QHBoxLayout(row)
        h.setContentsMargins(10, 3, 10, 3)
        h.setSpacing(8)

        c_lbl = QLabel("✓" if succ else "✗")
        c_lbl.setFont(sans_font(14, bold=True))
        c_lbl.setStyleSheet(f"color: {ACCENT_GREEN.name()}; border: none;" if succ else f"color: {ACCENT_RED.name()}; border: none;")
        h.addWidget(c_lbl)

        cat_lbl = QLabel(f"[{cat}]")
        cat_lbl.setFont(sans_font(12, bold=True))
        cat_lbl.setStyleSheet(f"color: {TEXT_DIM}; border: none;")
        h.addWidget(cat_lbl)

        txt_lbl = QLabel(lbl)
        txt_lbl.setFont(sans_font(14))
        txt_lbl.setStyleSheet(f"color: {TEXT_PRIMARY}; border: none;")
        h.addWidget(txt_lbl, stretch=1)

        dur_lbl = QLabel(f"{dur} ms")
        dur_lbl.setFont(mono_font(12, bold=True))
        dur_lbl.setStyleSheet(f"color: {ACCENT_RED_BRAND.name()}; background: rgba(255, 45, 85, 0.15); border: none; border-radius: 4px; padding: 2px 6px;")
        h.addWidget(dur_lbl)

        self.list_lay.insertWidget(0, row)

        # Trim old rows
        if self.list_lay.count() > self._max_actions + 1:
            item = self.list_lay.takeAt(self._max_actions)
            if item and item.widget():
                item.widget().deleteLater()


class ApiKeyUsageWidget(QWidget):
    """
    Displays API key usage at the bottom of the Telemetry tab:
    - Main Key, Worker 1, and Worker 2
    - Number of requests per key
    - Respective model used by each key
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        self._cards: Dict[str, Tuple[QLabel, QLabel]] = {}
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        card = StatCard()
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(18, 16, 18, 16)
        c_lay.setSpacing(12)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        title = QLabel("API KEY USAGE")
        title.setFont(sans_font(14, bold=True, letter_spacing=1.2))
        title.setStyleSheet(f"color: {TEXT_MUTED}; background: transparent; border: none;")
        hdr.addWidget(title)
        hdr.addStretch()
        c_lay.addLayout(hdr)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)

        for key_id, label_txt in (("main", "MAIN KEY"), ("worker_1", "WORKER 1"), ("worker_2", "WORKER 2")):
            box = QFrame()
            box.setStyleSheet(
                "background: rgba(255, 255, 255, 0.03); "
                "border: 1px solid rgba(255, 40, 70, 0.25); "
                "border-radius: 10px;"
            )
            bl = QVBoxLayout(box)
            bl.setContentsMargins(14, 12, 14, 12)
            bl.setSpacing(4)

            lbl_role = QLabel(label_txt)
            lbl_role.setFont(sans_font(13, bold=True, letter_spacing=1.0))
            lbl_role.setStyleSheet(f"color: {ACCENT_RED_BRAND.name()}; background: transparent; border: none;")
            bl.addWidget(lbl_role)

            h_cnt = QHBoxLayout()
            h_cnt.setContentsMargins(0, 0, 0, 0)
            h_cnt.setSpacing(6)
            lbl_req = QLabel("0")
            lbl_req.setFont(mono_font(28, bold=True))
            lbl_req.setStyleSheet(f"color: {TEXT_PRIMARY}; background: transparent; border: none;")
            h_cnt.addWidget(lbl_req)

            lbl_unit = QLabel("REQ")
            lbl_unit.setFont(sans_font(12, bold=True))
            lbl_unit.setStyleSheet(f"color: {TEXT_DIM}; background: transparent; border: none; padding-bottom: 4px;")
            h_cnt.addWidget(lbl_unit, alignment=Qt.AlignmentFlag.AlignBottom)
            h_cnt.addStretch()
            bl.addLayout(h_cnt)

            lbl_mod = QLabel("MODEL: --")
            lbl_mod.setFont(mono_font(12, bold=False))
            lbl_mod.setStyleSheet(f"color: {TEXT_DIM}; background: transparent; border: none;")
            bl.addWidget(lbl_mod)

            row.addWidget(box, stretch=1)
            self._cards[key_id] = (lbl_req, lbl_mod)

        c_lay.addLayout(row)
        root.addWidget(card)

    def update_stats(self, stats: Dict[str, Dict[str, Any]]):
        for key_id, (lbl_req, lbl_mod) in self._cards.items():
            info = stats.get(key_id) or {}
            req = int(info.get("requests", 0))
            mod = str(info.get("model") or "--")
            lbl_req.setText(str(req))
            lbl_mod.setText(f"MODEL: {mod}")


# ─────────────────────────────────────────────────────────────────────────────
# 10. Standalone Compatibility Widgets (Exported for test/module compatibility)
# ─────────────────────────────────────────────────────────────────────────────

class TopStatusBarWidget(QWidget):
    """Compatibility widget representing top status pills and clock."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedHeight(30)
        self.lbl_clock = QLabel("00:00:00.0", self)
        self.lbl_date = QLabel("DATE", self)
        self.lbl_uptime = QLabel("UPTIME 00:00:00", self)
        self.pill_conn = QLabel("CORE ONLINE", self)
        self.pill_state = QLabel("IDLE", self)
        self.pill_mode = QLabel("HYBRID", self)
        self.pill_abort = QLabel("STOP", self)
        self.setVisible(False)

    def update_clock(self, clock_info: Dict[str, Any]):
        self.lbl_clock.setText(clock_info.get("time_str", "00:00:00.0"))
        self.lbl_date.setText(clock_info.get("date_str", ""))
        self.lbl_uptime.setText(f"UPTIME {clock_info.get('uptime_str', '00:00:00')}")

    def update_status_pill(self, status: Dict[str, Any]):
        self.pill_conn.setText(status.get("connection", "CORE ONLINE"))
        self.pill_state.setText(status.get("agent_state", "IDLE"))
        self.pill_mode.setText(status.get("brain_mode", "HYBRID"))
        self.pill_abort.setText(status.get("abort_badge", "STOP"))


class EventStreamWidget(QWidget):
    """Compatibility widget for live event stream."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.log_text = QTextEdit(self)
        self.log_text.setReadOnly(True)
        self.setVisible(False)

    def add_event(self, entry: Dict[str, Any]):
        tag = entry.get("tag", "INFO")
        msg = entry.get("message", "")
        self.log_text.append(f"[{tag}] {msg}")


class ModelBenchWidget(QWidget):
    """Compatibility widget for model benchmarks."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setVisible(False)

    def update_model(self, data: Dict[str, Any]):
        pass


class ResponseCardPerfHeader(QFrame):
    """Metadata header attached to assistant response cards."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedHeight(22)
        h = QHBoxLayout(self)
        h.setContentsMargins(6, 0, 6, 0)
        self.lbl_model = QLabel("gemini-2.5-flash", self)
        self.lbl_link = QLabel("LINK 0 ms", self)
        self.lbl_req = QLabel("REQUESTS 0", self)
        self.lbl_act = QLabel("ACTIONS 0", self)
        self.lbl_tok = QLabel("TOKENS 0", self)
        h.addWidget(self.lbl_model)
        h.addWidget(self.lbl_link)
        h.addWidget(self.lbl_req)
        h.addWidget(self.lbl_act)
        h.addWidget(self.lbl_tok)
        h.addStretch()

    def update_perf(self, perf: Dict[str, Any]):
        self.lbl_model.setText(perf.get("model", "gemini-2.5-flash"))
        self.lbl_link.setText(f"{perf.get('latency_ms', 0)} ms")
        self.lbl_req.setText(f"REQUESTS {perf.get('requests', 0)}")
        self.lbl_act.setText(f"ACTIONS {perf.get('actions', 0)}")
        self.lbl_tok.setText(f"TOKENS {perf.get('tokens', 0)}")


# ─────────────────────────────────────────────────────────────────────────────
# 11. Master Telemetry Panel (Unified Command-Center View)
# ─────────────────────────────────────────────────────────────────────────────

class MasterTelemetryPanel(QWidget):
    """
    Redesigned, modern glassmorphic Telemetry Command Center:
    - 1. System Vitals (Radial Gauges for CPU, RAM, GPU, VRAM; Drives; Battery)
    - 2. Load, last 60 seconds (Smooth wide line chart with glow & gradient fill)
    - 3. Processes (Top 8 consumers table with inline magnitude bars, no radar)
    - 4. Internet Speed (Numbers only with auto-scaled units, no graph)
    - 5. Actions History (Live tool executions with duration chips)
    - Autonomously subscribes to TelemetryEventBus signals
    - Fully responsive across window sizes
    - Preserves all public methods, properties, and signals for backwards compatibility.
    """

    def __init__(self, main_win=None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._main_win = main_win
        self._operating_mode = "Performance"
        self.setStyleSheet(f"background-color: {BG_COLOR};")
        self._build_ui()
        self._wire_bus()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(8)

        # Responsive Scroll Area to allow graceful scaling from narrow to wide widths
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("""
            QScrollArea { background: transparent; border: none; }
            QScrollBar:vertical {
                background: transparent;
                width: 4px;
                margin: 0px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 0.15);
                min-height: 20px;
                border-radius: 2px;
            }
        """)

        content = QWidget()
        content.setStyleSheet("background: transparent;")
        c_lay = QVBoxLayout(content)
        c_lay.setContentsMargins(10, 10, 10, 10)
        c_lay.setSpacing(14)

        # ── 1. System Vitals (Radial Gauges, Drives, Internet Speed) ──
        self.vitals_widget = SystemVitalsWidget(content)
        c_lay.addWidget(self.vitals_widget)

        # ── 2. Load, Last 60 Seconds: Visual Centerpiece Line Chart ──
        self.load_chart = GlowLineChart(content)
        c_lay.addWidget(self.load_chart)

        # ── 3. Bottom Grid: Processes Table (Left) + Power & Battery + Actions (Right) ──
        bottom_row = QHBoxLayout()
        bottom_row.setContentsMargins(0, 0, 0, 0)
        bottom_row.setSpacing(14)

        # Left Column: Processes Table (Top 8 Consumers)
        self.process_table = ProcessTable(content)
        self.radar_widget = self.process_table  # Backwards compatibility alias
        bottom_row.addWidget(self.process_table, stretch=5)

        # Right Column: Power & Battery + Actions History
        col_right = QVBoxLayout()
        col_right.setContentsMargins(0, 0, 0, 0)
        col_right.setSpacing(14)

        self.card_battery = StatCard(content)
        v_bat = QVBoxLayout(self.card_battery)
        v_bat.setContentsMargins(18, 16, 18, 16)
        v_bat.setSpacing(10)
        lbl_bat_title = QLabel("POWER & BATTERY")
        lbl_bat_title.setFont(sans_font(14, bold=True, letter_spacing=1.2))
        lbl_bat_title.setStyleSheet(f"color: {TEXT_MUTED}; background: transparent; border: none;")
        v_bat.addWidget(lbl_bat_title)
        self.battery_widget = BatteryWidget(self.card_battery)
        v_bat.addWidget(self.battery_widget)
        v_bat.addStretch()
        col_right.addWidget(self.card_battery)

        self.vitals_widget.battery_widget = self.battery_widget
        self.net_widget = self.vitals_widget.net_widget

        self.actions_history = ActionsHistoryWidget(content)
        col_right.addWidget(self.actions_history)

        bottom_row.addLayout(col_right, stretch=4)
        c_lay.addLayout(bottom_row)

        # ── 4. Bottom Row: API Key Usage (Main Key, Worker 1, Worker 2) ──
        self.api_key_usage = ApiKeyUsageWidget(content)
        c_lay.addWidget(self.api_key_usage)

        scroll.setWidget(content)
        root.addWidget(scroll, stretch=1)

        # Retain hidden surrogate references for compatibility with any external caller
        self.top_status = TopStatusBarWidget(self)
        self.event_stream = EventStreamWidget(self)
        self.model_bench = ModelBenchWidget(self)

    def _wire_bus(self):
        bus = get_event_bus()
        bus.vitals_updated.connect(self.vitals_widget.update_vitals)
        bus.load_history_updated.connect(self.load_chart.update_history)
        bus.processes_updated.connect(self.process_table.update_processes)
        bus.net_updated.connect(self.net_widget.update_net)
        bus.clock_updated.connect(self.top_status.update_clock)
        bus.status_pill_updated.connect(self.top_status.update_status_pill)
        bus.event_logged.connect(self.event_stream.add_event)
        bus.model_bench_logged.connect(self.model_bench.update_model)
        bus.api_keys_updated.connect(self.api_key_usage.update_stats)
        bus.action_logged.connect(self.actions_history.add_action)
        self.api_key_usage.update_stats(bus.get_api_key_stats())

    # ── Compatibility Properties & Methods ────────────────────────────────────

    @property
    def _mode(self) -> str:
        return getattr(self, "_operating_mode", "Performance")

    @_mode.setter
    def _mode(self, val: str):
        self._operating_mode = str(val)

    def set_operating_mode(self, mode: str):
        self._operating_mode = str(mode)

    @property
    def lbl_cpu_usage(self):
        return self.vitals_widget.lbl_cpu_val

    @property
    def lbl_gpu_usage(self):
        return self.vitals_widget.lbl_gpu_val

    @property
    def lbl_cpu_temp(self):
        return self.vitals_widget.lbl_gpu_temp

    @property
    def bar_cpu(self):
        return self.vitals_widget.bar_cpu

    @property
    def bar_gpu(self):
        return self.vitals_widget.bar_gpu

    def update_metrics(self, snap: Dict[str, Any]):
        """Legacy compatibility slot for timer loops and unit tests."""
        vitals_payload: Dict[str, Any] = {}
        if "cpu" in snap:
            vitals_payload["cpu_pct"] = snap["cpu"]
        if "mem" in snap:
            vitals_payload["mem_pct"] = snap["mem"]
        if "gpu" in snap and snap["gpu"] is not None and float(snap["gpu"]) >= 0:
            vitals_payload["gpu_pct"] = snap["gpu"]
        if "tmp" in snap and snap["tmp"] is not None and float(snap["tmp"]) > 0:
            vitals_payload["gpu_temp_c"] = snap["tmp"]
        if vitals_payload:
            self.vitals_widget.update_vitals(vitals_payload)
