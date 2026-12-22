"""
gui/notch.py — macOS Notch Dynamic Panel interface for JARVIS (PyQt6).

Hard invariants:
- Created and mutated ONLY on the Qt main thread.
- Never steals keyboard focus unless an editable input inside it is clicked,
  and releases focus immediately when clicking elsewhere (WS_EX_NOACTIVATE).
- Excluded from screen capture on Windows (WDA_EXCLUDEFROMCAPTURE = 0x11).
- No OpenGL, no new dependencies, no blocking work in paint or hover handlers.
- Lazy-imported only when `mini_style != "orb"`; tabs lazy-built on first open.
- Zero idle timers while collapsed; all colors derived dynamically from `C`.
"""

from __future__ import annotations

import logging
import math
import os
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional, Tuple

logger = logging.getLogger("notch")

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from gui.base import keena_font, qcol
from gui.notch_theme import get_notch_icon, notch_palette
from gui.notch_widgets import BatteryChip, DockBar, JarvisMarkButton
from gui.theme import C


# ── Constants ────────────────────────────────────────────────────────────────

COLLAPSED_W = 180
SPEAKING_COLLAPSED_W = 320
COLLAPSED_H = 30
PEEK_W = 640
PEEK_H = 320
SETTINGS_EXPANDED_W = 720
SETTINGS_EXPANDED_H = 420
CONFIRM_H = 160

EXPAND_ANIM_MS = 230
COLLAPSE_ANIM_MS = 200
WIDTH_ANIM_MS = 200
COLOR_ANIM_MS = 200
PULSE_ANIM_MS = 340
TAB_SLIDE_MS = 120
LEAVE_DEBOUNCE_MS = 400
PROACTIVE_IDLE_MS = 4000

# Windows API constants
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020


# ── Pure Data & Mapping Functions (No Qt Objects) ────────────────────────────


@dataclass(frozen=True)
class StateVisual:
    state: str
    label: str
    notch_color: str
    dot_color: str
    bar_color: str
    anim_mode: str  # "pulse" | "shimmer" | "steady" | "viseme" | "dim" | "muted" | "error" | "idle"
    dot_alpha: float
    bar_reactive: bool


def state_visual_spec(
    state: str,
    muted: bool = False,
    accent_hex: Optional[str] = None,
    pri_dim_hex: Optional[str] = None,
    error_hex: Optional[str] = None,
) -> StateVisual:
    """Pure function mapping SessionState / HUD state to visual parameters (no Qt)."""
    accent = (accent_hex or getattr(C, "PRI", "#ff1744") or "#ff1744").strip()
    dim = (pri_dim_hex or getattr(C, "PRI_DIM", "#990e28") or "#990e28").strip()
    err = (error_hex or getattr(C, "RED", "#ff1744") or "#ff1744").strip()
    green = (getattr(C, "GREEN", "#00ffaa") or "#00ffaa").strip()

    st = str(state or "IDLE").strip().upper()
    if muted or st == "MUTED":
        return StateVisual(
            state="MUTED",
            label="Muted",
            notch_color="#8a8a8a",
            dot_color="#8a8a8a",
            bar_color="#6e6e6e",
            anim_mode="muted",
            dot_alpha=0.60,
            bar_reactive=False,
        )

    if st == "LISTENING":
        return StateVisual(
            state="LISTENING",
            label="Listening",
            notch_color=accent,
            dot_color=accent,
            bar_color=accent,
            anim_mode="pulse",
            dot_alpha=1.0,
            bar_reactive=True,
        )

    if st in ("THINKING", "PROCESSING"):
        return StateVisual(
            state=st,
            label="Thinking" if st == "THINKING" else "Processing",
            notch_color="#38bdf8",
            dot_color="#38bdf8",
            bar_color="#7dd3fc",
            anim_mode="shimmer",
            dot_alpha=1.0,
            bar_reactive=False,
        )

    if st in ("ACTING", "VERIFYING", "EXECUTING"):
        return StateVisual(
            state=st,
            label=st.capitalize(),
            notch_color=green,
            dot_color=green,
            bar_color=green,
            anim_mode="steady",
            dot_alpha=1.0,
            bar_reactive=False,
        )

    if st == "SPEAKING":
        return StateVisual(
            state="SPEAKING",
            label="Speaking",
            notch_color="#ffd700",
            dot_color="#ffd700",
            bar_color="#ffd700",
            anim_mode="viseme",
            dot_alpha=1.0,
            bar_reactive=False,
        )

    if st == "SLEEPING":
        return StateVisual(
            state="SLEEPING",
            label="Sleeping",
            notch_color=dim,
            dot_color=dim,
            bar_color=dim,
            anim_mode="dim",
            dot_alpha=0.40,
            bar_reactive=False,
        )

    if st in ("ERROR", "INTERRUPTED"):
        return StateVisual(
            state=st,
            label="Error" if st == "ERROR" else "Interrupted",
            notch_color=err,
            dot_color=err,
            bar_color=err,
            anim_mode="error",
            dot_alpha=1.0,
            bar_reactive=False,
        )

    return StateVisual(
        state=st if st in ("IDLE", "STANDBY", "RECONNECTING") else "IDLE",
        label=st.capitalize() if st in ("IDLE", "STANDBY", "RECONNECTING") else "Idle",
        notch_color=dim,
        dot_color=accent,
        bar_color=dim,
        anim_mode="idle",
        dot_alpha=0.75,
        bar_reactive=False,
    )


