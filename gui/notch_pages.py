"""
gui/notch_pages.py — Lazy-loaded screens and popovers for JARVIS Notch Panel.

Screens implemented (matching reference layout in pure JARVIS `C` theme):
  1. HomePage       — Screen Time + System (CPU/RAM/DISK rings) + Focus cards
  2. SystemPage     — 2x2 grid: Battery, Network sparklines, Performance sparklines, Volume
  3. NotesPage      — All notes list (pin, checklist count, search, '+') & inline editor
  4. TimersPage     — Vertical rail (Focus, Countdown, Stopwatch, Hydration) + large ring
  5. CalendarPage   — Agenda (7-day strip + events) / Month grid / Reminders + confirmation gate
  6. ClockPage      — Local digital clock (12/24h, seconds) + World Clocks via zoneinfo
  7. LinksPage      — Search/paste bar, quick-launch chips, 3-col saved links (Chrome/Ego only)
  8. ScreenTimePage — Daily total, limit ring & edit, ranked Apps & 7-day Week chart
  Plus DockCustomizeOverlay & NotchSettingsOverlay.
"""

from __future__ import annotations

import calendar as pycal
import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from PyQt6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from gui.notch_theme import get_notch_icon, notch_palette
from gui.notch_widgets import (
    DayStripWidget,
    HorizontalProgressBar,
    MiniWeekBarChart,
    MonthGridWidget,
    RingGauge,
    SegmentedPill,
    SparklineGraph,
)
from gui.theme import _NO_SCROLLBAR_STYLE

logger = logging.getLogger("notch_pages")


# ── Shared Browser & Styling Helpers ─────────────────────────────────────────