def compute_notch_geometry(
    screen_rect: Tuple[int, int, int, int],
    progress: float,
    scale: float = 1.0,
    style: str = "notch",
    expanded_h: Optional[int] = None,
    collapsed_w: Optional[int] = None,
    expanded_w: Optional[int] = None,
) -> Tuple[int, int, int, int]:
    """Pure geometry calculator returning (x, y, w, h) flush at top-center."""
    sx, sy, sw, sh = screen_rect
    sc = max(0.5, float(scale or 1.0))
    t = max(0.0, float(progress))

    cw = round((collapsed_w if collapsed_w is not None else COLLAPSED_W) * sc)
    ch = round(COLLAPSED_H * sc)
    target_w = expanded_w if expanded_w is not None else PEEK_W
    pw = min(max(320, sw - 16), round(target_w * sc))
    target_h = expanded_h if expanded_h is not None else PEEK_H
    ph = min(max(120, sh - 16), round(target_h * sc))

    w = max(round(120 * sc), round(cw + (pw - cw) * t))
    h = max(round(24 * sc), round(ch + (ph - ch) * t))

    x = int(sx + (sw - w) // 2)
    y = int(sy)
    return (x, y, w, h)


def _apply_win32_window_policies(
    hwnd: int, allow_activate: bool = False, set_affinity: bool = True
) -> None:
    """Apply WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW and WDA_EXCLUDEFROMCAPTURE on Windows."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
        set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
        ex_style = int(get_long(hwnd, _GWL_EXSTYLE))
        if allow_activate:
            desired = (ex_style | _WS_EX_TOOLWINDOW) & ~_WS_EX_NOACTIVATE
        else:
            desired = ex_style | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW
        if desired != ex_style:
            set_long(hwnd, _GWL_EXSTYLE, desired)
            user32.SetWindowPos(
                hwnd,
                0,
                0,
                0,
                0,
                0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
            )
    except Exception:
        pass
    if set_affinity:
        try:
            import ctypes

            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, _WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass


# ── Notch Widget ─────────────────────────────────────────────────────────────


class NotchWidget(QWidget):
    """Top-center macOS-style Notch Panel for minimized JARVIS.

    Must only be created and mutated on the Qt main thread.
    """

    restore_requested = pyqtSignal()
    expand_hud_requested = pyqtSignal()
    mute_toggled = pyqtSignal()
    sleep_wake_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    shutdown_requested = pyqtSignal()
    confirm_answered = pyqtSignal(bool)
    worker_approval_answered = pyqtSignal(str, bool)  # (task_id, approved)
    mini_style_selected = pyqtSignal(str)
    _page_data_sig = pyqtSignal(object)
    _undo_done_sig = pyqtSignal(str)

    DEFAULT_TABS = (
        "home",
        "system",
        "notes",
        "timers",
        "calendar",
        "clock",
        "links",
        "screen_time",
        "media",
    )

    _TAB_TITLES = {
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

    def __init__(
        self,
        main_win: Optional[QWidget] = None,
        style: str = "notch",
        scale: Optional[float] = None,
        assistant_name: str = "JARVIS",
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._main_win = main_win
        self._assistant_name = (assistant_name or "JARVIS").strip().upper()
        self._style = "notch"
        self._scale = self._resolve_scale(scale)

        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)

        # Core state
        self._state = "LISTENING"
        self._muted = False
        self._awake = True
        self._transcript = ""
        self._speech_text = ""
        self._progress = 0.0
        self._cur_collapsed_w = float(COLLAPSED_W)
        self._trans_pulse = 0.0
        self._trans_dir = 1.0
        _init_col = QColor(state_visual_spec(self._state, muted=self._muted).notch_color)
        self._cur_state_col = QColor(_init_col)
        self._from_state_col = QColor(_init_col)
        self._to_state_col = QColor(_init_col)
        self._expanded_target = False
        self._notch_active = False
        self._closed = False
        self._pinned = False
        self._suppress_reexpand = False
        self._input_focus_active = False
        self._learning_observing = False

        # Proactive & priority queue state
        self._proactive_mode: Optional[str] = None
        self._alert_queue: list[dict[str, Any]] = []
        self._alert_title = ""
        self._alert_message = ""
        self._approval_task_id = ""
        self._confirm_title = ""
        self._confirm_detail = ""
        self._confirm_tier = "MEDIUM"
        self._confirm_remaining = 60
        self._confirm_button_done = False

        # Lazy pages state
        self._current_page = "home"
        self._visible_pages: list[str] = self._load_configured_tabs()
        self._page_widgets: dict[str, QWidget] = {}
        self._overlay_mode: Optional[str] = None  # None | "customize" | "settings"
        self._customize_overlay: Optional[QWidget] = None
        self._settings_overlay: Optional[QWidget] = None
        self._focus_ctrl = None
        self._drag_origin: Optional[QPoint] = None
        self._swiped = False
        self._conv_history: list[tuple[str, str]] = []
        self._cur_exp_w = float(PEEK_W)
        self._cur_exp_h = float(PEEK_H)
        self._size_from_wh = (float(PEEK_W), float(PEEK_H))
        self._size_to_wh = (float(PEEK_W), float(PEEK_H))

        # Snapshots for header battery chip & Settings voice bar
        self._header_bat_pct: Optional[float] = None
        self._header_bat_chg = False
        self._engine_name = "gemini_live"
        self._can_undo = False

        # Audio / equalizer radar state (collapsed pill)
        self._audio_level = 0.0
        self._visemes = None
        self._vis_openness = 0.0
        self._vis_form = 0.0
        self._vis_tilt = 0.0
        self._bar_levels = [0.16] * 7

        # Spring expand/collapse animation
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(0.0)
        self._anim.valueChanged.connect(self._on_anim_value)
        self._anim.finished.connect(self._on_anim_finished)

        # Collapsed speaking caption width animation
        self._width_anim = QVariantAnimation(self)
        self._width_anim.setDuration(WIDTH_ANIM_MS)
        self._width_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._width_anim.valueChanged.connect(self._on_width_anim_value)
        self._width_anim.finished.connect(self._on_width_anim_finished)

        # Expanded panel size animation (e.g. 640x320 <-> 720x420 Settings Matrix)
        self._size_anim = QVariantAnimation(self)
        self._size_anim.setDuration(240)
        self._size_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._size_anim.valueChanged.connect(self._on_size_anim_value)
        self._size_anim.finished.connect(self._on_size_anim_finished)

        # State color transition animation
        self._color_anim = QVariantAnimation(self)
        self._color_anim.setDuration(COLOR_ANIM_MS)
        self._color_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._color_anim.valueChanged.connect(self._on_color_anim_value)

        # Expand / shrink shimmer sheen & ripple pulse
        self._pulse_anim = QVariantAnimation(self)
        self._pulse_anim.setDuration(PULSE_ANIM_MS)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pulse_anim.valueChanged.connect(self._on_pulse_anim_value)

        # Horizontal slide animation for tab switches (~120ms)
        self._slide_anim: Optional[QPropertyAnimation] = None
        self._slide_fade: Optional[QVariantAnimation] = None
        self._slide_target: Optional[QWidget] = None
        self._path_cache: dict[tuple, tuple[QPainterPath, Optional[QPainterPath], Optional[QPainterPath]]] = {}
        self._cached_srect: Optional[Tuple[int, int, int, int]] = None
        self._affinity_hwnd: int = 0

        # Leave debounce & proactive 4s idle
        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(LEAVE_DEBOUNCE_MS)
        self._leave_timer.timeout.connect(self._on_leave_timeout)

        self._proactive_timer = QTimer(self)
        self._proactive_timer.setSingleShot(True)
        self._proactive_timer.setInterval(PROACTIVE_IDLE_MS)
        self._proactive_timer.timeout.connect(self._on_proactive_timeout)

        self._confirm_timer = QTimer(self)
        self._confirm_timer.setInterval(1000)
        self._confirm_timer.timeout.connect(self._on_confirm_tick)

        # HUD clock / timer auto-collapse & collapsed timer pill tick (0 CPU when idle)
        self._clock_overlay_until: float = 0.0
        self._active_timer: Optional[dict[str, Any]] = None
        self._hud_overlay_timer = QTimer(self)
        self._hud_overlay_timer.setSingleShot(True)
        self._hud_overlay_timer.timeout.connect(self._on_hud_overlay_timeout)

        self._timer_pill_tick = QTimer(self)
        self._timer_pill_tick.setInterval(1000)
        self._timer_pill_tick.timeout.connect(self._on_timer_pill_tick)

        # Focus/hydration single-shot completion timer (zero CPU while collapsed)
        self._focus_done_timer = QTimer(self)
        self._focus_done_timer.setSingleShot(True)
        self._focus_done_timer.timeout.connect(self._check_focus_completion)

        # FX animation timer (~30fps calm pulse/shimmer, ~50fps active bars)
        self._fx_timer = QTimer(self)
        self._fx_timer.setInterval(33)
        self._fx_timer.timeout.connect(self._on_fx_tick)

        # Lightweight header refresh timer ONLY when panel is open
        self._hdr_poll_timer = QTimer(self)
        self._hdr_poll_timer.setInterval(3000)
        self._hdr_poll_timer.timeout.connect(self._refresh_header_meta_async)

        self._screen_conn_screen = None
        self._pinned_screen = None
        self._win_handle_connected = False
        self._poll_inflight = False
        self._poll_thread: Optional[threading.Thread] = None

        self._page_data_sig.connect(self._on_header_meta_ready)
        self._undo_done_sig.connect(self._on_undo_done)

        self._build_shell_ui()
        self._apply_geometry()
        self._sync_peek_visibility()

        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            try:
                app.focusChanged.connect(self._on_app_focus_changed)
            except Exception:
                pass

    def _resolve_scale(self, explicit_scale: Optional[float]) -> float:
        if explicit_scale is not None:
            return max(0.5, float(explicit_scale))
        if os.environ.get("QT_SCALE_FACTOR"):
            return 1.0
        app = QApplication.instance()
        if app is not None and app.platformName() == "offscreen":
            return 1.0
        try:
            from gui.facade import _auto_ui_scale

            return _auto_ui_scale()
        except Exception:
            return 1.0

    def _load_configured_tabs(self) -> list[str]:
        try:
            from memory.config_manager import get_notch_settings

            tabs = list(get_notch_settings().get("tabs") or list(self.DEFAULT_TABS))
            clean = [t for t in tabs if t in self.DEFAULT_TABS]
            if "home" not in clean:
                clean.insert(0, "home")
            return clean or list(self.DEFAULT_TABS)
        except Exception:
            return list(self.DEFAULT_TABS)

    def _ensure_focus_ctrl(self):
        if self._focus_ctrl is None:
            from gui.notch_pages import FocusController

            self._focus_ctrl = FocusController()
        return self._focus_ctrl

    # ── Shell UI Builder (Header + Lazy Body + Dock) ─────────────────────────

    def _build_shell_ui(self) -> None:
        sc = self._scale
        self._content_root = QWidget(self)
        self._content_root.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._content_root.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._content_opacity = QGraphicsOpacityEffect(self._content_root)
        self._content_opacity.setOpacity(0.0)
        self._content_root.setGraphicsEffect(self._content_opacity)

        root = QVBoxLayout(self._content_root)
        root.setContentsMargins(round(20 * sc), round(12 * sc), round(20 * sc), round(13 * sc))
        root.setSpacing(round(6 * sc))

        # ── 1. Shared Header (~18% height)
        self._hdr_bar = QWidget(self._content_root)
        self._hdr_bar.setFixedHeight(round(36 * sc))
        self._hdr_bar.setStyleSheet("background: transparent;")
        hl = QHBoxLayout(self._hdr_bar)
        hl.setContentsMargins(round(2 * sc), 0, round(2 * sc), 0)
        hl.setSpacing(round(8 * sc))

        self._mark_btn = JarvisMarkButton(scale=sc)
        self._mark_btn.clicked.connect(self.restore_requested.emit)
        hl.addWidget(self._mark_btn)

        self._hdr_title = QLabel("Home")
        self._hdr_title.setFont(QFont("Montserrat", max(10, round(12.5 * sc)), QFont.Weight.Bold))
        hl.addWidget(self._hdr_title)

        self._hdr_div1 = QFrame()
        self._hdr_div1.setFixedWidth(1)
        self._hdr_div1.setFixedHeight(round(14 * sc))
        hl.addWidget(self._hdr_div1)

        self._hdr_subtitle = QLabel(datetime.now().strftime("%A, %d %b"))
        self._hdr_subtitle.setFont(QFont("Montserrat", max(8, round(9.5 * sc))))
        hl.addWidget(self._hdr_subtitle)

        # Header dynamic slot (BatteryChip on normal tabs; Calendar controls on Calendar tab)
        self._hdr_right_stack = QStackedWidget()
        self._hdr_right_stack.setStyleSheet("background: transparent;")
        self._hdr_right_stack.setFixedHeight(round(28 * sc))

        # Index 0: Standard BatteryChip
        bat_wrap = QWidget()
        bw_l = QHBoxLayout(bat_wrap)
        bw_l.setContentsMargins(0, 0, 0, 0)
        bw_l.addStretch(1)
        self._bat_chip = BatteryChip(scale=sc)
        bw_l.addWidget(self._bat_chip)
        self._hdr_right_stack.addWidget(bat_wrap)

        # Index 1: Calendar controls (Dec 2026 < > Today + ...)
        cal_wrap = QWidget()
        cw_l = QHBoxLayout(cal_wrap)
        cw_l.setContentsMargins(0, 0, 0, 0)
        cw_l.setSpacing(round(4 * sc))
        self._cal_month_lbl = QLabel(datetime.now().strftime("%b"))
        self._cal_month_lbl.setFont(QFont("Montserrat", max(9, round(11.0 * sc)), QFont.Weight.Bold))
        cw_l.addWidget(self._cal_month_lbl)
        self._cal_year_lbl = QLabel(str(datetime.now().year))
        self._cal_year_lbl.setFont(QFont("Montserrat", max(9, round(11.0 * sc))))
        cw_l.addWidget(self._cal_year_lbl)

        self._cal_prev = QPushButton()
        self._cal_next = QPushButton()
        for b in (self._cal_prev, self._cal_next):
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedSize(round(20 * sc), round(22 * sc))
            cw_l.addWidget(b)
        self._cal_prev.clicked.connect(lambda: self._cal_action("prev"))
        self._cal_next.clicked.connect(lambda: self._cal_action("next"))

        self._cal_today = QPushButton("Today")
        self._cal_today.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._cal_today.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cal_today.setFixedHeight(round(22 * sc))
        self._cal_today.setFont(QFont("Montserrat", max(7, round(8.0 * sc)), QFont.Weight.DemiBold))
        self._cal_today.clicked.connect(lambda: self._cal_action("today"))
        cw_l.addWidget(self._cal_today)

        self._cal_add = QPushButton()
        self._cal_add.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._cal_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cal_add.setFixedSize(round(24 * sc), round(24 * sc))
        self._cal_add.setToolTip("New reminder")
        self._cal_add.clicked.connect(lambda: self._cal_action("add"))
        cw_l.addWidget(self._cal_add)

        self._cal_more = QPushButton()
        self._cal_more.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._cal_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cal_more.setFixedSize(round(24 * sc), round(24 * sc))
        self._cal_more.setToolTip("Sync Calendar & Reminders")
        self._cal_more.clicked.connect(lambda: self._cal_action("refresh"))
        cw_l.addWidget(self._cal_more)
        self._hdr_right_stack.addWidget(cal_wrap)

        hl.addStretch(1)
        hl.addWidget(self._hdr_right_stack)

        self._hdr_div2 = QFrame()
        self._hdr_div2.setFixedWidth(1)
        self._hdr_div2.setFixedHeight(round(16 * sc))
        hl.addWidget(self._hdr_div2)

        def _hbtn(tip: str) -> QPushButton:
            b = QPushButton()
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            b.setFixedSize(round(26 * sc), round(26 * sc))
            hl.addWidget(b)
            return b

        self._btn_customize = _hbtn("Customize dock tabs")
        self._btn_customize.clicked.connect(self._toggle_customize_overlay)

        self._btn_pin = _hbtn("Pin panel open")
        self._btn_pin.clicked.connect(self._toggle_pin)

        self._btn_settings = _hbtn("Expand JARVIS Settings Matrix")
        self._btn_settings.clicked.connect(self._toggle_settings_overlay)

        self._btn_close = _hbtn("Collapse to notch")
        self._btn_close.clicked.connect(self._on_close_clicked)

        root.addWidget(self._hdr_bar)

        # ── 2. Body stack (~55% height)
        self._stack = QStackedWidget(self._content_root)
        self._stack.setStyleSheet("background: transparent;")
        root.addWidget(self._stack, stretch=1)

        self._proactive_page = self._build_proactive_page()
        self._stack.addWidget(self._proactive_page)

        # ── 3. Bottom Dock capsule (~14% height)
        self._dock_row = QWidget(self._content_root)
        self._dock_row.setStyleSheet("background: transparent;")
        dr_l = QHBoxLayout(self._dock_row)
        dr_l.setContentsMargins(0, 0, 0, 0)
        dr_l.addStretch(1)
        self._dock = DockBar(scale=sc)
        self._dock.set_tabs(self._visible_pages, self._current_page)
        self._dock.tab_clicked.connect(lambda pid: self.set_page(pid, animate=True))
        self._dock.plus_clicked.connect(self._toggle_customize_overlay)
        self._dock.shutdown_clicked.connect(self.shutdown_requested.emit)
        dr_l.addWidget(self._dock)
        dr_l.addStretch(1)
        root.addWidget(self._dock_row)

        self._restyle_chrome()

    def _build_proactive_page(self) -> QWidget:
        sc = self._scale
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(round(4 * sc), round(2 * sc), round(4 * sc), round(2 * sc))
        lay.setSpacing(round(6 * sc))

        hdr = QHBoxLayout()
        self._pro_title_lbl = QLabel("ALERT")
        self._pro_title_lbl.setFont(keena_font(max(8, round(10.0 * sc)), True, 0.8))
        hdr.addWidget(self._pro_title_lbl, stretch=1)

        self._badge_lbl = QLabel("")
        self._badge_lbl.setFont(QFont("Montserrat", max(8, round(9.2 * sc)), QFont.Weight.Bold))
        self._badge_lbl.hide()
        hdr.addWidget(self._badge_lbl)
        lay.addLayout(hdr)

        self._pro_body_card = QFrame()
        pro_c_lay = QVBoxLayout(self._pro_body_card)
        pro_c_lay.setContentsMargins(round(12 * sc), round(6 * sc), round(12 * sc), round(6 * sc))
        self._pro_body_lbl = QLabel("")
        self._pro_body_lbl.setFont(QFont("Montserrat", max(8, round(9.2 * sc))))
        self._pro_body_lbl.setWordWrap(True)
        pro_c_lay.addWidget(self._pro_body_lbl)
        lay.addWidget(self._pro_body_card, stretch=1)

        self._pro_btns_row = QHBoxLayout()
        self._pro_btns_row.setSpacing(round(8 * sc))

        def _pbtn(txt: str) -> QPushButton:
            b = QPushButton(txt)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(round(28 * sc))
            b.setFont(QFont("Montserrat", max(7, round(8.5 * sc)), QFont.Weight.Bold))
            self._pro_btns_row.addWidget(b, stretch=1)
            return b

        self._btn_confirm = _pbtn("CONFIRM")
        self._btn_confirm.clicked.connect(lambda: self._on_user_confirm_click(True))

        self._btn_cancel = _pbtn("CANCEL")
        self._btn_cancel.clicked.connect(lambda: self._on_user_confirm_click(False))

        self._btn_approve = _pbtn("APPROVE")
        self._btn_approve.clicked.connect(lambda: self._on_user_approval_click(True))

        self._btn_reject = _pbtn("REJECT")
        self._btn_reject.clicked.connect(lambda: self._on_user_approval_click(False))

        self._btn_dismiss = _pbtn("DISMISS")
        self._btn_dismiss.clicked.connect(self._dismiss_proactive_alert)

        lay.addLayout(self._pro_btns_row)
        return w

    # ── Lazy Page Registry & Tab Transitions ─────────────────────────────────

    def _request_ui_confirmation(self, tool: str, params: dict, title: str, detail: str, run, tier: str = "MEDIUM") -> None:
        """Park sensitive UI action in ConfirmationManager and open Notch confirmation gate."""
        try:
            from core.confirm import ConfirmationManager

            ConfirmationManager.save_pending(
                tool=tool,
                params=params,
                run=run,
                title=title,
                detail=detail,
                tier=tier,
            )
            self.show_confirm(title, detail, tier=tier)
        except Exception as exc:
            logger.debug("Confirmation request error: %s", exc)

    def _ensure_page_widget(self, page_id: str) -> QWidget:
        if page_id in self._page_widgets:
            return self._page_widgets[page_id]

        from gui.notch_pages import (
            CalendarPage,
            ClockPage,
            HomePage,
            LinksPage,
            MediaPage,
            NotesPage,
            ScreenTimePage,
            SystemPage,
            TimersPage,
        )

        sc = self._scale
        if page_id == "home":
            w = HomePage(self._ensure_focus_ctrl(), scale=sc)
            w.navigate_requested.connect(lambda target: self.set_page(target, animate=True))
            w.focus_toggle_requested.connect(self._sync_focus_completion_timer)
            w.chat_submitted.connect(self._on_home_chat_submitted)
            if self._conv_history:
                w.set_conversation_history(self._conv_history)
            if self._transcript:
                w.set_transcript(self._transcript)
        elif page_id == "system":
            w = SystemPage(scale=sc)
        elif page_id == "notes":
            w = NotesPage(confirm_requester=self._request_ui_confirmation, scale=sc)
            w.subtitle_changed.connect(lambda s: self._update_tab_subtitle("notes", s))
        elif page_id == "timers":
            w = TimersPage(self._ensure_focus_ctrl(), scale=sc)
            w.alert_triggered.connect(lambda t, m, k: self.show_alert(t, m, kind=k))
        elif page_id == "calendar":
            w = CalendarPage(confirm_requester=self._request_ui_confirmation, scale=sc)
            w.header_month_changed.connect(self._on_calendar_month_changed)
        elif page_id == "clock":
            w = ClockPage(scale=sc)
        elif page_id == "links":
            w = LinksPage(scale=sc)
            w.open_status.connect(lambda msg: self.set_transcript(msg))
        elif page_id == "screen_time":
            w = ScreenTimePage(scale=sc)
        elif page_id == "media":
            w = MediaPage(scale=sc)
            w.status_message.connect(lambda msg: self.set_transcript(msg))
        else:
            return self._ensure_page_widget("home")

        self._page_widgets[page_id] = w
        self._stack.addWidget(w)
        return w

    def set_page(self, page_id: str, animate: bool = False) -> None:
        if page_id not in self._visible_pages:
            page_id = self._visible_pages[0] if self._visible_pages else "home"

        old_id = self._current_page
        old_w = self._page_widgets.get(old_id)
        if old_w is not None and hasattr(old_w, "set_active"):
            old_w.set_active(False)
        if self._settings_overlay is not None and hasattr(self._settings_overlay, "set_active"):
            self._settings_overlay.set_active(False)

        was_settings = self._overlay_mode == "settings"
        self._overlay_mode = None
        if was_settings:
            self._sync_expanded_size(animate=self.isVisible() and self._progress >= 0.4)
        self._current_page = page_id
        self._dock.set_active(page_id)

        if self._proactive_mode is None:
            new_w = self._ensure_page_widget(page_id)
            idx_old = self._visible_pages.index(old_id) if old_id in self._visible_pages else 0
            idx_new = self._visible_pages.index(page_id) if page_id in self._visible_pages else 0
            direction = 1 if idx_new >= idx_old else -1

            self._stack.setCurrentWidget(new_w)
            if hasattr(new_w, "set_active"):
                new_w.set_active(True)
            if animate and old_id != page_id and self._progress >= 0.55 and self.isVisible():
                self._run_tab_slide(new_w, direction)

        self._sync_header_for_current()

    def _run_tab_slide(self, target_w: QWidget, direction: int) -> None:
        if self._slide_anim is not None:
            self._slide_anim.stop()
        if self._slide_target is not None and self._slide_target is not target_w:
            try:
                self._slide_target.move(0, 0)
            except RuntimeError:
                pass
        self._slide_target = target_w

        dx = round(24 * self._scale) * direction
        self._slide_anim = QPropertyAnimation(target_w, b"pos", self)
        self._slide_anim.setDuration(TAB_SLIDE_MS)
        self._slide_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide_anim.setStartValue(QPoint(dx, 0))
        self._slide_anim.setEndValue(QPoint(0, 0))
        self._slide_anim.start()

    def _step_page(self, delta: int) -> None:
        if self._proactive_mode is not None or self._overlay_mode is not None or len(self._visible_pages) <= 1:
            return
        try:
            idx = self._visible_pages.index(self._current_page)
        except ValueError:
            idx = 0
        nxt = self._visible_pages[(idx + delta) % len(self._visible_pages)]
        self.set_page(nxt, animate=True)

    # ── Header Synchronization & Popovers ────────────────────────────────────

    def _update_tab_subtitle(self, tab_id: str, subtitle: str) -> None:
        if self._current_page == tab_id and self._overlay_mode is None:
            self._hdr_subtitle.setText(subtitle)

    def _on_calendar_month_changed(self, month_abbr: str, year_str: str) -> None:
        self._cal_month_lbl.setText(month_abbr)
        self._cal_year_lbl.setText(year_str)

    def _cal_action(self, action: str) -> None:
        cal_w = self._page_widgets.get("calendar")
        if cal_w is None:
            return
        if action == "prev":
            cal_w.step_period(-1)
        elif action == "next":
            cal_w.step_period(1)
        elif action == "today":
            cal_w.jump_today()
        elif action == "add":
            cal_w.open_creator()
        elif action == "refresh":
            cal_w.refresh_async()

    def _sync_header_for_current(self) -> None:
        if self._proactive_mode is not None:
            self._hdr_title.setText("Attention")
            self._hdr_div1.show()
            self._hdr_subtitle.setText("Action required")
            self._hdr_subtitle.show()
            self._hdr_right_stack.setCurrentIndex(0)
            self._hdr_right_stack.show()
            return

        if self._overlay_mode == "customize":
            self._hdr_title.setText("Customize")
            self._hdr_div1.show()
            self._hdr_subtitle.setText("Dock tabs")
            self._hdr_subtitle.show()
            self._hdr_right_stack.setCurrentIndex(0)
            self._hdr_right_stack.show()
            return

        if self._overlay_mode == "settings":
            self._hdr_title.setText("Expand Matrix")
            self._hdr_div1.show()
            self._hdr_subtitle.setText("Settings · Audio · Telemetry · Chat · Tasks")
            self._hdr_subtitle.show()
            self._hdr_right_stack.setCurrentIndex(0)
            self._hdr_right_stack.show()
            return

        pid = self._current_page
        self._hdr_title.setText(self._TAB_TITLES.get(pid, "Home"))

        if pid == "calendar":
            self._hdr_div1.hide()
            self._hdr_subtitle.hide()
            self._hdr_right_stack.setCurrentIndex(1)
            self._hdr_right_stack.show()
            return

        self._hdr_div1.show()
        self._hdr_subtitle.show()
        self._hdr_right_stack.setCurrentIndex(0)
        self._hdr_right_stack.show()

        if pid == "home":
            self._hdr_subtitle.setText(datetime.now().strftime("%A, %d %b"))
        elif pid == "system":
            self._hdr_subtitle.setText("Power · Network · Audio")
        elif pid == "notes":
            nw = self._page_widgets.get("notes")
            cnt = len(getattr(nw, "_notes", [])) if nw is not None else 0
            self._hdr_subtitle.setText(f"{cnt} note{'s' if cnt != 1 else ''}")
        elif pid == "timers":
            self._hdr_subtitle.setText("Focus & intervals")
        elif pid == "clock":
            self._hdr_subtitle.setText("Local Time & Date")
        elif pid == "links":
            self._hdr_subtitle.setText("Quick Bookmarks")
        elif pid == "screen_time":
            self._hdr_subtitle.setText(datetime.now().strftime("%a, %d %b"))
        elif pid == "media":
            self._hdr_subtitle.setText("Spotify · YouTube · Local")

    def _toggle_customize_overlay(self) -> None:
        if self._proactive_mode is not None:
            return
        if self._overlay_mode == "customize":
            self._close_popover_overlay()
            return
        if self._customize_overlay is None:
            from gui.notch_pages import DockCustomizeOverlay

            ov = DockCustomizeOverlay(scale=self._scale)
            ov.tabs_changed.connect(self._on_tabs_reconfigured)
            ov.done_clicked.connect(self._close_popover_overlay)
            self._customize_overlay = ov
            self._stack.addWidget(ov)
        self._customize_overlay.refresh()
        self._overlay_mode = "customize"
        self._stack.setCurrentWidget(self._customize_overlay)
        self._sync_header_for_current()

    def _toggle_settings_overlay(self) -> None:
        if self._proactive_mode is not None:
            return
        if self._overlay_mode == "settings":
            self._close_popover_overlay()
            return
        self._pause_all_page_timers()
        if self._settings_overlay is None:
            from gui.notch_pages import NotchSettingsOverlay

            ov = NotchSettingsOverlay(main_win=self._main_win, scale=self._scale)
            ov.mini_style_selected.connect(self.mini_style_selected.emit)
            ov.done_clicked.connect(self._close_popover_overlay)
            ov.mute_clicked.connect(self.mute_toggled.emit)
            ov.stop_clicked.connect(self.stop_requested.emit)
            ov.hud_clicked.connect(self._on_settings_expand_clicked)
            ov.undo_clicked.connect(self._on_undo_clicked)
            ov.chat_submitted.connect(self._on_home_chat_submitted)
            ov.hud_action_requested.connect(self._on_settings_hud_action)
            self._settings_overlay = ov
            self._stack.addWidget(ov)
        self._settings_overlay.sync_voice_state(
            self._engine_name, self._muted, self._can_undo, history=self._conv_history
        )
        self._overlay_mode = "settings"
        self._settings_overlay.set_active(True)
        self._stack.setCurrentWidget(self._settings_overlay)
        self._sync_header_for_current()
        self._sync_expanded_size(animate=self.isVisible())

    def _close_popover_overlay(self) -> None:
        if self._settings_overlay is not None and hasattr(self._settings_overlay, "set_active"):
            self._settings_overlay.set_active(False)
        was_settings = self._overlay_mode == "settings"
        self._overlay_mode = None
        if was_settings:
            self._sync_expanded_size(animate=self.isVisible())
        self.set_page(self._current_page, animate=False)

    def _on_tabs_reconfigured(self, tabs: list[str]) -> None:
        self._visible_pages = [t for t in tabs if t in self.DEFAULT_TABS] or ["home"]
        if self._current_page not in self._visible_pages:
            self._current_page = self._visible_pages[0]
        self._dock.set_tabs(self._visible_pages, self._current_page)

    def _toggle_pin(self) -> None:
        self._pinned = not self._pinned
        if self._pinned:
            self._leave_timer.stop()
        self._restyle_chrome()

    def _on_settings_expand_clicked(self) -> None:
        self._pinned = False
        self._overlay_mode = None
        self._release_text_input_focus()
        self.expand_hud_requested.emit()

    def _on_settings_hud_action(self, action_id: str) -> None:
        win = self._main_win
        if win is None:
            return
        inplace_map = {
            "brain": "_toggle_brain_engine",
            "wake": "_toggle_wake_word",
            "ptt": "_toggle_ptt",
            "brief": "_toggle_brief",
            "autostart": "_toggle_autostart",
        }
        if action_id in inplace_map:
            fn = getattr(win, inplace_map[action_id], None)
            if callable(fn):
                try:
                    fn()
                except Exception as exc:
                    logger.debug("Notch settings inplace action %s error: %s", action_id, exc)
            if self._settings_overlay is not None:
                self._settings_overlay.sync_voice_state(
                    self._engine_name, self._muted, self._can_undo, history=self._conv_history
                )
                self._settings_overlay.retheme()
            return

        modal_map = {
            "providers": "_open_providers",
            "setup": "_show_setup",
            "customize": "_open_customize",
            "permissions": "_open_permissions_drawer",
            "tiers": "_open_confirmation_tiers",
            "plugins": "_open_plugin_manager",
            "plugin_settings": "_open_plugin_settings",
            "memory": "_open_memory_panel",
            "remote": "_open_remote",
            "tasks": "_show_tasks",
        }
        attr = modal_map.get(action_id)
        if not attr:
            return
        fn = getattr(win, attr, None)
        if callable(fn):
            self._pinned = False
            self._overlay_mode = None
            self._release_text_input_focus()
            try:
                fn()
            except Exception as exc:
                logger.debug("Notch settings modal action %s error: %s", action_id, exc)

    def _record_conv(self, role: str, text: str) -> None:
        clean = str(text or "").strip()
        if not clean:
            return
        norm_role = "you" if str(role).lower() == "you" else "jarvis"
        if self._conv_history and self._conv_history[-1] == (norm_role, clean):
            return
        self._conv_history.append((norm_role, clean))
        if len(self._conv_history) > 40:
            self._conv_history = self._conv_history[-40:]
        hw = self._page_widgets.get("home")
        if hw is not None and hasattr(hw, "set_conversation_history"):
            hw.set_conversation_history(self._conv_history)
        if self._settings_overlay is not None and self._overlay_mode == "settings":
            if self._settings_overlay._stack.currentIndex() == 3:
                self._settings_overlay.sync_voice_state(
                    self._engine_name, self._muted, self._can_undo, history=self._conv_history
                )
            else:
                self._settings_overlay._history_items = list(self._conv_history[-40:])

    def _on_home_chat_submitted(self, text: str) -> None:
        clean = str(text or "").strip()
        if not clean:
            return
        self._record_conv("you", clean)
        win = self._main_win
        if win is not None:
            try:
                if hasattr(win, "_log"):
                    win._log.append_log(f"You: {clean}")
                if hasattr(win, "hud"):
                    win.hud.set_user_text(clean)
                cb = getattr(win, "on_text_command", None)
                if cb:
                    threading.Thread(target=cb, args=(clean,), daemon=True, name="notch-chat-send").start()
            except Exception as exc:
                logger.debug("Home chat submit error: %s", exc)

    def _on_close_clicked(self) -> None:
        self._pinned = False
        self._suppress_reexpand = True
        self._overlay_mode = None
        self._release_text_input_focus()
        self._restyle_chrome()
        self.collapse(force=False)

    # ── Background Header Meta Poll (Battery + Undo + Engine only while open) ─

    def _refresh_header_meta_async(self) -> None:
        if self._poll_inflight or not self._notch_active or self._closed or self._progress < 0.25:
            return
        self._poll_inflight = True

        def _work():
            meta: dict[str, Any] = {}
            try:
                from memory.config_manager import get_active_engine

                meta["engine"] = get_active_engine()
            except Exception:
                meta["engine"] = "gemini_live"
            try:
                from core.undo import can_undo

                meta["can_undo"] = bool(can_undo())
            except Exception:
                meta["can_undo"] = False
            try:
                import psutil

                bat = psutil.sensors_battery()
                if bat is not None:
                    meta["bat"] = float(bat.percent)
                    meta["bat_plugged"] = bool(bat.power_plugged)
                else:
                    meta["bat"] = None
                    meta["bat_plugged"] = True
            except Exception:
                meta["bat"] = None
                meta["bat_plugged"] = False
            if self._closed or not self._notch_active:
                return
            try:
                self._page_data_sig.emit(meta)
            except RuntimeError:
                pass

        t = threading.Thread(target=_work, daemon=True, name="notch-hdr-poll")
        self._poll_thread = t
        t.start()

    def _on_header_meta_ready(self, meta: object) -> None:
        self._poll_inflight = False
        if not isinstance(meta, dict):
            return
        self._engine_name = str(meta.get("engine") or "gemini_live")
        self._can_undo = bool(meta.get("can_undo", False))
        self._header_bat_pct = meta.get("bat")
        self._header_bat_chg = bool(meta.get("bat_plugged", False))
        self._bat_chip.set_battery(self._header_bat_pct, self._header_bat_chg)
        if self._settings_overlay is not None and self._overlay_mode == "settings":
            self._settings_overlay.sync_voice_state(self._engine_name, self._muted, self._can_undo)

    def _on_undo_clicked(self) -> None:
        def _work():
            try:
                from core.undo import undo_last

                msg = undo_last()
            except Exception as exc:
                msg = f"Undo error: {exc}"
            try:
                self._undo_done_sig.emit(str(msg))
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-undo").start()

    def _on_undo_done(self, msg: str) -> None:
        self.set_transcript(msg)
        self._refresh_header_meta_async()

    # ── Focus Completion Single-Shot Timer (0 CPU when idle/collapsed) ──────

    def _sync_focus_completion_timer(self) -> None:
        if self._focus_ctrl is None:
            self._focus_done_timer.stop()
            return
        rem_sec = None
        if self._focus_ctrl.running:
            rem_sec = self._focus_ctrl.current_focus_remaining()
        elif self._focus_ctrl.hydration_running:
            rem_sec = self._focus_ctrl.current_hydration_remaining()
        if rem_sec is not None and rem_sec > 0.0:
            self._focus_done_timer.start(max(250, int(round(rem_sec * 1000)) + 50))
        else:
            self._focus_done_timer.stop()

    def _check_focus_completion(self) -> None:
        if self._focus_ctrl is None or self._closed:
            return
        done = self._focus_ctrl.poll_completion()
        if done:
            self.show_alert(done[0], done[1], kind="timer_finished")

    # ── Safe Focus Policy for Editable Inputs ────────────────────────────────

    def _resolve_notch_input(self, obj: object) -> Optional[QWidget]:
        cur = obj
        for _ in range(5):
            if cur is None or cur is self:
                return None
            if isinstance(cur, (QLineEdit, QPlainTextEdit)):
                return cur if self.isAncestorOf(cur) else None
            cur = cur.parent() if hasattr(cur, "parent") else None
        return None

    def _is_notch_input(self, obj: object) -> bool:
        return self._resolve_notch_input(obj) is not None

    def _activate_for_input(self, edit_w: QWidget) -> None:
        if not self._input_focus_active:
            self._input_focus_active = True
            try:
                hwnd = int(self.winId())
                _apply_win32_window_policies(hwnd, allow_activate=True, set_affinity=False)
                if sys.platform == "win32" and hwnd:
                    app = QApplication.instance()
                    if app is not None and app.platformName() != "offscreen":
                        import ctypes

                        ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
        try:
            if edit_w.focusPolicy() != Qt.FocusPolicy.StrongFocus:
                edit_w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            if not self.isActiveWindow():
                self.activateWindow()
            if not edit_w.hasFocus():
                edit_w.setFocus(Qt.FocusReason.MouseFocusReason)
        except Exception:
            pass

    def _release_text_input_focus(self) -> None:
        fw = QApplication.focusWidget()
        if fw is not None and self.isAncestorOf(fw):
            try:
                fw.clearFocus()
            except Exception:
                pass
        if self._input_focus_active:
            self._input_focus_active = False
            try:
                _apply_win32_window_policies(int(self.winId()), allow_activate=False, set_affinity=False)
            except Exception:
                pass

    def _on_app_focus_changed(self, _old, new) -> None:
        if self._closed:
            return
        if new is None or not self.isAncestorOf(new):
            self._release_text_input_focus()

    def eventFilter(self, watched, event) -> bool:
        if self._closed:
            return False
        et = event.type()
        if et == QEvent.Type.MouseButtonPress:
            if isinstance(watched, QWidget) and self.isAncestorOf(watched):
                inp = self._resolve_notch_input(watched)
                if inp is not None:
                    self._activate_for_input(inp)
                else:
                    self._release_text_input_focus()
        elif et == QEvent.Type.WindowDeactivate and watched is self:
            self._release_text_input_focus()
        return False

    # ── Screen & Geometry Management ─────────────────────────────────────────

    def _target_screen(self):
        app = QApplication.instance()
        if app is None:
            return None
        scr = None
        if self._pinned_screen is not None:
            try:
                if self._pinned_screen in app.screens():
                    scr = self._pinned_screen
            except Exception:
                scr = None
        if scr is None and isinstance(self._main_win, QWidget):
            try:
                scr = app.screenAt(self._main_win.frameGeometry().center())
            except Exception:
                scr = None
            if scr is None:
                try:
                    scr = self._main_win.screen()
                except Exception:
                    scr = None
        if scr is None:
            scr = app.primaryScreen()
        return scr

    def _wire_screen_signals(self, scr) -> None:
        if scr is not None and scr is not self._screen_conn_screen:
            if self._screen_conn_screen is not None:
                for sig, slot in (("geometryChanged", self._apply_geometry), ("logicalDotsPerInchChanged", self._apply_geometry)):
                    try:
                        getattr(self._screen_conn_screen, sig).disconnect(slot)
                    except Exception:
                        pass
            self._screen_conn_screen = scr
            for sig, slot in (("geometryChanged", self._apply_geometry), ("logicalDotsPerInchChanged", self._apply_geometry)):
                try:
                    getattr(scr, sig).connect(slot)
                except Exception:
                    pass
        if not self._win_handle_connected and isinstance(self._main_win, QWidget):
            try:
                wh = self._main_win.windowHandle()
                if wh is not None:
                    wh.screenChanged.connect(self._on_main_screen_changed)
                    self._win_handle_connected = True
            except Exception:
                pass

    def _refresh_screen_rect(self) -> Tuple[int, int, int, int]:
        scr = self._target_screen()
        if scr is not None:
            self._wire_screen_signals(scr)
            g = scr.geometry()
            self._cached_srect = (g.left(), g.top(), g.width(), g.height())
        elif self._cached_srect is None:
            self._cached_srect = (0, 0, 1920, 1080)
        return self._cached_srect

    def _on_main_screen_changed(self, screen=None) -> None:
        if screen is not None:
            self._pinned_screen = screen
        self._cached_srect = None
        self._apply_geometry()

    def _target_collapsed_w(self) -> int:
        if self._state == "SPEAKING" and self._speech_text:
            return SPEAKING_COLLAPSED_W
        if self._active_timer is not None and self._active_timer.get("ends_at", 0.0) > time.monotonic():
            return 240
        if self._clock_overlay_until > time.monotonic():
            return 230
        return COLLAPSED_W

    def _sync_collapsed_width(self, animate: bool = True) -> None:
        target = float(self._target_collapsed_w())
        if not animate or not self.isVisible():
            self._width_anim.stop()
            self._cur_collapsed_w = target
            self._apply_geometry()
            return
        if abs(target - self._cur_collapsed_w) < 1.0:
            return
        self._width_anim.stop()
        self._width_anim.setStartValue(float(self._cur_collapsed_w))
        self._width_anim.setEndValue(target)
        self._width_anim.start()

    def _on_width_anim_value(self, val) -> None:
        self._cur_collapsed_w = float(val)
        self._apply_geometry()
        self.update()

    def _on_width_anim_finished(self) -> None:
        self._cur_collapsed_w = float(self._target_collapsed_w())
        self._apply_geometry()
        self.update()

    def _animate_state_color(self) -> None:
        vis = state_visual_spec(self._state, muted=self._muted)
        target = QColor(vis.notch_color)
        if not self.isVisible():
            self._color_anim.stop()
            self._cur_state_col = QColor(target)
            return
        self._from_state_col = QColor(self._cur_state_col)
        self._to_state_col = QColor(target)
        self._color_anim.stop()
        self._color_anim.setStartValue(0.0)
        self._color_anim.setEndValue(1.0)
        self._color_anim.start()

    def _on_color_anim_value(self, val) -> None:
        t = max(0.0, min(1.0, float(val)))
        c0, c1 = self._from_state_col, self._to_state_col
        self._cur_state_col = QColor(
            int(c0.red() + (c1.red() - c0.red()) * t),
            int(c0.green() + (c1.green() - c0.green()) * t),
            int(c0.blue() + (c1.blue() - c0.blue()) * t),
        )
        self.update()

    def _trigger_trans_pulse(self, expanding: bool) -> None:
        self._trans_dir = 1.0 if expanding else -1.0
        if not self.isVisible():
            self._trans_pulse = 0.0
            return
        self._pulse_anim.stop()
        self._pulse_anim.setStartValue(1.0)
        self._pulse_anim.setEndValue(0.0)
        self._pulse_anim.start()

    def _on_pulse_anim_value(self, val) -> None:
        self._trans_pulse = max(0.0, min(1.0, float(val)))
        self.update()

    def _target_expanded_wh(self) -> tuple[float, float]:
        if self._overlay_mode == "settings" and self._proactive_mode is None:
            return (float(SETTINGS_EXPANDED_W), float(SETTINGS_EXPANDED_H))
        return (float(PEEK_W), float(PEEK_H))

    def _sync_expanded_size(self, animate: bool = True) -> None:
        tw, th = self._target_expanded_wh()
        if not animate or not self.isVisible():
            self._size_anim.stop()
            self._cur_exp_w = tw
            self._cur_exp_h = th
            self._apply_geometry()
            return
        if abs(tw - self._cur_exp_w) < 1.0 and abs(th - self._cur_exp_h) < 1.0:
            return
        self._size_from_wh = (float(self._cur_exp_w), float(self._cur_exp_h))
        self._size_to_wh = (tw, th)
        self._size_anim.stop()
        self._size_anim.setStartValue(0.0)
        self._size_anim.setEndValue(1.0)
        self._size_anim.start()

    def _on_size_anim_value(self, val) -> None:
        t = max(0.0, min(1.0, float(val)))
        w0, h0 = self._size_from_wh
        w1, h1 = self._size_to_wh
        self._cur_exp_w = w0 + (w1 - w0) * t
        self._cur_exp_h = h0 + (h1 - h0) * t
        self._apply_geometry()
        self.update()

    def _on_size_anim_finished(self) -> None:
        tw, th = self._target_expanded_wh()
        self._cur_exp_w = tw
        self._cur_exp_h = th
        self._apply_geometry()
        self.update()

    def _apply_geometry(self, *_args) -> None:
        animating = (
            self._anim.state() == QVariantAnimation.State.Running
            or self._width_anim.state() == QVariantAnimation.State.Running
            or self._size_anim.state() == QVariantAnimation.State.Running
        )
        if _args or self._cached_srect is None or not animating:
            srect = self._refresh_screen_rect()
        else:
            srect = self._cached_srect

        if self._proactive_mode in ("confirm", "waiting_approval", "alert", "task", "timer_finished"):
            exp_w, exp_h = PEEK_W, CONFIRM_H
        else:
            exp_w, exp_h = round(self._cur_exp_w), round(self._cur_exp_h)
        x, y, w, h = compute_notch_geometry(
            srect,
            self._progress,
            scale=self._scale,
            style=self._style,
            expanded_h=exp_h,
            collapsed_w=round(self._cur_collapsed_w),
            expanded_w=exp_w,
        )
        self.setGeometry(x, y, w, h)
        if hasattr(self, "_content_root"):
            # Keep _content_root at target expanded dimensions during expand/collapse/size
            # animations so child pages do zero intermediate layout passes per frame.
            tw, th = (PEEK_W, CONFIRM_H) if self._proactive_mode in ("confirm", "waiting_approval", "alert", "task", "timer_finished") else self._target_expanded_wh()
            sc = self._scale
            _, _, sw, sh = srect
            cw_target = min(max(320, sw - 16), round(tw * sc))
            ch_target = min(max(120, sh - 16), round(th * sc))
            cx = (w - cw_target) // 2
            self._content_root.setGeometry(cx, 0, cw_target, ch_target)

    def _sync_peek_visibility(self) -> None:
        p = self._progress
        show_peek = p >= 0.42
        is_proactive = self._proactive_mode is not None
        if hasattr(self, "_content_root"):
            self._content_root.setVisible(show_peek)
        if hasattr(self, "_dock_row"):
            self._dock_row.setVisible(show_peek and not is_proactive)
        if hasattr(self, "_content_opacity"):
            fade = max(0.0, min(1.0, (p - 0.42) / 0.48))
            self._content_opacity.setOpacity(fade)
            self._content_opacity.setEnabled(fade < 0.995)

    # ── Lifecycle & Show / Hide ──────────────────────────────────────────────

    def show_collapsed(self) -> None:
        self._pinned_screen = None
        self._pinned_screen = self._target_screen()
        self._notch_active = True
        self._progress = 0.0
        self._expanded_target = False
        self._cur_collapsed_w = float(self._target_collapsed_w())
        self._cur_state_col = QColor(state_visual_spec(self._state, muted=self._muted).notch_color)
        self._apply_geometry()
        self._sync_peek_visibility()
        self.show()
        self.raise_()
        self._update_fx_timer()

    def hide_notch(self) -> None:
        self._notch_active = False
        self._pinned_screen = None
        self._anim.stop()
        self._width_anim.stop()
        self._size_anim.stop()
        self._color_anim.stop()
        self._pulse_anim.stop()
        self._leave_timer.stop()
        self._proactive_timer.stop()
        self._confirm_timer.stop()
        self._hud_overlay_timer.stop()
        self._timer_pill_tick.stop()
        self._fx_timer.stop()
        self._hdr_poll_timer.stop()
        self._pause_all_page_timers()
        self._release_text_input_focus()
        self._proactive_mode = None
        self._overlay_mode = None
        self._cur_exp_w = float(PEEK_W)
        self._cur_exp_h = float(PEEK_H)
        self._alert_queue.clear()
        self._progress = 0.0
        self._trans_pulse = 0.0
        self._expanded_target = False
        self.hide()

    def _pause_all_page_timers(self) -> None:
        for w in self._page_widgets.values():
            if hasattr(w, "set_active"):
                try:
                    w.set_active(False)
                except Exception:
                    pass
        if self._settings_overlay is not None and hasattr(self._settings_overlay, "set_active"):
            try:
                self._settings_overlay.set_active(False)
            except Exception:
                pass

    def closeEvent(self, event) -> None:
        self._closed = True
        self.hide_notch()
        self._focus_done_timer.stop()
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
                app.focusChanged.disconnect(self._on_app_focus_changed)
            except Exception:
                pass
        t = self._poll_thread
        if t is not None and t.is_alive():
            try:
                t.join(timeout=0.5)
            except Exception:
                pass
        super().closeEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        try:
            hwnd = int(self.winId())
        except Exception:
            hwnd = 0
        need_aff = bool(hwnd and hwnd != self._affinity_hwnd)
        if need_aff:
            self._affinity_hwnd = hwnd
        _apply_win32_window_policies(hwnd, allow_activate=self._input_focus_active, set_affinity=need_aff)

    # ── Expand / Collapse Animation ──────────────────────────────────────────

    def expand(self) -> None:
        self._leave_timer.stop()
        if self._proactive_mode is None:
            if self._overlay_mode == "customize" and self._customize_overlay is not None:
                self._stack.setCurrentWidget(self._customize_overlay)
            elif self._overlay_mode == "settings" and self._settings_overlay is not None:
                self._stack.setCurrentWidget(self._settings_overlay)
            else:
                w = self._ensure_page_widget(self._current_page)
                self._stack.setCurrentWidget(w)
                if hasattr(w, "set_active"):
                    w.set_active(True)
            self._sync_header_for_current()
            self._refresh_header_meta_async()
            if not self._hdr_poll_timer.isActive():
                self._hdr_poll_timer.start()

        if self._expanded_target and self._progress >= 0.99:
            self._sync_peek_visibility()
            return
        self._expanded_target = True
        self._anim.stop()
        self._anim.setDuration(EXPAND_ANIM_MS)
        curve = QEasingCurve(QEasingCurve.Type.OutBack)
        curve.setOvershoot(0.70)
        self._anim.setEasingCurve(curve)
        self._anim.setStartValue(float(self._progress))
        self._anim.setEndValue(1.0)
        self._anim.start()
        self._trigger_trans_pulse(expanding=True)

    def collapse(self, force: bool = False) -> None:
        if not force and self._proactive_mode in ("confirm", "waiting_approval"):
            return
        self._leave_timer.stop()
        self._hdr_poll_timer.stop()
        self._pause_all_page_timers()
        self._release_text_input_focus()
        if not self._expanded_target and self._progress <= 0.01:
            return
        self._hud_overlay_timer.stop()
        self._expanded_target = False
        self._anim.stop()
        self._anim.setDuration(COLLAPSE_ANIM_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._anim.setStartValue(float(self._progress))
        self._anim.setEndValue(0.0)
        self._anim.start()
        self._trigger_trans_pulse(expanding=False)

    def _on_anim_value(self, val) -> None:
        self._progress = float(val)
        self._apply_geometry()
        self._sync_peek_visibility()
        self.update()

    def _on_anim_finished(self) -> None:
        self._progress = 1.0 if self._expanded_target else 0.0
        self._cur_collapsed_w = float(self._target_collapsed_w())
        self._apply_geometry()
        self._sync_peek_visibility()
        self.update()

    # ── Hover / Mouse / Wheel Events ─────────────────────────────────────────

    def enterEvent(self, event) -> None:
        self._leave_timer.stop()
        self._proactive_timer.stop()
        if not self._suppress_reexpand and (self._notch_active or self.isVisible()):
            self.expand()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._suppress_reexpand = False
        if not self._pinned and self._proactive_mode not in ("confirm", "waiting_approval"):
            self._leave_timer.start()
        super().leaveEvent(event)

    def _on_leave_timeout(self) -> None:
        if self._pinned or self._proactive_mode in ("confirm", "waiting_approval") or self._input_focus_active:
            return
        try:
            if self.rect().contains(self.mapFromGlobal(QCursor.pos())):
                return
        except Exception:
            pass
        if self._proactive_mode is not None:
            self._proactive_mode = None
            self._switch_to_status_view()
        self.collapse()

    def wheelEvent(self, event) -> None:
        if self._progress >= 0.55 and self._proactive_mode is None and self._overlay_mode is None and len(self._visible_pages) > 1:
            dx = event.angleDelta().x()
            dy = event.angleDelta().y()
            # Always treat horizontal wheel or Shift+wheel as tab switch
            if abs(dx) >= abs(dy) and dx != 0:
                self._step_page(-1 if dx > 0 else 1)
                event.accept()
                return
            if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) and dy != 0:
                self._step_page(-1 if dy > 0 else 1)
                event.accept()
                return
            # Over dock/header/non-scrollable pages, vertical wheel switches tabs smoothly
            cur_w = self._page_widgets.get(self._current_page)
            if cur_w is None or not any(
                getattr(cur_w, attr, None) is not None and getattr(cur_w, attr).verticalScrollBar().maximum() > 0
                for attr in ("_scroll", "_ag_scroll", "_rm_scroll", "_wc_scroll", "_apps_scroll")
            ):
                if dy != 0:
                    self._step_page(-1 if dy > 0 else 1)
                    event.accept()
                    return
        super().wheelEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self.mute_toggled.emit()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.position().toPoint()
            self._swiped = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if (
            self._drag_origin is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
            and self._progress >= 0.55
            and self._proactive_mode is None
            and not self._swiped
        ):
            child = self.childAt(self._drag_origin)
            if not isinstance(child, (QSlider, QLineEdit, QPlainTextEdit)):
                dx = event.position().toPoint().x() - self._drag_origin.x()
                if abs(dx) >= 34:
                    self._swiped = True
                    self._step_page(-1 if dx > 0 else 1)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            was_swiped = self._swiped
            self._drag_origin = None
            self._swiped = False
            if was_swiped:
                event.accept()
                return
            # Quick click while collapsed opens full HUD
            if self._progress < 0.35 and self._proactive_mode not in ("confirm", "waiting_approval"):
                self.restore_requested.emit()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    # ── State, Audio, Visemes, Transcript ────────────────────────────────────

    def set_style(self, style: str) -> None:
        self._style = "notch"
        self._apply_geometry()
        self.update()

    def set_state(self, state: str) -> None:
        prev_state = self._state
        self._state = str(state or "IDLE").strip().upper()
        if prev_state == "SPEAKING" and self._state != "SPEAKING":
            self._speech_text = ""
        if self._state != "SLEEPING":
            self._awake = True
        self._update_fx_timer()
        self._animate_state_color()
        self._sync_collapsed_width(animate=True)
        self._sync_mark_visual()
        self.update()

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self._update_fx_timer()
        self._animate_state_color()
        self._sync_mark_visual()
        if self._settings_overlay is not None and self._overlay_mode == "settings":
            self._settings_overlay.sync_voice_state(self._engine_name, self._muted, self._can_undo)
        self.update()

    def set_awake(self, awake: bool) -> None:
        self._awake = bool(awake)

    def set_learning_observing(self, observing: bool) -> None:
        self._learning_observing = bool(observing)
        self._sync_mark_visual()
        self.update()

    def set_transcript(self, text: str, record: bool = True) -> None:
        clean = str(text or "").strip()
        if not clean:
            return
        if clean == self._transcript and not record:
            return
        self._transcript = clean
        is_you = clean.lower().startswith("you:")
        if is_you:
            self._speech_text = ""
            body = clean[4:].strip()
            if record and body:
                self._record_conv("you", body)
        else:
            self._speech_text = clean
            body = clean[7:].strip() if clean.lower().startswith("jarvis:") else clean
            if record and body:
                self._record_conv("jarvis", body)
        hw = self._page_widgets.get("home")
        if hw is not None and hasattr(hw, "set_transcript"):
            hw.set_transcript(clean)
        if self._state == "SPEAKING" and self._progress < 0.05:
            self._sync_collapsed_width(animate=True)
        if self._progress < 0.45 and self.isVisible():
            self.update()

    def set_audio_level(self, level: float) -> None:
        try:
            raw = max(0.0, min(1.0, float(level)))
            lv = min(1.0, (raw ** 0.72) * 1.50) if raw > 0.0 else 0.0
        except (TypeError, ValueError):
            lv = 0.0
        if lv > self._audio_level:
            self._audio_level = lv
        if lv > 0.01 and self._notch_active and self._progress < 0.45 and not self._fx_timer.isActive():
            self._fx_timer.start()

    def push_visemes(self, frames, hop: float, at: float) -> None:
        try:
            if not frames:
                return
            self._visemes = (list(frames), max(1e-3, float(hop)), float(at))
            if self._notch_active and self._progress < 0.45 and not self._fx_timer.isActive():
                self._fx_timer.start()
        except Exception:
            pass

    def show_clock(self, duration_sec: int = 15, style: str = "") -> None:
        """Show live time in Notch (expands Clock tab and displays time in pill until timeout)."""
        dur_s = max(4.0, float(duration_sec or 15))
        self._clock_overlay_until = time.monotonic() + dur_s
        if self._proactive_mode is None:
            self.set_page("clock", animate=True)
            self.expand()
            self._hud_overlay_timer.start(int(round(dur_s * 1000)))
        self._sync_collapsed_width(animate=True)
        self.update()

    def show_timer(self, duration_sec: float, label: str = "Timer") -> None:
        """Sync active countdown timer into Notch Timers tab and collapsed countdown pill."""
        dur = max(1.0, float(duration_sec))
        clean_lbl = str(label or "Timer").strip() or "Timer"
        self._active_timer = {
            "duration_sec": dur,
            "ends_at": time.monotonic() + dur,
            "label": clean_lbl,
        }
        tw = self._ensure_page_widget("timers")
        if hasattr(tw, "show_countdown_timer"):
            tw.show_countdown_timer(dur, clean_lbl)
        if not self._timer_pill_tick.isActive():
            self._timer_pill_tick.start()
        if self._proactive_mode is None:
            self.set_page("timers", animate=True)
            self.expand()
            self._hud_overlay_timer.start(4500)
        self._sync_collapsed_width(animate=True)
        self.update()

    def clear_timer_overlay(self) -> None:
        self._active_timer = None
        self._clock_overlay_until = 0.0
        self._timer_pill_tick.stop()
        self._hud_overlay_timer.stop()
        self._sync_collapsed_width(animate=True)
        self.update()

    def _on_hud_overlay_timeout(self) -> None:
        self._clock_overlay_until = 0.0
        if self._pinned or self._proactive_mode is not None:
            return
        try:
            if self.rect().contains(self.mapFromGlobal(QCursor.pos())):
                return
        except Exception:
            pass
        self.collapse(force=False)

    def _on_timer_pill_tick(self) -> None:
        if self._active_timer is None:
            self._timer_pill_tick.stop()
            return
        if self._active_timer.get("ends_at", 0.0) <= time.monotonic():
            self._active_timer = None
            self._timer_pill_tick.stop()
            self._sync_collapsed_width(animate=True)
        self.update()

    # ── Proactive Queue & Handlers ───────────────────────────────────────────

    def _switch_to_status_view(self) -> None:
        self.set_page(self._current_page, animate=False)
        self._apply_geometry()
        self._sync_peek_visibility()

    def _show_proactive_item(self, item: dict[str, Any]) -> None:
        mode = item["mode"]
        self._proactive_mode = mode
        self._proactive_timer.stop()
        self._leave_timer.stop()
        self._confirm_timer.stop()

        self._btn_confirm.setVisible(mode == "confirm")
        self._btn_cancel.setVisible(mode == "confirm")
        self._btn_approve.setVisible(mode == "waiting_approval")
        self._btn_reject.setVisible(mode == "waiting_approval")
        self._btn_dismiss.setVisible(mode in ("alert", "task", "timer_finished"))

        pal = notch_palette()
        if mode == "confirm":
            self._confirm_title = item.get("title", "CONFIRM ACTION")
            self._confirm_detail = item.get("detail", "")
            self._confirm_tier = str(item.get("tier", "MEDIUM")).upper()
            self._confirm_remaining = 60
            self._confirm_button_done = False
            hdr_txt = "⚠ CONFIRM · SPEAK OR CLICK" if "HIGH" in self._confirm_tier else "✓ CONFIRM ACTION · SPEAK OR CLICK"
            self._pro_title_lbl.setText(hdr_txt)
            col_h = pal.red_hex if "HIGH" in self._confirm_tier else pal.accent_hex
            self._pro_title_lbl.setStyleSheet(f"color: {col_h}; background: transparent;")
            self._pro_body_lbl.setText(f"{self._confirm_title}: {self._confirm_detail}" if self._confirm_detail else self._confirm_title)
            self._badge_lbl.setText("60s")
            self._badge_lbl.show()
            self._confirm_timer.start()
        elif mode == "waiting_approval":
            self._approval_task_id = str(item.get("task_id") or "")
            self._pro_title_lbl.setText(item.get("title", "APPROVAL REQUIRED"))
            self._pro_title_lbl.setStyleSheet(f"color: {pal.accent_hex}; background: transparent;")
            self._pro_body_lbl.setText(item.get("message", "Worker paused waiting for approval."))
            self._badge_lbl.hide()
        else:
            self._alert_title = item.get("title", "ALERT")
            self._alert_message = item.get("message", "")
            self._pro_title_lbl.setText(self._alert_title[:42])
            self._pro_title_lbl.setStyleSheet(f"color: {pal.accent_hex}; background: transparent;")
            self._pro_body_lbl.setText(self._alert_message[:200])
            self._badge_lbl.hide()
            self._proactive_timer.start()

        if not self.isVisible():
            self.show_collapsed()
        self._stack.setCurrentWidget(self._proactive_page)
        self._sync_header_for_current()
        self._restyle_chrome()
        self._apply_geometry()
        self.expand()

    def _advance_queue_or_collapse(self) -> None:
        if self._alert_queue:
            nxt = self._alert_queue.pop(0)
            self._show_proactive_item(nxt)
            return
        self._proactive_mode = None
        self._switch_to_status_view()
        if not self._pinned:
            self.collapse(force=True)

    def show_alert(self, title: str, message: str, kind: str = "alert") -> None:
        item = {"mode": kind or "alert", "title": str(title or "ALERT").strip().upper(), "message": str(message or "").strip()}
        if self._proactive_mode is not None:
            self._alert_queue.append(item)
            return
        self._show_proactive_item(item)

    def show_task_progress(self, job: dict) -> None:
        if not job:
            return
        folder = str(job.get("folder") or "TASK").upper()
        status = str(job.get("status") or "").lower()
        summary = str(job.get("summary") or job.get("request") or "").strip()
        task_id = str(job.get("task_id") or "")

        if status == "waiting_approval":
            item = {
                "mode": "waiting_approval",
                "task_id": task_id,
                "title": f"APPROVAL REQUIRED · {folder[:24]}",
                "message": summary or "Background task waiting for approval.",
            }
            if self._proactive_mode == "confirm":
                self._alert_queue.insert(0, item)
                return
            self._show_proactive_item(item)
            return

        item = {
            "mode": "task",
            "title": f"WORKER · {folder[:24]} ({status.upper() or 'RUNNING'})",
            "message": summary or status.upper(),
        }
        if self._proactive_mode is not None:
            self._alert_queue.append(item)
            return
        self._show_proactive_item(item)

    def show_confirm(self, title: str, detail: str, tier: str = "MEDIUM") -> None:
        if self._proactive_mode in ("alert", "task", "timer_finished", "waiting_approval"):
            paused = {
                "mode": self._proactive_mode,
                "title": self._pro_title_lbl.text(),
                "message": self._pro_body_lbl.text(),
                "task_id": self._approval_task_id,
            }
            self._alert_queue.insert(0, paused)

        self._show_proactive_item(
            {
                "mode": "confirm",
                "title": str(title or "CONFIRM ACTION").strip(),
                "detail": str(detail or "").strip(),
                "tier": str(tier or "MEDIUM").strip().upper(),
            }
        )

    def set_confirm_button_confirmed(self, confirmed: bool = True) -> None:
        self._confirm_button_done = bool(confirmed)
        if self._proactive_mode == "confirm" and confirmed:
            self._pro_body_lbl.setText(f"{self._confirm_title} — Button confirmed. Speak confirmation.")

    def hide_confirm(self) -> None:
        self._confirm_timer.stop()
        if self._proactive_mode == "confirm":
            self._advance_queue_or_collapse()
            # Refresh current view in case deletion/creation altered notes/calendar
            cur = self._page_widgets.get(self._current_page)
            if cur is not None and hasattr(cur, "refresh_async"):
                cur.refresh_async()

    def _on_user_confirm_click(self, accepted: bool) -> None:
        self.confirm_answered.emit(bool(accepted))

    def _on_user_approval_click(self, approved: bool) -> None:
        tid = self._approval_task_id
        self._approval_task_id = ""
        self.worker_approval_answered.emit(tid, bool(approved))
        self._advance_queue_or_collapse()

    def _dismiss_proactive_alert(self) -> None:
        self._proactive_timer.stop()
        if self._proactive_mode == "timer_finished":
            try:
                from actions.timers_stopwatch import stop_alarm

                stop_alarm()
            except Exception:
                pass
        self._advance_queue_or_collapse()

    def _on_confirm_tick(self) -> None:
        self._confirm_remaining -= 1
        if self._confirm_remaining <= 0:
            self._confirm_timer.stop()
            self.confirm_answered.emit(False)
            self._advance_queue_or_collapse()
        else:
            self._badge_lbl.setText(f"{self._confirm_remaining}s")

    def _on_proactive_timeout(self) -> None:
        if self._proactive_mode in ("confirm", "waiting_approval") or self._pinned:
            return
        try:
            if self.rect().contains(self.mapFromGlobal(QCursor.pos())):
                return
        except Exception:
            pass
        self._advance_queue_or_collapse()

    # ── Styling, Retheme, Voice FX ───────────────────────────────────────────

    def _sync_mark_visual(self) -> None:
        if not hasattr(self, "_mark_btn"):
            return
        vis = state_visual_spec(self._state, muted=self._muted)
        now = time.time()
        alpha = vis.dot_alpha
        col = QColor(vis.dot_color)
        if self._learning_observing:
            col = qcol(C.RED)
            alpha = 0.7 + 0.3 * math.sin(now * 6.0)
        elif vis.anim_mode == "pulse":
            alpha = 0.65 + 0.35 * (0.5 + 0.5 * math.sin(now * 4.2))
        self._mark_btn.set_voice_visual(col, alpha=alpha, phase=now, muted=self._muted)

    def _restyle_chrome(self) -> None:
        pal = notch_palette()
        sc = self._scale
        self._hdr_title.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
        self._hdr_subtitle.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        self._cal_month_lbl.setStyleSheet(f"color: {pal.text_hex}; background: transparent;")
        self._cal_year_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        div_css = f"background: {pal.divider_css}; border: none;"
        self._hdr_div1.setStyleSheet(div_css)
        self._hdr_div2.setStyleSheet(div_css)

        isz = round(14 * sc)
        hdr_btn_css = (
            f"QPushButton {{ background: transparent; border: none; border-radius: {round(8 * sc)}px; }}"
            f"QPushButton:hover {{ background: {pal.card_hover_css}; }}"
        )
        for btn, iname in (
            (self._btn_customize, "customize"),
            (self._btn_settings, "settings"),
            (self._btn_close, "close"),
        ):
            btn.setIcon(get_notch_icon(iname, pal.text_med_hex, size=isz))
            btn.setIconSize(QSize(isz, isz))
            btn.setStyleSheet(hdr_btn_css)

        if self._pinned:
            self._btn_pin.setIcon(get_notch_icon("pin", pal.pill_active_fg_hex, size=isz))
            self._btn_pin.setStyleSheet(
                f"QPushButton {{ background: {pal.pill_active_css}; border: none; border-radius: {round(8 * sc)}px; }}"
            )
        else:
            self._btn_pin.setIcon(get_notch_icon("pin", pal.text_med_hex, size=isz))
            self._btn_pin.setStyleSheet(hdr_btn_css)
        self._btn_pin.setIconSize(QSize(isz, isz))

        # Calendar header controls
        c_isz = round(12 * sc)
        for btn, iname in ((self._cal_prev, "chevron_left"), (self._cal_next, "chevron_right"), (self._cal_add, "plus"), (self._cal_more, "more_h")):
            btn.setIcon(get_notch_icon(iname, pal.text_med_hex, size=c_isz))
            btn.setIconSize(QSize(c_isz, c_isz))
            btn.setStyleSheet(
                f"QPushButton {{ background: {pal.card_css if btn in (self._cal_add, self._cal_more) else 'transparent'}; "
                f"border: 1px solid {pal.card_border_css if btn in (self._cal_add, self._cal_more) else 'transparent'}; "
                f"border-radius: {round(12 * sc)}px; }}"
                f"QPushButton:hover {{ background: {pal.card_hover_css}; }}"
            )
        self._cal_today.setStyleSheet(
            f"QPushButton {{ background: {pal.card_css}; color: {pal.text_med_hex}; "
            f"border: 1px solid {pal.card_border_css}; border-radius: {round(11 * sc)}px; padding: 0 {round(9 * sc)}px; }}"
            f"QPushButton:hover {{ background: {pal.card_hover_css}; color: {pal.text_hex}; }}"
        )

        # Proactive banner styles
        self._badge_lbl.setStyleSheet(f"color: {pal.text_dim_hex}; background: transparent;")
        self._pro_body_card.setStyleSheet(
            f"QFrame {{ background: {pal.card_css}; border: 1px solid {pal.card_border_css}; "
            f"border-left: {round(3 * sc)}px solid {pal.accent_hex}; border-radius: {round(10 * sc)}px; }}"
        )
        self._pro_body_lbl.setStyleSheet(f"color: {pal.text_hex}; background: transparent; border: none;")

        c_rad = round(8 * sc)
        conf_col = pal.red_hex if "HIGH" in self._confirm_tier else pal.accent_hex
        self._btn_confirm.setStyleSheet(
            f"QPushButton {{ background: {pal.pill_active_css}; color: {pal.pill_active_fg_hex}; "
            f"border: 1px solid {conf_col}; border-radius: {c_rad}px; }}"
        )
        self._btn_cancel.setStyleSheet(
            f"QPushButton {{ background: {pal.card_css}; color: {pal.text_hex}; border: 1px solid {pal.card_border_css}; border-radius: {c_rad}px; }}"
        )
        self._btn_approve.setStyleSheet(
            f"QPushButton {{ background: {pal.accent_ghost_hex}; color: {pal.green_hex}; border: 1px solid {pal.green_hex}; border-radius: {c_rad}px; }}"
        )
        self._btn_reject.setStyleSheet(
            f"QPushButton {{ background: rgba(255,45,75,0.16); color: {pal.red_hex}; border: 1px solid {pal.red_hex}; border-radius: {c_rad}px; }}"
        )
        self._btn_dismiss.setStyleSheet(
            f"QPushButton {{ background: {pal.card_css}; color: {pal.text_hex}; border: 1px solid {pal.card_border_css}; border-radius: {c_rad}px; }}"
        )

        self._dock.retheme()
        self._bat_chip.update()
        self._mark_btn.update()

    def retheme(self) -> None:
        """Apply live accent updates from gui/theme.py C to every built screen."""
        self._animate_state_color()
        self._restyle_chrome()
        self._sync_mark_visual()
        for w in self._page_widgets.values():
            if hasattr(w, "retheme"):
                try:
                    w.retheme()
                except Exception:
                    pass
        for ov in (self._customize_overlay, self._settings_overlay):
            if ov is not None and hasattr(ov, "retheme"):
                try:
                    ov.retheme()
                except Exception:
                    pass
        self.update()

    def _update_fx_timer(self) -> None:
        if not self._notch_active:
            self._fx_timer.stop()
            return
        vis = state_visual_spec(self._state, muted=self._muted)
        has_audio = self._audio_level > 0.01 or self._visemes is not None
        if vis.anim_mode in ("pulse", "shimmer", "viseme", "error") or has_audio:
            desired_ms = 22 if (has_audio or vis.anim_mode == "viseme") else 33
            if self._fx_timer.interval() != desired_ms:
                self._fx_timer.setInterval(desired_ms)
            if not self._fx_timer.isActive():
                self._fx_timer.start()
        else:
            self._fx_timer.stop()

    def _on_fx_tick(self) -> None:
        now = time.time()
        sched = self._visemes
        if sched is not None:
            frames, t0, hop = sched
            idx = int((now - t0) / hop)
            if 0 <= idx < len(frames):
                f = frames[idx]
                if isinstance(f, (tuple, list)):
                    energy = max(0.0, min(1.0, float(f[0]))) if len(f) >= 1 else 0.0
                    openness = max(0.0, min(1.0, float(f[1]))) if len(f) >= 2 else energy
                    form = max(0.0, min(1.0, float(f[2]))) if len(f) >= 3 else 0.5
                    tilt = max(-1.0, min(1.0, float(f[3]))) if len(f) >= 4 else 0.0
                    self._vis_openness = openness
                    self._vis_form = form
                    self._vis_tilt = tilt
                    if energy > self._audio_level:
                        self._audio_level = energy
                elif isinstance(f, (int, float)):
                    self._vis_openness = max(0.0, min(1.0, float(f)))
            elif idx >= len(frames):
                self._visemes = None
                self._vis_openness = 0.0
                self._vis_form = 0.0
                self._vis_tilt = 0.0

        self._audio_level *= 0.84
        vis = state_visual_spec(self._state, muted=self._muted)
        sound_drive = max(self._audio_level, self._vis_openness)

        # Only compute equalizer bars when collapsed pill is visible
        if self._progress < 0.45:
            n = len(self._bar_levels)
            for i in range(n):
                u = i / max(1, n - 1)
                if self._muted or vis.anim_mode in ("dim", "muted"):
                    target = 0.14
                elif sound_drive > 0.015:
                    bell = 1.0 - 0.25 * abs(u - 0.5)
                    harmonic = 0.58 + 0.42 * abs(math.sin(now * 13.5 + i * 0.95))
                    target = 0.18 + 0.82 * min(1.0, sound_drive * bell * 1.35) * harmonic
                elif vis.anim_mode == "pulse":
                    target = 0.20 + 0.30 * (0.5 + 0.5 * math.sin(now * 4.8 + i * 0.85))
                elif vis.anim_mode == "shimmer":
                    target = 0.18 + 0.60 * (0.5 + 0.5 * math.sin(now * 7.5 - i * 0.85))
                else:
                    target = 0.16
                self._bar_levels[i] += (target - self._bar_levels[i]) * 0.50

        if self._progress >= 0.42:
            self._sync_mark_visual()
        # Only repaint the whole NotchWidget shell when collapsed content is shown or transitioning;
        # when expanded and idle, only the 26x26 _mark_btn repaints (zero full-window DWM thrashing).
        if self.isVisible() and (
            self._progress < 0.45
            or self._trans_pulse > 0.01
            or self._color_anim.state() == QVariantAnimation.State.Running
        ):
            self.update()
        if vis.anim_mode in ("dim", "muted", "idle", "steady") and self._audio_level < 0.01 and self._visemes is None:
            self._fx_timer.stop()

    # ── Custom Paint (Collapsed Pill & Expanded 36px-Corner Panel + Soft Glow) ─

    def _build_shape_path(self, w: float, h: float, inset: float = 0.0) -> QPainterPath:
        sc = self._scale
        p_norm = max(0.0, min(1.0, self._progress))
        path = QPainterPath()
        ear_r = max(3.0 * sc, (10.0 - 3.0 * p_norm) * sc)
        bot_r = min((14.0 + 22.0 * p_norm) * sc, h * 0.65, (w - 2 * ear_r) * 0.45)

        x0 = inset
        x1 = w - inset
        y0 = 0.0
        y1 = h - 1.5 - inset

        path.moveTo(x0, y0)
        path.lineTo(x1, y0)
        path.quadTo(x1 - ear_r, y0, x1 - ear_r, y0 + ear_r)
        path.lineTo(x1 - ear_r, y1 - bot_r)
        path.quadTo(x1 - ear_r, y1, x1 - ear_r - bot_r, y1)
        path.lineTo(x0 + ear_r + bot_r, y1)
        path.quadTo(x0 + ear_r, y1, x0 + ear_r, y1 - bot_r)
        path.lineTo(x0 + ear_r, y0 + ear_r)
        path.quadTo(x0 + ear_r, y0, x0, y0)
        path.closeSubpath()
        return path

    def _get_cached_paths(
        self, w: float, h: float, p_norm: float
    ) -> tuple[QPainterPath, Optional[QPainterPath], Optional[QPainterPath]]:
        sc = self._scale
        key = (int(round(w)), int(round(h)), round(p_norm, 3), round(sc, 3))
        cached = self._path_cache.get(key)
        if cached is not None:
            return cached
        shell = self._build_shape_path(w, h, inset=2.5 * sc * p_norm)
        if p_norm > 0.15:
            g0 = self._build_shape_path(w, h, inset=0.0)
            g1 = self._build_shape_path(w, h, inset=1.5 * sc)
        else:
            g0 = g1 = None
        if len(self._path_cache) >= 64:
            self._path_cache.clear()
        val = (shell, g0, g1)
        self._path_cache[key] = val
        return val

    def paintEvent(self, event) -> None:
        w, h = float(self.width()), float(self.height())
        if w <= 2 or h <= 2:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pal = notch_palette()
            sc = self._scale
            p_norm = max(0.0, min(1.0, self._progress))
            vis = state_visual_spec(self._state, muted=self._muted)
            state_col = QColor(self._cur_state_col)
            if self._proactive_mode in ("confirm", "waiting_approval"):
                state_col = qcol(C.RED) if "HIGH" in self._confirm_tier else qcol(C.ACC)

            path, g0, g1 = self._get_cached_paths(w, h, p_norm)

            # Soft accent glow under the expanded panel perimeter (zero extra window padding needed)
            if p_norm > 0.15 and g0 is not None and g1 is not None:
                p.setBrush(Qt.BrushStyle.NoBrush)
                for step, glow_path, alpha_base in ((0.0, g0, 26), (1.5, g1, 42)):
                    glow_col = QColor(pal.accent)
                    glow_col.setAlpha(int(alpha_base * p_norm))
                    p.setPen(QPen(glow_col, (3.2 - step) * sc))
                    p.drawPath(glow_path)

            # Background: collapsed pill mixes state color cleanly; expanded uses JARVIS HUD dark navy-obsidian
            base_bg = QColor(pal.bg)
            if p_norm < 0.4:
                tint_mix = 0.08 if vis.anim_mode in ("dim", "idle") else 0.18
                tint_mix += 0.07 * self._trans_pulse
                bg_col = QColor(
                    min(255, int(base_bg.red() + (state_col.red() - base_bg.red()) * tint_mix)),
                    min(255, int(base_bg.green() + (state_col.green() - base_bg.green()) * tint_mix)),
                    min(255, int(base_bg.blue() + (state_col.blue() - base_bg.blue()) * tint_mix)),
                    248,
                )
            else:
                bg_col = QColor(base_bg)

            p.setBrush(bg_col)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawPath(path)

            # Expand / collapse sweep sheen
            if self._trans_pulse > 0.01:
                p.save()
                p.setClipPath(path)
                sweep_prog = (1.0 - self._trans_pulse) if self._trans_dir > 0 else self._trans_pulse
                sx = (sweep_prog * 1.4 - 0.2) * w
                grad = QLinearGradient(sx - w * 0.25, 0.0, sx + w * 0.25, h)
                c_mid = QColor(state_col if p_norm < 0.5 else pal.accent)
                c_mid.setAlpha(int(55 * self._trans_pulse))
                grad.setColorAt(0.0, QColor(0, 0, 0, 0))
                grad.setColorAt(0.5, c_mid)
                grad.setColorAt(1.0, QColor(0, 0, 0, 0))
                p.fillPath(path, grad)
                p.restore()

            # 1 px accent-tinted border around shell
            border_col = QColor(state_col if p_norm < 0.35 else pal.shell_border)
            border_col.setAlpha(210 if p_norm < 0.35 else 175)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(border_col, 1.25))
            p.drawPath(path)

            if p_norm < 0.45:
                self._paint_collapsed_pill_content(p, w, h)
        finally:
            if p.isActive():
                p.end()

    def _paint_collapsed_pill_content(self, p: QPainter, w: float, h: float) -> None:
        sc = self._scale
        pal = notch_palette()
        vis = state_visual_spec(self._state, muted=self._muted)
        now = time.time()
        ear_pad = 10.0 * sc
        p_norm = max(0.0, min(1.0, self._progress))
        collapsed_fade = max(0.0, min(1.0, 1.0 - (p_norm / 0.45)))
        if collapsed_fade <= 0.01:
            return

        dot_x = ear_pad + 14.0 * sc
        dot_y = h * 0.5
        dot_col = QColor(vis.dot_color)
        alpha = vis.dot_alpha
        dot_r = (4.0 * sc) * (1.0 + 0.32 * math.sin(math.pi * self._trans_pulse))

        if vis.anim_mode == "pulse":
            pulse = 0.5 + 0.5 * math.sin(now * 4.2)
            alpha = 0.55 + 0.45 * pulse
            dot_r = ((3.6 + 1.1 * pulse) * sc) * (1.0 + 0.28 * math.sin(math.pi * self._trans_pulse))
        elif vis.anim_mode == "shimmer":
            shimmer = 0.5 + 0.5 * math.sin(now * 7.0)
            dot_col = QColor("#7dd3fc") if shimmer > 0.45 else QColor(vis.dot_color)
            alpha = 0.70 + 0.30 * shimmer
        elif vis.anim_mode == "error":
            alpha = 1.0 if int(now * 4) % 2 == 0 else 0.55

        if self._trans_pulse > 0.02:
            rip_r = dot_r * (1.2 + 2.4 * (1.0 - self._trans_pulse))
            rip_col = QColor(dot_col)
            rip_col.setAlpha(int(140 * self._trans_pulse))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(rip_col, 1.3 * sc))
            p.drawEllipse(QPointF(dot_x, dot_y), rip_r, rip_r)

        if vis.anim_mode != "muted":
            halo = QColor(dot_col)
            halo.setAlpha(int(90 * alpha * collapsed_fade))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(dot_x, dot_y), dot_r * 1.7, dot_r * 1.7)

        core = QColor(dot_col)
        core.setAlpha(int(255 * alpha * collapsed_fade))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(core)
        p.drawEllipse(QPointF(dot_x, dot_y), dot_r, dot_r)

        if vis.anim_mode == "muted":
            slash_r = dot_r * 1.25
            p.setPen(QPen(QColor(pal.text_dim), 1.5 * sc, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(dot_x - slash_r, dot_y + slash_r), QPointF(dot_x + slash_r, dot_y - slash_r))

        show_bars = (not self._muted) and (vis.anim_mode == "pulse")
        bx0 = w - ear_pad - 12.0 * sc
        if show_bars:
            bar_col = QColor(vis.bar_color)
            bar_col.setAlpha(int(235 * collapsed_fade))
            p.setBrush(bar_col)
            p.setPen(Qt.PenStyle.NoPen)

            n_bars = len(self._bar_levels)
            bar_w = 2.4 * sc
            bar_gap = 2.2 * sc
            total_bw = n_bars * bar_w + (n_bars - 1) * bar_gap
            bx0 = w - ear_pad - 12.0 * sc - total_bw
            max_bh = 15.0 * sc
            for i, lv in enumerate(self._bar_levels):
                bh = max(3.0 * sc, max_bh * max(0.16, min(1.0, float(lv))))
                bx = bx0 + i * (bar_w + bar_gap)
                by = (h * 0.5) - bh * 0.5 - (3.0 * sc * (1.0 - collapsed_fade))
                p.drawRoundedRect(QRectF(bx, by, bar_w, bh), bar_w * 0.5, bar_w * 0.5)

        text_left = dot_x + 11.0 * sc
        text_right = (bx0 - 8.0 * sc) if show_bars else (w - ear_pad - 14.0 * sc)
        text_w = max(20.0 * sc, text_right - text_left)
        y_shift = -4.0 * sc * (1.0 - collapsed_fade)
        text_rect = QRectF(text_left, y_shift, text_w, h)

        spoken = ""
        if vis.anim_mode == "viseme":
            cand = self._speech_text or (
                self._transcript if (self._transcript and not self._transcript.lower().startswith("you:")) else ""
            )
            spoken = cand.strip()

        if spoken:
            font = QFont("Montserrat", max(7, round(8.2 * sc)), QFont.Weight.DemiBold)
            p.setFont(font)
            col = QColor(vis.dot_color)
            col.setAlpha(int(255 * collapsed_fade))
            p.setPen(col)
            elided = p.fontMetrics().elidedText(spoken, Qt.TextElideMode.ElideLeft, int(text_w))
            p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
        elif self._active_timer is not None and self._active_timer.get("ends_at", 0.0) > time.monotonic():
            rem_s = max(0, int(round(self._active_timer["ends_at"] - time.monotonic())))
            mm, ss = divmod(rem_s, 60)
            lbl = str(self._active_timer.get("label") or "Timer")[:12]
            pill_txt = f"{lbl}  {mm:02d}:{ss:02d}"
            font = QFont("Montserrat", max(7, round(8.2 * sc)), QFont.Weight.Bold)
            p.setFont(font)
            col = QColor(pal.accent)
            col.setAlpha(int(255 * collapsed_fade))
            p.setPen(col)
            p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, pill_txt)
        elif self._clock_overlay_until > time.monotonic():
            tm_txt = datetime.now().strftime("%I:%M %p").lstrip("0")
            font = QFont("Montserrat", max(7, round(8.4 * sc)), QFont.Weight.Bold)
            p.setFont(font)
            col = QColor(pal.text)
            col.setAlpha(int(255 * collapsed_fade))
            p.setPen(col)
            p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, tm_txt)
        else:
            font = keena_font(max(7, round(8.0 * sc)), True, 1.3)
            p.setFont(font)
            if vis.anim_mode in ("dim", "muted"):
                txt_col = QColor(pal.text_dim)
            elif vis.anim_mode == "idle":
                txt_col = QColor(pal.text)
            else:
                txt_col = QColor(vis.dot_color)
            txt_col.setAlpha(int(255 * collapsed_fade))
            p.setPen(txt_col)
            title_rect = text_rect if show_bars else QRectF(ear_pad + 18.0 * sc, y_shift, w - 2.0 * (ear_pad + 18.0 * sc), h)
            p.drawText(title_rect, Qt.AlignmentFlag.AlignCenter, self._assistant_name)