def open_url_in_allowed_browser(url: str) -> tuple[bool, str]:
    """Open URL or search query strictly in Ego Lite or Google Chrome (NEVER Edge)."""
    raw = str(url or "").strip()
    if not raw:
        return (False, "Empty link")
    if "://" not in raw:
        if "." in raw and " " not in raw and not raw.startswith("."):
            target = "https://" + raw
        else:
            target = "https://www.google.com/search?q=" + urllib.parse.quote_plus(raw)
    else:
        target = raw

    low = target.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return (False, "Only http/https URLs are supported.")

    preferred = "ego"
    explicit = None
    try:
        from memory import config_manager

        explicit = config_manager.get_explicit_allowed_browser()
        preferred = explicit or config_manager.get_allowed_browser()
    except Exception:
        pass

    # 1. Try BrowserProviderManager (handles Ego & CDP Chrome safely, explicitly blocks Edge)
    try:
        from actions.browser.provider_manager import BrowserProviderManager

        pm = BrowserProviderManager.get_instance()
        res = pm.open_url(target, new_tab=True, foreground=True, timeout=4.0)
        if getattr(res, "success", False):
            return (True, target)
    except Exception:
        pass

    # 2. Try Ego Lite GUI directly when Ego is allowed/preferred
    if preferred == "ego" or explicit == "ego":
        try:
            from actions.browser.ego_provider import locate_ego_gui_executable

            ego_exe = locate_ego_gui_executable()
            if ego_exe and os.path.exists(ego_exe):
                subprocess.Popen([ego_exe, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return (True, target)
        except Exception:
            pass
        if explicit == "ego":
            return (False, "Ego browser could not be opened.")

    # 3. Chrome executable directly (never Edge)
    try:
        from actions.browser_session import locate_browser_executable

        chrome_exe = locate_browser_executable("chrome")
        if chrome_exe and "msedge" not in chrome_exe.lower() and os.path.exists(chrome_exe):
            subprocess.Popen([chrome_exe, target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return (True, target)
    except Exception as exc:
        return (False, str(exc))

    return (False, "Neither Ego Lite nor Google Chrome is available.")


def _input_css(sc: float, radius: int = 10) -> str:
    pal = notch_palette()
    return (
        f"background: {pal.card_css}; color: {pal.text_hex}; "
        f"border: 1px solid {pal.card_border_css}; border-radius: {round(radius * sc)}px; "
        f"padding: {round(4 * sc)}px {round(10 * sc)}px;"
    )


def _pill_btn_css(sc: float, active: bool = False, danger: bool = False, radius: int = 9) -> str:
    pal = notch_palette()
    rad = round(radius * sc)
    if danger:
        return (
            f"QPushButton {{ background: rgba(255, 45, 75, 0.14); color: {pal.red_hex}; "
            f"border: 1px solid rgba(255, 45, 75, 0.40); border-radius: {rad}px; "
            f"padding: {round(3 * sc)}px {round(10 * sc)}px; }}"
            f"QPushButton:hover {{ background: rgba(255, 45, 75, 0.28); color: {pal.text_hex}; }}"
        )
    if active:
        return (
            f"QPushButton {{ background: {pal.pill_active_css}; color: {pal.pill_active_fg_hex}; "
            f"border: none; border-radius: {rad}px; padding: {round(4 * sc)}px {round(12 * sc)}px; }}"
            f"QPushButton:hover {{ border: 1px solid {pal.text_hex}; }}"
        )
    return (
        f"QPushButton {{ background: {pal.card_css}; color: {pal.text_hex}; "
        f"border: 1px solid {pal.card_border_css}; border-radius: {rad}px; "
        f"padding: {round(3 * sc)}px {round(10 * sc)}px; }}"
        f"QPushButton:hover {{ background: {pal.card_hover_css}; border-color: {pal.accent_hex}; }}"
    )


def _autostart_is_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_READ,
        ) as reg:
            val, _ = winreg.QueryValueEx(reg, "JARVIS_AI")
            return bool(str(val or "").strip())
    except Exception:
        return False


class _TogglePillButton(QPushButton):
    """Settings toggle button with explicit ON / OFF text badge and animated-style switch track."""

    def __init__(self, label: str = "", checked: bool = False, scale: float = 1.0, compact: bool = False, parent=None):
        super().__init__(parent)
        self._label = str(label or "")
        self._checked_state = bool(checked)
        self._sc = max(0.5, float(scale))
        self._compact = bool(compact)
        self._hovered = False
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(round((24 if self._compact else 28) * self._sc))
        if self._compact:
            self.setMinimumWidth(round(78 * self._sc))
        self._sync_accessible_text()

    def _sync_accessible_text(self) -> None:
        state_txt = "ON" if self._checked_state else "OFF"
        self.setText(f"{self._label} ({state_txt})" if self._label else state_txt)

    def set_on(self, on: bool) -> None:
        val = bool(on)
        if val != self._checked_state:
            self._checked_state = val
            self._sync_accessible_text()
            self.update()
        else:
            self._sync_accessible_text()

    def is_on(self) -> bool:
        return self._checked_state

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        pal = notch_palette()
        sc = self._sc
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rad = min(8.0 * sc, rect.height() * 0.45)

        accent = QColor(pal.accent_hex)
        if self._checked_state:
            bg = QColor(accent.red(), accent.green(), accent.blue(), 42 if self._hovered else 28)
            border = QColor(accent.red(), accent.green(), accent.blue(), 220 if self._hovered else 155)
        else:
            bg = QColor(255, 255, 255, 22 if self._hovered else 10)
            border = QColor(accent.red(), accent.green(), accent.blue(), 120) if self._hovered else QColor(255, 255, 255, 34)

        p.setBrush(bg)
        p.setPen(QPen(border, 1.0))
        p.drawRoundedRect(rect, rad, rad)

        # Right-side switch + ON/OFF state label
        pad_x = 10.0 * sc
        sw_w = 28.0 * sc
        sw_h = 15.0 * sc
        sw_x = rect.right() - pad_x - sw_w
        sw_y = rect.center().y() - sw_h * 0.5
        sw_rect = QRectF(sw_x, sw_y, sw_w, sw_h)

        if self._checked_state:
            p.setBrush(accent)
            p.setPen(Qt.PenStyle.NoPen)
        else:
            p.setBrush(QColor(255, 255, 255, 28))
            p.setPen(QPen(QColor(255, 255, 255, 55), 1.0))
        p.drawRoundedRect(sw_rect, sw_h * 0.5, sw_h * 0.5)

        knob_d = sw_h - 4.0 * sc
        knob_x = (sw_rect.right() - knob_d - 2.0 * sc) if self._checked_state else (sw_rect.left() + 2.0 * sc)
        knob_y = sw_rect.center().y() - knob_d * 0.5
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffffff") if self._checked_state else QColor(pal.text_dim_hex))
        p.drawEllipse(QRectF(knob_x, knob_y, knob_d, knob_d))

        state_txt = "ON" if self._checked_state else "OFF"
        st_font = QFont("Montserrat", max(6, round(7.2 * sc)), QFont.Weight.Bold)
        p.setFont(st_font)
        st_fm = QFontMetrics(st_font)
        st_w = max(24.0 * sc, st_fm.horizontalAdvance("OFF") + 2.0)
        st_rect = QRectF(sw_x - 6.0 * sc - st_w, rect.top(), st_w, rect.height())
        p.setPen(accent if self._checked_state else QColor(pal.text_dim_hex))
        p.drawText(st_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, state_txt)

        if self._label:
            lbl_font = QFont("Montserrat", max(7, round(8.0 * sc)), QFont.Weight.DemiBold)
            p.setFont(lbl_font)
            lbl_fm = QFontMetrics(lbl_font)
            lbl_left = rect.left() + pad_x
            lbl_max_w = max(20.0, st_rect.left() - lbl_left - 6.0 * sc)
            elided = lbl_fm.elidedText(self._label, Qt.TextElideMode.ElideRight, int(lbl_max_w))
            p.setPen(QColor(pal.text_hex) if self._checked_state else QColor(pal.text_med_hex))
            p.drawText(
                QRectF(lbl_left, rect.top(), lbl_max_w, rect.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided,
            )
        p.end()


def _icon_circle_btn(size: int, sc: float) -> QPushButton:
    b = QPushButton()
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setFixedSize(round(size * sc), round(size * sc))
    return b


def _scroll_area(sc: float) -> QScrollArea:
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.Shape.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    sa.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    sa.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }" + _NO_SCROLLBAR_STYLE)
    sa.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return sa


# ── Shared Focus & Timer Controller ──────────────────────────────────────────


class FocusController:
    """Shared state for Pomodoro Focus + Hydration synced between Home & Timers."""

    def __init__(self) -> None:
        try:
            from memory.config_manager import get_notch_settings

            cfg = get_notch_settings()
        except Exception:
            cfg = {}
        self.focus_minutes = int(cfg.get("focus_minutes", 25))
        self.break_minutes = int(cfg.get("break_minutes", 5))
        self.total_sessions = int(cfg.get("focus_sessions", 4))
        self.hydration_minutes = int(cfg.get("hydration_minutes", 45))

        self.mode = "focus"  # focus | countdown | stopwatch | hydration
        self.phase = "focus"  # focus | break
        self.session_idx = 2 if False else 1
        self.completed_today = 0
        self.running = False
        self.total_sec = float(self.focus_minutes * 60)
        self.remaining_sec = float(self.focus_minutes * 60)
        self._ends_mono: Optional[float] = None
        self.countdown_total_sec = 600.0
        self.countdown_label = "Countdown"
        self.hydration_running = False
        self.hydration_remaining = float(self.hydration_minutes * 60)
        self._hyd_ends_mono: Optional[float] = None

    def reload_config(self) -> None:
        try:
            from memory.config_manager import get_notch_settings

            cfg = get_notch_settings()
            self.focus_minutes = int(cfg.get("focus_minutes", self.focus_minutes))
            self.break_minutes = int(cfg.get("break_minutes", self.break_minutes))
            self.total_sessions = int(cfg.get("focus_sessions", self.total_sessions))
            self.hydration_minutes = int(cfg.get("hydration_minutes", self.hydration_minutes))
            if not self.running and self.phase == "focus" and abs(self.remaining_sec - self.total_sec) < 1.0:
                self.total_sec = float(self.focus_minutes * 60)
                self.remaining_sec = self.total_sec
        except Exception:
            pass

    def current_focus_remaining(self) -> float:
        if self.running and self._ends_mono is not None:
            self.remaining_sec = max(0.0, self._ends_mono - time.monotonic())
        return self.remaining_sec

    def current_hydration_remaining(self) -> float:
        if self.hydration_running and self._hyd_ends_mono is not None:
            self.hydration_remaining = max(0.0, self._hyd_ends_mono - time.monotonic())
        return self.hydration_remaining

    def toggle_focus(self) -> bool:
        rem = self.current_focus_remaining()
        if self.running:
            self.remaining_sec = rem
            self.running = False
            self._ends_mono = None
        else:
            if rem <= 0.5:
                self.remaining_sec = self.total_sec
            self._ends_mono = time.monotonic() + self.remaining_sec
            self.running = True
        return self.running

    def reset_focus(self) -> None:
        self.running = False
        self._ends_mono = None
        self.total_sec = float((self.focus_minutes if self.phase == "focus" else self.break_minutes) * 60)
        self.remaining_sec = self.total_sec

    def advance_focus(self, completed: bool = False) -> str:
        """Advance from focus -> break or break -> next focus; returns completion label if phase completed."""
        finished_lbl = ""
        if self.phase == "focus":
            if completed:
                self.completed_today += 1
                finished_lbl = f"Focus {self.session_idx} of {self.total_sessions} complete"
            self.phase = "break"
            self.total_sec = float(self.break_minutes * 60)
        else:
            if completed:
                finished_lbl = "Break complete"
            self.phase = "focus"
            self.session_idx = (self.session_idx % self.total_sessions) + 1
            self.total_sec = float(self.focus_minutes * 60)
        self.remaining_sec = self.total_sec
        self.running = False
        self._ends_mono = None
        return finished_lbl

    def toggle_hydration(self) -> bool:
        rem = self.current_hydration_remaining()
        if self.hydration_running:
            self.hydration_remaining = rem
            self.hydration_running = False
            self._hyd_ends_mono = None
        else:
            if rem <= 0.5:
                self.hydration_remaining = float(self.hydration_minutes * 60)
            self._hyd_ends_mono = time.monotonic() + self.hydration_remaining
            self.hydration_running = True
        return self.hydration_running

    def reset_hydration(self) -> None:
        self.hydration_running = False
        self._hyd_ends_mono = None
        self.hydration_remaining = float(self.hydration_minutes * 60)

    def poll_completion(self) -> Optional[tuple[str, str]]:
        """Check if focus/hydration timer just finished; returns (title, body) or None."""
        if self.running and self.current_focus_remaining() <= 0.0:
            lbl = self.advance_focus(completed=True)
            return ("TIMER FINISHED", lbl or "Focus interval finished!")
        if self.hydration_running and self.current_hydration_remaining() <= 0.0:
            self.reset_hydration()
            return ("TIMER FINISHED", "💧 Hydration reminder — time to drink water!")
        return None

    def home_status(self) -> tuple[str, str, bool]:
        rem = max(0, int(round(self.current_focus_remaining())))
        mm, ss = divmod(rem, 60)
        status = "Focusing" if (self.running and self.phase == "focus") else (
            "On Break" if (self.running and self.phase == "break") else (
                "Paused" if rem < int(self.total_sec) else "Ready"
            )
        )
        return (f"{mm:02d}:{ss:02d}", status, self.running)


# ── Base Page Mixin ──────────────────────────────────────────────────────────


class _ClickableCard(QFrame):
    clicked = pyqtSignal()

    def __init__(self, scale: float, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = scale
        self._press_pos: Optional[QPoint] = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._press_pos is not None:
            if (event.position().toPoint() - self._press_pos).manhattanLength() <= 10:
                child = self.childAt(event.position().toPoint())
                if not isinstance(child, QPushButton):
                    self.clicked.emit()
        self._press_pos = None
        super().mouseReleaseEvent(event)


# ── 1. Home Page ─────────────────────────────────────────────────────────────


class HomePage(QWidget):
    """Home overview: 12h clock (top-left), CPU & RAM (top-right), Screen Time & Focus cards, and bottom JARVIS chat input."""

    navigate_requested = pyqtSignal(str)
    focus_toggle_requested = pyqtSignal()
    chat_submitted = pyqtSignal(str)
    _data_sig = pyqtSignal(object)

    def __init__(self, focus_ctrl: FocusController, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._focus = focus_ctrl
        self._inflight = False
        self._active = False
        self._history_items: list[tuple[str, str]] = []
        self._rendered_history: list[tuple[str, str]] = []
        self._rendered_pal_sig: Optional[tuple] = None
        self._in_chat_mode = False
        self._poll_counter = 0
        self._last_transcript_txt = ""
        self._data_sig.connect(self._apply_snapshot)
        self.setStyleSheet("background: transparent;")

        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._on_tick)

        self._build_ui()
        self.retheme()

    def _card_header(self, icon_name: str, title: str) -> tuple[QHBoxLayout, QLabel, QLabel]:
        sc = self._sc
        row = QHBoxLayout()
        row.setSpacing(round(6 * sc))
        ic = QLabel()
        ic.setFixedSize(round(13 * sc), round(13 * sc))
        ic.setProperty("icon_name", icon_name)
        row.addWidget(ic)
        lbl = QLabel(title.upper())
        lbl.setFont(QFont("Montserrat", max(7, round(8.0 * sc)), QFont.Weight.DemiBold))
        row.addWidget(lbl, stretch=1)
        return (row, ic, lbl)

    def _build_ui(self) -> None:
        sc = self._sc
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(round(7 * sc))

        # ── Top Row: 12h Local Time (left) + CPU/RAM usage in top-right corner
        top_row = QHBoxLayout()
        top_row.setSpacing(round(10 * sc))

        time_col = QVBoxLayout()
        time_col.setSpacing(round(1 * sc))
        self._clock_lbl = QLabel(self._format_12h_now())
        self._clock_lbl.setFont(QFont("Montserrat", max(14, round(20 * sc)), QFont.Weight.Bold))
        time_col.addWidget(self._clock_lbl)

        self._reply_lbl = QLabel("Ready to assist")
        self._reply_lbl.setFont(QFont("Montserrat", max(7, round(8.2 * sc))))
        time_col.addWidget(self._reply_lbl)
        top_row.addLayout(time_col, stretch=1)

        self._btn_overview = QPushButton("Overview")
        self._btn_overview.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_overview.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_overview.setFixedHeight(round(22 * sc))
        self._btn_overview.setFont(QFont("Montserrat", max(7, round(7.6 * sc)), QFont.Weight.DemiBold))
        self._btn_overview.clicked.connect(lambda: self.set_chat_mode(False))
        self._btn_overview.hide()
        top_row.addWidget(self._btn_overview, alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # Compact CPU & RAM pill in the right top corner
        self._sys_card = _ClickableCard(sc)
        self._sys_card.clicked.connect(lambda: self.navigate_requested.emit("system"))
        sy_l = QHBoxLayout(self._sys_card)
        sy_l.setContentsMargins(round(8 * sc), round(4 * sc), round(8 * sc), round(4 * sc))
        sy_l.setSpacing(round(8 * sc))
        self._sys_cpu_ring = RingGauge("CPU", "--%", scale=sc * 0.85, stroke_px=3.4, value_font_px=7.8)
        self._sys_ram_ring = RingGauge("RAM", "--%", scale=sc * 0.85, stroke_px=3.4, value_font_px=7.8)
        for rg in (self._sys_cpu_ring, self._sys_ram_ring):
            rg.setFixedSize(round(40 * sc), round(44 * sc))
            sy_l.addWidget(rg)
        top_row.addWidget(self._sys_card, alignment=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        outer.addLayout(top_row)

        # ── Middle Stack: 0 = Overview (Screen Time + Focus), 1 = Conversation History
        self._mid_stack = QStackedWidget()
        self._mid_stack.setStyleSheet("background: transparent;")

        overview_w = QWidget()
        overview_w.setStyleSheet("background: transparent;")
        cards_row = QHBoxLayout(overview_w)
        cards_row.setContentsMargins(0, 0, 0, 0)
        cards_row.setSpacing(round(9 * sc))

        # Card 1: Screen Time
        self._st_card = _ClickableCard(sc)
        self._st_card.clicked.connect(lambda: self.navigate_requested.emit("screen_time"))
        st_l = QHBoxLayout(self._st_card)
        st_l.setContentsMargins(round(11 * sc), round(8 * sc), round(11 * sc), round(8 * sc))
        st_l.setSpacing(round(8 * sc))

        st_left = QVBoxLayout()
        st_left.setSpacing(round(3 * sc))
        st_hdr, self._st_ic, self._st_hdr_lbl = self._card_header("screen_time", "Screen Time")
        st_left.addLayout(st_hdr)

        self._st_total_lbl = QLabel("0m")
        self._st_total_lbl.setFont(QFont("Montserrat", max(13, round(17 * sc)), QFont.Weight.Bold))
        st_left.addWidget(self._st_total_lbl)

        app_row = QHBoxLayout()
        app_row.setSpacing(round(5 * sc))
        self._st_app_badge = QLabel("A")
        self._st_app_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._st_app_badge.setFixedSize(round(15 * sc), round(15 * sc))
        self._st_app_badge.setFont(QFont("Montserrat", max(6, round(7.0 * sc)), QFont.Weight.Bold))
        app_row.addWidget(self._st_app_badge)
        self._st_top_app_lbl = QLabel("Collecting…")
        self._st_top_app_lbl.setFont(QFont("Montserrat", max(7, round(8.0 * sc))))
        app_row.addWidget(self._st_top_app_lbl, stretch=1)
        st_left.addLayout(app_row)
        st_l.addLayout(st_left, stretch=1)

        self._st_chart = MiniWeekBarChart(scale=sc, show_labels=False)
        self._st_chart.setFixedSize(round(78 * sc), round(46 * sc))
        st_l.addWidget(self._st_chart, alignment=Qt.AlignmentFlag.AlignBottom)
        cards_row.addWidget(self._st_card, stretch=1)

        # Card 2: Focus
        self._foc_card = _ClickableCard(sc)
        self._foc_card.clicked.connect(lambda: self.navigate_requested.emit("timers"))
        fc_l = QVBoxLayout(self._foc_card)
        fc_l.setContentsMargins(round(11 * sc), round(8 * sc), round(11 * sc), round(8 * sc))
        fc_l.setSpacing(round(4 * sc))

        fc_hdr, self._fc_ic, self._fc_hdr_lbl = self._card_header("timers", "Focus")
        fc_l.addLayout(fc_hdr)

        mid_row = QHBoxLayout()
        mid_row.setSpacing(round(8 * sc))
        txt_col = QVBoxLayout()
        txt_col.setSpacing(round(1 * sc))
        self._foc_time_lbl = QLabel("25:00")
        self._foc_time_lbl.setFont(QFont("Montserrat", max(13, round(17 * sc)), QFont.Weight.Bold))
        txt_col.addWidget(self._foc_time_lbl)
        self._foc_status_lbl = QLabel("Ready")
        self._foc_status_lbl.setFont(QFont("Montserrat", max(7, round(8.0 * sc))))
        txt_col.addWidget(self._foc_status_lbl)
        mid_row.addLayout(txt_col, stretch=1)

        self._foc_btn = _icon_circle_btn(34, sc)
        self._foc_btn.clicked.connect(self._on_focus_btn)
        mid_row.addWidget(self._foc_btn)
        fc_l.addLayout(mid_row)
        cards_row.addWidget(self._foc_card, stretch=1)
        self._mid_stack.addWidget(overview_w)

        # Index 1: Conversation History (replaces Screen Time & Focus once user starts typing)
        hist_w = QWidget()
        hist_w.setStyleSheet("background: transparent;")
        hw_l = QVBoxLayout(hist_w)
        hw_l.setContentsMargins(0, 0, 0, 0)
        hw_l.setSpacing(round(4 * sc))
        self._hist_scroll = _scroll_area(sc)
        self._hist_host = QWidget()
        self._hist_lay = QVBoxLayout(self._hist_host)
        self._hist_lay.setContentsMargins(0, round(2 * sc), round(2 * sc), round(2 * sc))
        self._hist_lay.setSpacing(round(5 * sc))
        self._hist_lay.addStretch(1)
        self._hist_scroll.setWidget(self._hist_host)
        hw_l.addWidget(self._hist_scroll, stretch=1)
        self._mid_stack.addWidget(hist_w)

        outer.addWidget(self._mid_stack, stretch=1)

        # ── Bottom Row: Chat text box with JARVIS
        chat_row = QHBoxLayout()
        chat_row.setSpacing(round(6 * sc))
        self._chat_input = QLineEdit()
        self._chat_input.setPlaceholderText("Message JARVIS…")
        self._chat_input.setFixedHeight(round(28 * sc))
        self._chat_input.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        self._chat_input.textChanged.connect(self._on_chat_typing)
        self._chat_input.returnPressed.connect(self._on_chat_submit)
        chat_row.addWidget(self._chat_input, stretch=1)

        self._btn_chat_send = QPushButton("Send")
        self._btn_chat_send.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_chat_send.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_chat_send.setFixedHeight(round(28 * sc))
        self._btn_chat_send.setFont(QFont("Montserrat", max(7, round(8.5 * sc)), QFont.Weight.Bold))
        self._btn_chat_send.clicked.connect(self._on_chat_submit)
        chat_row.addWidget(self._btn_chat_send)
        outer.addLayout(chat_row)

    @staticmethod
    def _format_12h_now() -> str:
        return datetime.now().strftime("%I:%M %p").lstrip("0")

    def _on_chat_typing(self, txt: str) -> None:
        if self._in_chat_mode:
            return
        if str(txt or "").strip():
            self.set_chat_mode(True)

    def set_chat_mode(self, enabled: bool) -> None:
        want = bool(enabled)
        if want == self._in_chat_mode:
            return
        self._in_chat_mode = want
        self._mid_stack.setCurrentIndex(1 if want else 0)
        self._btn_overview.setVisible(want)
        if want:
            self._render_history()

    def set_conversation_history(self, items: list[tuple[str, str]]) -> None:
        new_items = list(items[-30:])
        if new_items == self._history_items:
            return
        self._history_items = new_items
        if self._in_chat_mode:
            self._render_history()

    def _make_history_card(self, role: str, msg: str, pal) -> QFrame:
        sc = self._sc
        is_user = str(role).lower() == "you"
        card = QFrame()
        card.setProperty("chat_role", "you" if is_user else "jarvis")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(round(9 * sc), round(4 * sc), round(9 * sc), round(4 * sc))
        cl.setSpacing(round(1 * sc))
        rlbl = QLabel("YOU" if is_user else "JARVIS")
        rlbl.setFont(QFont("Montserrat", max(6, round(7.0 * sc)), QFont.Weight.Bold))
        rlbl.setProperty("chat_part", "role_you" if is_user else "role_jarvis")
        cl.addWidget(rlbl)
        mlbl = QLabel(str(msg))
        mlbl.setWordWrap(True)
        mlbl.setFont(QFont("Montserrat", max(7, round(8.4 * sc))))
        mlbl.setProperty("chat_part", "msg")
        cl.addWidget(mlbl)
        return card

    def _apply_history_host_css(self, pal) -> None:
        sc = self._sc
        rad = round(9 * sc)
        bw = round(3 * sc)
        self._hist_host.setStyleSheet(
            f'QFrame[chat_role="you"] {{ background: {pal.card_hover_css}; border: 1px solid {pal.card_border_css}; border-right: {bw}px solid {pal.accent_hex}; border-radius: {rad}px; }}'
            f'QFrame[chat_role="jarvis"] {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-left: {bw}px solid {pal.accent_hex}; border-radius: {rad}px; }}'
            f'QLabel[chat_part="role_you"] {{ color: {pal.text_dim_hex}; background: transparent; border: none; }}'
            f'QLabel[chat_part="role_jarvis"] {{ color: {pal.accent_hex}; background: transparent; border: none; }}'
            f'QLabel[chat_part="msg"] {{ color: {pal.text_hex}; background: transparent; border: none; }}'
        )

    def _render_history(self) -> None:
        pal = notch_palette()
        pal_sig = (pal.accent_hex, pal.card_css, pal.card_hover_css, pal.text_hex, pal.text_dim_hex)
        sc = self._sc

        if self._rendered_pal_sig == pal_sig and self._history_items == self._rendered_history and self._hist_lay.count() > 1:
            return

        # Fast incremental path: single message appended under unchanged theme
        if (
            self._rendered_pal_sig == pal_sig
            and self._rendered_history
            and len(self._history_items) == len(self._rendered_history) + 1
            and self._history_items[:-1] == self._rendered_history
        ):
            role, msg = self._history_items[-1]
            card = self._make_history_card(role, msg, pal)
            self._hist_lay.insertWidget(self._hist_lay.count() - 1, card)
            self._rendered_history = list(self._history_items)
            try:
                sb = self._hist_scroll.verticalScrollBar()
                sb.setValue(sb.maximum())
            except Exception:
                pass
            return

        self._apply_history_host_css(pal)
        while self._hist_lay.count() > 1:
            it = self._hist_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        self._rendered_pal_sig = pal_sig
        if not self._history_items:
            self._rendered_history = []
            empty = QLabel("Type your instruction below to chat with JARVIS…")
            empty.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
            empty.setStyleSheet(f"color: {pal.text_dim_hex}; padding: {round(10 * sc)}px;")
            self._hist_lay.insertWidget(0, empty)
            return

        for idx, (role, msg) in enumerate(self._history_items):
            self._hist_lay.insertWidget(idx, self._make_history_card(role, msg, pal))

        self._rendered_history = list(self._history_items)
        try:
            sb = self._hist_scroll.verticalScrollBar()
            sb.setValue(sb.maximum())
        except Exception:
            pass

    def set_transcript(self, text: str) -> None:
        clean = " ".join(str(text or "").splitlines()).strip()
        if clean:
            short = clean if len(clean) <= 52 else clean[:51] + "…"
            if short != self._last_transcript_txt:
                self._last_transcript_txt = short
                self._reply_lbl.setText(short)

    def _on_chat_submit(self) -> None:
        txt = (self._chat_input.text() or "").strip()
        if not txt:
            return
        self.set_chat_mode(True)
        self._chat_input.blockSignals(True)
        self._chat_input.clear()
        self._chat_input.blockSignals(False)
        self._history_items.append(("you", txt))
        self.set_transcript(f"You: {txt}")
        self._render_history()
        self.chat_submitted.emit(txt)

    def _on_focus_btn(self) -> None:
        self._focus.toggle_focus()
        self._sync_focus_card()
        self.focus_toggle_requested.emit()

    def _sync_focus_card(self) -> None:
        pal = notch_palette()
        sc = self._sc
        time_str, status_str, is_running = self._focus.home_status()
        if self._foc_time_lbl.text() != time_str:
            self._foc_time_lbl.setText(time_str)
        if self._foc_status_lbl.text() != status_str:
            self._foc_status_lbl.setText(status_str)
        foc_sig = (is_running, pal.pill_active_css, pal.pill_active_fg_hex, pal.text_hex)
        if getattr(self, "_last_foc_sig", None) == foc_sig:
            return
        self._last_foc_sig = foc_sig
        isz = round(13 * sc)
        icon_name = "pause" if is_running else "play"
        if is_running:
            self._foc_btn.setIcon(get_notch_icon(icon_name, pal.pill_active_fg_hex, size=isz))
            self._foc_btn.setStyleSheet(
                f"QPushButton {{ background: {pal.pill_active_css}; border: none; border-radius: {round(17 * sc)}px; }}"
            )
        else:
            self._foc_btn.setIcon(get_notch_icon(icon_name, pal.text_hex, size=isz))
            self._foc_btn.setStyleSheet(
                f"QPushButton {{ background: {pal.pill_bg_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(17 * sc)}px; }}"
                f"QPushButton:hover {{ border-color: {pal.accent_hex}; }}"
            )
        self._foc_btn.setIconSize(QSize(isz, isz))

    def _on_tick(self) -> None:
        if not self._active:
            return
        now_txt = self._format_12h_now()
        if self._clock_lbl.text() != now_txt:
            self._clock_lbl.setText(now_txt)
        self._sync_focus_card()
        self._poll_counter += 1
        if self._poll_counter >= 4:
            self._poll_counter = 0
            self.refresh_async()

    def show_countdown_timer(self, duration_sec: float, label: str = "Timer") -> None:
        """Immediately switch to Countdown view and display a newly started timer."""
        dur = max(1.0, float(duration_sec))
        self._active_timers = [
            {
                "id": "hud_live",
                "label": str(label or "Timer").strip() or "Timer",
                "duration_sec": dur,
                "remaining_sec": dur,
                "status": "running",
            }
        ]
        self._select_mode("countdown")
        self._poll_backend_timers()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if active:
            self._clock_lbl.setText(self._format_12h_now())
            self._sync_focus_card()
            self.refresh_async()
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._tick.stop()

    def refresh_async(self) -> None:
        if self._inflight:
            return
        self._inflight = True

        def _work():
            snap: dict[str, Any] = {}
            try:
                from gui.base import _metrics

                m = _metrics.snapshot()
                snap["cpu"] = float(m.get("cpu", 0.0))
                snap["mem"] = float(m.get("mem", 0.0))
            except Exception:
                snap["cpu"] = snap["mem"] = 0.0

            try:
                from services.screen_time import get_screen_time_tracker

                snap["st"] = get_screen_time_tracker().get_summary()
            except Exception:
                snap["st"] = {}

            try:
                self._data_sig.emit(snap)
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-home-poll").start()

    def _apply_snapshot(self, snap: dict) -> None:
        self._inflight = False
        if not isinstance(snap, dict):
            return
        cpu = max(0.0, min(100.0, float(snap.get("cpu", 0.0))))
        mem = max(0.0, min(100.0, float(snap.get("mem", 0.0))))
        self._sys_cpu_ring.set_value(cpu / 100.0, f"{cpu:.0f}%", label="CPU")
        self._sys_ram_ring.set_value(mem / 100.0, f"{mem:.0f}%", label="RAM")

        st = snap.get("st") or {}
        if st:
            self._st_total_lbl.setText(str(st.get("total_formatted") or "0m"))
            top = st.get("top_app")
            if top:
                name = str(top.get("name") or "")
                self._st_app_badge.setText(name[:1].upper() or "A")
                self._st_top_app_lbl.setText(name if len(name) <= 18 else name[:17] + "…")
            elif not st.get("enabled", True):
                self._st_app_badge.setText("○")
                self._st_top_app_lbl.setText("Tracking off")
            else:
                self._st_app_badge.setText("•")
                self._st_top_app_lbl.setText("No activity yet")
            week = st.get("week") or []
            if week:
                self._st_chart.set_data(week)
        self._sync_focus_card()

    def apply_external_system(self, sdata: dict) -> None:
        cpu = max(0.0, min(100.0, float(sdata.get("cpu", 0.0))))
        mem = max(0.0, min(100.0, float(sdata.get("mem", 0.0))))
        self._sys_cpu_ring.set_value(cpu / 100.0, f"{cpu:.0f}%", label="CPU")
        self._sys_ram_ring.set_value(mem / 100.0, f"{mem:.0f}%", label="RAM")

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        card_rad = round(13 * sc)
        card_css = (
            f"_ClickableCard {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {card_rad}px; }}"
            f"_ClickableCard:hover {{ background: {pal.card_hover_css}; border-color: {pal.accent_hex}; }}"
        )
        for card in (self._st_card, self._sys_card, self._foc_card):
            card.setStyleSheet(card_css)

        isz = round(12 * sc)
        for ic_lbl, hdr_lbl in ((self._st_ic, self._st_hdr_lbl), (self._fc_ic, self._fc_hdr_lbl)):
            iname = str(ic_lbl.property("icon_name") or "home")
            ic_lbl.setPixmap(get_notch_icon(iname, pal.text_dim_hex, size=isz).pixmap(isz, isz))
            hdr_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent; border: none;")

        for big in (self._clock_lbl, self._st_total_lbl, self._foc_time_lbl):
            big.setStyleSheet(f"color: {pal.text_hex}; background: transparent; border: none;")
        for dim in (self._reply_lbl, self._st_top_app_lbl, self._foc_status_lbl):
            dim.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent; border: none;")
        self._st_app_badge.setStyleSheet(
            f"background: {pal.accent_ghost_hex}; color: {pal.accent_hex}; "
            f"border: 1px solid {pal.card_border_css}; border-radius: {round(4 * sc)}px;"
        )
        self._chat_input.setStyleSheet(_input_css(sc, radius=11))
        self._btn_chat_send.setStyleSheet(_pill_btn_css(sc, active=True, radius=11))
        self._btn_overview.setStyleSheet(_pill_btn_css(sc, radius=9))
        self._sync_focus_card()
        self._st_chart.update()
        self._sys_cpu_ring.update()
        self._sys_ram_ring.update()
        if self._in_chat_mode:
            self._render_history()
        self._sys_ram_ring.update()


# ── 2. System Page ───────────────────────────────────────────────────────────


def _fmt_rate(bps: float) -> str:
    kbps = max(0.0, float(bps)) / 1024.0
    if kbps >= 1024.0:
        return f"{kbps / 1024.0:.1f} MB/s"
    return f"{kbps:.0f} KB/s"


class SystemPage(QWidget):
    """2x2 grid: Battery | Network / Performance | Volume matching System.png."""

    _data_sig = pyqtSignal(object)
    _vol_done_sig = pyqtSignal(object)

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._active = False
        self._inflight = False
        self._last_net_io = None
        self._last_net_t = 0.0
        self._last_slow_probe = 0.0
        self._cached_ssid = ""
        self._cached_net_meta = ""
        self._cached_bat_health = ""
        self._cached_audio_dev = "System Output"
        self._cached_devices: list[str] = []
        self._vol_dragging = False
        self._last_vol_icon_sig: Optional[tuple] = None
        self._data_sig.connect(self._apply_snapshot)
        self._vol_done_sig.connect(self._on_vol_done)
        self.setStyleSheet("background: transparent;")

        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self.refresh_async)

        self._build_ui()
        self.retheme()

    def _build_ui(self) -> None:
        sc = self._sc
        outer = QVBoxLayout(self)
        outer.setContentsMargins(round(2 * sc), 0, round(2 * sc), 0)
        outer.setSpacing(0)

        top_row = QHBoxLayout()
        top_row.setSpacing(round(12 * sc))

        # ── Top-Left: Battery
        bat_w = QWidget()
        bat_w.setStyleSheet("background: transparent;")
        bl = QVBoxLayout(bat_w)
        bl.setContentsMargins(0, round(2 * sc), round(6 * sc), round(6 * sc))
        bl.setSpacing(round(6 * sc))

        bhdr = QHBoxLayout()
        self._bat_ic = QLabel()
        self._bat_ic.setFixedSize(round(14 * sc), round(14 * sc))
        bhdr.addWidget(self._bat_ic)
        self._bat_title = QLabel("Battery")
        self._bat_title.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        bhdr.addWidget(self._bat_title, stretch=1)
        self._bat_health_lbl = QLabel("")
        self._bat_health_lbl.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        bhdr.addWidget(self._bat_health_lbl)
        bl.addLayout(bhdr)

        bmid = QHBoxLayout()
        bmid.setSpacing(round(6 * sc))
        self._bat_pct_lbl = QLabel("--%")
        self._bat_pct_lbl.setFont(QFont("Montserrat", max(14, round(21 * sc)), QFont.Weight.Bold))
        bmid.addWidget(self._bat_pct_lbl)
        self._bat_bolt_ic = QLabel()
        self._bat_bolt_ic.setFixedSize(round(13 * sc), round(13 * sc))
        bmid.addWidget(self._bat_bolt_ic)
        self._bat_state_lbl = QLabel("Checking…")
        self._bat_state_lbl.setFont(QFont("Montserrat", max(7, round(8.8 * sc))))
        bmid.addWidget(self._bat_state_lbl, stretch=1)
        bl.addLayout(bmid)

        self._bat_bar = HorizontalProgressBar(scale=sc)
        bl.addWidget(self._bat_bar)

        # Compatibility labels for direct inspection if needed
        self._sys_cpu_lbl = QLabel("CPU\n--%")
        self._sys_ram_lbl = QLabel("RAM\n--%")
        self._sys_bat_lbl = QLabel("BAT\n--")

        # ── Top-Right: Network
        net_w = QWidget()
        net_w.setStyleSheet("background: transparent;")
        nl = QVBoxLayout(net_w)
        nl.setContentsMargins(round(6 * sc), round(2 * sc), 0, round(6 * sc))
        nl.setSpacing(round(5 * sc))

        nhdr = QHBoxLayout()
        self._net_ic = QLabel()
        self._net_ic.setFixedSize(round(14 * sc), round(14 * sc))
        nhdr.addWidget(self._net_ic)
        self._net_title = QLabel("Network")
        self._net_title.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        nhdr.addWidget(self._net_title, stretch=1)
        nl.addLayout(nhdr)

        nmid = QHBoxLayout()
        nmid.setSpacing(round(8 * sc))
        self._net_ssid_lbl = QLabel("Connected")
        self._net_ssid_lbl.setFont(QFont("Montserrat", max(13, round(18 * sc)), QFont.Weight.Bold))
        nmid.addWidget(self._net_ssid_lbl, stretch=1)
        self._net_meta_lbl = QLabel("")
        self._net_meta_lbl.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        nmid.addWidget(self._net_meta_lbl)
        nl.addLayout(nmid)

        rates = QHBoxLayout()
        rates.setSpacing(round(8 * sc))
        self._net_down_lbl = QLabel("↓ 0 KB/s")
        self._net_down_lbl.setFont(QFont("Montserrat", max(7, round(8.8 * sc))))
        rates.addWidget(self._net_down_lbl)
        self._net_down_spark = SparklineGraph(max_scale=0.0, scale=sc)
        self._net_down_spark.setFixedSize(round(52 * sc), round(16 * sc))
        rates.addWidget(self._net_down_spark)

        self._net_up_lbl = QLabel("↑ 0 KB/s")
        self._net_up_lbl.setFont(QFont("Montserrat", max(7, round(8.8 * sc))))
        rates.addWidget(self._net_up_lbl)
        self._net_up_spark = SparklineGraph(max_scale=0.0, scale=sc)
        self._net_up_spark.setFixedSize(round(52 * sc), round(16 * sc))
        rates.addWidget(self._net_up_spark)
        nl.addLayout(rates)

        self._vdiv1 = QFrame()
        self._vdiv1.setFixedWidth(1)
        top_row.addWidget(bat_w, stretch=1)
        top_row.addWidget(self._vdiv1)
        top_row.addWidget(net_w, stretch=1)
        outer.addLayout(top_row, stretch=1)

        self._hdiv = QFrame()
        self._hdiv.setFixedHeight(1)
        outer.addWidget(self._hdiv)

        bot_row = QHBoxLayout()
        bot_row.setSpacing(round(12 * sc))

        # ── Bottom-Left: Performance
        perf_w = QWidget()
        perf_w.setStyleSheet("background: transparent;")
        pl = QVBoxLayout(perf_w)
        pl.setContentsMargins(0, round(6 * sc), round(6 * sc), round(2 * sc))
        pl.setSpacing(round(5 * sc))

        phdr = QHBoxLayout()
        self._perf_ic = QLabel()
        self._perf_ic.setFixedSize(round(14 * sc), round(14 * sc))
        phdr.addWidget(self._perf_ic)
        self._perf_title = QLabel("Performance")
        self._perf_title.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        phdr.addWidget(self._perf_title, stretch=1)
        pl.addLayout(phdr)

        pcols = QHBoxLayout()
        pcols.setSpacing(round(10 * sc))
        self._perf_items: list[tuple[QLabel, QLabel, SparklineGraph]] = []
        for nm in ("CPU", "RAM", "Disk"):
            cw = QVBoxLayout()
            cw.setSpacing(round(4 * sc))
            tr = QHBoxLayout()
            tr.setSpacing(round(3 * sc))
            val_lbl = QLabel("--%")
            val_lbl.setFont(QFont("Montserrat", max(10, round(13 * sc)), QFont.Weight.Bold))
            tag_lbl = QLabel(nm)
            tag_lbl.setFont(QFont("Montserrat", max(7, round(8.0 * sc))))
            tr.addWidget(val_lbl)
            tr.addWidget(tag_lbl)
            tr.addStretch(1)
            cw.addLayout(tr)
            sp = SparklineGraph(max_scale=100.0, scale=sc)
            sp.setFixedHeight(round(16 * sc))
            cw.addWidget(sp)
            pcols.addLayout(cw, stretch=1)
            self._perf_items.append((val_lbl, tag_lbl, sp))
        pl.addLayout(pcols)

        # ── Bottom-Right: Volume
        vol_w = QWidget()
        vol_w.setStyleSheet("background: transparent;")
        vl = QVBoxLayout(vol_w)
        vl.setContentsMargins(round(6 * sc), round(6 * sc), 0, round(2 * sc))
        vl.setSpacing(round(6 * sc))

        vhdr = QHBoxLayout()
        self._vol_ic = QLabel()
        self._vol_ic.setFixedSize(round(14 * sc), round(14 * sc))
        vhdr.addWidget(self._vol_ic)
        self._vol_title = QLabel("Volume")
        self._vol_title.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        vhdr.addWidget(self._vol_title, stretch=1)
        self._vol_dev_lbl = QLabel("System Audio")
        self._vol_dev_lbl.setFont(QFont("Montserrat", max(7, round(8.2 * sc))))
        vhdr.addWidget(self._vol_dev_lbl)
        vl.addLayout(vhdr)

        vctrl = QHBoxLayout()
        vctrl.setSpacing(round(8 * sc))
        self._vol_pct_lbl = QLabel("--%")
        self._vol_pct_lbl.setFixedWidth(round(42 * sc))
        self._vol_pct_lbl.setFont(QFont("Montserrat", max(11, round(13.5 * sc)), QFont.Weight.Bold))
        vctrl.addWidget(self._vol_pct_lbl)

        self._vol_slider = QSlider(Qt.Orientation.Horizontal)
        self._vol_slider.setRange(0, 100)
        self._vol_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._vol_slider.sliderPressed.connect(lambda: setattr(self, "_vol_dragging", True))
        self._vol_slider.valueChanged.connect(lambda v: self._vol_pct_lbl.setText(f"{v}%"))
        self._vol_slider.sliderReleased.connect(self._on_volume_slider_committed)
        vctrl.addWidget(self._vol_slider, stretch=1)

        self._vol_mute_btn = _icon_circle_btn(30, sc)
        self._vol_mute_btn.setToolTip("Mute / Unmute system volume")
        self._vol_mute_btn.clicked.connect(self._on_volume_mute_clicked)
        vctrl.addWidget(self._vol_mute_btn)
        vl.addLayout(vctrl)
        vl.addStretch(1)

        self._vdiv2 = QFrame()
        self._vdiv2.setFixedWidth(1)
        bot_row.addWidget(perf_w, stretch=1)
        bot_row.addWidget(self._vdiv2)
        bot_row.addWidget(vol_w, stretch=1)
        outer.addLayout(bot_row, stretch=1)

    def _on_volume_slider_committed(self) -> None:
        self._vol_dragging = False
        val = int(self._vol_slider.value())
        def _work():
            try:
                from actions.computer_settings import volume_set

                volume_set(val)
            except Exception:
                pass
            try:
                self._vol_done_sig.emit(val)
            except RuntimeError:
                pass
        threading.Thread(target=_work, daemon=True, name="notch-vol-set").start()

    def _on_volume_mute_clicked(self) -> None:
        def _work():
            try:
                from actions.computer_settings import volume_mute

                volume_mute()
            except Exception:
                pass
            try:
                self._vol_done_sig.emit(None)
            except RuntimeError:
                pass
        threading.Thread(target=_work, daemon=True, name="notch-vol-mute").start()

    def _on_vol_done(self, _val) -> None:
        self.refresh_async()

    def show_countdown_timer(self, duration_sec: float, label: str = "Timer") -> None:
        """Immediately switch to Countdown view and display a newly started timer."""
        dur = max(1.0, float(duration_sec))
        self._active_timers = [
            {
                "id": "hud_live",
                "label": str(label or "Timer").strip() or "Timer",
                "duration_sec": dur,
                "remaining_sec": dur,
                "status": "running",
            }
        ]
        self._select_mode("countdown")
        self._poll_backend_timers()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if active:
            self.refresh_async()
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._tick.stop()

    def refresh_async(self) -> None:
        if self._inflight:
            return
        self._inflight = True

        def _work():
            snap: dict[str, Any] = {}
            now = time.monotonic()
            try:
                from gui.base import _metrics
                import psutil

                m = _metrics.snapshot()
                snap["cpu"] = float(m.get("cpu", 0.0))
                snap["mem"] = float(m.get("mem", 0.0))
                try:
                    snap["disk"] = float(psutil.disk_usage(os.path.abspath(os.sep)).percent)
                except Exception:
                    snap["disk"] = 0.0

                bat = psutil.sensors_battery()
                if bat is not None:
                    snap["bat"] = float(bat.percent)
                    snap["bat_plugged"] = bool(bat.power_plugged)
                else:
                    snap["bat"] = None
                    snap["bat_plugged"] = True

                nc = psutil.net_io_counters()
                dt = now - self._last_net_t if self._last_net_t > 0 else 0.0
                if self._last_net_io is not None and dt > 0.2:
                    snap["down_bps"] = max(0.0, (nc.bytes_recv - self._last_net_io.bytes_recv) / dt)
                    snap["up_bps"] = max(0.0, (nc.bytes_sent - self._last_net_io.bytes_sent) / dt)
                else:
                    snap["down_bps"] = 0.0
                    snap["up_bps"] = 0.0
                self._last_net_io = nc
                self._last_net_t = now
            except Exception:
                pass

            # Slow probe (every ~12s): SSID, Wi-Fi link speed, audio device name, battery health
            if now - self._last_slow_probe >= 12.0 or not self._cached_ssid:
                self._last_slow_probe = now
                try:
                    import psutil

                    stats = psutil.net_if_stats()
                    active_nics = [
                        (name, st)
                        for name, st in stats.items()
                        if st.isup and "loopback" not in name.lower()
                    ]
                    if active_nics:
                        best_name, best_st = max(active_nics, key=lambda it: it[1].speed or 0)
                        spd = f"{best_st.speed} Mbps" if best_st.speed else "Connected"
                        self._cached_net_meta = f"{best_name[:12]} · {spd}"
                except Exception:
                    pass
                try:
                    from actions.computer_settings import get_wifi_status

                    wf = get_wifi_status() or {}
                    ssid = str(wf.get("connected_ssid") or "").strip()
                    if ssid:
                        self._cached_ssid = ssid
                    elif not self._cached_ssid:
                        self._cached_ssid = "Wi-Fi" if str(wf.get("status", "")).lower() == "connected" else "Offline"
                except Exception:
                    if not self._cached_ssid:
                        self._cached_ssid = "Network"

                if sys.platform == "win32":
                    _com_init = False
                    spk = None
                    try:
                        import comtypes
                        from pycaw.pycaw import AudioUtilities

                        comtypes.CoInitialize()
                        _com_init = True
                        spk = AudioUtilities.GetSpeakers()
                        fname = getattr(spk, "FriendlyName", "") or ""
                        if fname:
                            self._cached_audio_dev = fname.split("(")[0].strip()[:22]
                    except Exception:
                        pass
                    finally:
                        spk = None
                        if _com_init:
                            try:
                                comtypes.CoUninitialize()
                            except Exception:
                                pass

            # Live volume + mute readout
            _com_vol_init = False
            ep = None
            try:
                if sys.platform == "win32":
                    try:
                        import comtypes

                        comtypes.CoInitialize()
                        _com_vol_init = True
                    except Exception:
                        pass
                from actions.computer_settings import volume_get

                vol = volume_get()
                snap["vol"] = vol
            except Exception:
                snap["vol"] = None
            snap["vol_muted"] = False
            if sys.platform == "win32":
                try:
                    from actions.computer_settings import _win_endpoint_volume

                    ep = _win_endpoint_volume()
                    snap["vol_muted"] = bool(ep.GetMute())
                except Exception:
                    pass
                finally:
                    ep = None
            if _com_vol_init:
                try:
                    import comtypes

                    comtypes.CoUninitialize()
                except Exception:
                    pass

            snap["ssid"] = self._cached_ssid or "Network"
            snap["net_meta"] = self._cached_net_meta
            snap["bat_health"] = self._cached_bat_health
            snap["audio_dev"] = self._cached_audio_dev

            try:
                self._data_sig.emit(snap)
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-sys-poll").start()

    def _apply_snapshot(self, s: dict) -> None:
        self._inflight = False
        if not isinstance(s, dict):
            return
        cpu = max(0.0, min(100.0, float(s.get("cpu", 0.0))))
        mem = max(0.0, min(100.0, float(s.get("mem", 0.0))))
        disk = max(0.0, min(100.0, float(s.get("disk", 0.0))))
        bat = s.get("bat")
        plugged = bool(s.get("bat_plugged", False))

        self._sys_cpu_lbl.setText(f"CPU\n{cpu:.0f}%")
        self._sys_ram_lbl.setText(f"RAM\n{mem:.0f}%")
        self._sys_bat_lbl.setText(f"BAT\n{bat:.0f}%" if bat is not None else "BAT\nAC")

        if bat is not None:
            self._bat_pct_lbl.setText(f"{bat:.0f}%")
            self._bat_state_lbl.setText("Charging" if plugged else "On Battery")
            self._bat_bar.set_value(bat / 100.0, use_green=False)
            self._bat_bolt_ic.setVisible(plugged)
        else:
            self._bat_pct_lbl.setText("AC")
            self._bat_state_lbl.setText("Plugged In")
            self._bat_bar.set_value(1.0, use_green=False)
            self._bat_bolt_ic.setVisible(True)
        self._bat_health_lbl.setText(str(s.get("bat_health") or ""))

        self._net_ssid_lbl.setText(str(s.get("ssid") or "Network")[:16])
        self._net_meta_lbl.setText(str(s.get("net_meta") or ""))
        down = float(s.get("down_bps", 0.0))
        up = float(s.get("up_bps", 0.0))
        self._net_down_lbl.setText(f"↓ {_fmt_rate(down)}")
        self._net_up_lbl.setText(f"↑ {_fmt_rate(up)}")
        self._net_down_spark.push(down / 1024.0)
        self._net_up_spark.push(up / 1024.0)

        for idx, val in enumerate((cpu, mem, disk)):
            vlbl, _, sp = self._perf_items[idx]
            vlbl.setText(f"{val:.0f}%")
            sp.push(val)

        vol = s.get("vol")
        muted = bool(s.get("vol_muted", False))
        self._vol_dev_lbl.setText(str(s.get("audio_dev") or "System Audio"))
        if vol is not None and not self._vol_dragging:
            self._vol_slider.blockSignals(True)
            self._vol_slider.setValue(int(vol))
            self._vol_slider.blockSignals(False)
            self._vol_pct_lbl.setText(f"{int(vol)}%")
        pal = notch_palette()
        icon_sig = (muted, pal.red_hex, pal.text_hex)
        if icon_sig != self._last_vol_icon_sig:
            self._last_vol_icon_sig = icon_sig
            isz = round(14 * self._sc)
            self._vol_mute_btn.setIcon(
                get_notch_icon("volume_mute" if muted else "volume", pal.red_hex if muted else pal.text_hex, size=isz)
            )
            self._vol_mute_btn.setIconSize(QSize(isz, isz))

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        div_css = f"background: {pal.divider_css}; border: none;"
        self._vdiv1.setStyleSheet(div_css)
        self._vdiv2.setStyleSheet(div_css)
        self._hdiv.setStyleSheet(div_css)

        isz = round(13 * sc)
        self._bat_ic.setPixmap(get_notch_icon("battery", pal.text_dim_hex, size=isz).pixmap(isz, isz))
        self._bat_bolt_ic.setPixmap(get_notch_icon("bolt", pal.green_hex, size=round(12 * sc)).pixmap(round(12 * sc), round(12 * sc)))
        self._net_ic.setPixmap(get_notch_icon("wifi", pal.text_dim_hex, size=isz).pixmap(isz, isz))
        self._perf_ic.setPixmap(get_notch_icon("system", pal.text_dim_hex, size=isz).pixmap(isz, isz))
        self._vol_ic.setPixmap(get_notch_icon("volume", pal.text_dim_hex, size=isz).pixmap(isz, isz))

        for dim in (
            self._bat_title, self._bat_health_lbl, self._bat_state_lbl,
            self._net_title, self._net_meta_lbl, self._net_down_lbl, self._net_up_lbl,
            self._perf_title, self._vol_title, self._vol_dev_lbl,
        ):
            dim.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")

        for big in (self._bat_pct_lbl, self._net_ssid_lbl, self._vol_pct_lbl):
            big.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")

        for vlbl, tlbl, sp in self._perf_items:
            vlbl.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
            tlbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
            sp.update()

        self._vol_slider.setStyleSheet(
            f"QSlider::groove:horizontal {{ height: {round(5 * sc)}px; background: {pal.track_css}; border-radius: {round(2 * sc)}px; }}"
            f"QSlider::sub-page:horizontal {{ background: {pal.accent_hex}; border-radius: {round(2 * sc)}px; }}"
            f"QSlider::handle:horizontal {{ background: {pal.pill_active_css}; border: 2px solid {pal.text_hex}; "
            f"width: {round(14 * sc)}px; height: {round(14 * sc)}px; margin: -{round(5 * sc)}px 0; border-radius: {round(7 * sc)}px; }}"
        )
        self._vol_mute_btn.setStyleSheet(
            f"QPushButton {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(15 * sc)}px; }}"
            f"QPushButton:hover {{ border-color: {pal.accent_hex}; background: {pal.card_hover_css}; }}"
        )
        self._bat_bar.update()
        self._net_down_spark.update()
        self._net_up_spark.update()


# ── 3. Notes Page ────────────────────────────────────────────────────────────


class _NoteRowWidget(QFrame):
    clicked = pyqtSignal(dict)

    def __init__(self, note: dict, selected: bool, scale: float, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._note = note
        self._selected = selected
        self._sc = scale
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(round(10 * scale), round(6 * scale), round(10 * scale), round(6 * scale))
        lay.setSpacing(round(9 * scale))

        pal = notch_palette()
        ic = QLabel()
        ic.setFixedSize(round(16 * scale), round(16 * scale))
        iname = "checklist" if note.get("is_checklist") else "note"
        ic.setPixmap(get_notch_icon(iname, pal.text_dim_hex if not selected else pal.accent_hex, size=round(15 * scale)).pixmap(round(15 * scale), round(15 * scale)))
        lay.addWidget(ic)

        col = QVBoxLayout()
        col.setSpacing(round(1 * scale))

        t_lbl = QLabel(str(note.get("title") or "Untitled"))
        t_lbl.setFont(QFont("Montserrat", max(8, round(9.5 * scale)), QFont.Weight.Bold))
        t_lbl.setStyleSheet(f"color: {pal.text_hex}; background: transparent; border: none;")
        col.addWidget(t_lbl)

        ts = float(note.get("updated_at") or note.get("created_at") or time.time())
        try:
            dt_s = datetime.fromtimestamp(ts).strftime("%b %d")
        except Exception:
            dt_s = ""
        if note.get("is_checklist"):
            preview = f"{note.get('done_count', 0)}/{note.get('total_count', 0)} done"
        else:
            raw_c = " ".join(str(note.get("content") or "").splitlines()).strip()
            preview = (raw_c[:48] + "…") if len(raw_c) > 48 else (raw_c or "Empty note")
        pin_prefix = "📌 " if note.get("pinned") else ""
        sub_txt = f"{pin_prefix}{dt_s} · {preview}" if dt_s else f"{pin_prefix}{preview}"
        s_lbl = QLabel(sub_txt)
        s_lbl.setFont(QFont("Montserrat", max(7, round(8.0 * scale))))
        s_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent; border: none;")
        col.addWidget(s_lbl)
        lay.addLayout(col, stretch=1)

        rad = round(10 * scale)
        if selected:
            self.setStyleSheet(
                f"_NoteRowWidget {{ background: {pal.card_hover_css}; "
                f"border: 1px solid {pal.card_border_css}; "
                f"border-left: {round(3 * scale)}px solid {pal.accent_hex}; border-radius: {rad}px; }}"
            )
        else:
            self.setStyleSheet(
                f"_NoteRowWidget {{ background: transparent; border: none; border-radius: {rad}px; }}"
                f"_NoteRowWidget:hover {{ background: {pal.card_css}; }}"
            )

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._note)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class NotesPage(QWidget):
    """Notes browser & inline editor matching Notes.png + voice-live updates."""

    subtitle_changed = pyqtSignal(str)
    _notes_sig = pyqtSignal(object)
    _saved_sig = pyqtSignal(str)

    def __init__(
        self,
        confirm_requester: Optional[Callable[..., None]] = None,
        scale: float = 1.0,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._confirm_req = confirm_requester
        self._notes: list[dict] = []
        self._selected_id: Optional[int] = None
        self._editing_id: Optional[int] = None
        self._editing_pinned = False
        self._notes_sig.connect(self._on_notes_loaded)
        self._saved_sig.connect(self._on_op_done)
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(140)
        self._search_debounce.timeout.connect(self.refresh_async)
        self._rendered_notes_sig: Optional[tuple] = None
        self.setStyleSheet("background: transparent;")

        self._bus_cb = lambda _d: self._notes_bus_trigger()
        try:
            from ui.event_bus import get_ui_event_bus

            get_ui_event_bus().subscribe("notes.changed", self._bus_cb)
        except Exception:
            pass

        self._build_ui()
        self.retheme()

    def _notes_bus_trigger(self) -> None:
        # Refresh safely via worker thread -> Qt signal
        self.refresh_async()

    def _build_ui(self) -> None:
        sc = self._sc
        self._stack = QStackedWidget(self)
        self._stack.setStyleSheet("background: transparent;")
        main_lay = QVBoxLayout(self)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.addWidget(self._stack)

        # ── View 0: Notes List
        list_w = QWidget()
        list_l = QVBoxLayout(list_w)
        list_l.setContentsMargins(0, 0, 0, 0)
        list_l.setSpacing(round(6 * sc))

        bar = QHBoxLayout()
        bar.setSpacing(round(6 * sc))
        self._all_lbl = QLabel("All notes")
        self._all_lbl.setFont(QFont("Montserrat", max(8, round(9.5 * sc)), QFont.Weight.DemiBold))
        bar.addWidget(self._all_lbl)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search notes…")
        self._search_edit.setFixedHeight(round(24 * sc))
        self._search_edit.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        self._search_edit.textChanged.connect(lambda _t: self._search_debounce.start())
        self._search_edit.hide()
        bar.addWidget(self._search_edit, stretch=1)

        self._hdr_spacer = QLabel("")
        bar.addWidget(self._hdr_spacer, stretch=1)

        self._btn_search = _icon_circle_btn(26, sc)
        self._btn_search.setToolTip("Search notes")
        self._btn_search.clicked.connect(self._toggle_search)
        bar.addWidget(self._btn_search)

        self._btn_new = _icon_circle_btn(26, sc)
        self._btn_new.setToolTip("Create new note")
        self._btn_new.clicked.connect(self._open_new_note)
        bar.addWidget(self._btn_new)
        list_l.addLayout(bar)

        self._scroll = _scroll_area(sc)
        self._rows_host = QWidget()
        self._rows_lay = QVBoxLayout(self._rows_host)
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setSpacing(round(3 * sc))
        self._rows_lay.addStretch(1)
        self._scroll.setWidget(self._rows_host)
        list_l.addWidget(self._scroll, stretch=1)
        self._stack.addWidget(list_w)

        # ── View 1: Inline Note Editor
        ed_w = QWidget()
        ed_l = QVBoxLayout(ed_w)
        ed_l.setContentsMargins(0, 0, 0, 0)
        ed_l.setSpacing(round(6 * sc))

        etop = QHBoxLayout()
        etop.setSpacing(round(6 * sc))
        self._btn_back = _icon_circle_btn(26, sc)
        self._btn_back.setToolTip("Back to All notes")
        self._btn_back.clicked.connect(lambda: self._stack.setCurrentIndex(0))
        etop.addWidget(self._btn_back)

        self._note_title_edit = QLineEdit()
        self._note_title_edit.setPlaceholderText("Note title…")
        self._note_title_edit.setFixedHeight(round(26 * sc))
        self._note_title_edit.setFont(QFont("Montserrat", max(8, round(9.5 * sc)), QFont.Weight.Bold))
        etop.addWidget(self._note_title_edit, stretch=1)

        self._btn_ed_chk = _icon_circle_btn(26, sc)
        self._btn_ed_chk.setToolTip("Add checklist item")
        self._btn_ed_chk.clicked.connect(self._append_checklist_item)
        etop.addWidget(self._btn_ed_chk)

        self._btn_ed_pin = _icon_circle_btn(26, sc)
        self._btn_ed_pin.setToolTip("Pin / Unpin note")
        self._btn_ed_pin.clicked.connect(self._toggle_edit_pin)
        etop.addWidget(self._btn_ed_pin)

        self._btn_ed_del = _icon_circle_btn(26, sc)
        self._btn_ed_del.setToolTip("Delete note")
        self._btn_ed_del.clicked.connect(self._request_delete_note)
        etop.addWidget(self._btn_ed_del)

        self._btn_note_save = QPushButton("Save")
        self._btn_note_save.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_note_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_note_save.setFixedHeight(round(26 * sc))
        self._btn_note_save.setFont(QFont("Montserrat", max(7, round(8.2 * sc)), QFont.Weight.Bold))
        self._btn_note_save.clicked.connect(self._save_current_note)
        etop.addWidget(self._btn_note_save)
        ed_l.addLayout(etop)

        self._note_input = QPlainTextEdit()
        self._note_input.setPlaceholderText("Write note or checklist (- [ ] item)…")
        self._note_input.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        ed_l.addWidget(self._note_input, stretch=1)
        self._stack.addWidget(ed_w)

    def _toggle_search(self) -> None:
        vis = not self._search_edit.isVisible()
        self._search_edit.setVisible(vis)
        self._hdr_spacer.setVisible(not vis)
        if not vis:
            self._search_edit.clear()

    def _open_new_note(self) -> None:
        self._editing_id = None
        self._editing_pinned = False
        self._note_title_edit.clear()
        self._note_input.clear()
        self._btn_ed_del.setVisible(False)
        self._btn_ed_pin.setVisible(False)
        self._stack.setCurrentIndex(1)

    def _open_note_editor(self, note: dict) -> None:
        self._selected_id = note.get("id")
        self._editing_id = note.get("id")
        self._editing_pinned = bool(note.get("pinned", False))
        self._note_title_edit.setText(str(note.get("title") or ""))
        self._note_input.setPlainText(str(note.get("content") or ""))
        self._btn_ed_del.setVisible(True)
        self._btn_ed_pin.setVisible(True)
        self._stack.setCurrentIndex(1)
        self._rendered_notes_sig = None

    def _append_checklist_item(self) -> None:
        cur = self._note_input.toPlainText()
        prefix = "\n" if cur and not cur.endswith("\n") else ""
        self._note_input.setPlainText(f"{cur}{prefix}- [ ] ")

    def _toggle_edit_pin(self) -> None:
        if self._editing_id is None:
            return
        nid = self._editing_id
        self._editing_pinned = not self._editing_pinned

        def _work():
            try:
                from plugins.notes_manager import run as notes_run

                notes_run({"action": "toggle_pin", "id": nid, "pinned": self._editing_pinned})
            except Exception:
                pass
            self.refresh_async()

        threading.Thread(target=_work, daemon=True, name="notch-note-pin").start()

    def _request_delete_note(self) -> None:
        if self._editing_id is None:
            return
        nid = int(self._editing_id)
        title = (self._note_title_edit.text() or f"Note #{nid}").strip()

        def _exec_delete():
            from plugins.notes_manager import run as notes_run

            return notes_run({"action": "delete", "id": nid})

        if self._confirm_req is not None:
            self._confirm_req(
                tool="notes_manager",
                params={"action": "delete", "id": nid},
                title="Delete Note",
                detail=f"Permanently delete '{title}'?",
                run=_exec_delete,
                tier="MEDIUM",
            )
        else:
            threading.Thread(target=_exec_delete, daemon=True, name="notch-note-del").start()
        self._stack.setCurrentIndex(0)

    def _save_current_note(self) -> None:
        title = (self._note_title_edit.text() or "").strip()
        content = self._note_input.toPlainText().strip()
        if not title and not content:
            return
        nid = self._editing_id
        final_title = title or (content.splitlines()[0][:36] if content else "Untitled Note")

        def _work():
            try:
                from plugins.notes_manager import run as notes_run

                if nid is None:
                    res = notes_run({"action": "add", "title": final_title, "content": content})
                else:
                    res = notes_run({"action": "update", "id": nid, "title": final_title, "content": content})
            except Exception as exc:
                res = f"Error: {exc}"
            try:
                self._saved_sig.emit(str(res))
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-note-save").start()
        self._stack.setCurrentIndex(0)

    def _on_op_done(self, _msg: str) -> None:
        self.refresh_async()

    def show_countdown_timer(self, duration_sec: float, label: str = "Timer") -> None:
        """Immediately switch to Countdown view and display a newly started timer."""
        dur = max(1.0, float(duration_sec))
        self._active_timers = [
            {
                "id": "hud_live",
                "label": str(label or "Timer").strip() or "Timer",
                "duration_sec": dur,
                "remaining_sec": dur,
                "status": "running",
            }
        ]
        self._select_mode("countdown")
        self._poll_backend_timers()

    def set_active(self, active: bool) -> None:
        if active:
            self.refresh_async()

    def refresh_async(self) -> None:
        q = self._search_edit.text().strip() if hasattr(self, "_search_edit") else ""

        def _work():
            rows: list[dict] = []
            try:
                from plugins.notes_manager import list_notes_detailed

                rows = list_notes_detailed(query=q, limit=50)
            except Exception:
                pass
            try:
                self._notes_sig.emit(rows)
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-notes-poll").start()

    def _on_notes_loaded(self, rows: object) -> None:
        if not isinstance(rows, list):
            return
        self._notes = rows
        if rows and self._selected_id is None:
            self._selected_id = rows[0].get("id")
        cnt = len(rows)
        self.subtitle_changed.emit(f"{cnt} note{'s' if cnt != 1 else ''}")
        self._render_rows()

    def _render_rows(self) -> None:
        pal = notch_palette()
        sig = (
            tuple((n.get("id"), n.get("title"), n.get("updated_at"), n.get("pinned"), n.get("done_count"), n.get("total_count")) for n in self._notes),
            self._selected_id,
            pal.accent_hex,
            pal.card_css,
        )
        if sig == self._rendered_notes_sig and self._rows_lay.count() > 1:
            return
        self._rendered_notes_sig = sig

        while self._rows_lay.count() > 1:
            item = self._rows_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not self._notes:
            empty = QLabel("No notes yet — click + or ask JARVIS to add a note.")
            empty.setFont(QFont("Montserrat", max(7, round(8.5 * self._sc))))
            empty.setStyleSheet(f"color: {pal.text_dim_hex}; padding: {round(14 * self._sc)}px;")
            self._rows_lay.insertWidget(0, empty)
            return

        for idx, note in enumerate(self._notes):
            sel = note.get("id") == self._selected_id
            rw = _NoteRowWidget(note, selected=sel, scale=self._sc)
            rw.clicked.connect(self._open_note_editor)
            self._rows_lay.insertWidget(idx, rw)

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        self._all_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        self._search_edit.setStyleSheet(_input_css(sc, radius=8))
        self._note_title_edit.setStyleSheet(_input_css(sc, radius=8))
        self._note_input.setStyleSheet(_input_css(sc, radius=10))
        self._btn_note_save.setStyleSheet(_pill_btn_css(sc, active=True, radius=9))

        isz = round(14 * sc)
        icon_css = (
            f"QPushButton {{ background: transparent; border: none; border-radius: {round(13 * sc)}px; }}"
            f"QPushButton:hover {{ background: {pal.card_hover_css}; }}"
        )
        for btn, iname in (
            (self._btn_search, "search"),
            (self._btn_new, "plus"),
            (self._btn_back, "back"),
            (self._btn_ed_chk, "checklist"),
            (self._btn_ed_pin, "pin"),
            (self._btn_ed_del, "trash"),
        ):
            col = pal.red_hex if iname == "trash" else pal.text_med_hex
            btn.setIcon(get_notch_icon(iname, col, size=isz))
            btn.setIconSize(QSize(isz, isz))
            btn.setStyleSheet(icon_css)
        self._render_rows()


# ── 4. Timers & Focus Page ───────────────────────────────────────────────────


class TimersPage(QWidget):
    """Left vertical rail + big RingGauge + right controls matching Timers & Focus.png."""

    _sync_sig = pyqtSignal(object)
    alert_triggered = pyqtSignal(str, str, str)

    def __init__(self, focus_ctrl: FocusController, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._focus = focus_ctrl
        self._active = False
        self._mode = "focus"  # focus | countdown | stopwatch | hydration
        self._rail_btns: dict[str, QPushButton] = {}
        self._active_timers: list[dict] = []
        self._sw_data: dict = {"state": "not_started", "formatted": "00:00.00", "laps": []}
        self._show_settings = False
        self._poll_inflight = False
        self._poll_tick_n = 0
        self._last_presets_vis: Optional[bool] = None
        self._last_dots_sig: Optional[tuple] = None
        self._last_play_sig: Optional[tuple] = None
        self._sync_sig.connect(self._apply_backend_timers)
        self.setStyleSheet("background: transparent;")

        self._tick = QTimer(self)
        self._tick.setInterval(250)
        self._tick.timeout.connect(self._on_tick)

        self._build_ui()
        self.retheme()

    def _build_ui(self) -> None:
        sc = self._sc
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(round(12 * sc))

        # Left vertical rail
        rail = QVBoxLayout()
        rail.setSpacing(round(6 * sc))
        rail.setContentsMargins(0, round(2 * sc), 0, round(2 * sc))
        for m_id, iname, tip in (
            ("focus", "timers", "Focus Intervals"),
            ("countdown", "hourglass", "Countdown Timers"),
            ("stopwatch", "stopwatch_tick", "Stopwatch"),
            ("hydration", "droplet", "Hydration Interval"),
        ):
            b = _icon_circle_btn(36, sc)
            b.setToolTip(tip)
            b.clicked.connect(lambda _=False, md=m_id: self._select_mode(md))
            self._rail_btns[m_id] = b
            rail.addWidget(b)
        rail.addStretch(1)
        root.addLayout(rail)

        self._rail_div = QFrame()
        self._rail_div.setFixedWidth(1)
        root.addWidget(self._rail_div)

        # Center large RingGauge
        center_box = QVBoxLayout()
        center_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._ring = RingGauge("", "25:00", scale=sc, stroke_px=5.5, sub_text="Focus", value_font_px=18.5)
        self._ring.setFixedSize(round(142 * sc), round(142 * sc))
        center_box.addWidget(self._ring, alignment=Qt.AlignmentFlag.AlignCenter)
        root.addLayout(center_box, stretch=1)

        # Right column
        right = QVBoxLayout()
        right.setContentsMargins(0, round(6 * sc), round(10 * sc), round(6 * sc))
        right.setSpacing(round(7 * sc))

        self._title_lbl = QLabel("Focus 1 of 4")
        self._title_lbl.setFont(QFont("Montserrat", max(10, round(13.0 * sc)), QFont.Weight.Bold))
        right.addWidget(self._title_lbl)

        self._dots_row = QHBoxLayout()
        self._dots_row.setSpacing(round(6 * sc))
        self._dots_labels: list[QLabel] = []
        for _ in range(8):
            d = QLabel("●")
            d.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
            self._dots_labels.append(d)
            self._dots_row.addWidget(d)
        self._dots_row.addStretch(1)
        right.addLayout(self._dots_row)

        self._next_lbl = QLabel("Break 05:00 next")
        self._next_lbl.setFont(QFont("Montserrat", max(7, round(9.0 * sc))))
        right.addWidget(self._next_lbl)

        # Presets row (shown in Countdown / Hydration / Settings inline mode)
        self._presets_row = QHBoxLayout()
        self._presets_row.setSpacing(round(5 * sc))
        self._preset_btns: list[QPushButton] = []
        for mins in (5, 10, 15, 25):
            pb = QPushButton(f"{mins}m")
            pb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            pb.setCursor(Qt.CursorShape.PointingHandCursor)
            pb.setFixedHeight(round(22 * sc))
            pb.setFont(QFont("Montserrat", max(7, round(7.8 * sc)), QFont.Weight.DemiBold))
            pb.clicked.connect(lambda _=False, m=mins: self._on_preset_clicked(m))
            self._preset_btns.append(pb)
            self._presets_row.addWidget(pb)
        self._presets_row.addStretch(1)
        right.addLayout(self._presets_row)

        # Main controls: Reset, Big Pause/Play, Skip/Lap, Settings
        ctrl = QHBoxLayout()
        ctrl.setSpacing(round(9 * sc))
        self._btn_reset = _icon_circle_btn(30, sc)
        self._btn_reset.setToolTip("Reset")
        self._btn_reset.clicked.connect(self._on_reset)
        ctrl.addWidget(self._btn_reset)

        self._btn_play = _icon_circle_btn(42, sc)
        self._btn_play.setToolTip("Start / Pause")
        self._btn_play.clicked.connect(self._on_play_pause)
        ctrl.addWidget(self._btn_play)

        self._btn_skip = _icon_circle_btn(30, sc)
        self._btn_skip.setToolTip("Skip phase / Record lap")
        self._btn_skip.clicked.connect(self._on_skip_or_lap)
        ctrl.addWidget(self._btn_skip)

        self._btn_tsettings = _icon_circle_btn(30, sc)
        self._btn_tsettings.setToolTip("Interval presets")
        self._btn_tsettings.clicked.connect(self._toggle_inline_settings)
        ctrl.addWidget(self._btn_tsettings)
        ctrl.addStretch(1)
        right.addLayout(ctrl)

        self._footer_lbl = QLabel("0 completed today")
        self._footer_lbl.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        right.addWidget(self._footer_lbl)
        right.addStretch(1)

        root.addLayout(right, stretch=1)

    def _select_mode(self, mode_id: str) -> None:
        self._mode = mode_id
        self._focus.mode = mode_id
        self._show_settings = False
        self.retheme()
        self._render_view()
        self._poll_backend_timers()

    def _toggle_inline_settings(self) -> None:
        self._show_settings = not self._show_settings
        self._render_view()

    def _on_preset_clicked(self, mins: int) -> None:
        if self._mode == "countdown":
            def _work():
                try:
                    from actions.timers_stopwatch import timer_set

                    timer_set(float(mins * 60), label=f"{mins}m Timer")
                except Exception:
                    pass
                self._poll_backend_timers()
            threading.Thread(target=_work, daemon=True, name="notch-tmr-set").start()
        elif self._mode == "hydration":
            self._focus.hydration_minutes = mins
            self._focus.reset_hydration()
            try:
                from memory.config_manager import save_notch_settings

                save_notch_settings({"hydration_minutes": mins})
            except Exception:
                pass
            self._render_view()
        elif self._show_settings:
            self._focus.focus_minutes = mins
            self._focus.reset_focus()
            try:
                from memory.config_manager import save_notch_settings

                save_notch_settings({"focus_minutes": mins})
            except Exception:
                pass
            self._show_settings = False
            self._render_view()

    def _on_play_pause(self) -> None:
        if self._mode == "focus":
            self._focus.toggle_focus()
        elif self._mode == "hydration":
            self._focus.toggle_hydration()
        elif self._mode == "countdown":
            if self._active_timers:
                tid = str(self._active_timers[0].get("id") or "")
                threading.Thread(
                    target=lambda: (
                        __import__("actions.timers_stopwatch", fromlist=["timer_cancel"]).timer_cancel(tid),
                        self._poll_backend_timers(),
                    ),
                    daemon=True,
                ).start()
            else:
                self._on_preset_clicked(10)
        elif self._mode == "stopwatch":
            state = self._sw_data.get("state")
            def _work():
                try:
                    from actions.timers_stopwatch import stopwatch_start, stopwatch_stop

                    if state == "running":
                        stopwatch_stop()
                    else:
                        stopwatch_start()
                except Exception:
                    pass
                self._poll_backend_timers()
            threading.Thread(target=_work, daemon=True).start()
        self._render_view()

    def _on_reset(self) -> None:
        if self._mode == "focus":
            self._focus.reset_focus()
        elif self._mode == "hydration":
            self._focus.reset_hydration()
        elif self._mode == "countdown" and self._active_timers:
            tid = str(self._active_timers[0].get("id") or "")
            threading.Thread(
                target=lambda: (
                    __import__("actions.timers_stopwatch", fromlist=["timer_cancel"]).timer_cancel(tid),
                    self._poll_backend_timers(),
                ),
                daemon=True,
            ).start()
        elif self._mode == "stopwatch":
            threading.Thread(
                target=lambda: (
                    __import__("actions.timers_stopwatch", fromlist=["stopwatch_reset"]).stopwatch_reset(),
                    self._poll_backend_timers(),
                ),
                daemon=True,
            ).start()
        self._render_view()

    def _on_skip_or_lap(self) -> None:
        if self._mode == "focus":
            self._focus.advance_focus(completed=False)
            self._render_view()
        elif self._mode == "stopwatch" and self._sw_data.get("state") == "running":
            threading.Thread(
                target=lambda: (
                    __import__("actions.timers_stopwatch", fromlist=["stopwatch_lap"]).stopwatch_lap(),
                    self._poll_backend_timers(),
                ),
                daemon=True,
            ).start()

    def show_countdown_timer(self, duration_sec: float, label: str = "Timer") -> None:
        """Immediately switch to Countdown view and display a newly started timer."""
        dur = max(1.0, float(duration_sec))
        self._active_timers = [
            {
                "id": "hud_live",
                "label": str(label or "Timer").strip() or "Timer",
                "duration_sec": dur,
                "remaining_sec": dur,
                "status": "running",
            }
        ]
        self._select_mode("countdown")
        self._poll_backend_timers()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if active:
            self._poll_backend_timers()
            self._render_view()
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._tick.stop()

    def _on_tick(self) -> None:
        if not self._active:
            return
        done = self._focus.poll_completion()
        if done:
            self.alert_triggered.emit(done[0], done[1], "timer_finished")
        self._render_view()
        self._poll_tick_n += 1
        if self._poll_tick_n >= 4:
            self._poll_tick_n = 0
            if self._mode in ("countdown", "stopwatch"):
                self._poll_backend_timers()

    def _poll_backend_timers(self) -> None:
        if self._poll_inflight:
            return
        self._poll_inflight = True
        def _work():
            timers: list[dict] = []
            sw: dict = {"state": "not_started", "formatted": "00:00.00", "laps": []}
            try:
                from actions import timers_stopwatch

                with timers_stopwatch._LOCK:
                    conn = timers_stopwatch._get_db()
                    now_ts = time.time()
                    rows = conn.execute(
                        "SELECT id, label, duration_sec, ends_at FROM timers WHERE status = 'running' AND ends_at > ? ORDER BY ends_at ASC LIMIT 4",
                        (now_ts,),
                    ).fetchall()
                    timers = [
                        {
                            "id": r["id"],
                            "label": r["label"],
                            "duration_sec": float(r["duration_sec"] or 1.0),
                            "remaining_sec": max(0.0, float(r["ends_at"]) - now_ts),
                        }
                        for r in rows
                    ]
                    sw_row = conn.execute(
                        "SELECT label, state, start_mono, elapsed_accum, laps_json FROM stopwatches ORDER BY updated_iso DESC LIMIT 1"
                    ).fetchone()
                    if sw_row:
                        el = float(sw_row["elapsed_accum"] or 0.0)
                        if sw_row["state"] == "running" and sw_row["start_mono"]:
                            el += max(0.0, time.monotonic() - float(sw_row["start_mono"]))
                        mins = int(el // 60)
                        secs = int(el % 60)
                        cs = int((el - int(el)) * 100)
                        try:
                            laps = json.loads(sw_row["laps_json"] or "[]")
                        except Exception:
                            laps = []
                        sw = {"label": sw_row["label"], "state": sw_row["state"], "formatted": f"{mins:02d}:{secs:02d}.{cs:02d}", "laps": laps, "elapsed": el}
            except Exception:
                pass
            try:
                self._sync_sig.emit({"timers": timers, "sw": sw})
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-timers-poll").start()

    def _apply_backend_timers(self, payload: object) -> None:
        self._poll_inflight = False
        if not isinstance(payload, dict):
            return
        self._active_timers = list(payload.get("timers") or [])
        self._sw_data = dict(payload.get("sw") or self._sw_data)
        self._render_view()

    def _render_view(self) -> None:
        pal = notch_palette()
        sc = self._sc
        show_presets = self._show_settings or self._mode in ("countdown", "hydration")
        if show_presets != self._last_presets_vis:
            self._last_presets_vis = show_presets
            for pb in self._preset_btns:
                pb.setVisible(show_presets)

        if self._mode != "focus" and self._last_dots_sig is not None and self._last_dots_sig[0] == "focus":
            for d in self._dots_labels:
                d.setVisible(False)
            self._last_dots_sig = (self._mode,)

        if self._mode == "focus":
            rem = self._focus.current_focus_remaining()
            tot = max(1.0, float(self._focus.total_sec))
            mm, ss = divmod(max(0, int(round(rem))), 60)
            phase_txt = "Focus" if self._focus.phase == "focus" else "Break"
            self._ring.set_value(rem / tot, f"{mm:02d}:{ss:02d}", sub_text=phase_txt)
            self._title_lbl.setText(f"{phase_txt} {self._focus.session_idx} of {self._focus.total_sessions}")
            dots_sig = ("focus", self._focus.session_idx, self._focus.total_sessions, pal.accent_hex, pal.text_dim_hex)
            if dots_sig != self._last_dots_sig:
                self._last_dots_sig = dots_sig
                for i, d in enumerate(self._dots_labels):
                    d.setVisible(i < self._focus.total_sessions)
                    done_or_cur = i < self._focus.session_idx
                    d.setStyleSheet(f"color: {pal.accent_hex if done_or_cur else pal.text_dim_hex}; background: transparent;")
            nxt = f"Break {self._focus.break_minutes:02d}:00 next" if self._focus.phase == "focus" else f"Focus {self._focus.focus_minutes:02d}:00 next"
            self._next_lbl.setText(nxt)
            self._footer_lbl.setText(f"{self._focus.completed_today} completed today")
            is_running = self._focus.running

        elif self._mode == "countdown":
            if self._active_timers:
                t0 = self._active_timers[0]
                rem = max(0, int(round(float(t0["remaining_sec"]))))
                tot = max(1.0, float(t0["duration_sec"]))
                mm, ss = divmod(rem, 60)
                self._ring.set_value(rem / tot, f"{mm:02d}:{ss:02d}", sub_text=str(t0.get("label") or "Timer")[:14])
                self._title_lbl.setText(str(t0.get("label") or "Active Timer")[:20])
                self._next_lbl.setText(f"{len(self._active_timers)} running timer(s)")
                self._footer_lbl.setText("Click pause/play to cancel")
                is_running = True
            else:
                self._ring.set_value(1.0, "10:00", sub_text="Countdown")
                self._title_lbl.setText("Countdown Timer")
                self._next_lbl.setText("Pick a duration below to start")
                self._footer_lbl.setText("0 active timers")
                is_running = False

        elif self._mode == "stopwatch":
            fmt = str(self._sw_data.get("formatted") or "00:00.00")
            state = str(self._sw_data.get("state") or "not_started")
            el = float(self._sw_data.get("elapsed", 0.0))
            frac = ((el % 60.0) / 60.0) if state in ("running", "stopped") else 0.0
            self._ring.set_value(frac, fmt[:5], sub_text="Stopwatch")
            self._title_lbl.setText("Stopwatch")
            laps = self._sw_data.get("laps") or []
            self._next_lbl.setText(f"State: {state.replace('_', ' ').title()}")
            self._footer_lbl.setText(f"{len(laps)} lap(s) recorded" if laps else fmt)
            is_running = state == "running"

        else:  # hydration
            rem = self._focus.current_hydration_remaining()
            tot = max(1.0, float(self._focus.hydration_minutes * 60))
            mm, ss = divmod(max(0, int(round(rem))), 60)
            self._ring.set_value(rem / tot, f"{mm:02d}:{ss:02d}", sub_text="Hydration")
            self._title_lbl.setText("Hydration Reminder")
            self._next_lbl.setText(f"Every {self._focus.hydration_minutes}m interval")
            self._footer_lbl.setText("Active" if self._focus.hydration_running else "Paused")
            is_running = self._focus.hydration_running

        play_sig = (is_running, pal.pill_active_fg_hex)
        if play_sig != self._last_play_sig:
            self._last_play_sig = play_sig
            isz = round(16 * sc)
            self._btn_play.setIcon(get_notch_icon("pause" if is_running else "play", pal.pill_active_fg_hex, size=isz))
            self._btn_play.setIconSize(QSize(isz, isz))

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        self._rail_div.setStyleSheet(f"background: {pal.divider_css}; border: none;")
        icon_map = {"focus": "timers", "countdown": "hourglass", "stopwatch": "stopwatch_tick", "hydration": "droplet"}
        isz = round(16 * sc)
        for mid, btn in self._rail_btns.items():
            active = mid == self._mode
            fg = pal.accent_hex if active else pal.text_dim_hex
            btn.setIcon(get_notch_icon(icon_map[mid], fg, size=isz))
            btn.setIconSize(QSize(isz, isz))
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {pal.card_hover_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(10 * sc)}px; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: transparent; border: none; border-radius: {round(10 * sc)}px; }}"
                    f"QPushButton:hover {{ background: {pal.card_css}; }}"
                )

        self._title_lbl.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
        self._next_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        self._footer_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        for pb in self._preset_btns:
            pb.setStyleSheet(_pill_btn_css(sc, radius=8))

        small_css = (
            f"QPushButton {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(15 * sc)}px; }}"
            f"QPushButton:hover {{ border-color: {pal.accent_hex}; background: {pal.card_hover_css}; }}"
        )
        sm_sz = round(13 * sc)
        for btn, iname in ((self._btn_reset, "reset"), (self._btn_skip, "skip"), (self._btn_tsettings, "settings")):
            btn.setIcon(get_notch_icon(iname, pal.text_med_hex, size=sm_sz))
            btn.setIconSize(QSize(sm_sz, sm_sz))
            btn.setStyleSheet(small_css)

        self._btn_play.setStyleSheet(
            f"QPushButton {{ background: {pal.pill_active_css}; border: none; border-radius: {round(21 * sc)}px; }}"
        )
        self._ring.update()
        self._render_view()


# ── 5. Calendar & Reminders Page ─────────────────────────────────────────────


class CalendarPage(QWidget):
    """Agenda / Month / Reminders views matching Calendar.png."""

    header_month_changed = pyqtSignal(str, str)  # (month_abbr, year_str)
    _data_sig = pyqtSignal(object)

    def __init__(
        self,
        confirm_requester: Optional[Callable[..., None]] = None,
        scale: float = 1.0,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._confirm_req = confirm_requester
        self._selected_day = date.today()
        self._view_month = date.today().replace(day=1)
        self._events: list[dict] = []
        self._reminders: list[dict] = []
        self._counts_by_day: dict[str, int] = {}
        self._creating = False
        self._data_sig.connect(self._apply_data)
        self.setStyleSheet("background: transparent;")
        self._build_ui()
        self.retheme()

    def _build_ui(self) -> None:
        sc = self._sc
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(round(6 * sc))

        top_bar = QHBoxLayout()
        self._seg = SegmentedPill([("agenda", "Agenda"), ("month", "Month"), ("reminders", "Reminders")], scale=sc)
        self._seg.changed.connect(self._on_view_changed)
        top_bar.addWidget(self._seg)
        top_bar.addStretch(1)
        lay.addLayout(top_bar)

        self._stack = QStackedWidget()
        self._stack.setStyleSheet("background: transparent;")
        lay.addWidget(self._stack, stretch=1)

        # Stack 0: Agenda
        ag_w = QWidget()
        ag_l = QVBoxLayout(ag_w)
        ag_l.setContentsMargins(0, 0, 0, 0)
        ag_l.setSpacing(round(6 * sc))
        self._day_strip = DayStripWidget(scale=sc)
        self._day_strip.day_selected.connect(self._select_day)
        ag_l.addWidget(self._day_strip)

        self._ag_scroll = _scroll_area(sc)
        self._ag_host = QWidget()
        self._ag_list = QVBoxLayout(self._ag_host)
        self._ag_list.setContentsMargins(0, 0, 0, 0)
        self._ag_list.setSpacing(round(4 * sc))
        self._ag_list.addStretch(1)
        self._ag_scroll.setWidget(self._ag_host)
        ag_l.addWidget(self._ag_scroll, stretch=1)
        self._stack.addWidget(ag_w)

        # Stack 1: Month grid
        mo_w = QWidget()
        mo_l = QVBoxLayout(mo_w)
        mo_l.setContentsMargins(0, 0, 0, 0)
        self._month_grid = MonthGridWidget(scale=sc)
        self._month_grid.day_selected.connect(self._on_month_day_picked)
        mo_l.addWidget(self._month_grid, stretch=1)
        self._stack.addWidget(mo_w)

        # Stack 2: Reminders
        rm_w = QWidget()
        rm_l = QVBoxLayout(rm_w)
        rm_l.setContentsMargins(0, 0, 0, 0)
        self._rm_scroll = _scroll_area(sc)
        self._rm_host = QWidget()
        self._rm_list = QVBoxLayout(self._rm_host)
        self._rm_list.setContentsMargins(0, 0, 0, 0)
        self._rm_list.setSpacing(round(4 * sc))
        self._rm_list.addStretch(1)
        self._rm_scroll.setWidget(self._rm_host)
        rm_l.addWidget(self._rm_scroll, stretch=1)
        self._stack.addWidget(rm_w)

        # Stack 3: Create Reminder / Routine inline form
        add_w = QWidget()
        add_l = QVBoxLayout(add_w)
        add_l.setContentsMargins(round(4 * sc), round(4 * sc), round(4 * sc), round(4 * sc))
        add_l.setSpacing(round(7 * sc))
        self._add_hdr = QLabel("New Reminder")
        self._add_hdr.setFont(QFont("Montserrat", max(9, round(10.5 * sc)), QFont.Weight.Bold))
        add_l.addWidget(self._add_hdr)

        self._add_msg = QLineEdit()
        self._add_msg.setPlaceholderText("Reminder title or event note…")
        self._add_msg.setFixedHeight(round(28 * sc))
        self._add_msg.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        add_l.addWidget(self._add_msg)

        row_dt = QHBoxLayout()
        row_dt.setSpacing(round(6 * sc))
        self._add_date = QLineEdit()
        self._add_date.setPlaceholderText("YYYY-MM-DD")
        self._add_date.setFixedHeight(round(26 * sc))
        self._add_date.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        row_dt.addWidget(self._add_date)

        self._add_time = QLineEdit("09:00")
        self._add_time.setPlaceholderText("HH:MM")
        self._add_time.setFixedHeight(round(26 * sc))
        self._add_time.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        row_dt.addWidget(self._add_time)
        add_l.addLayout(row_dt)

        row_b = QHBoxLayout()
        row_b.setSpacing(round(8 * sc))
        self._btn_add_cancel = QPushButton("Cancel")
        self._btn_add_cancel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_add_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add_cancel.setFixedHeight(round(26 * sc))
        self._btn_add_cancel.clicked.connect(lambda: self._close_creator())
        row_b.addWidget(self._btn_add_cancel)

        self._btn_add_save = QPushButton("Create Reminder")
        self._btn_add_save.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_add_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add_save.setFixedHeight(round(26 * sc))
        self._btn_add_save.setFont(QFont("Montserrat", max(7, round(8.5 * sc)), QFont.Weight.Bold))
        self._btn_add_save.clicked.connect(self._submit_creator)
        row_b.addWidget(self._btn_add_save, stretch=1)
        add_l.addLayout(row_b)
        add_l.addStretch(1)
        self._stack.addWidget(add_w)

    def step_period(self, delta: int) -> None:
        cur = self._seg.current()
        if cur == "month":
            m = self._view_month.month + delta
            y = self._view_month.year
            while m > 12:
                m -= 12
                y += 1
            while m < 1:
                m += 12
                y -= 1
            self._view_month = date(y, m, 1)
            self._selected_day = self._view_month
        else:
            self._selected_day += timedelta(days=delta * 7)
            self._view_month = self._selected_day.replace(day=1)
        self._emit_header_month()
        self._render_all()

    def jump_today(self) -> None:
        self._selected_day = date.today()
        self._view_month = self._selected_day.replace(day=1)
        self._emit_header_month()
        self._render_all()

    def open_creator(self) -> None:
        self._add_date.setText(self._selected_day.isoformat())
        self._add_msg.clear()
        self._creating = True
        self._stack.setCurrentIndex(3)

    def _close_creator(self) -> None:
        self._creating = False
        self._on_view_changed(self._seg.current())

    def _submit_creator(self) -> None:
        msg = (self._add_msg.text() or "").strip()
        if not msg:
            return
        d_txt = (self._add_date.text() or self._selected_day.isoformat()).strip()
        t_txt = (self._add_time.text() or "09:00").strip()
        try:
            target_dt = datetime.strptime(f"{d_txt} {t_txt}", "%Y-%m-%d %H:%M")
        except Exception:
            target_dt = datetime.combine(self._selected_day, datetime.min.time().replace(hour=9))

        def _exec_create():
            from actions.reminder import create_reminder

            return create_reminder(message=msg, target_dt=target_dt)

        if self._confirm_req is not None:
            self._confirm_req(
                tool="reminder",
                params={"action": "create", "message": msg, "due_time": target_dt.isoformat()},
                title="Create Reminder",
                detail=f"Schedule '{msg}' on {target_dt.strftime('%b %d at %I:%M %p')}?",
                run=_exec_create,
                tier="MEDIUM",
            )
        else:
            threading.Thread(target=_exec_create, daemon=True, name="notch-rem-create").start()
        self._close_creator()

    def _select_day(self, d: date) -> None:
        self._selected_day = d
        self._view_month = d.replace(day=1)
        self._emit_header_month()
        self._render_all()

    def _on_month_day_picked(self, d: date) -> None:
        self._select_day(d)
        self._seg.set_current("agenda", emit_signal=True)

    def _on_view_changed(self, view_id: str) -> None:
        self._creating = False
        idx = {"agenda": 0, "month": 1, "reminders": 2}.get(view_id, 0)
        self._stack.setCurrentIndex(idx)

    def _emit_header_month(self) -> None:
        self.header_month_changed.emit(self._view_month.strftime("%b"), str(self._view_month.year))

    def show_countdown_timer(self, duration_sec: float, label: str = "Timer") -> None:
        """Immediately switch to Countdown view and display a newly started timer."""
        dur = max(1.0, float(duration_sec))
        self._active_timers = [
            {
                "id": "hud_live",
                "label": str(label or "Timer").strip() or "Timer",
                "duration_sec": dur,
                "remaining_sec": dur,
                "status": "running",
            }
        ]
        self._select_mode("countdown")
        self._poll_backend_timers()

    def set_active(self, active: bool) -> None:
        if active:
            self._emit_header_month()
            self.refresh_async()

    def refresh_async(self) -> None:
        def _work():
            items: list[dict] = []
            rems: list[dict] = []
            # 1. Local Reminders
            try:
                from actions.reminder import list_reminders

                r_res = list_reminders("all")
                for r in (getattr(r_res, "data", None) or {}).get("reminders") or []:
                    rems.append(r)
                    if r.get("status") == "pending":
                        due_s = str(r.get("due_time") or "")
                        items.append(
                            {
                                "source": "reminder",
                                "id": r.get("id"),
                                "title": r.get("message", "Reminder"),
                                "start": due_s,
                                "end": "",
                                "date": due_s[:10],
                                "time_range": due_s[11:16] if len(due_s) >= 16 else "",
                            }
                        )
            except Exception:
                pass

            # 2. RoutineEngine scheduled items
            try:
                from core.routines import get_routine_engine

                for rt in get_routine_engine().store.list_routines(state="active", limit=20):
                    nr = str(getattr(rt, "next_run_at", "") or "")
                    items.append(
                        {
                            "source": "routine",
                            "id": rt.id,
                            "title": rt.title,
                            "start": nr,
                            "end": "",
                            "date": nr[:10],
                            "time_range": nr[11:16] if len(nr) >= 16 else "",
                        }
                    )
            except Exception:
                pass

            # 3. Read-only Google Calendar events (only if authorized; zero interactive prompt)
            try:
                from actions.google_calendar import google_calendar

                gc_res = google_calendar({"action": "list_events", "max_results": 25})
                if getattr(gc_res, "success", False):
                    for ev in (getattr(gc_res, "data", None) or {}).get("events") or []:
                        st = str(ev.get("start") or "")
                        en = str(ev.get("end") or "")
                        t_rng = f"{st[11:16]} – {en[11:16]}" if (len(st) >= 16 and len(en) >= 16) else (st[11:16] if len(st) >= 16 else "All day")
                        items.append(
                            {
                                "source": "google",
                                "id": ev.get("id", ""),
                                "title": ev.get("summary", "(No title)"),
                                "start": st,
                                "end": en,
                                "date": st[:10],
                                "time_range": t_rng,
                            }
                        )
            except Exception:
                pass

            items.sort(key=lambda x: str(x.get("start") or "9999"))
            try:
                self._data_sig.emit({"events": items, "reminders": rems})
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-cal-poll").start()

    def _apply_data(self, data: object) -> None:
        if not isinstance(data, dict):
            return
        self._events = list(data.get("events") or [])
        self._reminders = list(data.get("reminders") or [])
        counts: dict[str, int] = {}
        for ev in self._events:
            d = str(ev.get("date") or "")
            if d:
                counts[d] = counts.get(d, 0) + 1
        self._counts_by_day = counts
        self._render_all()

    def _render_all(self) -> None:
        self._day_strip.set_state(self._selected_day, self._counts_by_day)
        self._month_grid.set_state(self._view_month, self._selected_day, self._counts_by_day)
        self._render_agenda()
        self._render_reminders()

    def _render_agenda(self) -> None:
        while self._ag_list.count() > 1:
            it = self._ag_list.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        pal = notch_palette()
        sc = self._sc
        sel_str = self._selected_day.isoformat()
        upcoming = [e for e in self._events if str(e.get("date") or "") >= sel_str]

        if not upcoming:
            lbl = QLabel(f"No upcoming events on or after {self._selected_day.strftime('%a %d %b')}")
            lbl.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
            lbl.setStyleSheet(f"color: {pal.text_dim_hex}; padding: {round(8 * sc)}px;")
            self._ag_list.insertWidget(0, lbl)
            return

        # Featured next event card line
        first = upcoming[0]
        feat = QFrame()
        feat.setStyleSheet(
            f"QFrame {{ background: transparent; border: none; border-left: {round(3 * sc)}px solid {pal.accent_hex}; padding-left: {round(6 * sc)}px; }}"
        )
        fl = QVBoxLayout(feat)
        fl.setContentsMargins(round(8 * sc), round(2 * sc), round(4 * sc), round(2 * sc))
        fl.setSpacing(round(2 * sc))
        ft = QLabel(str(first.get("title") or ""))
        ft.setFont(QFont("Montserrat", max(9, round(11.0 * sc)), QFont.Weight.Bold))
        ft.setStyleSheet(f"color: {pal.text_hex}; border: none;")
        fl.addWidget(ft)
        fsub = QLabel(str(first.get("time_range") or first.get("date") or "Scheduled"))
        fsub.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        fsub.setStyleSheet(f"color: {pal.text_dim_hex}; border: none;")
        fl.addWidget(fsub)
        self._ag_list.insertWidget(0, feat)

        last_day = first.get("date")
        pos = 1
        for ev in upcoming[1:8]:
            d_s = str(ev.get("date") or "")
            if d_s and d_s != last_day:
                last_day = d_s
                try:
                    dt_obj = date.fromisoformat(d_s)
                    if dt_obj == date.today() + timedelta(days=1):
                        g_txt = f"Tomorrow · {dt_obj.strftime('%a %d %b')}"
                    else:
                        g_txt = dt_obj.strftime("%A · %d %b")
                except Exception:
                    g_txt = d_s
                gl = QLabel(g_txt)
                gl.setFont(QFont("Montserrat", max(7, round(8.2 * sc))))
                gl.setStyleSheet(f"color: {pal.text_dim_hex}; padding-top: {round(3 * sc)}px;")
                self._ag_list.insertWidget(pos, gl)
                pos += 1

            row_w = QWidget()
            rl = QHBoxLayout(row_w)
            rl.setContentsMargins(round(2 * sc), round(1 * sc), round(2 * sc), round(1 * sc))
            rl.setSpacing(round(8 * sc))
            tl = QLabel(str(ev.get("time_range") or "All day")[:14])
            tl.setFixedWidth(round(62 * sc))
            tl.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
            tl.setStyleSheet(f"color: {pal.text_dim_hex};")
            rl.addWidget(tl)

            bar = QFrame()
            bar.setFixedSize(round(3 * sc), round(14 * sc))
            bar_col = pal.green_hex if ev.get("source") == "google" else pal.accent_hex
            bar.setStyleSheet(f"background: {bar_col}; border: none; border-radius: 1px;")
            rl.addWidget(bar)

            ev_t = QLabel(str(ev.get("title") or ""))
            ev_t.setFont(QFont("Montserrat", max(7, round(8.8 * sc)), QFont.Weight.DemiBold))
            ev_t.setStyleSheet(f"color: {pal.text_hex};")
            rl.addWidget(ev_t, stretch=1)
            self._ag_list.insertWidget(pos, row_w)
            pos += 1

    def _render_reminders(self) -> None:
        while self._rm_list.count() > 1:
            it = self._rm_list.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        pal = notch_palette()
        sc = self._sc
        pending = [r for r in self._reminders if r.get("status") == "pending"]
        if not pending:
            lbl = QLabel("No pending reminders — click + above to add one.")
            lbl.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
            lbl.setStyleSheet(f"color: {pal.text_dim_hex}; padding: {round(8 * sc)}px;")
            self._rm_list.insertWidget(0, lbl)
            return

        for idx, r in enumerate(pending[:10]):
            card = QFrame()
            card.setStyleSheet(
                f"QFrame {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(9 * sc)}px; }}"
            )
            rl = QHBoxLayout(card)
            rl.setContentsMargins(round(8 * sc), round(5 * sc), round(8 * sc), round(5 * sc))
            rl.setSpacing(round(6 * sc))

            rid = str(r.get("id") or "")
            msg = str(r.get("message") or "")
            due = str(r.get("due_time") or "").replace("T", " ")[:16]

            chk_btn = _icon_circle_btn(22, sc)
            chk_btn.setIcon(get_notch_icon("check", pal.green_hex, size=round(12 * sc)))
            chk_btn.setIconSize(QSize(round(12 * sc), round(12 * sc)))
            chk_btn.setStyleSheet(_pill_btn_css(sc, radius=11))
            chk_btn.clicked.connect(lambda _=False, _id=rid: self._complete_reminder(_id))
            rl.addWidget(chk_btn)

            col = QVBoxLayout()
            col.setSpacing(0)
            ml = QLabel(msg)
            ml.setFont(QFont("Montserrat", max(7, round(8.6 * sc)), QFont.Weight.DemiBold))
            ml.setStyleSheet(f"color: {pal.text_hex}; background: transparent; border: none;")
            col.addWidget(ml)
            dl = QLabel(due)
            dl.setFont(QFont("Montserrat", max(6, round(7.4 * sc))))
            dl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent; border: none;")
            col.addWidget(dl)
            rl.addLayout(col, stretch=1)

            del_btn = _icon_circle_btn(22, sc)
            del_btn.setIcon(get_notch_icon("close", pal.red_hex, size=round(11 * sc)))
            del_btn.setIconSize(QSize(round(11 * sc), round(11 * sc)))
            del_btn.setStyleSheet(_pill_btn_css(sc, danger=True, radius=11))
            del_btn.clicked.connect(lambda _=False, _id=rid, _m=msg: self._delete_reminder(_id, _m))
            rl.addWidget(del_btn)
            self._rm_list.insertWidget(idx, card)

    def _complete_reminder(self, rid: str) -> None:
        def _work():
            try:
                from actions.reminder import complete_reminder

                complete_reminder(rid)
            except Exception:
                pass
            self.refresh_async()

        threading.Thread(target=_work, daemon=True).start()

    def _delete_reminder(self, rid: str, msg: str) -> None:
        def _exec_del():
            from actions.reminder import delete_reminder

            res = delete_reminder(rid)
            self.refresh_async()
            return res

        if self._confirm_req is not None:
            self._confirm_req(
                tool="reminder",
                params={"action": "delete", "id": rid},
                title="Delete Reminder",
                detail=f"Delete reminder '{msg}'?",
                run=_exec_del,
                tier="MEDIUM",
            )
        else:
            threading.Thread(target=_exec_del, daemon=True).start()

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        self._seg.retheme()
        self._add_hdr.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
        for ed in (self._add_msg, self._add_date, self._add_time):
            ed.setStyleSheet(_input_css(sc, radius=8))
        self._btn_add_cancel.setStyleSheet(_pill_btn_css(sc, radius=8))
        self._btn_add_save.setStyleSheet(_pill_btn_css(sc, active=True, radius=8))
        self._render_all()


# ── 6. Clock Page ────────────────────────────────────────────────────────────


_WORLD_CITY_CHOICES = [
    ("New York", "America/New_York"),
    ("London", "Europe/London"),
    ("Tokyo", "Asia/Tokyo"),
    ("Singapore", "Asia/Singapore"),
    ("Dubai", "Asia/Dubai"),
    ("San Francisco", "America/Los_Angeles"),
    ("Berlin", "Europe/Berlin"),
    ("Sydney", "Australia/Sydney"),
    ("Toronto", "America/Toronto"),
    ("Paris", "Europe/Paris"),
]


class ClockPage(QWidget):
    """Local Time & Date + zoneinfo World Clocks matching Clock.png."""

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._active = False
        self._use_24h = False
        self._show_secs = False
        self._world_clocks: list[dict[str, str]] = []
        self._settings_open = False
        self._city_picker_open = False
        self._wc_rows: list[tuple[QLabel, QLabel]] = []
        self._wc_rows_sig: Optional[tuple] = None
        self.setStyleSheet("background: transparent;")

        self._tick = QTimer(self)
        self._tick.setInterval(1000)
        self._tick.timeout.connect(self._render_clocks)

        self._load_prefs()
        self._build_ui()
        self.retheme()
        self._render_clocks()

    def _load_prefs(self) -> None:
        try:
            from memory.config_manager import get_notch_settings

            cfg = get_notch_settings()
            self._use_24h = bool(cfg.get("clock_24h", False))
            self._show_secs = bool(cfg.get("clock_seconds", False))
            self._world_clocks = [dict(c) for c in (cfg.get("world_clocks") or [])]
        except Exception:
            self._world_clocks = [
                {"city": "New York", "tz": "America/New_York"},
                {"city": "London", "tz": "Europe/London"},
            ]

    def _save_prefs(self) -> None:
        try:
            from memory.config_manager import save_notch_settings

            save_notch_settings(
                {
                    "clock_24h": self._use_24h,
                    "clock_seconds": self._show_secs,
                    "world_clocks": self._world_clocks,
                }
            )
        except Exception:
            pass

    def _build_ui(self) -> None:
        sc = self._sc
        root = QHBoxLayout(self)
        root.setContentsMargins(round(4 * sc), round(2 * sc), round(4 * sc), round(2 * sc))
        root.setSpacing(round(16 * sc))

        # Left column: Local big time
        left = QVBoxLayout()
        left.setSpacing(round(4 * sc))

        l_top = QHBoxLayout()
        l_top.addStretch(1)
        self._btn_csettings = _icon_circle_btn(28, sc)
        self._btn_csettings.setToolTip("Clock format options (12/24h, seconds)")
        self._btn_csettings.clicked.connect(self._toggle_format_opts)
        l_top.addWidget(self._btn_csettings)
        left.addLayout(l_top)

        self._opts_row = QHBoxLayout()
        self._opts_row.setSpacing(round(6 * sc))
        self._btn_24h = QPushButton("24h")
        self._btn_24h.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_24h.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_24h.setFixedHeight(round(20 * sc))
        self._btn_24h.clicked.connect(self._toggle_24h)
        self._opts_row.addWidget(self._btn_24h)

        self._btn_secs = QPushButton("Sec")
        self._btn_secs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_secs.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_secs.setFixedHeight(round(20 * sc))
        self._btn_secs.clicked.connect(self._toggle_secs)
        self._opts_row.addWidget(self._btn_secs)
        self._opts_row.addStretch(1)
        self._btn_24h.hide()
        self._btn_secs.hide()
        left.addLayout(self._opts_row)

        left.addStretch(1)
        self._big_time_lbl = QLabel("00:00")
        self._big_time_lbl.setFont(QFont("Montserrat", max(20, round(30 * sc)), QFont.Weight.Bold))
        left.addWidget(self._big_time_lbl)

        self._date_lbl = QLabel("")
        self._date_lbl.setFont(QFont("Montserrat", max(8, round(9.5 * sc)), QFont.Weight.Medium))
        left.addWidget(self._date_lbl)

        self._tz_lbl = QLabel("")
        self._tz_lbl.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        left.addWidget(self._tz_lbl)
        left.addStretch(2)
        root.addLayout(left, stretch=5)

        # Right column: World Clocks
        right = QVBoxLayout()
        right.setSpacing(round(6 * sc))

        rhdr = QHBoxLayout()
        self._wc_hdr = QLabel("WORLD CLOCKS")
        self._wc_hdr.setFont(QFont("Montserrat", max(7, round(8.2 * sc)), QFont.Weight.DemiBold))
        rhdr.addWidget(self._wc_hdr, stretch=1)

        self._btn_add_city = QPushButton("+ Add city")
        self._btn_add_city.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_add_city.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add_city.setFont(QFont("Montserrat", max(7, round(8.5 * sc)), QFont.Weight.DemiBold))
        self._btn_add_city.clicked.connect(self._toggle_city_picker)
        rhdr.addWidget(self._btn_add_city)
        right.addLayout(rhdr)

        self._picker_row = QHBoxLayout()
        self._picker_row.setSpacing(round(4 * sc))
        self._city_combo = QComboBox()
        self._city_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._city_combo.setFixedHeight(round(24 * sc))
        for city, tz in _WORLD_CITY_CHOICES:
            self._city_combo.addItem(city, tz)
        self._picker_row.addWidget(self._city_combo, stretch=1)

        self._btn_city_confirm = QPushButton("Add")
        self._btn_city_confirm.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_city_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_city_confirm.setFixedHeight(round(24 * sc))
        self._btn_city_confirm.clicked.connect(self._add_selected_city)
        self._picker_row.addWidget(self._btn_city_confirm)
        self._city_combo.hide()
        self._btn_city_confirm.hide()
        right.addLayout(self._picker_row)

        self._wc_scroll = _scroll_area(sc)
        self._wc_host = QWidget()
        self._wc_list = QVBoxLayout(self._wc_host)
        self._wc_list.setContentsMargins(0, 0, 0, 0)
        self._wc_list.setSpacing(round(7 * sc))
        self._wc_list.addStretch(1)
        self._wc_scroll.setWidget(self._wc_host)
        right.addWidget(self._wc_scroll, stretch=1)

        root.addLayout(right, stretch=6)

    def _toggle_format_opts(self) -> None:
        self._settings_open = not self._settings_open
        self._btn_24h.setVisible(self._settings_open)
        self._btn_secs.setVisible(self._settings_open)

    def _toggle_24h(self) -> None:
        self._use_24h = not self._use_24h
        self._save_prefs()
        self.retheme()
        self._render_clocks()

    def _toggle_secs(self) -> None:
        self._show_secs = not self._show_secs
        self._save_prefs()
        self.retheme()
        self._render_clocks()

    def _toggle_city_picker(self) -> None:
        self._city_picker_open = not self._city_picker_open
        self._city_combo.setVisible(self._city_picker_open)
        self._btn_city_confirm.setVisible(self._city_picker_open)

    def _add_selected_city(self) -> None:
        city = self._city_combo.currentText()
        tz = str(self._city_combo.currentData() or "")
        if city and tz and not any(c.get("tz") == tz for c in self._world_clocks):
            self._world_clocks.append({"city": city, "tz": tz})
            self._save_prefs()
        self._city_picker_open = False
        self._city_combo.hide()
        self._btn_city_confirm.hide()
        self._render_clocks()

    def _remove_city(self, tz: str) -> None:
        self._world_clocks = [c for c in self._world_clocks if c.get("tz") != tz]
        self._save_prefs()
        self._render_clocks()

    def _fmt_time(self, dt_obj: datetime) -> str:
        if self._use_24h:
            return dt_obj.strftime("%H:%M:%S" if self._show_secs else "%H:%M")
        txt = dt_obj.strftime("%I:%M:%S %p" if self._show_secs else "%I:%M %p")
        return txt.lstrip("0")

    def _render_clocks(self) -> None:
        pal = notch_palette()
        sc = self._sc
        local_now = datetime.now().astimezone()
        big_txt = self._fmt_time(local_now)
        if self._big_time_lbl.text() != big_txt:
            self._big_time_lbl.setText(big_txt)
        date_txt = local_now.strftime("%A, %d %B, %Y")
        if self._date_lbl.text() != date_txt:
            self._date_lbl.setText(date_txt)

        tz_abbr = local_now.tzname() or "Local"
        off = local_now.utcoffset() or timedelta(0)
        off_total_min = int(off.total_seconds() // 60)
        sign = "+" if off_total_min >= 0 else "-"
        oh, om = divmod(abs(off_total_min), 60)
        tz_txt = f"{tz_abbr} (UTC{sign}{oh:02d}:{om:02d})"
        if self._tz_lbl.text() != tz_txt:
            self._tz_lbl.setText(tz_txt)

        rows: list[tuple[str, str, str, str]] = [("Local", tz_abbr, big_txt, "")]
        for item in self._world_clocks:
            city = str(item.get("city") or "")
            tz_name = str(item.get("tz") or "")
            try:
                zdt = local_now.astimezone(ZoneInfo(tz_name))
                z_abbr = zdt.tzname() or tz_name.split("/")[-1][:4]
                diff_min = int(round(((zdt.utcoffset() or timedelta(0)) - off).total_seconds() / 60.0))
                if diff_min == 0:
                    diff_s = f"{z_abbr} · Same time"
                else:
                    dsign = "+" if diff_min > 0 else "-"
                    dh, dm = divmod(abs(diff_min), 60)
                    diff_s = f"{z_abbr} · {dsign}{dh}h {dm:02d}m" if dm else f"{z_abbr} · {dsign}{dh}h"
                rows.append((city, diff_s, self._fmt_time(zdt), tz_name))
            except Exception:
                continue

        rows_sig = (tuple((r[0], r[3]) for r in rows), pal.text_hex, pal.text_dim_hex, pal.red_hex)
        if rows_sig == self._wc_rows_sig and len(self._wc_rows) == len(rows):
            # Fast in-place label update (zero widget churn on 1s ticks)
            for idx, (_city, sub, tm_txt, _rem_tz) in enumerate(rows):
                sl, tl = self._wc_rows[idx]
                if sl.text() != sub:
                    sl.setText(sub)
                if tl.text() != tm_txt:
                    tl.setText(tm_txt)
            return

        self._wc_rows_sig = rows_sig
        self._wc_rows.clear()
        while self._wc_list.count() > 1:
            it = self._wc_list.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        for idx, (city, sub, tm_txt, rem_tz) in enumerate(rows):
            rw = QWidget()
            rl = QHBoxLayout(rw)
            rl.setContentsMargins(round(2 * sc), round(1 * sc), round(2 * sc), round(1 * sc))
            rl.setSpacing(round(6 * sc))

            lcol = QVBoxLayout()
            lcol.setSpacing(0)
            cl = QLabel(city)
            cl.setFont(QFont("Montserrat", max(8, round(10.0 * sc)), QFont.Weight.DemiBold))
            cl.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
            lcol.addWidget(cl)
            sl = QLabel(sub)
            sl.setFont(QFont("Montserrat", max(7, round(8.0 * sc))))
            sl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
            lcol.addWidget(sl)
            rl.addLayout(lcol, stretch=1)

            tl = QLabel(tm_txt)
            tl.setFont(QFont("Montserrat", max(9, round(12.0 * sc)), QFont.Weight.Bold))
            tl.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
            rl.addWidget(tl)

            if rem_tz:
                rb = _icon_circle_btn(20, sc)
                rb.setIcon(get_notch_icon("close", pal.text_dim_hex, size=round(10 * sc)))
                rb.setIconSize(QSize(round(10 * sc), round(10 * sc)))
                rb.setStyleSheet(f"QPushButton {{ background: transparent; border: none; }} QPushButton:hover {{ color: {pal.red_hex}; }}")
                rb.clicked.connect(lambda _=False, z=rem_tz: self._remove_city(z))
                rl.addWidget(rb)

            self._wc_rows.append((sl, tl))
            self._wc_list.insertWidget(idx, rw)

    def show_countdown_timer(self, duration_sec: float, label: str = "Timer") -> None:
        """Immediately switch to Countdown view and display a newly started timer."""
        dur = max(1.0, float(duration_sec))
        self._active_timers = [
            {
                "id": "hud_live",
                "label": str(label or "Timer").strip() or "Timer",
                "duration_sec": dur,
                "remaining_sec": dur,
                "status": "running",
            }
        ]
        self._select_mode("countdown")
        self._poll_backend_timers()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if active:
            self._render_clocks()
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._tick.stop()

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        self._big_time_lbl.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
        self._date_lbl.setStyleSheet(f"color: {pal.text_med_hex}; background: transparent;")
        self._tz_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        self._wc_hdr.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        self._btn_add_city.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; color: {pal.text_dim_hex}; }}"
            f"QPushButton:hover {{ color: {pal.accent_hex}; }}"
        )
        isz = round(14 * sc)
        self._btn_csettings.setIcon(get_notch_icon("settings", pal.text_med_hex, size=isz))
        self._btn_csettings.setIconSize(QSize(isz, isz))
        self._btn_csettings.setStyleSheet(
            f"QPushButton {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(14 * sc)}px; }}"
            f"QPushButton:hover {{ border-color: {pal.accent_hex}; }}"
        )
        self._btn_24h.setStyleSheet(_pill_btn_css(sc, active=self._use_24h, radius=8))
        self._btn_24h.setText("24h" if self._use_24h else "12h")
        self._btn_secs.setStyleSheet(_pill_btn_css(sc, active=self._show_secs, radius=8))
        self._btn_secs.setText("Sec ON" if self._show_secs else "Sec OFF")
        self._city_combo.setStyleSheet(_input_css(sc, radius=7))
        self._btn_city_confirm.setStyleSheet(_pill_btn_css(sc, active=True, radius=7))
        self._render_clocks()


# ── 7. Links Page ────────────────────────────────────────────────────────────


_DEFAULT_QUICK_LINKS = [
    ("Inbox", "https://mail.google.com/mail/u/0/?tab=rm&ogbl#inbox", "brand_google"),
    ("Gemini", "https://gemini.google.com/app/c0173de08513ef56", "brand_ai"),
    ("ChatGPT", "https://chatgpt.com/", "brand_ai"),
    ("GitHub", "https://github.com/VISHWAJITH-GS", "brand_github"),
    ("YouTube", "https://www.youtube.com/", "brand_youtube"),
]

_DEFAULT_SAVED_LINKS = [
    {"title": "Inbox", "url": "https://mail.google.com/mail/u/0/?tab=rm&ogbl#inbox"},
    {"title": "Gemini", "url": "https://gemini.google.com/app/c0173de08513ef56"},
    {"title": "ChatGPT", "url": "https://chatgpt.com/"},
    {"title": "Drive", "url": "https://drive.google.com/drive/u/0/home"},
    {"title": "Github", "url": "https://github.com/VISHWAJITH-GS"},
    {"title": "LinkedIn", "url": "https://www.linkedin.com/feed/"},
    {"title": "NotebookLM", "url": "https://notebooklm.google.com/"},
    {"title": "Claude", "url": "https://claude.ai/"},
    {"title": "YouTube", "url": "https://www.youtube.com/"},
    {"title": "Kaggle", "url": "https://www.kaggle.com/"},
    {"title": "iStudio", "url": "https://dashboard.internshipstudio.com/"},
    {"title": "Naukri", "url": "https://www.naukri.com/mnjuser/homepage"},
    {"title": "Arena", "url": "https://arena.ai/"},
    {"title": "Portfolio", "url": "https://vishwajith.vercel.app/"},
    {"title": "FACEPrep Student", "url": "https://student.faceprep.in/auth"},
]


def _ego_bookmark_files() -> list[Path]:
    """Locate Ego Lite Chromium Bookmarks JSON files across user profiles."""
    roots: list[Path] = []
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    if str(local):
        roots.append(local / "Citro Labs" / "ego lite" / "User Data")
        roots.append(local / "ego" / "User Data")
    roots.append(Path.home() / ".local" / "share" / "ego" / "User Data")

    found: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for sub in ("Profile 1", "Default"):
            cand = root / sub / "Bookmarks"
            if cand.is_file() and cand not in found:
                found.append(cand)
        try:
            for cand in root.glob("*/Bookmarks"):
                if cand.is_file() and cand not in found:
                    found.append(cand)
        except OSError:
            pass
    return found


def load_ego_bookmarks() -> list[dict[str, str]]:
    """Extract quick bookmarks (title + URL) from Ego Lite's local Bookmarks JSON."""
    out: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    def _walk(node: object) -> None:
        if not isinstance(node, dict):
            return
        if node.get("type") == "url":
            url = str(node.get("url") or "").strip()
            name = str(node.get("name") or "").strip()
            if url and url.startswith(("http://", "https://")) and url not in seen_urls:
                seen_urls.add(url)
                out.append({"title": (name or _domain_of(url))[:48], "url": url})
        for ch in node.get("children") or []:
            _walk(ch)

    for bpath in _ego_bookmark_files():
        try:
            data = json.loads(bpath.read_text(encoding="utf-8"))
        except Exception:
            continue
        roots = data.get("roots")
        if isinstance(roots, dict):
            for key in ("bookmark_bar", "other", "synced"):
                _walk(roots.get(key))
    return out


def _links_file() -> Path:
    try:
        from memory.config_manager import get_user_data_dir

        d = get_user_data_dir()
    except Exception:
        d = Path("memory")
    d.mkdir(parents=True, exist_ok=True)
    return d / "notch_links.json"


def load_saved_links() -> list[dict[str, str]]:
    p = _links_file()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, list):
                out = []
                for item in data:
                    if isinstance(item, dict) and item.get("url"):
                        out.append({"title": str(item.get("title") or item["url"])[:48], "url": str(item["url"])})
                if out:
                    return out
        except Exception:
            pass
    ego_items = load_ego_bookmarks()
    if ego_items:
        return ego_items
    return [dict(x) for x in _DEFAULT_SAVED_LINKS]


def save_saved_links(items: list[dict[str, str]]) -> None:
    try:
        _links_file().write_text(json.dumps(items, indent=2), encoding="utf-8")
    except Exception:
        pass


def _domain_of(url: str) -> str:
    try:
        host = urllib.parse.urlparse(url if "://" in url else "https://" + url).netloc
        return host.removeprefix("www.") or url
    except Exception:
        return url


class LinksPage(QWidget):
    """Search/paste bar + Quick Bookmarks + 3-col saved links grid matching Links.png."""

    open_status = pyqtSignal(str)

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._links = load_saved_links()
        self._editing_idx: Optional[int] = None
        self._extra_open = False
        self.setStyleSheet("background: transparent;")
        self._build_ui()
        self.retheme()

    def _build_ui(self) -> None:
        sc = self._sc
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(round(7 * sc))

        # Top Search / Paste bar + Search button
        srow = QHBoxLayout()
        srow.setSpacing(round(7 * sc))
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search or paste a link")
        self._search_edit.setFixedHeight(round(28 * sc))
        self._search_edit.setFont(QFont("Montserrat", max(7, round(8.6 * sc))))
        self._search_edit.returnPressed.connect(self._on_search)
        srow.addWidget(self._search_edit, stretch=1)

        self._btn_search = QPushButton("Search")
        self._btn_search.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_search.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_search.setFixedHeight(round(28 * sc))
        self._btn_search.setFont(QFont("Montserrat", max(7, round(8.6 * sc)), QFont.Weight.Bold))
        self._btn_search.clicked.connect(self._on_search)
        srow.addWidget(self._btn_search)
        lay.addLayout(srow)

        # Quick-launch chips row
        qrow = QHBoxLayout()
        qrow.setSpacing(round(5 * sc))
        self._quick_btns: list[tuple[QPushButton, str, str]] = []
        for label, url, iname in _DEFAULT_QUICK_LINKS:
            b = QPushButton(label)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(round(24 * sc))
            b.setFont(QFont("Montserrat", max(6, round(7.6 * sc)), QFont.Weight.DemiBold))
            b.clicked.connect(lambda _=False, u=url: self._launch(u))
            qrow.addWidget(b)
            self._quick_btns.append((b, iname, url))

        self._btn_qmore = _icon_circle_btn(24, sc)
        self._btn_qmore.setToolTip("More quick tools")
        self._btn_qmore.clicked.connect(self._show_more_quick_menu)
        qrow.addWidget(self._btn_qmore)
        qrow.addStretch(1)
        lay.addLayout(qrow)

        # Saved Links header + count + '+'
        shdr = QHBoxLayout()
        shdr.setSpacing(round(6 * sc))
        self._saved_hdr = QLabel("SAVED LINKS")
        self._saved_hdr.setFont(QFont("Montserrat", max(7, round(8.0 * sc)), QFont.Weight.DemiBold))
        shdr.addWidget(self._saved_hdr, stretch=1)

        self._count_lbl = QLabel("")
        self._count_lbl.setFont(QFont("Montserrat", max(7, round(8.2 * sc))))
        shdr.addWidget(self._count_lbl)

        self._btn_sync_ego = _icon_circle_btn(24, sc)
        self._btn_sync_ego.setToolTip("Sync bookmarks from Ego Lite")
        self._btn_sync_ego.clicked.connect(self._sync_from_ego)
        shdr.addWidget(self._btn_sync_ego)

        self._btn_add_link = _icon_circle_btn(24, sc)
        self._btn_add_link.setToolTip("Add bookmark")
        self._btn_add_link.clicked.connect(lambda: self._toggle_editor(None))
        shdr.addWidget(self._btn_add_link)
        lay.addLayout(shdr)

        # Inline add/edit bookmark bar (hidden by default)
        self._add_box = QWidget()
        al = QHBoxLayout(self._add_box)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(round(5 * sc))
        self._in_title = QLineEdit()
        self._in_title.setPlaceholderText("Title")
        self._in_title.setFixedHeight(round(24 * sc))
        self._in_url = QLineEdit()
        self._in_url.setPlaceholderText("https://...")
        self._in_url.setFixedHeight(round(24 * sc))
        self._btn_save_link = QPushButton("Save")
        self._btn_save_link.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_save_link.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_save_link.setFixedHeight(round(24 * sc))
        self._btn_save_link.clicked.connect(self._save_bookmark)
        al.addWidget(self._in_title, stretch=2)
        al.addWidget(self._in_url, stretch=3)
        al.addWidget(self._btn_save_link)
        self._add_box.hide()
        lay.addWidget(self._add_box)

        # 3-column grid inside scroll area
        self._scroll = _scroll_area(sc)
        self._grid_host = QWidget()
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(round(7 * sc))
        self._scroll.setWidget(self._grid_host)
        lay.addWidget(self._scroll, stretch=1)

    def _on_search(self) -> None:
        q = (self._search_edit.text() or "").strip()
        if q:
            self._launch(q)

    def _launch(self, url_or_query: str) -> None:
        def _work():
            ok, info = open_url_in_allowed_browser(url_or_query)
            if not ok:
                try:
                    self.open_status.emit(f"Link blocked: {info}")
                except RuntimeError:
                    pass

        threading.Thread(target=_work, daemon=True, name="notch-open-url").start()

    def _sync_from_ego(self) -> None:
        ego_links = load_ego_bookmarks()
        if not ego_links:
            self.open_status.emit("No Ego Lite bookmarks found.")
            return
        existing = {x.get("url") for x in self._links}
        merged = list(ego_links)
        for item in self._links:
            if item.get("url") not in {e["url"] for e in merged}:
                merged.append(item)
        self._links = merged
        save_saved_links(self._links)
        self._render_grid()
        added = sum(1 for e in ego_links if e["url"] not in existing)
        self.open_status.emit(f"Synced {len(ego_links)} Ego bookmarks ({added} new).")

    def _show_more_quick_menu(self) -> None:
        menu = QMenu(self)
        pal = notch_palette()
        menu.setStyleSheet(
            f"QMenu {{ background: {pal.bg_css}; color: {pal.text_hex}; border: 1px solid {pal.shell_border.name()}; border-radius: 8px; padding: 4px; }}"
            f"QMenu::item:selected {{ background: {pal.pill_active_css}; color: {pal.pill_active_fg_hex}; border-radius: 5px; }}"
        )
        extra_items = [
            ("Drive", "https://drive.google.com/drive/u/0/home"),
            ("LinkedIn", "https://www.linkedin.com/feed/"),
            ("NotebookLM", "https://notebooklm.google.com/"),
            ("Claude", "https://claude.ai/"),
            ("Kaggle", "https://www.kaggle.com/"),
            ("Arena", "https://arena.ai/"),
            ("Portfolio", "https://vishwajith.vercel.app/"),
            ("FACEPrep Student", "https://student.faceprep.in/auth"),
        ]
        for lbl, u in extra_items:
            act = menu.addAction(lbl)
            act.triggered.connect(lambda _=False, url=u: self._launch(url))
        menu.exec(self._btn_qmore.mapToGlobal(QPoint(0, self._btn_qmore.height())))

    def _toggle_editor(self, idx: Optional[int]) -> None:
        if self._add_box.isVisible() and self._editing_idx == idx:
            self._add_box.hide()
            return
        self._editing_idx = idx
        if idx is not None and 0 <= idx < len(self._links):
            self._in_title.setText(self._links[idx].get("title", ""))
            self._in_url.setText(self._links[idx].get("url", ""))
        else:
            self._in_title.clear()
            self._in_url.clear()
        self._add_box.show()

    def _save_bookmark(self) -> None:
        raw_u = (self._in_url.text() or "").strip()
        if not raw_u:
            return
        u = raw_u if "://" in raw_u else ("https://" + raw_u)
        t = (self._in_title.text() or _domain_of(u)).strip()[:48]
        if self._editing_idx is not None and 0 <= self._editing_idx < len(self._links):
            self._links[self._editing_idx] = {"title": t, "url": u}
        else:
            self._links.append({"title": t, "url": u})
        save_saved_links(self._links)
        self._add_box.hide()
        self._editing_idx = None
        self._render_grid()

    def _delete_bookmark(self, idx: int) -> None:
        if 0 <= idx < len(self._links):
            self._links.pop(idx)
            save_saved_links(self._links)
            self._render_grid()

    def _render_grid(self) -> None:
        while self._grid.count():
            it = self._grid.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        pal = notch_palette()
        sc = self._sc
        cnt = len(self._links)
        self._count_lbl.setText(f"{cnt} link{'s' if cnt != 1 else ''}")

        # Derive subtle tile background variants from C.PRI shifted around hue wheel cleanly
        base_col = QColor(pal.accent)
        bh, bs, _, _ = base_col.getHslF()

        for idx, item in enumerate(self._links):
            title = str(item.get("title") or "Link")
            url = str(item.get("url") or "")
            domain = _domain_of(url)

            card = QFrame()
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            card.setStyleSheet(
                f"QFrame {{ background: transparent; border: none; border-radius: {round(8 * sc)}px; }}"
                f"QFrame:hover {{ background: {pal.card_css}; }}"
            )
            hl = QHBoxLayout(card)
            hl.setContentsMargins(round(3 * sc), round(3 * sc), round(2 * sc), round(3 * sc))
            hl.setSpacing(round(7 * sc))

            badge = QLabel(title[:1].upper() or "L")
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setFixedSize(round(28 * sc), round(28 * sc))
            badge.setFont(QFont("Montserrat", max(8, round(10.0 * sc)), QFont.Weight.Bold))
            tile_col = QColor.fromHslF((bh + idx * 0.14) % 1.0, max(0.25, bs * 0.55), 0.16, 1.0)
            badge.setStyleSheet(
                f"background: {tile_col.name()}; color: {pal.text_hex}; "
                f"border: 1px solid {pal.card_border_css}; border-radius: {round(7 * sc)}px;"
            )
            hl.addWidget(badge)

            # Clickable open button wrapping text
            tbtn = QPushButton()
            tbtn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            tbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            tbtn.setStyleSheet("QPushButton { background: transparent; border: none; text-align: left; padding: 0; }")
            tl = QVBoxLayout(tbtn)
            tl.setContentsMargins(0, 0, 0, 0)
            tl.setSpacing(0)
            t_lbl = QLabel(title if len(title) <= 13 else title[:12] + "…")
            t_lbl.setFont(QFont("Montserrat", max(7, round(8.5 * sc)), QFont.Weight.Bold))
            t_lbl.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
            d_lbl = QLabel(domain if len(domain) <= 15 else domain[:14] + "…")
            d_lbl.setFont(QFont("Montserrat", max(6, round(7.4 * sc))))
            d_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
            tl.addWidget(t_lbl)
            tl.addWidget(d_lbl)
            tbtn.clicked.connect(lambda _=False, u=url: self._launch(u))
            hl.addWidget(tbtn, stretch=1)

            mbtn = _icon_circle_btn(20, sc)
            mbtn.setIcon(get_notch_icon("more_v", pal.text_dim_hex, size=round(12 * sc)))
            mbtn.setIconSize(QSize(round(12 * sc), round(12 * sc)))
            mbtn.setStyleSheet(f"QPushButton {{ background: transparent; border: none; border-radius: {round(10 * sc)}px; }} QPushButton:hover {{ background: {pal.card_hover_css}; }}")
            mbtn.clicked.connect(lambda _=False, i=idx, btn=mbtn: self._open_link_menu(i, btn))
            hl.addWidget(mbtn)

            self._grid.addWidget(card, idx // 3, idx % 3)

    def _open_link_menu(self, idx: int, anchor: QWidget) -> None:
        if idx < 0 or idx >= len(self._links):
            return
        pal = notch_palette()
        menu = QMenu(self)
        menu.setStyleSheet(
            f"QMenu {{ background: {pal.bg_css}; color: {pal.text_hex}; border: 1px solid {pal.shell_border.name()}; border-radius: 8px; padding: 4px; }}"
            f"QMenu::item:selected {{ background: {pal.pill_active_css}; color: {pal.pill_active_fg_hex}; border-radius: 5px; }}"
        )
        u = self._links[idx].get("url", "")
        act_open = menu.addAction("Open")
        act_open.triggered.connect(lambda: self._launch(u))
        act_edit = menu.addAction("Edit")
        act_edit.triggered.connect(lambda: self._toggle_editor(idx))
        act_del = menu.addAction("Delete")
        act_del.triggered.connect(lambda: self._delete_bookmark(idx))
        menu.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def show_countdown_timer(self, duration_sec: float, label: str = "Timer") -> None:
        """Immediately switch to Countdown view and display a newly started timer."""
        dur = max(1.0, float(duration_sec))
        self._active_timers = [
            {
                "id": "hud_live",
                "label": str(label or "Timer").strip() or "Timer",
                "duration_sec": dur,
                "remaining_sec": dur,
                "status": "running",
            }
        ]
        self._select_mode("countdown")
        self._poll_backend_timers()

    def set_active(self, active: bool) -> None:
        if active:
            self._render_grid()

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        self._search_edit.setStyleSheet(_input_css(sc, radius=14))
        self._btn_search.setStyleSheet(_pill_btn_css(sc, active=True, radius=14))
        isz_s = round(13 * sc)
        self._btn_search.setIcon(get_notch_icon("search", pal.pill_active_fg_hex, size=isz_s))
        self._btn_search.setIconSize(QSize(isz_s, isz_s))

        q_css = _pill_btn_css(sc, radius=12)
        q_isz = round(12 * sc)
        for btn, iname, _ in self._quick_btns:
            btn.setIcon(get_notch_icon(iname, pal.text_hex, size=q_isz))
            btn.setIconSize(QSize(q_isz, q_isz))
            btn.setStyleSheet(q_css)

        round_btn = (
            f"QPushButton {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(12 * sc)}px; }}"
            f"QPushButton:hover {{ border-color: {pal.accent_hex}; background: {pal.card_hover_css}; }}"
        )
        self._btn_qmore.setIcon(get_notch_icon("more_h", pal.text_med_hex, size=q_isz))
        self._btn_qmore.setIconSize(QSize(q_isz, q_isz))
        self._btn_sync_ego.setIcon(get_notch_icon("refresh", pal.text_med_hex, size=q_isz))
        self._btn_sync_ego.setIconSize(QSize(q_isz, q_isz))
        self._btn_sync_ego.setStyleSheet(round_btn)
        self._btn_qmore.setStyleSheet(round_btn)

        self._btn_add_link.setIcon(get_notch_icon("plus", pal.text_med_hex, size=q_isz))
        self._btn_add_link.setIconSize(QSize(q_isz, q_isz))
        self._btn_add_link.setStyleSheet(round_btn)

        self._saved_hdr.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        self._count_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        self._in_title.setStyleSheet(_input_css(sc, radius=7))
        self._in_url.setStyleSheet(_input_css(sc, radius=7))
        self._btn_save_link.setStyleSheet(_pill_btn_css(sc, active=True, radius=7))
        self._render_grid()


# ── 8. Screen Time Page ──────────────────────────────────────────────────────


class ScreenTimePage(QWidget):
    """Daily screen time, limit ring, top apps & weekly bar chart matching Screen Time.png."""

    _data_sig = pyqtSignal(object)

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._limit_editor_open = False
        self._summary: dict[str, Any] = {}
        self._last_apps_sig: Optional[tuple] = None
        self._data_sig.connect(self._apply_summary)
        self.setStyleSheet("background: transparent;")
        self._build_ui()
        self.retheme()

    def _build_ui(self) -> None:
        sc = self._sc
        root = QHBoxLayout(self)
        root.setContentsMargins(round(2 * sc), round(2 * sc), round(2 * sc), round(2 * sc))
        root.setSpacing(round(14 * sc))

        # Left summary column
        left = QVBoxLayout()
        left.setSpacing(round(4 * sc))
        self._total_lbl = QLabel("0m")
        self._total_lbl.setFont(QFont("Montserrat", max(18, round(24 * sc)), QFont.Weight.Bold))
        left.addWidget(self._total_lbl)

        self._st_sub_lbl = QLabel("Screen time")
        self._st_sub_lbl.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        left.addWidget(self._st_sub_lbl)

        left.addStretch(1)
        lim_row = QHBoxLayout()
        lim_row.setSpacing(round(8 * sc))
        self._limit_ring = RingGauge("", "", scale=sc, stroke_px=3.2, value_font_px=6.5)
        self._limit_ring.setFixedSize(round(36 * sc), round(36 * sc))
        lim_row.addWidget(self._limit_ring)

        l_txt = QVBoxLayout()
        l_txt.setSpacing(round(1 * sc))
        self._rem_lbl = QLabel("6h 0m left")
        self._rem_lbl.setFont(QFont("Montserrat", max(9, round(10.5 * sc)), QFont.Weight.Bold))
        l_txt.addWidget(self._rem_lbl)

        lim_bot = QHBoxLayout()
        lim_bot.setSpacing(round(4 * sc))
        self._lim_of_lbl = QLabel("of 6h limit")
        self._lim_of_lbl.setFont(QFont("Montserrat", max(7, round(8.2 * sc))))
        lim_bot.addWidget(self._lim_of_lbl)
        self._btn_edit_limit = _icon_circle_btn(18, sc)
        self._btn_edit_limit.setToolTip("Edit daily Screen Time limit")
        self._btn_edit_limit.clicked.connect(self._toggle_limit_editor)
        lim_bot.addWidget(self._btn_edit_limit)
        lim_bot.addStretch(1)
        l_txt.addLayout(lim_bot)
        lim_row.addLayout(l_txt, stretch=1)
        left.addLayout(lim_row)

        # Inline limit quick chips
        self._lim_chips_row = QHBoxLayout()
        self._lim_chips_row.setSpacing(round(4 * sc))
        self._lim_btns: list[QPushButton] = []
        for hrs in (2, 4, 6, 8):
            b = QPushButton(f"{hrs}h")
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(round(20 * sc))
            b.clicked.connect(lambda _=False, h=hrs: self._set_limit_hours(h))
            b.hide()
            self._lim_btns.append(b)
            self._lim_chips_row.addWidget(b)
        left.addLayout(self._lim_chips_row)

        left.addStretch(1)
        apps_row = QHBoxLayout()
        apps_row.setSpacing(round(6 * sc))
        self._apps_num_lbl = QLabel("0")
        self._apps_num_lbl.setFont(QFont("Montserrat", max(10, round(12.5 * sc)), QFont.Weight.Bold))
        apps_row.addWidget(self._apps_num_lbl)
        self._apps_txt_lbl = QLabel("Apps used")
        self._apps_txt_lbl.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        apps_row.addWidget(self._apps_txt_lbl, stretch=1)
        left.addLayout(apps_row)
        root.addLayout(left, stretch=4)

        # Right column: Apps | Week segmented + Refresh + content stack
        right = QVBoxLayout()
        right.setSpacing(round(6 * sc))

        rhdr = QHBoxLayout()
        self._seg = SegmentedPill([("apps", "Apps"), ("week", "Week")], scale=sc)
        self._seg.changed.connect(self._on_view_changed)
        rhdr.addWidget(self._seg)
        rhdr.addStretch(1)

        self._btn_refresh = _icon_circle_btn(26, sc)
        self._btn_refresh.setToolTip("Refresh Screen Time data")
        self._btn_refresh.clicked.connect(self.refresh_async)
        rhdr.addWidget(self._btn_refresh)
        right.addLayout(rhdr)

        self._rstack = QStackedWidget()
        self._rstack.setStyleSheet("background: transparent;")

        self._apps_scroll = _scroll_area(sc)
        self._apps_host = QWidget()
        self._apps_lay = QVBoxLayout(self._apps_host)
        self._apps_lay.setContentsMargins(0, 0, 0, 0)
        self._apps_lay.setSpacing(round(5 * sc))
        self._apps_lay.addStretch(1)
        self._apps_scroll.setWidget(self._apps_host)
        self._rstack.addWidget(self._apps_scroll)

        wk_w = QWidget()
        wk_l = QVBoxLayout(wk_w)
        wk_l.setContentsMargins(0, round(6 * sc), 0, round(4 * sc))
        self._week_chart = MiniWeekBarChart(scale=sc, show_labels=True)
        wk_l.addWidget(self._week_chart, stretch=1)
        self._rstack.addWidget(wk_w)

        right.addWidget(self._rstack, stretch=1)
        root.addLayout(right, stretch=7)

    def _toggle_limit_editor(self) -> None:
        self._limit_editor_open = not self._limit_editor_open
        for b in self._lim_btns:
            b.setVisible(self._limit_editor_open)

    def _set_limit_hours(self, hrs: int) -> None:
        self._limit_editor_open = False
        for b in self._lim_btns:
            b.hide()

        def _work():
            try:
                from services.screen_time import get_screen_time_tracker

                get_screen_time_tracker().set_daily_limit_sec(hrs * 3600)
            except Exception:
                pass
            self.refresh_async()

        threading.Thread(target=_work, daemon=True, name="notch-st-limit").start()

    def _on_view_changed(self, view_id: str) -> None:
        self._rstack.setCurrentIndex(0 if view_id == "apps" else 1)

    def show_countdown_timer(self, duration_sec: float, label: str = "Timer") -> None:
        """Immediately switch to Countdown view and display a newly started timer."""
        dur = max(1.0, float(duration_sec))
        self._active_timers = [
            {
                "id": "hud_live",
                "label": str(label or "Timer").strip() or "Timer",
                "duration_sec": dur,
                "remaining_sec": dur,
                "status": "running",
            }
        ]
        self._select_mode("countdown")
        self._poll_backend_timers()

    def set_active(self, active: bool) -> None:
        if active:
            self.refresh_async()

    def refresh_async(self) -> None:
        def _work():
            snap = {}
            try:
                from services.screen_time import get_screen_time_tracker

                snap = get_screen_time_tracker().get_summary()
            except Exception:
                pass
            try:
                self._data_sig.emit(snap)
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-st-poll").start()

    def _apply_summary(self, s: object) -> None:
        if not isinstance(s, dict) or not s:
            return
        self._summary = s
        tot = float(s.get("total_sec", 0.0))
        lim = max(1.0, float(s.get("limit_sec", 6 * 3600)))
        self._total_lbl.setText(str(s.get("total_formatted") or "0m"))
        self._rem_lbl.setText(f"{s.get('remaining_formatted', '0m')} left")
        lim_h = int(round(lim / 3600.0))
        self._lim_of_lbl.setText(f"of {lim_h}h limit")
        self._limit_ring.set_value(min(1.0, tot / lim), "")
        self._apps_num_lbl.setText(str(s.get("apps_count", 0)))
        self._apps_txt_lbl.setText("Apps used" if s.get("enabled", True) else "Tracking off")

        week = s.get("week") or []
        if week:
            self._week_chart.set_data(week)
        self._render_apps()

    def _render_apps(self) -> None:
        pal = notch_palette()
        sc = self._sc
        apps = self._summary.get("apps") or []
        apps_sig = (
            tuple((a.get("name"), a.get("formatted"), a.get("percent"), round(float(a.get("seconds", 0.0)), 1)) for a in apps[:8]),
            pal.accent_hex,
            pal.card_css,
        )
        if apps_sig == self._last_apps_sig and self._apps_lay.count() > 1:
            return
        self._last_apps_sig = apps_sig

        while self._apps_lay.count() > 1:
            it = self._apps_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        if not apps:
            empty = QLabel("No foreground activity recorded yet today.")
            empty.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
            empty.setStyleSheet(f"color: {pal.text_dim_hex}; padding: {round(10 * sc)}px;")
            self._apps_lay.insertWidget(0, empty)
            return

        top_sec = max(1.0, float(apps[0].get("seconds", 1.0)))
        for idx, app in enumerate(apps[:8]):
            card = QFrame()
            if idx == 0:
                card.setStyleSheet(
                    f"QFrame {{ background: {pal.card_hover_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(10 * sc)}px; }}"
                )
            else:
                card.setStyleSheet("QFrame { background: transparent; border: none; }")
            hl = QHBoxLayout(card)
            hl.setContentsMargins(round(8 * sc), round(5 * sc), round(8 * sc), round(5 * sc))
            hl.setSpacing(round(9 * sc))

            nm = str(app.get("name") or "App")
            badge = QLabel(nm[:1].upper())
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setFixedSize(round(24 * sc), round(24 * sc))
            badge.setFont(QFont("Montserrat", max(8, round(9.5 * sc)), QFont.Weight.Bold))
            badge.setStyleSheet(
                f"background: {pal.accent_ghost_hex if idx == 0 else pal.card_css}; "
                f"color: {pal.accent_hex if idx == 0 else pal.text_med_hex}; "
                f"border: 1px solid {pal.card_border_css}; border-radius: {round(6 * sc)}px;"
            )
            hl.addWidget(badge)

            mid = QVBoxLayout()
            mid.setSpacing(round(3 * sc))
            top_line = QHBoxLayout()
            al = QLabel(nm if len(nm) <= 22 else nm[:21] + "…")
            al.setFont(QFont("Montserrat", max(8, round(9.2 * sc)), QFont.Weight.DemiBold))
            al.setStyleSheet(f"color: {pal.text_hex}; background: transparent; border: none;")
            top_line.addWidget(al, stretch=1)

            dur_l = QLabel(str(app.get("formatted") or "0m"))
            dur_l.setFont(QFont("Montserrat", max(8, round(9.2 * sc)), QFont.Weight.Bold))
            dur_l.setStyleSheet(f"color: {pal.text_hex}; background: transparent; border: none;")
            top_line.addWidget(dur_l)
            mid.addLayout(top_line)

            bot_line = QHBoxLayout()
            bar = HorizontalProgressBar(scale=sc)
            bar.setFixedHeight(round(5 * sc))
            bar.set_value(float(app.get("seconds", 0.0)) / top_sec)
            bot_line.addWidget(bar, stretch=1)

            pct_l = QLabel(f"{app.get('percent', 0)}%")
            pct_l.setFont(QFont("Montserrat", max(6, round(7.4 * sc))))
            pct_l.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent; border: none;")
            bot_line.addWidget(pct_l)
            mid.addLayout(bot_line)

            hl.addLayout(mid, stretch=1)
            self._apps_lay.insertWidget(idx, card)

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        self._seg.retheme()
        for big in (self._total_lbl, self._rem_lbl, self._apps_num_lbl):
            big.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
        for dim in (self._st_sub_lbl, self._lim_of_lbl, self._apps_txt_lbl):
            dim.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        self._btn_edit_limit.setIcon(get_notch_icon("pencil", pal.text_dim_hex, size=round(11 * sc)))
        self._btn_edit_limit.setIconSize(QSize(round(11 * sc), round(11 * sc)))
        self._btn_edit_limit.setStyleSheet("QPushButton { background: transparent; border: none; }")
        self._btn_refresh.setIcon(get_notch_icon("refresh", pal.text_med_hex, size=round(13 * sc)))
        self._btn_refresh.setIconSize(QSize(round(13 * sc), round(13 * sc)))
        self._btn_refresh.setStyleSheet(
            f"QPushButton {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(13 * sc)}px; }}"
            f"QPushButton:hover {{ border-color: {pal.accent_hex}; }}"
        )
        for b in self._lim_btns:
            b.setStyleSheet(_pill_btn_css(sc, radius=7))
        self._limit_ring.update()
        self._week_chart.update()
        self._render_apps()


# ── 9. Media Player Page ─────────────────────────────────────────────────────


class MediaPage(QWidget):
    """Now-playing card, transport controls, Spotify/media quick play, and volume bar."""

    _data_sig = pyqtSignal(object)
    status_message = pyqtSignal(str)

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self._active = False
        self._inflight = False
        self._playing = False
        self._source = "Idle"
        self._title = "Nothing Playing"
        self._artist = "Play a song or open Spotify / YouTube"
        self._sessions: list[dict[str, Any]] = []
        self._selected_app_id: str = ""
        self._session_btns: list[tuple[QPushButton, str]] = []
        self._vol = 50
        self._vol_muted = False
        self._slider_dragging = False
        self._last_pills_sig: Optional[tuple] = None
        self._last_dyn_sig: Optional[tuple] = None
        self._last_static_pal_sig: Optional[tuple] = None
        self._data_sig.connect(self._apply_snapshot)
        self.setStyleSheet("background: transparent;")

        self._tick = QTimer(self)
        self._tick.setInterval(2000)
        self._tick.timeout.connect(self.refresh_async)

        self._build_ui()
        self.retheme()

    def _build_ui(self) -> None:
        sc = self._sc
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(round(8 * sc))

        # Top Search / Quick Play Bar
        qrow = QHBoxLayout()
        qrow.setSpacing(round(7 * sc))
        self._play_input = QLineEdit()
        self._play_input.setPlaceholderText("Play song or artist on Spotify…")
        self._play_input.setFixedHeight(round(27 * sc))
        self._play_input.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        self._play_input.returnPressed.connect(self._on_play_query)
        qrow.addWidget(self._play_input, stretch=1)

        self._btn_play_query = QPushButton("Play")
        self._btn_play_query.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_play_query.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_play_query.setFixedHeight(round(27 * sc))
        self._btn_play_query.setFont(QFont("Montserrat", max(7, round(8.5 * sc)), QFont.Weight.Bold))
        self._btn_play_query.clicked.connect(self._on_play_query)
        qrow.addWidget(self._btn_play_query)
        root.addLayout(qrow)

        # Active Laptop Media Sessions Strip (shown when 1+ sessions exist)
        self._sessions_bar = QWidget()
        self._sessions_bar.setStyleSheet("background: transparent;")
        self._sessions_lay = QHBoxLayout(self._sessions_bar)
        self._sessions_lay.setContentsMargins(0, 0, 0, 0)
        self._sessions_lay.setSpacing(round(5 * sc))
        self._sessions_lay.addStretch(1)
        self._sessions_bar.hide()
        root.addWidget(self._sessions_bar)

        # Center Now Playing Card + Transport Controls
        self._card = QFrame()
        cl = QHBoxLayout(self._card)
        cl.setContentsMargins(round(12 * sc), round(10 * sc), round(12 * sc), round(10 * sc))
        cl.setSpacing(round(12 * sc))

        self._art_tile = QLabel()
        self._art_tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._art_tile.setFixedSize(round(56 * sc), round(56 * sc))
        cl.addWidget(self._art_tile)

        info_col = QVBoxLayout()
        info_col.setSpacing(round(3 * sc))
        top_meta = QHBoxLayout()
        top_meta.setSpacing(round(6 * sc))
        self._src_badge = QLabel("IDLE")
        self._src_badge.setFont(QFont("Montserrat", max(6, round(7.2 * sc)), QFont.Weight.Bold))
        top_meta.addWidget(self._src_badge)
        top_meta.addStretch(1)
        info_col.addLayout(top_meta)

        self._title_lbl = QLabel("Nothing Playing")
        self._title_lbl.setFont(QFont("Montserrat", max(10, round(12.0 * sc)), QFont.Weight.Bold))
        info_col.addWidget(self._title_lbl)

        self._artist_lbl = QLabel("Play a song or open Spotify / YouTube")
        self._artist_lbl.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
        info_col.addWidget(self._artist_lbl)
        cl.addLayout(info_col, stretch=1)

        # Transport buttons: Prev | Play/Pause | Next
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(round(6 * sc))
        self._btn_prev = _icon_circle_btn(32, sc)
        self._btn_prev.setToolTip("Previous track")
        self._btn_prev.clicked.connect(lambda: self._dispatch_action("previous"))
        ctrl_row.addWidget(self._btn_prev)

        self._btn_toggle = _icon_circle_btn(40, sc)
        self._btn_toggle.setToolTip("Play / Pause")
        self._btn_toggle.clicked.connect(self._on_toggle_play)
        ctrl_row.addWidget(self._btn_toggle)

        self._btn_next = _icon_circle_btn(32, sc)
        self._btn_next.setToolTip("Next track")
        self._btn_next.clicked.connect(lambda: self._dispatch_action("next"))
        ctrl_row.addWidget(self._btn_next)
        cl.addLayout(ctrl_row)

        root.addWidget(self._card, stretch=1)

        # Bottom Volume Bar
        vrow = QHBoxLayout()
        vrow.setSpacing(round(8 * sc))
        self._vol_ic = QLabel()
        self._vol_ic.setFixedSize(round(16 * sc), round(16 * sc))
        vrow.addWidget(self._vol_ic)

        self._vol_slider = QSlider(Qt.Orientation.Horizontal)
        self._vol_slider.setRange(0, 100)
        self._vol_slider.setValue(self._vol)
        self._vol_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._vol_slider.sliderPressed.connect(lambda: setattr(self, "_slider_dragging", True))
        self._vol_slider.sliderReleased.connect(self._on_vol_released)
        self._vol_slider.valueChanged.connect(lambda v: self._vol_val_lbl.setText(f"{v}%"))
        vrow.addWidget(self._vol_slider, stretch=1)

        self._vol_val_lbl = QLabel(f"{self._vol}%")
        self._vol_val_lbl.setFont(QFont("Montserrat", max(8, round(9.0 * sc)), QFont.Weight.DemiBold))
        self._vol_val_lbl.setFixedWidth(round(34 * sc))
        self._vol_val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        vrow.addWidget(self._vol_val_lbl)

        self._btn_mute = _icon_circle_btn(28, sc)
        self._btn_mute.setToolTip("Mute / Unmute audio")
        self._btn_mute.clicked.connect(self._on_mute_toggle)
        vrow.addWidget(self._btn_mute)

        root.addLayout(vrow)

    def _on_play_query(self) -> None:
        q = (self._play_input.text() or "").strip()
        if not q:
            return
        self._play_input.clear()
        self._dispatch_action("play", query=q)

    def _on_toggle_play(self) -> None:
        act = "pause" if self._playing else "resume"
        self._dispatch_action(act)

    def _dispatch_action(self, action: str, query: str = "") -> None:
        target_id = self._selected_app_id

        def _work():
            try:
                from actions.media_control import media_control

                params: dict[str, Any] = {"action": action}
                if query:
                    params["query"] = query
                if target_id and action in ("pause", "resume", "next", "previous"):
                    params["app_id"] = target_id
                res = media_control(params)
                if res:
                    try:
                        self.status_message.emit(str(res))
                    except RuntimeError:
                        pass
            except Exception as exc:
                try:
                    self.status_message.emit(f"Media error: {exc}")
                except RuntimeError:
                    pass
            self.refresh_async()

        threading.Thread(target=_work, daemon=True, name="notch-media-act").start()

    def _on_vol_released(self) -> None:
        self._slider_dragging = False
        val = int(self._vol_slider.value())
        self._vol = val

        def _work():
            try:
                from actions.windows_control import windows_control

                windows_control({"action": "set_volume", "value": val})
            except Exception:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-media-vol").start()

    def _on_mute_toggle(self) -> None:
        self._vol_muted = not self._vol_muted
        muted = self._vol_muted

        def _work():
            try:
                from actions.windows_control import windows_control

                windows_control({"action": "mute" if muted else "unmute"})
            except Exception:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-media-mute").start()
        self._sync_dynamic_view()

    def refresh_async(self) -> None:
        if self._inflight or not self._active:
            return
        self._inflight = True

        def _work():
            if not self._active:
                self._inflight = False
                return
            _com_init = False
            if sys.platform == "win32":
                try:
                    import comtypes

                    comtypes.CoInitialize()
                    _com_init = True
                except Exception:
                    pass
            try:
                snap: dict[str, Any] = {"sessions": [], "playing": False, "source": "Idle", "title": "", "artist": "", "vol": self._vol, "muted": self._vol_muted}
                try:
                    from actions._windows_media import list_all_media_sessions

                    sessions = list_all_media_sessions()
                    snap["sessions"] = sessions
                    if sessions:
                        top = sessions[0]
                        snap["playing"] = bool(top.get("playing", False))
                        snap["source"] = str(top.get("source") or "Media")
                        snap["title"] = str(top.get("title") or snap["source"])
                        snap["artist"] = str(top.get("artist") or snap["source"])
                except Exception:
                    pass
                if not self._active:
                    self._inflight = False
                    return
                try:
                    from actions.windows_control import get_volume

                    snap["vol"] = max(0, min(100, int(get_volume())))
                except Exception:
                    pass
                if not self._active:
                    self._inflight = False
                    return
                try:
                    self._data_sig.emit(snap)
                except RuntimeError:
                    self._inflight = False
            finally:
                if _com_init:
                    try:
                        import comtypes

                        comtypes.CoUninitialize()
                    except Exception:
                        pass

        threading.Thread(target=_work, daemon=True, name="notch-media-poll").start()

    def _select_session(self, app_id: str) -> None:
        self._selected_app_id = app_id
        self._sync_selected_session_view()
        self._sync_dynamic_view()

    def _sync_selected_session_view(self) -> None:
        if not self._sessions:
            return
        chosen = next((x for x in self._sessions if x.get("id") == self._selected_app_id), None)
        if chosen is None:
            chosen = self._sessions[0]
            self._selected_app_id = str(chosen.get("id") or "")
        self._playing = bool(chosen.get("playing", False))
        self._source = str(chosen.get("source") or ("Playing" if self._playing else "Idle"))
        self._title = str(chosen.get("title") or "Nothing Playing")
        self._artist = str(chosen.get("artist") or self._source)

    def _rebuild_session_pills(self) -> None:
        pills_sig = tuple(
            (str(s.get("id") or ""), str(s.get("source") or "Media"), bool(s.get("playing")))
            for s in self._sessions[:5]
        )
        if len(self._sessions) <= 1:
            if self._last_pills_sig == ():
                return
            self._last_pills_sig = ()
            while self._sessions_lay.count() > 1:
                it = self._sessions_lay.takeAt(0)
                if it.widget():
                    it.widget().deleteLater()
            self._session_btns.clear()
            self._sessions_bar.hide()
            return

        if pills_sig == self._last_pills_sig and self._session_btns:
            return
        self._last_pills_sig = pills_sig

        while self._sessions_lay.count() > 1:
            it = self._sessions_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self._session_btns.clear()

        sc = self._sc
        for idx, s in enumerate(self._sessions[:5]):
            sid = str(s.get("id") or "")
            src = str(s.get("source") or "Media")
            dot = "● " if s.get("playing") else "❚❚ "
            b = QPushButton(f"{dot}{src}")
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(round(20 * sc))
            b.setFont(QFont("Montserrat", max(6, round(7.2 * sc)), QFont.Weight.DemiBold))
            b.clicked.connect(lambda _=False, app_id=sid: self._select_session(app_id))
            self._sessions_lay.insertWidget(idx, b)
            self._session_btns.append((b, sid))
        self._sessions_bar.show()

    def _apply_snapshot(self, s: object) -> None:
        self._inflight = False
        if not isinstance(s, dict):
            return
        if "sessions" in s and isinstance(s["sessions"], list):
            self._sessions = list(s["sessions"])
            if self._sessions:
                self._sync_selected_session_view()
            else:
                self._selected_app_id = ""
                self._playing = False
                self._source = "Idle"
                self._title = "Nothing Playing"
                self._artist = "Play a song or open Spotify / YouTube / Media"
            self._rebuild_session_pills()
        else:
            self._playing = bool(s.get("playing", False))
            self._source = str(s.get("source") or ("Playing" if self._playing else "Idle"))
            self._title = str(s.get("title") or "Nothing Playing")
            self._artist = str(s.get("artist") or "Play a song or open Spotify / YouTube")
        if not self._slider_dragging and "vol" in s:
            self._vol = int(s["vol"])
            self._vol_slider.blockSignals(True)
            self._vol_slider.setValue(self._vol)
            self._vol_slider.blockSignals(False)
            self._vol_val_lbl.setText(f"{self._vol}%")
        self._sync_dynamic_view()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if active:
            self.refresh_async()
            if not self._tick.isActive():
                self._tick.start()
        else:
            self._tick.stop()

    def _sync_dynamic_view(self) -> None:
        pal = notch_palette()
        sc = self._sc
        dyn_sig = (
            self._playing,
            self._source,
            self._title,
            self._artist,
            self._selected_app_id,
            self._vol_muted,
            tuple((sid, b.text()) for b, sid in self._session_btns),
            pal.accent_hex,
            pal.pill_active_fg_hex,
            pal.text_hex,
            pal.red_hex,
        )
        if dyn_sig == self._last_dyn_sig:
            return
        self._last_dyn_sig = dyn_sig

        for b, sid in self._session_btns:
            b.setStyleSheet(_pill_btn_css(sc, active=(sid == self._selected_app_id), radius=9))

        self._art_tile.setPixmap(get_notch_icon("media", pal.accent_hex if self._playing else pal.text_dim_hex, size=round(26 * sc)).pixmap(round(26 * sc), round(26 * sc)))
        self._art_tile.setStyleSheet(
            f"QLabel {{ background: {pal.pill_bg_css}; border: 1px solid {pal.accent_hex if self._playing else pal.card_border_css}; border-radius: {round(12 * sc)}px; }}"
        )

        badge_bg = pal.pill_active_css if self._playing else pal.pill_bg_css
        badge_fg = pal.pill_active_fg_hex if self._playing else pal.text_dim_hex
        badge_txt = f"● {self._source.upper()}" if self._playing else (f"❚❚ {self._source.upper()} · PAUSED" if self._source.lower() != "idle" else "IDLE")
        self._src_badge.setText(badge_txt)
        self._src_badge.setStyleSheet(
            f"color: {badge_fg}; background: {badge_bg}; border-radius: {round(6 * sc)}px; padding: {round(2 * sc)}px {round(7 * sc)}px;"
        )

        fm_t = self._title_lbl.fontMetrics()
        self._title_lbl.setText(fm_t.elidedText(self._title, Qt.TextElideMode.ElideRight, round(240 * sc)))
        fm_a = self._artist_lbl.fontMetrics()
        self._artist_lbl.setText(fm_a.elidedText(self._artist, Qt.TextElideMode.ElideRight, round(240 * sc)))

        isz_lg = round(18 * sc)
        self._btn_toggle.setIcon(get_notch_icon("pause" if self._playing else "play", pal.pill_active_fg_hex, size=isz_lg))
        self._btn_toggle.setIconSize(QSize(isz_lg, isz_lg))
        self._vol_ic.setPixmap(get_notch_icon("volume_mute" if self._vol_muted else "volume", pal.text_med_hex, size=round(14 * sc)).pixmap(round(14 * sc), round(14 * sc)))
        m_ic = "volume_mute" if self._vol_muted else "volume"
        self._btn_mute.setIcon(get_notch_icon(m_ic, pal.red_hex if self._vol_muted else pal.text_med_hex, size=round(13 * sc)))

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        static_sig = (pal.accent_hex, pal.card_css, pal.card_border_css, pal.text_hex, pal.text_dim_hex, pal.pill_active_fg_hex)
        if static_sig != self._last_static_pal_sig:
            self._last_static_pal_sig = static_sig
            self._play_input.setStyleSheet(_input_css(sc, radius=13))
            self._btn_play_query.setStyleSheet(_pill_btn_css(sc, active=True, radius=13))
            self._card.setStyleSheet(
                f"QFrame {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(14 * sc)}px; }}"
            )
            self._title_lbl.setStyleSheet(f"color: {pal.text_hex}; background: transparent; border: none;")
            self._artist_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent; border: none;")

            isz_sm = round(14 * sc)
            sec_css = (
                f"QPushButton {{ background: {pal.pill_bg_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(16 * sc)}px; }}"
                f"QPushButton:hover {{ border-color: {pal.accent_hex}; background: {pal.card_hover_css}; }}"
            )
            self._btn_prev.setIcon(get_notch_icon("skip_prev", pal.text_hex, size=isz_sm))
            self._btn_prev.setIconSize(QSize(isz_sm, isz_sm))
            self._btn_prev.setStyleSheet(sec_css)

            self._btn_next.setIcon(get_notch_icon("skip", pal.text_hex, size=isz_sm))
            self._btn_next.setIconSize(QSize(isz_sm, isz_sm))
            self._btn_next.setStyleSheet(sec_css)

            self._btn_toggle.setStyleSheet(
                f"QPushButton {{ background: {pal.pill_active_css}; border: none; border-radius: {round(20 * sc)}px; }}"
            )
            self._vol_val_lbl.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
            self._vol_slider.setStyleSheet(
                f"QSlider::groove:horizontal {{ height: {round(5 * sc)}px; background: {pal.track_css}; border-radius: {round(2 * sc)}px; }}"
                f"QSlider::sub-page:horizontal {{ background: {pal.accent_hex}; border-radius: {round(2 * sc)}px; }}"
                f"QSlider::handle:horizontal {{ width: {round(12 * sc)}px; height: {round(12 * sc)}px; margin: -{round(4 * sc)}px 0; "
                f"background: {pal.text_hex}; border: 2px solid {pal.accent_hex}; border-radius: {round(6 * sc)}px; }}"
            )
            self._btn_mute.setIconSize(QSize(round(13 * sc), round(13 * sc)))
            self._btn_mute.setStyleSheet(
                f"QPushButton {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(14 * sc)}px; }}"
                f"QPushButton:hover {{ border-color: {pal.accent_hex}; }}"
            )
        self._last_dyn_sig = None
        self._sync_dynamic_view()


# ── 10. In-Panel Popovers: Dock Customize & Notch Settings ───────────────────


class DockCustomizeOverlay(QWidget):
    """Toggle/reorder dock tabs directly inside the Notch panel body."""

    tabs_changed = pyqtSignal(list)
    done_clicked = pyqtSignal()

    _TAB_LABELS = {
        "home": "Home",
        "system": "System",
        "notes": "Notes",
        "timers": "Timers",
        "calendar": "Calendar",
        "clock": "Clock",
        "links": "Links",
        "screen_time": "Screen Time",
        "media": "Media",
    }

    def __init__(self, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._sc = max(0.5, float(scale))
        self.setStyleSheet("background: transparent;")
        self._rows_lay: Optional[QVBoxLayout] = None
        self._build_ui()
        self.retheme()

    def _load_tabs(self) -> list[str]:
        try:
            from memory.config_manager import get_notch_settings

            return list(get_notch_settings().get("tabs") or list(self._TAB_LABELS.keys()))
        except Exception:
            return list(self._TAB_LABELS.keys())

    def _save_tabs(self, tabs: list[str]) -> None:
        try:
            from memory.config_manager import save_notch_settings

            saved = save_notch_settings({"tabs": tabs})
            self.tabs_changed.emit(list(saved.get("tabs") or tabs))
        except Exception:
            self.tabs_changed.emit(tabs)
        self._rebuild_rows()

    def _build_ui(self) -> None:
        sc = self._sc
        lay = QVBoxLayout(self)
        lay.setContentsMargins(round(2 * sc), round(2 * sc), round(2 * sc), round(2 * sc))
        lay.setSpacing(round(6 * sc))

        hdr = QHBoxLayout()
        self._title = QLabel("Customize Dock Tabs")
        self._title.setFont(QFont("Montserrat", max(9, round(10.5 * sc)), QFont.Weight.Bold))
        hdr.addWidget(self._title, stretch=1)

        self._btn_reset = QPushButton("Reset All")
        self._btn_reset.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_reset.setFixedHeight(round(22 * sc))
        self._btn_reset.clicked.connect(lambda: self._save_tabs(list(self._TAB_LABELS.keys())))
        hdr.addWidget(self._btn_reset)

        self._btn_done = QPushButton("Done")
        self._btn_done.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_done.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_done.setFixedHeight(round(22 * sc))
        self._btn_done.clicked.connect(self.done_clicked.emit)
        hdr.addWidget(self._btn_done)
        lay.addLayout(hdr)

        sa = _scroll_area(sc)
        host = QWidget()
        self._rows_lay = QVBoxLayout(host)
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setSpacing(round(4 * sc))
        self._rows_lay.addStretch(1)
        sa.setWidget(host)
        lay.addWidget(sa, stretch=1)

    def _rebuild_rows(self) -> None:
        if self._rows_lay is None:
            return
        while self._rows_lay.count() > 1:
            it = self._rows_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        pal = notch_palette()
        sc = self._sc
        active_tabs = self._load_tabs()
        ordered = active_tabs + [t for t in self._TAB_LABELS if t not in active_tabs]

        for idx, tid in enumerate(ordered):
            enabled = tid in active_tabs
            row = QFrame()
            row.setStyleSheet(
                f"QFrame {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(8 * sc)}px; }}"
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(round(8 * sc), round(4 * sc), round(8 * sc), round(4 * sc))
            rl.setSpacing(round(6 * sc))

            lbl = QLabel(self._TAB_LABELS.get(tid, tid))
            lbl.setFont(QFont("Montserrat", max(8, round(9.0 * sc)), QFont.Weight.DemiBold))
            lbl.setStyleSheet(f"color: {pal.text_hex}; background: transparent; border: none;")
            rl.addWidget(lbl, stretch=1)

            if tid != "home":
                up_b = QPushButton("▲")
                up_b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                up_b.setFixedSize(round(22 * sc), round(20 * sc))
                up_b.setStyleSheet(_pill_btn_css(sc, radius=6))
                up_b.clicked.connect(lambda _=False, t=tid: self._move_tab(t, -1))
                rl.addWidget(up_b)

                dn_b = QPushButton("▼")
                dn_b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                dn_b.setFixedSize(round(22 * sc), round(20 * sc))
                dn_b.setStyleSheet(_pill_btn_css(sc, radius=6))
                dn_b.clicked.connect(lambda _=False, t=tid: self._move_tab(t, 1))
                rl.addWidget(dn_b)

                tog = QPushButton("Shown" if enabled else "Hidden")
                tog.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                tog.setFixedHeight(round(20 * sc))
                tog.setStyleSheet(_pill_btn_css(sc, active=enabled, radius=7))
                tog.clicked.connect(lambda _=False, t=tid: self._toggle_tab(t))
                rl.addWidget(tog)
            else:
                lock_l = QLabel("Always shown")
                lock_l.setFont(QFont("Montserrat", max(7, round(7.6 * sc))))
                lock_l.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent; border: none;")
                rl.addWidget(lock_l)

            self._rows_lay.insertWidget(idx, row)

    def _toggle_tab(self, tid: str) -> None:
        tabs = self._load_tabs()
        if tid in tabs:
            tabs = [t for t in tabs if t != tid]
        else:
            tabs.append(tid)
        self._save_tabs(tabs)

    def _move_tab(self, tid: str, delta: int) -> None:
        tabs = self._load_tabs()
        if tid not in tabs:
            return
        i = tabs.index(tid)
        j = max(1, min(len(tabs) - 1, i + delta))
        if i != j:
            tabs[i], tabs[j] = tabs[j], tabs[i]
            self._save_tabs(tabs)

    def refresh(self) -> None:
        self._rebuild_rows()

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc
        self._title.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
        self._btn_reset.setStyleSheet(_pill_btn_css(sc, radius=7))
        self._btn_done.setStyleSheet(_pill_btn_css(sc, active=True, radius=7))
        self._rebuild_rows()


class NotchSettingsOverlay(QWidget):
    """Expanded HUD Intelligence Matrix & Settings inside Notch Mode."""

    mini_style_selected = pyqtSignal(str)
    done_clicked = pyqtSignal()
    mute_clicked = pyqtSignal()
    stop_clicked = pyqtSignal()
    hud_clicked = pyqtSignal()
    undo_clicked = pyqtSignal()
    chat_submitted = pyqtSignal(str)
    hud_action_requested = pyqtSignal(str)  # customize | providers | setup | permissions | tiers | plugins | memory | remote | todos
    _tele_sig = pyqtSignal(object)
    _audio_sig = pyqtSignal(object)
    _tasks_sig = pyqtSignal(str)

    def __init__(self, main_win: Optional[QWidget] = None, scale: float = 1.0, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._main_win = main_win
        self._sc = max(0.5, float(scale))
        self._active = False
        self._history_items: list[tuple[str, str]] = []
        self._last_retheme_sig: Optional[tuple] = None
        self._tele_sig.connect(self._apply_telemetry)
        self._audio_sig.connect(self._apply_audio_combos)
        self._tasks_sig.connect(self._apply_tasks_text)
        self.setStyleSheet("background: transparent;")

        self._tele_tick = QTimer(self)
        self._tele_tick.setInterval(1200)
        self._tele_tick.timeout.connect(self._poll_telemetry)

        self._build_ui()
        self.retheme()

    def _build_ui(self) -> None:
        sc = self._sc
        lay = QVBoxLayout(self)
        lay.setContentsMargins(round(2 * sc), round(2 * sc), round(2 * sc), round(2 * sc))
        lay.setSpacing(round(7 * sc))

        # Top Matrix Navigation Bar (mirrors HUD Expand Drawer tabs)
        hdr = QHBoxLayout()
        hdr.setSpacing(round(6 * sc))
        self._seg = SegmentedPill(
            [
                ("settings", "Settings"),
                ("audio", "Audio Core"),
                ("telemetry", "Telemetry"),
                ("chat", "Chat Log"),
                ("tasks", "Tasks"),
            ],
            scale=sc,
        )
        self._seg.changed.connect(self._on_tab_changed)
        hdr.addWidget(self._seg)
        hdr.addStretch(1)

        self._btn_done = QPushButton("Collapse Settings")
        self._btn_done.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_done.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_done.setFixedHeight(round(24 * sc))
        self._btn_done.setFont(QFont("Montserrat", max(7, round(8.0 * sc)), QFont.Weight.DemiBold))
        self._btn_done.clicked.connect(self.done_clicked.emit)
        hdr.addWidget(self._btn_done)
        lay.addLayout(hdr)

        self._stack = QStackedWidget()
        self._stack.setStyleSheet("background: transparent;")
        lay.addWidget(self._stack, stretch=1)

        # ── Tab 0: HUD Expand Settings
        self._stack.addWidget(self._build_settings_subtab())
        # ── Tab 1: Audio Core
        self._stack.addWidget(self._build_audio_subtab())
        # ── Tab 2: Telemetry
        self._stack.addWidget(self._build_telemetry_subtab())
        # ── Tab 3: Chat Log
        self._stack.addWidget(self._build_chat_subtab())
        # ── Tab 4: Tasks
        self._stack.addWidget(self._build_tasks_subtab())

    def _row_card(self) -> QFrame:
        f = QFrame()
        f.setProperty("notch_setting_card", True)
        return f

    def _build_settings_subtab(self) -> QWidget:
        sc = self._sc
        sa = _scroll_area(sc)
        host = QWidget()
        hl = QVBoxLayout(host)
        hl.setContentsMargins(0, round(2 * sc), round(4 * sc), round(2 * sc))
        hl.setSpacing(round(6 * sc))

        def _sec(lbl: str) -> QLabel:
            l = QLabel(f"◈  {lbl}")
            l.setFont(QFont("Montserrat", max(7, round(8.0 * sc)), QFont.Weight.Bold))
            l.setProperty("notch_sec_hdr", True)
            return l

        # 1. Intelligence & Models
        hl.addWidget(_sec("INTELLIGENCE & MODELS"))
        r_brain = self._row_card()
        rb_l = QHBoxLayout(r_brain)
        rb_l.setContentsMargins(round(10 * sc), round(5 * sc), round(10 * sc), round(5 * sc))
        self._lbl_brain = QLabel("Brain Engine")
        self._lbl_brain.setFont(QFont("Montserrat", max(8, round(8.6 * sc)), QFont.Weight.DemiBold))
        rb_l.addWidget(self._lbl_brain, stretch=1)
        self._btn_brain = QPushButton("Gemini Live")
        self._btn_brain.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_brain.setFixedHeight(round(23 * sc))
        self._btn_brain.clicked.connect(lambda: self.hud_action_requested.emit("brain"))
        rb_l.addWidget(self._btn_brain)

        self._btn_providers = QPushButton("Providers")
        self._btn_providers.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_providers.setFixedHeight(round(23 * sc))
        self._btn_providers.clicked.connect(lambda: self.hud_action_requested.emit("providers"))
        rb_l.addWidget(self._btn_providers)

        self._btn_apikey = QPushButton("API Key")
        self._btn_apikey.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_apikey.setFixedHeight(round(23 * sc))
        self._btn_apikey.clicked.connect(lambda: self.hud_action_requested.emit("setup"))
        rb_l.addWidget(self._btn_apikey)
        hl.addWidget(r_brain)

        # 2. Interface & Modules
        hl.addWidget(_sec("INTERFACE & MODULES"))
        r_ui = self._row_card()
        rui_l = QGridLayout(r_ui)
        rui_l.setContentsMargins(round(10 * sc), round(6 * sc), round(10 * sc), round(6 * sc))
        rui_l.setSpacing(round(6 * sc))

        self._lbl_mini = QLabel("Minimized Style")
        self._lbl_mini.setFont(QFont("Montserrat", max(8, round(8.5 * sc)), QFont.Weight.DemiBold))
        rui_l.addWidget(self._lbl_mini, 0, 0)
        m_box = QHBoxLayout()
        m_box.setSpacing(round(4 * sc))
        self._btn_notch = QPushButton("Notch")
        self._btn_notch.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_notch.setFixedHeight(round(22 * sc))
        self._btn_notch.clicked.connect(lambda: self._pick_style("notch"))
        self._btn_orb = QPushButton("Orb")
        self._btn_orb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_orb.setFixedHeight(round(22 * sc))
        self._btn_orb.clicked.connect(lambda: self._pick_style("orb"))
        m_box.addWidget(self._btn_notch)
        m_box.addWidget(self._btn_orb)
        rui_l.addLayout(m_box, 0, 1)

        self._lbl_brw = QLabel("Allowed Browser")
        self._lbl_brw.setFont(QFont("Montserrat", max(8, round(8.5 * sc)), QFont.Weight.DemiBold))
        rui_l.addWidget(self._lbl_brw, 0, 2)
        b_box = QHBoxLayout()
        b_box.setSpacing(round(4 * sc))
        self._btn_brw_ego = QPushButton("Ego")
        self._btn_brw_ego.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_brw_ego.setFixedHeight(round(22 * sc))
        self._btn_brw_ego.clicked.connect(lambda: self._pick_browser("ego"))
        self._btn_brw_chrome = QPushButton("Chrome")
        self._btn_brw_chrome.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_brw_chrome.setFixedHeight(round(22 * sc))
        self._btn_brw_chrome.clicked.connect(lambda: self._pick_browser("chrome"))
        b_box.addWidget(self._btn_brw_ego)
        b_box.addWidget(self._btn_brw_chrome)
        rui_l.addLayout(b_box, 0, 3)

        self._lbl_st = QLabel("Screen Time (5s)")
        self._lbl_st.setFont(QFont("Montserrat", max(8, round(8.5 * sc)), QFont.Weight.DemiBold))
        rui_l.addWidget(self._lbl_st, 1, 0)
        self._btn_st_tog = _TogglePillButton("", checked=True, scale=sc, compact=True)
        self._btn_st_tog.clicked.connect(self._toggle_screen_time)
        rui_l.addWidget(self._btn_st_tog, 1, 1)
        hl.addWidget(r_ui)

        # 2b. Jarvis Word Detection (Similarity & Strength)
        hl.addWidget(_sec("JARVIS WORD DETECTION"))
        r_wk = self._row_card()
        rw_g = QGridLayout(r_wk)
        rw_g.setContentsMargins(round(10 * sc), round(6 * sc), round(10 * sc), round(6 * sc))
        rw_g.setSpacing(round(6 * sc))

        self._lbl_wake_sim = QLabel("Word Similarity")
        self._lbl_wake_sim.setFont(QFont("Montserrat", max(8, round(8.4 * sc)), QFont.Weight.DemiBold))
        rw_g.addWidget(self._lbl_wake_sim, 0, 0)

        self._sl_wake_sim = QSlider(Qt.Orientation.Horizontal)
        self._sl_wake_sim.setRange(50, 95)
        self._sl_wake_sim.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._sl_wake_sim.setToolTip("Fuzzy phonetic match required for 'Jarvis' (lower = more lenient, higher = stricter)")
        rw_g.addWidget(self._sl_wake_sim, 0, 1)

        self._val_wake_sim = QLabel("55%")
        self._val_wake_sim.setFont(QFont("Montserrat", max(7, round(8.0 * sc)), QFont.Weight.Bold))
        self._val_wake_sim.setFixedWidth(round(40 * sc))
        self._val_wake_sim.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        rw_g.addWidget(self._val_wake_sim, 0, 2)

        self._lbl_wake_str = QLabel("Detection Strength")
        self._lbl_wake_str.setFont(QFont("Montserrat", max(8, round(8.4 * sc)), QFont.Weight.DemiBold))
        rw_g.addWidget(self._lbl_wake_str, 1, 0)

        self._sl_wake_str = QSlider(Qt.Orientation.Horizontal)
        self._sl_wake_str.setRange(5, 70)
        self._sl_wake_str.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._sl_wake_str.setToolTip("Wake model confidence threshold (lower = more sensitive, higher = fewer false wakes)")
        rw_g.addWidget(self._sl_wake_str, 1, 1)

        self._val_wake_str = QLabel("20%")
        self._val_wake_str.setFont(QFont("Montserrat", max(7, round(8.0 * sc)), QFont.Weight.Bold))
        self._val_wake_str.setFixedWidth(round(40 * sc))
        self._val_wake_str.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        rw_g.addWidget(self._val_wake_str, 1, 2)

        try:
            from memory.config_manager import get_wake_similarity_threshold, get_wake_word_threshold

            sim_pct = max(50, min(95, round(get_wake_similarity_threshold() * 100)))
            str_pct = max(5, min(70, round(get_wake_word_threshold() * 100)))
        except Exception:
            sim_pct, str_pct = 55, 20
        self._sl_wake_sim.setValue(sim_pct)
        self._val_wake_sim.setText(f"{sim_pct}%")
        self._sl_wake_str.setValue(str_pct)
        self._val_wake_str.setText(f"{str_pct}%")

        self._sl_wake_sim.valueChanged.connect(self._on_wake_sim_changed)
        self._sl_wake_str.valueChanged.connect(self._on_wake_str_changed)
        hl.addWidget(r_wk)

        # 2c. Startup Actions
        hl.addWidget(_sec("STARTUP ACTIONS"))
        r_su = self._row_card()
        rsu_g = QGridLayout(r_su)
        rsu_g.setContentsMargins(round(8 * sc), round(6 * sc), round(8 * sc), round(6 * sc))
        rsu_g.setSpacing(round(6 * sc))
        self._startup_btns: list[tuple[_TogglePillButton, str, str]] = []
        startup_specs = [
            ("greeting", "Startup Greeting"),
            ("news", "Startup News"),
            ("task_reminder", "Task Reminder"),
            ("classroom_assessments", "Classroom Due"),
            ("check_gmail", "Check Gmail"),
        ]
        for idx, (skey, slabel) in enumerate(startup_specs):
            b = _TogglePillButton(slabel, checked=True, scale=sc)
            b.clicked.connect(lambda _=False, k=skey: self._toggle_startup_action(k))
            rsu_g.addWidget(b, idx // 2, idx % 2)
            self._startup_btns.append((b, skey, slabel))
        hl.addWidget(r_su)

        # 2d. System Toggles (Explicit ON/OFF switches)
        hl.addWidget(_sec("SYSTEM TOGGLES"))
        r_sys_togs = self._row_card()
        rst_g = QGridLayout(r_sys_togs)
        rst_g.setContentsMargins(round(8 * sc), round(6 * sc), round(8 * sc), round(6 * sc))
        rst_g.setSpacing(round(6 * sc))
        self._system_toggle_btns: list[tuple[_TogglePillButton, str]] = []
        sys_toggle_specs = [
            ("Wake Word", "wake"),
            ("Push-to-Talk", "ptt"),
            ("Morning Brief", "brief"),
            ("Auto-Start", "autostart"),
        ]
        for idx, (txt, act_id) in enumerate(sys_toggle_specs):
            b = _TogglePillButton(txt, checked=False, scale=sc)
            b.clicked.connect(lambda _=False, a=act_id: self._on_toggle_setting_clicked(a))
            rst_g.addWidget(b, idx // 2, idx % 2)
            self._system_toggle_btns.append((b, act_id))
        hl.addWidget(r_sys_togs)

        # 3. Tools, Security & Settings Popups
        hl.addWidget(_sec("SECURITY, MODULES & TOOLS"))
        r_acts = self._row_card()
        ra_g = QGridLayout(r_acts)
        ra_g.setContentsMargins(round(8 * sc), round(6 * sc), round(8 * sc), round(6 * sc))
        ra_g.setSpacing(round(5 * sc))
        self._hud_action_btns: list[tuple[QPushButton, str]] = []
        action_specs = [
            ("Customize UI / Hue", "customize"),
            ("Permissions", "permissions"),
            ("Confirm Tiers", "tiers"),
            ("Plugins", "plugins"),
            ("Plugin Settings", "plugin_settings"),
            ("Memory Panel", "memory"),
            ("Remote Access", "remote"),
            ("Undo Last", "undo"),
        ]
        for idx, (txt, act_id) in enumerate(action_specs):
            b = QPushButton(txt)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(round(24 * sc))
            b.setFont(QFont("Montserrat", max(7, round(7.8 * sc)), QFont.Weight.DemiBold))
            if act_id == "undo":
                b.clicked.connect(self.undo_clicked.emit)
            else:
                b.clicked.connect(lambda _=False, a=act_id: self.hud_action_requested.emit(a))
            ra_g.addWidget(b, idx // 4, idx % 4)
            self._hud_action_btns.append((b, act_id))
        hl.addWidget(r_acts)

        # Quick Voice Bar
        vbar = QHBoxLayout()
        vbar.setSpacing(round(6 * sc))
        self._engine_lbl = QLabel("GEMINI LIVE")
        self._engine_lbl.setFont(QFont("Montserrat", max(7, round(7.8 * sc)), QFont.Weight.Bold))
        vbar.addWidget(self._engine_lbl)
        self._btn_mic = QPushButton("MIC")
        self._btn_mic.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_mic.setFixedHeight(round(24 * sc))
        self._btn_mic.clicked.connect(self.mute_clicked.emit)
        vbar.addWidget(self._btn_mic)
        self._btn_stop = QPushButton("STOP VOICE")
        self._btn_stop.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_stop.setFixedHeight(round(24 * sc))
        self._btn_stop.clicked.connect(self.stop_clicked.emit)
        vbar.addWidget(self._btn_stop)
        vbar.addStretch(1)
        hl.addLayout(vbar)
        hl.addStretch(1)

        sa.setWidget(host)
        return sa

    def _build_audio_subtab(self) -> QWidget:
        sc = self._sc
        sa = _scroll_area(sc)
        w = QWidget()
        al = QVBoxLayout(w)
        al.setContentsMargins(round(2 * sc), round(4 * sc), round(4 * sc), round(4 * sc))
        al.setSpacing(round(7 * sc))

        grid = QGridLayout()
        grid.setSpacing(round(6 * sc))
        self._aud_lbls: list[QLabel] = []

        def _albl(txt: str) -> QLabel:
            l = QLabel(txt)
            l.setFont(QFont("Montserrat", max(8, round(8.5 * sc)), QFont.Weight.DemiBold))
            self._aud_lbls.append(l)
            return l

        grid.addWidget(_albl("Conversation Mic"), 0, 0)
        self._cb_mic = QComboBox()
        self._cb_mic.setFixedHeight(round(25 * sc))
        self._cb_mic.activated.connect(self._on_mic_selected)
        grid.addWidget(self._cb_mic, 0, 1)

        grid.addWidget(_albl("Output Speakers"), 1, 0)
        self._cb_spk = QComboBox()
        self._cb_spk.setFixedHeight(round(25 * sc))
        self._cb_spk.activated.connect(self._on_spk_selected)
        grid.addWidget(self._cb_spk, 1, 1)

        grid.addWidget(_albl("Voice Persona"), 2, 0)
        self._cb_voice = QComboBox()
        self._cb_voice.setFixedHeight(round(25 * sc))
        self._cb_voice.addItems(["Puck", "Charon", "Kore", "Fenrir", "Aoede"])
        self._cb_voice.activated.connect(self._on_voice_selected)
        grid.addWidget(self._cb_voice, 2, 1)

        grid.addWidget(_albl("Audio Routing"), 3, 0)
        self._cb_route = QComboBox()
        self._cb_route.setFixedHeight(round(25 * sc))
        self._cb_route.addItem("Hybrid (Auto)", "auto_hybrid")
        self._cb_route.addItem("Laptop Mic Only", "built_in_only")
        self._cb_route.addItem("Bluetooth Mic Only", "bluetooth_only")
        self._cb_route.activated.connect(self._on_route_selected)
        grid.addWidget(self._cb_route, 3, 1)
        al.addLayout(grid)

        self._btn_aud_mute = QPushButton("Toggle Microphone Mute (F4)")
        self._btn_aud_mute.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_aud_mute.setFixedHeight(round(26 * sc))
        self._btn_aud_mute.clicked.connect(self.mute_clicked.emit)
        al.addWidget(self._btn_aud_mute)
        al.addStretch(1)
        sa.setWidget(w)
        return sa

    def _build_telemetry_subtab(self) -> QWidget:
        sc = self._sc
        w = QWidget()
        tl = QVBoxLayout(w)
        tl.setContentsMargins(round(2 * sc), round(4 * sc), round(2 * sc), round(4 * sc))
        tl.setSpacing(round(8 * sc))

        cards = QHBoxLayout()
        cards.setSpacing(round(8 * sc))
        self._tel_cpu = RingGauge("CPU", "--%", scale=sc, stroke_px=4.0, value_font_px=9.0)
        self._tel_ram = RingGauge("RAM", "--%", scale=sc, stroke_px=4.0, value_font_px=9.0)
        self._tel_disk = RingGauge("DISK", "--%", scale=sc, stroke_px=4.0, value_font_px=9.0)
        for rg in (self._tel_cpu, self._tel_ram, self._tel_disk):
            rg.setFixedSize(round(78 * sc), round(92 * sc))
            cards.addWidget(rg)
        cards.addStretch(1)
        tl.addLayout(cards)

        self._tel_info = QLabel("Sampling live system telemetry…")
        self._tel_info.setWordWrap(True)
        self._tel_info.setFont(QFont("Montserrat", max(8, round(8.8 * sc))))
        tl.addWidget(self._tel_info)
        tl.addStretch(1)
        return w

    def _build_chat_subtab(self) -> QWidget:
        sc = self._sc
        w = QWidget()
        cl = QVBoxLayout(w)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(round(6 * sc))

        self._chat_log_box = QPlainTextEdit()
        self._chat_log_box.setReadOnly(True)
        self._chat_log_box.setFont(QFont("Montserrat", max(7, round(8.3 * sc))))
        cl.addWidget(self._chat_log_box, stretch=1)

        crow = QHBoxLayout()
        crow.setSpacing(round(6 * sc))
        self._mat_chat_in = QLineEdit()
        self._mat_chat_in.setPlaceholderText("Send instruction to JARVIS…")
        self._mat_chat_in.setFixedHeight(round(26 * sc))
        self._mat_chat_in.returnPressed.connect(self._submit_matrix_chat)
        crow.addWidget(self._mat_chat_in, stretch=1)
        self._btn_mat_send = QPushButton("Send")
        self._btn_mat_send.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_mat_send.setFixedHeight(round(26 * sc))
        self._btn_mat_send.clicked.connect(self._submit_matrix_chat)
        crow.addWidget(self._btn_mat_send)
        cl.addLayout(crow)
        return w

    def _build_tasks_subtab(self) -> QWidget:
        sc = self._sc
        w = QWidget()
        tl = QVBoxLayout(w)
        tl.setContentsMargins(round(2 * sc), round(4 * sc), round(2 * sc), round(4 * sc))
        tl.setSpacing(round(6 * sc))
        self._tasks_lbl = QLabel("Loading active tasks & reminders…")
        self._tasks_lbl.setWordWrap(True)
        self._tasks_lbl.setFont(QFont("Montserrat", max(8, round(8.8 * sc))))
        tl.addWidget(self._tasks_lbl, stretch=1)

        self._btn_open_todos = QPushButton("Open To-Do Matrix")
        self._btn_open_todos.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_open_todos.setFixedHeight(round(26 * sc))
        self._btn_open_todos.clicked.connect(lambda: self.hud_action_requested.emit("todos"))
        tl.addWidget(self._btn_open_todos)
        return w

    def _submit_matrix_chat(self) -> None:
        txt = (self._mat_chat_in.text() or "").strip()
        if txt:
            self._mat_chat_in.clear()
            self.chat_submitted.emit(txt)
            self._refresh_chat_log()

    def _on_tab_changed(self, tab_id: str) -> None:
        idx = {"settings": 0, "audio": 1, "telemetry": 2, "chat": 3, "tasks": 4}.get(tab_id, 0)
        self._stack.setCurrentIndex(idx)
        if idx == 2 and self._active:
            if not self._tele_tick.isActive():
                self._tele_tick.start()
        else:
            self._tele_tick.stop()
        if idx == 1:
            self._refresh_audio_combos()
        elif idx == 2:
            self._poll_telemetry()
        elif idx == 3:
            self._refresh_chat_log()
        elif idx == 4:
            self._refresh_tasks_text()

    def _refresh_audio_combos(self) -> None:
        def _work():
            payload: dict[str, Any] = {}
            try:
                from core.audio_devices import DEFAULT_LABEL, get_input_devices, get_output_devices
                from memory.config_manager import (
                    get_audio_routing_mode,
                    get_conversation_microphone,
                    get_output_device,
                    get_voice,
                )

                payload = {
                    "in_devs": get_input_devices(refresh=False),
                    "out_devs": get_output_devices(refresh=False),
                    "cur_in": get_conversation_microphone() or DEFAULT_LABEL,
                    "cur_out": get_output_device() or DEFAULT_LABEL,
                    "cur_v": get_voice(),
                    "cur_r": get_audio_routing_mode(),
                }
            except Exception:
                return
            try:
                self._audio_sig.emit(payload)
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-audio-combos").start()

    def _apply_audio_combos(self, payload: object) -> None:
        if not isinstance(payload, dict) or not payload:
            return
        in_devs = payload.get("in_devs") or []
        out_devs = payload.get("out_devs") or []
        cur_in = payload.get("cur_in") or ""
        cur_out = payload.get("cur_out") or ""
        cur_v = payload.get("cur_v") or ""
        cur_r = payload.get("cur_r") or ""

        for cb, items, cur in ((self._cb_mic, in_devs, cur_in), (self._cb_spk, out_devs, cur_out)):
            cb.blockSignals(True)
            cb.clear()
            cb.addItems(items)
            i = cb.findText(cur)
            cb.setCurrentIndex(i if i >= 0 else 0)
            cb.blockSignals(False)

        iv = self._cb_voice.findText(cur_v)
        if iv >= 0:
            self._cb_voice.setCurrentIndex(iv)
        ir = self._cb_route.findData(cur_r)
        if ir >= 0:
            self._cb_route.setCurrentIndex(ir)

    def _on_mic_selected(self) -> None:
        val = self._cb_mic.currentText()
        if hasattr(self._main_win, "_on_mic_combo_changed"):
            self._main_win._on_mic_combo_changed(val)

    def _on_spk_selected(self) -> None:
        val = self._cb_spk.currentText()
        if hasattr(self._main_win, "_on_spk_combo_changed"):
            self._main_win._on_spk_combo_changed(val)

    def _on_voice_selected(self) -> None:
        val = self._cb_voice.currentText()
        if hasattr(self._main_win, "_on_voice_combo_changed"):
            self._main_win._on_voice_combo_changed(val)

    def _on_route_selected(self) -> None:
        mode = str(self._cb_route.currentData() or "")
        if not mode:
            return
        try:
            from memory import config_manager

            config_manager.save_audio_routing_mode(mode)
            if self._main_win and getattr(self._main_win, "on_routing_mode_change", None):
                self._main_win.on_routing_mode_change(mode)
        except Exception:
            pass

    def _poll_telemetry(self) -> None:
        def _work():
            snap: dict[str, Any] = {}
            try:
                from gui.base import _metrics
                import psutil

                m = _metrics.snapshot()
                snap["cpu"] = float(m.get("cpu", 0.0))
                snap["mem"] = float(m.get("mem", 0.0))
                snap["net"] = float(m.get("net", 0.0))
                snap["tmp"] = float(m.get("tmp", -1.0))
                snap["gpu"] = float(m.get("gpu", -1.0))
                try:
                    snap["disk"] = float(psutil.disk_usage(os.path.abspath(os.sep)).percent)
                except Exception:
                    snap["disk"] = 0.0
            except Exception:
                pass
            try:
                self._tele_sig.emit(snap)
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-mat-tele").start()

    def _apply_telemetry(self, s: object) -> None:
        if not isinstance(s, dict) or not s:
            return
        cpu = float(s.get("cpu", 0.0))
        mem = float(s.get("mem", 0.0))
        disk = float(s.get("disk", 0.0))
        self._tel_cpu.set_value(cpu / 100.0, f"{cpu:.0f}%", label="CPU")
        self._tel_ram.set_value(mem / 100.0, f"{mem:.0f}%", label="RAM")
        self._tel_disk.set_value(disk / 100.0, f"{disk:.0f}%", label="DISK")
        parts = [f"Network throughput: {s.get('net', 0.0):.2f} MB/s"]
        if float(s.get("gpu", -1.0)) >= 0:
            parts.append(f"GPU Load: {s['gpu']:.0f}%")
        if float(s.get("tmp", -1.0)) > 0:
            parts.append(f"CPU Temp: {s['tmp']:.0f}°C")
        self._tel_info.setText("  ·  ".join(parts))

    def _refresh_chat_log(self) -> None:
        lines: list[str] = []
        if self._main_win is not None and hasattr(self._main_win, "_log"):
            try:
                txt = self._main_win._log.toPlainText()
                if txt:
                    lines = txt.splitlines()[-40:]
            except Exception:
                pass
        if not lines and self._history_items:
            lines = [f"{'You' if r == 'you' else 'JARVIS'}: {m}" for r, m in self._history_items]
        self._chat_log_box.setPlainText("\n".join(lines) or "No conversation entries yet.")

    def _refresh_tasks_text(self) -> None:
        def _work():
            lines: list[str] = []
            try:
                from actions.reminder import list_reminders

                res = list_reminders("upcoming")
                rems = (getattr(res, "data", None) or {}).get("reminders") or []
                lines.append(f"Pending Reminders: {len(rems)}")
                for r in rems[:5]:
                    lines.append(f"• {str(r.get('due_time', ''))[:16].replace('T', ' ')} — {r.get('message', '')}")
            except Exception:
                pass
            try:
                from core.dispatcher import BackgroundWorkflowDispatcher

                jobs = BackgroundWorkflowDispatcher.get_instance().list_jobs()
                if jobs:
                    lines.append(f"\nBackground Workers: {len(jobs)}")
                    for j in jobs[:4]:
                        lines.append(f"• {j.get('folder', 'Task')} [{j.get('status', '')}]")
            except Exception:
                pass
            try:
                self._tasks_sig.emit("\n".join(lines) or "No active reminders or background tasks.")
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-tasks-poll").start()

    def _apply_tasks_text(self, text: str) -> None:
        if self._tasks_lbl.text() != text:
            self._tasks_lbl.setText(text)

    def _pick_style(self, st: str) -> None:
        self.mini_style_selected.emit(st)
        self.retheme()

    def _toggle_hud_centerpiece(self) -> None:
        if self._main_win is not None and hasattr(self._main_win, "_toggle_hud_style"):
            self._main_win._toggle_hud_style()
        self.retheme()

    def _pick_browser(self, br: str) -> None:
        try:
            from memory.config_manager import save_allowed_browser

            save_allowed_browser(br)
        except Exception:
            pass
        self.retheme()

    def _toggle_screen_time(self) -> None:
        try:
            from memory.config_manager import get_notch_settings, save_notch_settings
            from services.screen_time import get_screen_time_tracker

            cur = bool(get_notch_settings().get("screen_time_enabled", True))
            nxt = not cur
            save_notch_settings({"screen_time_enabled": nxt})
            tracker = get_screen_time_tracker()
            if nxt:
                tracker.start()
            else:
                tracker.stop()
        except Exception:
            pass
        self.retheme()

    def _toggle_startup_action(self, key: str) -> None:
        try:
            from memory.config_manager import get_startup_actions_config, save_startup_actions_config

            cur = bool(get_startup_actions_config().get(key, True))
            save_startup_actions_config({key: not cur})
        except Exception:
            pass
        self.retheme()

    def _on_toggle_setting_clicked(self, act_id: str) -> None:
        self.hud_action_requested.emit(act_id)
        self.retheme()

    def _on_wake_sim_changed(self, pct: int) -> None:
        pct = max(50, min(95, int(pct)))
        self._val_wake_sim.setText(f"{pct}%")
        try:
            from memory.config_manager import save_wake_similarity_threshold

            save_wake_similarity_threshold(pct / 100.0)
        except Exception:
            pass
        cb = getattr(self._main_win, "on_wake_settings_changed", None) if self._main_win is not None else None
        if cb:
            try:
                cb()
            except Exception:
                pass

    def _on_wake_str_changed(self, pct: int) -> None:
        pct = max(5, min(70, int(pct)))
        self._val_wake_str.setText(f"{pct}%")
        try:
            from memory.config_manager import save_wake_word_threshold

            save_wake_word_threshold(pct / 100.0)
        except Exception:
            pass
        cb = getattr(self._main_win, "on_wake_settings_changed", None) if self._main_win is not None else None
        if cb:
            try:
                cb()
            except Exception:
                pass

    def show_countdown_timer(self, duration_sec: float, label: str = "Timer") -> None:
        """Immediately switch to Countdown view and display a newly started timer."""
        dur = max(1.0, float(duration_sec))
        self._active_timers = [
            {
                "id": "hud_live",
                "label": str(label or "Timer").strip() or "Timer",
                "duration_sec": dur,
                "remaining_sec": dur,
                "status": "running",
            }
        ]
        self._select_mode("countdown")
        self._poll_backend_timers()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)
        if active:
            if not self._tele_tick.isActive() and self._stack.currentIndex() == 2:
                self._tele_tick.start()
            if self._stack.currentIndex() == 3:
                self._refresh_chat_log()
            self.retheme()
        else:
            self._tele_tick.stop()

    def sync_voice_state(self, engine: str, muted: bool, can_undo: bool, history: Optional[list[tuple[str, str]]] = None) -> None:
        if history is not None:
            self._history_items = list(history[-40:])
        eng_txt = "LOCAL (OLLAMA)" if ("local" in engine.lower() or "ollama" in engine.lower()) else "GEMINI LIVE"
        if self._engine_lbl.text() != eng_txt:
            self._engine_lbl.setText(eng_txt)
        mic_txt = "MUTED" if muted else "MIC ACTIVE"
        mic_changed = self._btn_mic.text() != mic_txt
        if mic_changed:
            self._btn_mic.setText(mic_txt)
            pal = notch_palette()
            self._btn_mic.setStyleSheet(_pill_btn_css(self._sc, danger=bool(muted), radius=8))
        for b, act_id in self._hud_action_btns:
            if act_id == "undo":
                b.setEnabled(bool(can_undo))
        if self._stack.currentIndex() == 3:
            self._refresh_chat_log()

    def retheme(self) -> None:
        pal = notch_palette()
        sc = self._sc

        cur_style = "notch"
        brw = "ego"
        st_on = True
        eng_local = False
        wake_on = True
        ptt_on = False
        brief_on = True
        auto_on = _autostart_is_enabled()
        su_cfg: dict = {}
        try:
            from memory.config_manager import (
                ENGINE_LOCAL,
                get_active_engine,
                get_allowed_browser,
                get_brief_enabled,
                get_mini_style,
                get_notch_settings,
                get_push_to_talk_enabled,
                get_startup_actions_config,
                get_wake_word_enabled,
            )

            cur_style = get_mini_style()
            brw = get_allowed_browser()
            st_on = bool(get_notch_settings().get("screen_time_enabled", True))
            eng_local = get_active_engine() == ENGINE_LOCAL
            wake_on = bool(get_wake_word_enabled())
            ptt_on = bool(get_push_to_talk_enabled())
            brief_on = bool(get_brief_enabled())
            su_cfg = get_startup_actions_config()
        except Exception:
            pass

        is_muted = "MUTED" in self._btn_mic.text()
        su_sig = tuple((k, bool(su_cfg.get(k, True))) for _, k, _ in getattr(self, "_startup_btns", []))
        sys_togs = {"wake": wake_on, "ptt": ptt_on, "brief": brief_on, "autostart": auto_on}
        sys_sig = tuple((k, sys_togs[k]) for _, k in getattr(self, "_system_toggle_btns", []))
        retheme_sig = (
            pal.accent_hex,
            pal.card_css,
            pal.text_hex,
            cur_style,
            brw,
            st_on,
            eng_local,
            is_muted,
            su_sig,
            sys_sig,
        )
        if retheme_sig == self._last_retheme_sig:
            return
        self._last_retheme_sig = retheme_sig

        self._seg.retheme()
        self._btn_done.setStyleSheet(_pill_btn_css(sc, active=True, radius=8))

        for lbl in self.findChildren(QLabel):
            if lbl.property("notch_sec_hdr"):
                lbl.setStyleSheet(f"color: {pal.accent_hex}; background: transparent; border-bottom: 1px solid {pal.divider_css}; padding-bottom: 2px;")

        for card in self.findChildren(QFrame):
            if card.property("notch_setting_card"):
                card.setStyleSheet(
                    f"QFrame {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; border-radius: {round(10 * sc)}px; }}"
                )

        for l in (
            self._lbl_brain,
            self._lbl_mini,
            self._lbl_brw,
            self._lbl_st,
            self._lbl_wake_sim,
            self._lbl_wake_str,
            self._tel_info,
            self._tasks_lbl,
        ) + tuple(self._aud_lbls):
            l.setStyleSheet(f"color: {pal.text_med_hex}; background: transparent; border: none;")

        for vl in (self._val_wake_sim, self._val_wake_str):
            vl.setStyleSheet(f"color: {pal.accent_hex}; background: transparent; border: none;")

        sl_css = (
            f"QSlider::groove:horizontal {{ height: {round(4 * sc)}px; background: {pal.track_css}; border-radius: {round(2 * sc)}px; }}"
            f"QSlider::sub-page:horizontal {{ background: {pal.accent_hex}; border-radius: {round(2 * sc)}px; }}"
            f"QSlider::handle:horizontal {{ width: {round(11 * sc)}px; height: {round(11 * sc)}px; margin: -{round(4 * sc)}px 0; border-radius: {round(5 * sc)}px; background: {pal.text_hex}; }}"
        )
        self._sl_wake_sim.setStyleSheet(sl_css)
        self._sl_wake_str.setStyleSheet(sl_css)

        self._engine_lbl.setStyleSheet(
            f"color: {pal.text_dim_hex}; background: {pal.card_css}; border: 1px solid {pal.card_border_css}; "
            f"border-radius: {round(6 * sc)}px; padding: {round(2 * sc)}px {round(7 * sc)}px;"
        )

        self._btn_brain.setText("Local (Ollama)" if eng_local else "Gemini Live")
        self._btn_brain.setStyleSheet(_pill_btn_css(sc, active=True, radius=7))
        self._btn_providers.setStyleSheet(_pill_btn_css(sc, radius=7))
        self._btn_apikey.setStyleSheet(_pill_btn_css(sc, radius=7))

        self._btn_notch.setStyleSheet(_pill_btn_css(sc, active=(cur_style != "orb"), radius=7))
        self._btn_orb.setStyleSheet(_pill_btn_css(sc, active=(cur_style == "orb"), radius=7))
        self._btn_brw_ego.setStyleSheet(_pill_btn_css(sc, active=(brw == "ego"), radius=7))
        self._btn_brw_chrome.setStyleSheet(_pill_btn_css(sc, active=(brw == "chrome"), radius=7))
        self._btn_st_tog.set_on(st_on)

        for b, skey, _ in getattr(self, "_startup_btns", []):
            b.set_on(bool(su_cfg.get(skey, True)))

        for b, act_id in getattr(self, "_system_toggle_btns", []):
            b.set_on(sys_togs.get(act_id, False))

        for b, _ in self._hud_action_btns:
            b.setStyleSheet(_pill_btn_css(sc, radius=7))

        self._btn_mic.setStyleSheet(_pill_btn_css(sc, danger=is_muted, radius=8))
        self._btn_stop.setStyleSheet(_pill_btn_css(sc, danger=True, radius=8))
        self._btn_aud_mute.setStyleSheet(_pill_btn_css(sc, radius=8))
        self._btn_open_todos.setStyleSheet(_pill_btn_css(sc, active=True, radius=8))

        cb_css = _input_css(sc, radius=7)
        for cb in (self._cb_mic, self._cb_spk, self._cb_voice, self._cb_route):
            cb.setStyleSheet(cb_css)
        self._chat_log_box.setStyleSheet(_input_css(sc, radius=9))
        self._mat_chat_in.setStyleSheet(_input_css(sc, radius=9))
        self._btn_mat_send.setStyleSheet(_pill_btn_css(sc, active=True, radius=9))
        for rg in (self._tel_cpu, self._tel_ram, self._tel_disk):
            rg.update()
