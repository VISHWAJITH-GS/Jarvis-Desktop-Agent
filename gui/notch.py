"""
gui/notch.py — macOS Notch minimized interface for JARVIS (PyQt6).

Hard invariants:
- Created and mutated ONLY on the Qt main thread.
- Never steals focus (WA_ShowWithoutActivating + WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW).
- Excluded from screen capture on Windows (WDA_EXCLUDEFROMCAPTURE = 0x11).
- No OpenGL, no new dependencies, no blocking work in paint or hover handlers.
- Lazy-imported only when `mini_style != "orb"`.
- Pages are built lazily on first open and hidden from dots when empty.
"""

from __future__ import annotations

import math
import os
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional, Tuple

from PyQt6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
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
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from gui.base import get_uicon, keena_font, qcol
from gui.theme import C


class _RingGauge(QWidget):
    """Lightweight QPainter circular progress card matching notch System & Timer visuals."""

    def __init__(self, label: str, initial: str = "--%", scale: float = 1.0, compact: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._label = label
        self._center_text = initial
        self._fraction = 0.0
        self._scale = max(0.5, float(scale))
        self._compact = compact
        self._accent_override: Optional[str] = None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def set_value(
        self,
        fraction: float,
        center_text: str,
        label: Optional[str] = None,
        accent: Optional[str] = None,
    ) -> None:
        self._fraction = max(0.0, min(1.0, float(fraction)))
        self._center_text = str(center_text)
        if label is not None:
            self._label = str(label)
        self._accent_override = accent
        self.update()

    def text(self) -> str:
        return f"{self._label}\n{self._center_text}"

    def paintEvent(self, event) -> None:
        w, h = float(self.width()), float(self.height())
        if w <= 4 or h <= 4:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            sc = self._scale

            if not self._compact:
                p.setBrush(QColor(255, 255, 255, 13))
                p.setPen(QPen(QColor(255, 255, 255, 24), 1.0))
                p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 8.0 * sc, 8.0 * sc)

            label_h = 13.0 * sc if (self._label and not self._compact) else 0.0
            avail = min(w - 10.0 * sc, h - label_h - 6.0 * sc)
            diameter = max(18.0 * sc, avail)
            cx = w * 0.5
            cy = (h - label_h) * 0.5
            arc_r = diameter * 0.5
            arc_rect = QRectF(cx - arc_r, cy - arc_r, diameter, diameter)

            stroke = max(2.2, 3.0 * sc)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 28), stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawEllipse(arc_rect)

            if self._fraction > 0.005:
                col_hex = self._accent_override or getattr(C, "PRI", "#ff1744")
                arc_col = QColor(col_hex)
                p.setPen(QPen(arc_col, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                span_deg = -int(round(self._fraction * 360.0 * 16.0))
                p.drawArc(arc_rect, 90 * 16, span_deg)

            p.setPen(QColor(getattr(C, "TEXT", "#f4f4f5")))
            p.setFont(QFont("Montserrat", max(6, round((7.2 if not self._compact else 7.6) * sc)), QFont.Weight.Bold))
            p.drawText(arc_rect, Qt.AlignmentFlag.AlignCenter, self._center_text)

            if label_h > 0:
                p.setPen(QColor(getattr(C, "TEXT_DIM", "#a1a1aa")))
                p.setFont(QFont("Montserrat", max(5, round(6.5 * sc)), QFont.Weight.Bold))
                lbl_rect = QRectF(2.0, h - label_h - 2.0 * sc, w - 4.0, label_h)
                p.drawText(lbl_rect, Qt.AlignmentFlag.AlignCenter, self._label)
        finally:
            if p.isActive():
                p.end()


# ── Constants ────────────────────────────────────────────────────────────────

COLLAPSED_W = 180
SPEAKING_COLLAPSED_W = 320
COLLAPSED_H = 30
PEEK_W = 380
PEEK_H = 110
CONFIRM_H = 132

EXPAND_ANIM_MS = 320
COLLAPSE_ANIM_MS = 280
WIDTH_ANIM_MS = 240
COLOR_ANIM_MS = 240
PULSE_ANIM_MS = 420
LEAVE_DEBOUNCE_MS = 400
PROACTIVE_IDLE_MS = 4000

# Windows API constants
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_WDA_EXCLUDEFROMCAPTURE = 0x00000011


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
        green = (getattr(C, "GREEN", "#00ffaa") or "#00ffaa").strip()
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
) -> Tuple[int, int, int, int]:
    """Pure geometry calculator returning (x, y, w, h) flush at top-center."""
    sx, sy, sw, _sh = screen_rect
    sc = max(0.5, float(scale or 1.0))
    t = max(0.0, float(progress))

    cw = round((collapsed_w if collapsed_w is not None else COLLAPSED_W) * sc)
    ch = round(COLLAPSED_H * sc)
    pw = round(PEEK_W * sc)
    ph = round((expanded_h if expanded_h is not None else PEEK_H) * sc)

    w = max(round(120 * sc), round(cw + (pw - cw) * t))
    h = max(round(24 * sc), round(ch + (ph - ch) * t))

    x = int(sx + (sw - w) // 2)
    y = int(sy)
    return (x, y, w, h)


def _apply_win32_window_policies(hwnd: int) -> None:
    """Apply WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW and WDA_EXCLUDEFROMCAPTURE on Windows."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        get_long = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
        set_long = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
        ex_style = get_long(hwnd, _GWL_EXSTYLE)
        desired = ex_style | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW
        if desired != ex_style:
            set_long(hwnd, _GWL_EXSTYLE, desired)
    except Exception:
        pass
    try:
        import ctypes

        ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, _WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass


def _parse_track_artist(raw_title: str) -> tuple[str, str]:
    """Split 'Artist - Track' cleanly for music display."""
    txt = str(raw_title or "").strip()
    if not txt or txt.lower() in ("none / paused", "spotify", "spotify free", "spotify premium"):
        return ("", "")
    if " - " in txt:
        a, b = txt.split(" - ", 1)
        return (b.strip(), a.strip())
    return (txt, "")


# ── Notch Widget ─────────────────────────────────────────────────────────────


class NotchWidget(QWidget):
    """Top-center macOS-style Notch for minimized JARVIS.

    Must only be created and mutated on the Qt main thread.
    """

    restore_requested = pyqtSignal()
    mute_toggled = pyqtSignal()
    sleep_wake_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    confirm_answered = pyqtSignal(bool)
    worker_approval_answered = pyqtSignal(str, bool)  # (task_id, approved)
    _page_data_sig = pyqtSignal(object)
    _note_saved_sig = pyqtSignal(str)
    _undo_done_sig = pyqtSignal(str)

    PAGE_ORDER = ("status", "music", "timers", "system", "notes")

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
        self._trans_dir = 1.0  # 1.0 = expanding, -1.0 = shrinking
        _init_col = QColor(state_visual_spec(self._state, muted=self._muted).notch_color)
        self._cur_state_col = QColor(_init_col)
        self._from_state_col = QColor(_init_col)
        self._to_state_col = QColor(_init_col)
        self._expanded_target = False
        self._notch_active = False
        self._closed = False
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

        # Pages state (lazy-built on first open)
        self._current_page = "status"
        self._visible_pages: list[str] = ["status", "system", "notes"]
        self._page_widgets: dict[str, QWidget] = {}
        self._page_snapshots: dict[str, Any] = {
            "music": {"playing": False, "track": "", "artist": ""},
            "timers": {"active": [], "stopwatch": None},
            "system": {"cpu": 0.0, "mem": 0.0, "bat": None},
            "engine": "gemini_live",
            "can_undo": False,
        }
        self._drag_origin: Optional[QPoint] = None
        self._swiped = False

        # Audio / lip-sync radar state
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

        # Smooth collapsed width animation (180 <-> 320 when speaking)
        self._width_anim = QVariantAnimation(self)
        self._width_anim.setDuration(WIDTH_ANIM_MS)
        self._width_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._width_anim.valueChanged.connect(self._on_width_anim_value)
        self._width_anim.finished.connect(self._on_width_anim_finished)

        # Smooth state color interpolation
        self._color_anim = QVariantAnimation(self)
        self._color_anim.setDuration(COLOR_ANIM_MS)
        self._color_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._color_anim.valueChanged.connect(self._on_color_anim_value)

        # Subtle flare / shimmer pulse triggered on expand & collapse
        self._pulse_anim = QVariantAnimation(self)
        self._pulse_anim.setDuration(PULSE_ANIM_MS)
        self._pulse_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pulse_anim.valueChanged.connect(self._on_pulse_anim_value)

        # Mouse leave debounce
        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(LEAVE_DEBOUNCE_MS)
        self._leave_timer.timeout.connect(self._on_leave_timeout)

        # Proactive 4s auto-collapse
        self._proactive_timer = QTimer(self)
        self._proactive_timer.setSingleShot(True)
        self._proactive_timer.setInterval(PROACTIVE_IDLE_MS)
        self._proactive_timer.timeout.connect(self._on_proactive_timeout)

        # 60s confirm countdown
        self._confirm_timer = QTimer(self)
        self._confirm_timer.setInterval(1000)
        self._confirm_timer.timeout.connect(self._on_confirm_tick)

        # FX animation timer (60fps when pulsing/shimmering/speaking)
        self._fx_timer = QTimer(self)
        self._fx_timer.setInterval(16)
        self._fx_timer.timeout.connect(self._on_fx_tick)

        # Live refresh timer for expanded pages only (stopped when collapsed!)
        self._page_poll_timer = QTimer(self)
        self._page_poll_timer.setInterval(1500)
        self._page_poll_timer.timeout.connect(self._refresh_pages_async)

        self._note_clear_timer = QTimer(self)
        self._note_clear_timer.setSingleShot(True)
        self._note_clear_timer.setInterval(2000)
        self._note_clear_timer.timeout.connect(self._clear_note_status)

        self._screen_conn_screen = None
        self._pinned_screen = None
        self._win_handle_connected = False
        self._poll_inflight = False
        self._poll_thread: Optional[threading.Thread] = None

        self._page_data_sig.connect(self._on_page_data_ready)
        self._note_saved_sig.connect(self._on_note_saved)
        self._undo_done_sig.connect(self._on_undo_done)

        self._build_peek_ui()
        self._apply_geometry()
        self._sync_peek_visibility()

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

    # ── UI Builders (Status + Proactive + Lazy Pages) ────────────────────────

    def _build_peek_ui(self) -> None:
        sc = self._scale
        self._content_root = QWidget(self)
        self._content_root.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._content_root.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._content_opacity = QGraphicsOpacityEffect(self._content_root)
        self._content_opacity.setOpacity(0.0)
        self._content_root.setGraphicsEffect(self._content_opacity)

        root = QVBoxLayout(self._content_root)
        root.setContentsMargins(round(14 * sc), round(7 * sc), round(14 * sc), round(6 * sc))
        root.setSpacing(round(3 * sc))

        self._stack = QStackedWidget(self._content_root)
        self._stack.setStyleSheet("background: transparent;")
        root.addWidget(self._stack, stretch=1)

        # Stack 0: Status page (always present)
        self._status_page = self._build_status_page()
        self._page_widgets["status"] = self._status_page
        self._stack.addWidget(self._status_page)

        # Stack 1: Dedicated Proactive Overlay View
        self._proactive_page = self._build_proactive_page()
        self._stack.addWidget(self._proactive_page)

        # Bottom page dock strip
        self._dots_row = QWidget(self._content_root)
        self._dots_row.setFixedHeight(round(13 * sc))
        self._dots_row.setStyleSheet("background: transparent;")
        self._dots_lay = QHBoxLayout(self._dots_row)
        self._dots_lay.setContentsMargins(0, 0, 0, 0)
        self._dots_lay.setSpacing(round(4 * sc))
        self._dots_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self._dots_row)

        self._rebuild_page_dots()
        self._restyle_buttons()

    def _btn_style(self, active: bool = False, danger: bool = False) -> str:
        if danger:
            return (
                f"QPushButton {{ background: rgba(255, 23, 68, 0.14); color: {C.MUTED_C}; "
                f"border: 1px solid rgba(255, 23, 68, 0.45); border-radius: 6px; padding: 2px 7px; }}"
                f"QPushButton:hover {{ background: rgba(255, 23, 68, 0.28); color: #ffffff; }}"
            )
        if active:
            return (
                f"QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI}; "
                f"border: 1px solid {C.PRI}; border-radius: 6px; padding: 2px 7px; }}"
                f"QPushButton:hover {{ background: rgba(255, 255, 255, 0.14); color: #ffffff; }}"
            )
        return (
            f"QPushButton {{ background: rgba(255, 255, 255, 0.06); color: {C.TEXT}; "
            f"border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 6px; padding: 2px 7px; }}"
            f"QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; color: #ffffff; }}"
        )

    def _build_status_page(self) -> QWidget:
        sc = self._scale
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(round(4 * sc))

        # Top row: state label + status chips (battery, learning dot, engine, undo)
        hdr = QHBoxLayout()
        hdr.setContentsMargins(round(14 * sc), 0, 0, 0)
        hdr.setSpacing(round(4 * sc))

        self._state_lbl = QLabel("Listening")
        self._state_lbl.setFont(keena_font(max(7, round(8.5 * sc)), True, 0.8))
        self._state_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(self._state_lbl, stretch=1)

        self._bat_chip = QLabel("")
        self._bat_chip.setFont(QFont("Montserrat", max(6, round(6.5 * sc)), QFont.Weight.Bold))
        self._bat_chip.setStyleSheet(
            f"color: {C.GREEN}; background: rgba(255, 255, 255, 0.06); "
            f"border: 1px solid rgba(255, 255, 255, 0.10); border-radius: 5px; padding: 1px 5px;"
        )
        self._bat_chip.hide()
        hdr.addWidget(self._bat_chip)

        self._learning_chip = QLabel("● REC")
        self._learning_chip.setFont(QFont("Montserrat", max(6, round(6.5 * sc)), QFont.Weight.Bold))
        self._learning_chip.setStyleSheet(
            "color: #ff3344; background: rgba(255, 51, 68, 0.14); "
            "border: 1px solid rgba(255, 51, 68, 0.5); border-radius: 5px; padding: 1px 5px;"
        )
        self._learning_chip.hide()
        hdr.addWidget(self._learning_chip)

        self._engine_chip = QLabel("GEMINI")
        self._engine_chip.setFont(QFont("Montserrat", max(6, round(6.5 * sc)), QFont.Weight.Bold))
        self._engine_chip.setStyleSheet(
            f"color: {C.TEXT_DIM}; background: rgba(255, 255, 255, 0.05); "
            f"border: 1px solid rgba(255, 255, 255, 0.09); border-radius: 5px; padding: 1px 5px;"
        )
        hdr.addWidget(self._engine_chip)

        self._btn_undo = QPushButton("UNDO")
        self._btn_undo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_undo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_undo.setFixedHeight(round(17 * sc))
        self._btn_undo.setFont(QFont("Montserrat", max(6, round(6.5 * sc)), QFont.Weight.Bold))
        self._btn_undo.clicked.connect(self._on_undo_clicked)
        self._btn_undo.hide()
        hdr.addWidget(self._btn_undo)

        lay.addLayout(hdr)

        # Middle: elevated dark card holding latest transcript line
        self._transcript_card = QFrame()
        self._transcript_card.setStyleSheet(
            "QFrame { background: rgba(255, 255, 255, 0.045); "
            "border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 7px; }"
        )
        tc_lay = QVBoxLayout(self._transcript_card)
        tc_lay.setContentsMargins(round(8 * sc), round(3 * sc), round(8 * sc), round(3 * sc))
        tc_lay.setSpacing(0)

        self._transcript_lbl = QLabel("Ready")
        self._transcript_lbl.setFont(QFont("Montserrat", max(7, round(8.2 * sc))))
        self._transcript_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        self._transcript_lbl.setWordWrap(True)
        self._transcript_lbl.setMaximumHeight(round(30 * sc))
        tc_lay.addWidget(self._transcript_lbl)
        lay.addWidget(self._transcript_card, stretch=1)

        # Bottom quick buttons: mute/unmute, sleep/wake, stop, open full HUD
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(round(5 * sc))

        def _mk_btn(text: str, tip: str, icon_name: str = "") -> QPushButton:
            b = QPushButton(text)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            b.setFixedHeight(round(22 * sc))
            b.setFont(QFont("Montserrat", max(7, round(7.2 * sc)), QFont.Weight.Bold))
            if icon_name:
                b.setIcon(get_uicon(icon_name, color=C.PRI, size=max(9, round(10.5 * sc))))
                b.setIconSize(QSize(max(9, round(10.5 * sc)), max(9, round(10.5 * sc))))
            row.addWidget(b)
            return b

        self._btn_mute = _mk_btn("MIC", "Mute / Unmute microphone", "circle-microphone")
        self._btn_mute.clicked.connect(self.mute_toggled.emit)

        self._btn_sleep = _mk_btn("SLEEP", "Sleep / Wake assistant")
        self._btn_sleep.clicked.connect(self.sleep_wake_requested.emit)

        self._btn_stop = _mk_btn("STOP", "Stop / Interrupt")
        self._btn_stop.clicked.connect(self.stop_requested.emit)

        self._btn_open = _mk_btn("HUD", "Open full JARVIS HUD")
        self._btn_open.clicked.connect(self.restore_requested.emit)

        lay.addLayout(row)
        return w

    def _build_proactive_page(self) -> QWidget:
        sc = self._scale
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(round(4 * sc))

        hdr = QHBoxLayout()
        hdr.setContentsMargins(round(14 * sc), 0, 0, 0)
        self._pro_title_lbl = QLabel("ALERT")
        self._pro_title_lbl.setFont(keena_font(max(7, round(8.5 * sc)), True, 0.8))
        self._pro_title_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(self._pro_title_lbl, stretch=1)

        self._badge_lbl = QLabel("")
        self._badge_lbl.setFont(QFont("Montserrat", max(7, round(8 * sc)), QFont.Weight.Bold))
        self._badge_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._badge_lbl.hide()
        hdr.addWidget(self._badge_lbl)
        lay.addLayout(hdr)

        self._pro_body_card = QFrame()
        self._pro_body_card.setStyleSheet(
            f"QFrame {{ background: rgba(255, 255, 255, 0.05); "
            f"border: 1px solid rgba(255, 255, 255, 0.09); "
            f"border-left: 3px solid {C.PRI}; border-radius: 7px; }}"
        )
        pro_c_lay = QVBoxLayout(self._pro_body_card)
        pro_c_lay.setContentsMargins(round(8 * sc), round(4 * sc), round(8 * sc), round(4 * sc))
        pro_c_lay.setSpacing(0)

        self._pro_body_lbl = QLabel("")
        self._pro_body_lbl.setFont(QFont("Montserrat", max(7, round(8.3 * sc))))
        self._pro_body_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        self._pro_body_lbl.setWordWrap(True)
        self._pro_body_lbl.setMaximumHeight(round(40 * sc))
        pro_c_lay.addWidget(self._pro_body_lbl)
        lay.addWidget(self._pro_body_card, stretch=1)

        self._pro_btns_row = QHBoxLayout()
        self._pro_btns_row.setSpacing(round(6 * sc))

        def _pbtn(txt: str) -> QPushButton:
            b = QPushButton(txt)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(round(24 * sc))
            b.setFont(QFont("Montserrat", max(7, round(7.8 * sc)), QFont.Weight.Bold))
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

    # ── Lazy Page Builders (built only when first opened) ────────────────────

    def _ensure_page_widget(self, page_id: str) -> QWidget:
        if page_id in self._page_widgets:
            return self._page_widgets[page_id]

        if page_id == "music":
            w = self._build_music_page()
        elif page_id == "timers":
            w = self._build_timers_page()
        elif page_id == "system":
            w = self._build_system_page()
        elif page_id == "notes":
            w = self._build_notes_page()
        else:
            return self._status_page

        self._page_widgets[page_id] = w
        self._stack.addWidget(w)
        return w

    def _build_music_page(self) -> QWidget:
        sc = self._scale
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(round(4 * sc))

        hdr = QLabel("♫  NOW PLAYING")
        hdr.setContentsMargins(round(14 * sc), 0, 0, 0)
        hdr.setFont(keena_font(max(7, round(8 * sc)), True, 0.8))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)

        card = QFrame()
        card.setStyleSheet(
            "QFrame { background: rgba(255, 255, 255, 0.045); "
            "border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 7px; }"
        )
        cl = QVBoxLayout(card)
        cl.setContentsMargins(round(8 * sc), round(3 * sc), round(8 * sc), round(3 * sc))
        cl.setSpacing(round(1 * sc))

        self._music_track_lbl = QLabel("No music playing")
        self._music_track_lbl.setFont(QFont("Montserrat", max(8, round(8.6 * sc)), QFont.Weight.Bold))
        self._music_track_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        cl.addWidget(self._music_track_lbl)

        self._music_artist_lbl = QLabel("")
        self._music_artist_lbl.setFont(QFont("Montserrat", max(6, round(7.4 * sc))))
        self._music_artist_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        cl.addWidget(self._music_artist_lbl)
        lay.addWidget(card, stretch=1)

        row = QHBoxLayout()
        row.setSpacing(round(4 * sc))

        def _mbtn(lbl: str, action: str) -> QPushButton:
            b = QPushButton(lbl)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFixedHeight(round(21 * sc))
            b.setFont(QFont("Montserrat", max(7, round(7.5 * sc)), QFont.Weight.Bold))
            b.setStyleSheet(self._btn_style())
            b.clicked.connect(lambda _=False, act=action: self._run_media_action(act))
            row.addWidget(b)
            return b

        self._btn_prev = _mbtn("⏮", "previous")
        self._btn_playpause = _mbtn("⏯", "toggle_play")
        self._btn_next = _mbtn("⏭", "next")
        self._btn_vdown = _mbtn("VOL-", "volume_down")
        self._btn_vup = _mbtn("VOL+", "volume_up")
        lay.addLayout(row)
        return w

    def _build_timers_page(self) -> QWidget:
        sc = self._scale
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(round(4 * sc))

        hdr = QLabel("⏱  TIMERS & STOPWATCH")
        hdr.setContentsMargins(round(14 * sc), 0, 0, 0)
        hdr.setFont(keena_font(max(7, round(8 * sc)), True, 0.8))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)

        self._timers_list_lay = QVBoxLayout()
        self._timers_list_lay.setSpacing(round(4 * sc))
        lay.addLayout(self._timers_list_lay, stretch=1)
        return w

    def _build_system_page(self) -> QWidget:
        sc = self._scale
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(round(4 * sc))

        hdr = QLabel("◈  SYSTEM")
        hdr.setContentsMargins(round(14 * sc), 0, 0, 0)
        hdr.setFont(keena_font(max(7, round(8 * sc)), True, 0.8))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        lay.addWidget(hdr)

        row = QHBoxLayout()
        row.setSpacing(round(7 * sc))
        self._sys_cpu_lbl = _RingGauge("CPU", "--%", scale=sc)
        self._sys_ram_lbl = _RingGauge("RAM", "--%", scale=sc)
        self._sys_bat_lbl = _RingGauge("BAT", "--", scale=sc)
        for gauge in (self._sys_cpu_lbl, self._sys_ram_lbl, self._sys_bat_lbl):
            row.addWidget(gauge, stretch=1)
        lay.addLayout(row, stretch=1)
        return w

    def _build_notes_page(self) -> QWidget:
        sc = self._scale
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(round(4 * sc))

        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(round(14 * sc), 0, 0, 0)
        hdr = QLabel("✎  NOTES")
        hdr.setFont(keena_font(max(7, round(8 * sc)), True, 0.8))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr_row.addWidget(hdr, stretch=1)

        self._note_status_lbl = QLabel("")
        self._note_status_lbl.setFont(QFont("Montserrat", max(6, round(7 * sc))))
        self._note_status_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent;")
        hdr_row.addWidget(self._note_status_lbl)
        lay.addLayout(hdr_row)

        self._note_input = QLineEdit()
        self._note_input.setPlaceholderText("Capture a quick note…")
        self._note_input.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._note_input.setFixedHeight(round(26 * sc))
        self._note_input.setFont(QFont("Montserrat", max(7, round(8.3 * sc))))
        self._note_input.setStyleSheet(
            f"QLineEdit {{ background: rgba(255,255,255,0.055); color: {C.TEXT}; "
            f"border: 1px solid rgba(255,255,255,0.10); border-left: 3px solid {C.PRI}; "
            f"border-radius: 6px; padding: 2px 8px; }}"
        )
        lay.addWidget(self._note_input)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(round(6 * sc))

        self._btn_note_paste = QPushButton("PASTE")
        self._btn_note_paste.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_note_paste.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_note_paste.setFixedHeight(round(21 * sc))
        self._btn_note_paste.setFont(QFont("Montserrat", max(7, round(7.2 * sc)), QFont.Weight.Bold))
        self._btn_note_paste.setStyleSheet(self._btn_style())
        self._btn_note_paste.clicked.connect(self._on_note_paste)
        btn_row.addWidget(self._btn_note_paste)

        self._btn_note_save = QPushButton("SAVE NOTE")
        self._btn_note_save.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_note_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_note_save.setFixedHeight(round(21 * sc))
        self._btn_note_save.setFont(QFont("Montserrat", max(7, round(7.2 * sc)), QFont.Weight.Bold))
        self._btn_note_save.setStyleSheet(self._btn_style(active=True))
        self._btn_note_save.clicked.connect(self._on_note_save)
        btn_row.addWidget(self._btn_note_save, stretch=1)
        lay.addLayout(btn_row)
        return w

    # ── Page Navigation & Dots ───────────────────────────────────────────────

    def _rebuild_page_dots(self) -> None:
        while self._dots_lay.count():
            item = self._dots_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        show_dots = len(self._visible_pages) > 1 and self._proactive_mode is None
        self._dots_row.setVisible(show_dots)
        if not show_dots:
            return

        sc = self._scale
        glyphs = {
            "status": "●",
            "music": "♫",
            "timers": "⏱",
            "system": "◈",
            "notes": "✎",
        }
        for pid in self._visible_pages:
            active = pid == self._current_page
            dot = QPushButton(glyphs.get(pid, "●"))
            dot.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            dot.setCursor(Qt.CursorShape.PointingHandCursor)
            dot.setToolTip(pid.title())
            dot.setFixedSize(round((20 if active else 14) * sc), round(12 * sc))
            dot.setFont(QFont("Montserrat", max(6, round(7.0 * sc)), QFont.Weight.Bold if active else QFont.Weight.Normal))
            if active:
                dot.setStyleSheet(
                    f"QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI}; "
                    f"border: 1px solid rgba(255, 255, 255, 0.22); border-radius: 5px; padding: 0; }}"
                )
            else:
                dot.setStyleSheet(
                    f"QPushButton {{ background: transparent; border: none; padding: 0; "
                    f"color: {C.TEXT_DIM}; }}"
                    f"QPushButton:hover {{ color: {C.TEXT}; }}"
                )
            dot.clicked.connect(lambda _=False, p_id=pid: self.set_page(p_id))
            self._dots_lay.addWidget(dot)

    def set_page(self, page_id: str) -> None:
        if page_id not in self._visible_pages:
            page_id = "status"
        self._current_page = page_id
        if self._proactive_mode is None:
            w = self._ensure_page_widget(page_id)
            self._stack.setCurrentWidget(w)
            self._apply_page_snapshot(page_id)
        self._rebuild_page_dots()

    def _step_page(self, delta: int) -> None:
        if self._proactive_mode is not None or len(self._visible_pages) <= 1:
            return
        try:
            idx = self._visible_pages.index(self._current_page)
        except ValueError:
            idx = 0
        nxt = self._visible_pages[(idx + delta) % len(self._visible_pages)]
        self.set_page(nxt)

    def _apply_page_snapshot(self, page_id: str) -> None:
        snap = self._page_snapshots
        if page_id == "music" and "music" in self._page_widgets:
            m = snap["music"]
            self._music_track_lbl.setText(m.get("track") or "No music playing")
            self._music_artist_lbl.setText(m.get("artist") or m.get("source") or "")
        elif page_id == "timers" and "timers" in self._page_widgets:
            self._render_timers_page(snap["timers"])
        elif page_id == "system" and "system" in self._page_widgets:
            s = snap["system"]
            cpu = max(0.0, min(100.0, float(s.get("cpu", 0.0))))
            mem = max(0.0, min(100.0, float(s.get("mem", 0.0))))
            bat = s.get("bat")
            self._sys_cpu_lbl.set_value(
                cpu / 100.0,
                f"{cpu:.0f}%",
                label="CPU",
                accent="#ff3344" if cpu >= 85.0 else C.PRI,
            )
            self._sys_ram_lbl.set_value(
                mem / 100.0,
                f"{mem:.0f}%",
                label="RAM",
                accent="#ff3344" if mem >= 85.0 else C.ACC,
            )
            if bat is not None:
                bat_v = max(0.0, min(100.0, float(bat)))
                self._sys_bat_lbl.set_value(
                    bat_v / 100.0,
                    f"{bat_v:.0f}%",
                    label="BAT",
                    accent=C.GREEN if bat_v >= 25.0 else "#ff3344",
                )
            else:
                self._sys_bat_lbl.set_value(1.0, "AC", label="BAT", accent=C.GREEN)

    def _render_timers_page(self, tdata: dict) -> None:
        sc = self._scale
        while self._timers_list_lay.count():
            item = self._timers_list_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        rows_shown = 0
        for t in (tdata.get("active") or [])[:2]:
            rem = max(0, int(round(float(t.get("remaining_sec", 0)))))
            dur = max(rem, int(round(float(t.get("duration_sec") or t.get("total_sec") or max(1, rem)))))
            mm, ss = divmod(rem, 60)
            card = QFrame()
            card.setStyleSheet(
                "QFrame { background: rgba(255, 255, 255, 0.045); "
                "border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 7px; }"
            )
            rl = QHBoxLayout(card)
            rl.setContentsMargins(round(6 * sc), round(3 * sc), round(6 * sc), round(3 * sc))
            rl.setSpacing(round(6 * sc))

            if rows_shown == 0:
                ring = _RingGauge("", f"{mm:02d}:{ss:02d}", scale=sc, compact=True)
                ring.setFixedSize(round(36 * sc), round(36 * sc))
                ring.set_value(rem / max(1, dur), f"{mm:02d}:{ss:02d}", label="", accent=C.PRI)
                rl.addWidget(ring)
                lbl = QLabel(str(t.get("label", "Timer"))[:22])
            else:
                lbl = QLabel(f"{str(t.get('label', 'Timer'))[:18]}  {mm:02d}:{ss:02d}")
            lbl.setFont(QFont("Montserrat", max(7, round(8.3 * sc)), QFont.Weight.Bold))
            lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
            rl.addWidget(lbl, stretch=1)

            cbtn = QPushButton("CANCEL")
            cbtn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            cbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            cbtn.setFixedHeight(round(20 * sc))
            cbtn.setFont(QFont("Montserrat", max(6, round(7 * sc)), QFont.Weight.Bold))
            cbtn.setStyleSheet(self._btn_style(danger=True))
            tid = str(t.get("id", ""))
            cbtn.clicked.connect(lambda _=False, _id=tid: self._cancel_timer(_id))
            rl.addWidget(cbtn)
            self._timers_list_lay.addWidget(card)
            rows_shown += 1

        sw = tdata.get("stopwatch")
        if sw and sw.get("state") in ("running", "stopped"):
            card = QFrame()
            card.setStyleSheet(
                "QFrame { background: rgba(255, 255, 255, 0.045); "
                "border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 7px; }"
            )
            rl = QHBoxLayout(card)
            rl.setContentsMargins(round(8 * sc), round(3 * sc), round(6 * sc), round(3 * sc))
            rl.setSpacing(round(6 * sc))
            lbl = QLabel(f"Stopwatch  {sw.get('formatted', '00:00.00')}")
            lbl.setFont(QFont("Montserrat", max(7, round(8.3 * sc)), QFont.Weight.Bold))
            lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
            rl.addWidget(lbl, stretch=1)
            act = "stop" if sw.get("state") == "running" else "reset"
            sbtn = QPushButton("STOP" if act == "stop" else "RESET")
            sbtn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            sbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            sbtn.setFixedHeight(round(20 * sc))
            sbtn.setFont(QFont("Montserrat", max(6, round(7 * sc)), QFont.Weight.Bold))
            sbtn.setStyleSheet(self._btn_style(danger=True))
            sbtn.clicked.connect(lambda _=False, _a=act: self._control_stopwatch(_a))
            rl.addWidget(sbtn)
            self._timers_list_lay.addWidget(card)
            rows_shown += 1

        if rows_shown == 0:
            empty = QLabel("No active timers")
            empty.setFont(QFont("Montserrat", max(7, round(8.5 * sc))))
            empty.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            self._timers_list_lay.addWidget(empty)

    # ── Background Non-Blocking Page & Status Refresh ────────────────────────

    def _refresh_pages_async(self) -> None:
        if self._poll_inflight or not self._notch_active or self._closed:
            return
        self._poll_inflight = True

        def _work():
            snap: dict[str, Any] = {}
            try:
                from memory.config_manager import get_active_engine
                snap["engine"] = get_active_engine()
            except Exception:
                snap["engine"] = "gemini_live"

            try:
                from core.undo import can_undo
                snap["can_undo"] = bool(can_undo())
            except Exception:
                snap["can_undo"] = False

            # Music check (Spotify / media)
            music_info = {"playing": False, "track": "", "artist": "", "source": ""}
            try:
                from actions.media_control import get_current_playing_media
                res = get_current_playing_media()
                title = str((res.data or {}).get("title") or "").strip()
                src = str((res.data or {}).get("source") or "").strip()
                if title and src != "None":
                    trk, art = _parse_track_artist(title)
                    music_info = {"playing": True, "track": trk or title, "artist": art, "source": src}
            except Exception:
                pass
            snap["music"] = music_info

            # Timers & stopwatch check
            timers_info: dict[str, Any] = {"active": [], "stopwatch": None}
            try:
                from actions import timers_stopwatch
                with timers_stopwatch._LOCK:
                    conn = timers_stopwatch._get_db()
                    now_ts = time.time()
                    rows = conn.execute(
                        "SELECT id, label, duration_sec, ends_at FROM timers WHERE status = 'running' AND ends_at > ? ORDER BY ends_at ASC LIMIT 4",
                        (now_ts,),
                    ).fetchall()
                    timers_info["active"] = [
                        {
                            "id": r["id"],
                            "label": r["label"],
                            "remaining_sec": max(0.0, float(r["ends_at"]) - now_ts),
                        }
                        for r in rows
                    ]
                    sw_row = conn.execute(
                        "SELECT label, state, start_mono, elapsed_accum FROM stopwatches WHERE state IN ('running', 'stopped') ORDER BY updated_iso DESC LIMIT 1"
                    ).fetchone()
                    if sw_row:
                        el = float(sw_row["elapsed_accum"] or 0.0)
                        if sw_row["state"] == "running" and sw_row["start_mono"]:
                            el += max(0.0, time.monotonic() - float(sw_row["start_mono"]))
                        mins = int(el // 60)
                        secs = int(el % 60)
                        cs = int((el - int(el)) * 100)
                        timers_info["stopwatch"] = {
                            "label": sw_row["label"],
                            "state": sw_row["state"],
                            "formatted": f"{mins:02d}:{secs:02d}.{cs:02d}",
                        }
            except Exception:
                pass
            snap["timers"] = timers_info

            # System vitals (CPU, RAM, Battery)
            sys_info = {"cpu": 0.0, "mem": 0.0, "bat": None}
            try:
                from gui.base import _metrics
                m = _metrics.snapshot()
                sys_info["cpu"] = float(m.get("cpu", 0.0))
                sys_info["mem"] = float(m.get("mem", 0.0))
            except Exception:
                pass
            try:
                import psutil
                bat = psutil.sensors_battery()
                if bat is not None:
                    sys_info["bat"] = float(bat.percent)
            except Exception:
                pass
            snap["system"] = sys_info

            if self._closed or not self._notch_active:
                return
            try:
                self._page_data_sig.emit(snap)
            except RuntimeError:
                pass

        t = threading.Thread(target=_work, daemon=True, name="notch-page-poll")
        self._poll_thread = t
        t.start()

    def _on_page_data_ready(self, snap: dict) -> None:
        self._poll_inflight = False
        if not isinstance(snap, dict):
            return
        self._page_snapshots.update(snap)

        eng = str(snap.get("engine") or "gemini_live").lower()
        self._engine_chip.setText("LOCAL" if "local" in eng or "ollama" in eng else "GEMINI")
        self._btn_undo.setVisible(bool(snap.get("can_undo", False)))
        self._learning_chip.setVisible(bool(self._learning_observing))

        bat = (snap.get("system") or {}).get("bat")
        if hasattr(self, "_bat_chip"):
            if bat is not None:
                self._bat_chip.setText(f"{float(bat):.0f}%")
                self._bat_chip.show()
            else:
                self._bat_chip.hide()

        vis_pages = ["status"]
        if (snap.get("music") or {}).get("playing"):
            vis_pages.append("music")
        t = snap.get("timers") or {}
        if (t.get("active")) or (t.get("stopwatch") and t["stopwatch"].get("state") in ("running", "stopped")):
            vis_pages.append("timers")
        vis_pages.extend(["system", "notes"])

        self._visible_pages = vis_pages
        if self._current_page not in vis_pages:
            self.set_page("status")
        else:
            self._apply_page_snapshot(self._current_page)
            self._rebuild_page_dots()

    # ── Page Actions (run off main thread) ───────────────────────────────────

    def _on_undo_clicked(self) -> None:
        def _work():
            try:
                from core.undo import undo_last
                msg = undo_last()
            except Exception as e:
                msg = f"Undo error: {e}"
            try:
                self._undo_done_sig.emit(str(msg))
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-undo").start()

    def _on_undo_done(self, msg: str) -> None:
        self.set_transcript(msg)
        self._refresh_pages_async()

    def _run_media_action(self, action: str) -> None:
        def _work():
            try:
                from actions.media_control import media_control
                if action == "toggle_play":
                    playing = bool((self._page_snapshots.get("music") or {}).get("playing"))
                    media_control({"action": "pause" if playing else "resume"})
                else:
                    media_control({"action": action})
            except Exception:
                pass
            self._refresh_pages_async()

        threading.Thread(target=_work, daemon=True, name="notch-media").start()

    def _cancel_timer(self, timer_id: str) -> None:
        def _work():
            try:
                from actions.timers_stopwatch import timer_cancel
                timer_cancel(timer_id, player=getattr(self._main_win, "facade", None))
            except Exception:
                pass
            self._refresh_pages_async()

        threading.Thread(target=_work, daemon=True, name="notch-timer-cancel").start()

    def _control_stopwatch(self, action: str) -> None:
        def _work():
            try:
                from actions.timers_stopwatch import stopwatch_reset, stopwatch_stop
                if action == "stop":
                    stopwatch_stop()
                else:
                    stopwatch_reset()
            except Exception:
                pass
            self._refresh_pages_async()

        threading.Thread(target=_work, daemon=True, name="notch-sw-ctrl").start()

    def _on_note_paste(self) -> None:
        try:
            cb = QApplication.clipboard()
            if cb:
                txt = (cb.text() or "").strip()
                if txt:
                    self._note_input.setText(txt[:200])
        except Exception:
            pass

    def _on_note_save(self) -> None:
        txt = (self._note_input.text() or "").strip()
        if not txt:
            return
        self._note_input.clear()

        def _work():
            try:
                from plugins.notes_manager import run as notes_run
                res = notes_run({"action": "add", "content": txt})
            except Exception as e:
                res = f"Error: {e}"
            try:
                self._note_saved_sig.emit(str(res))
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-note-save").start()

    def _on_note_saved(self, msg: str) -> None:
        if self._closed:
            return
        self._note_status_lbl.setText("Saved ✓")
        self.set_transcript(msg)
        self._note_clear_timer.start()

    def _clear_note_status(self) -> None:
        if not self._closed and hasattr(self, "_note_status_lbl"):
            self._note_status_lbl.setText("")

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
        if scr is None and self._main_win is not None:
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
        if not self._win_handle_connected and self._main_win is not None:
            try:
                wh = self._main_win.windowHandle()
                if wh is not None:
                    wh.screenChanged.connect(self._on_main_screen_changed)
                    self._win_handle_connected = True
            except Exception:
                pass

    def _on_main_screen_changed(self, screen=None) -> None:
        if screen is not None:
            self._pinned_screen = screen
        self._apply_geometry()

    def _target_collapsed_w(self) -> int:
        return SPEAKING_COLLAPSED_W if (self._state == "SPEAKING" and self._speech_text) else COLLAPSED_W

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

    def _apply_geometry(self, *_args) -> None:
        scr = self._target_screen()
        if scr is not None:
            self._wire_screen_signals(scr)
            g = scr.geometry()
            srect = (g.left(), g.top(), g.width(), g.height())
        else:
            srect = (0, 0, 1920, 1080)

        exp_h = CONFIRM_H if self._proactive_mode in ("confirm", "waiting_approval") else PEEK_H
        x, y, w, h = compute_notch_geometry(
            srect,
            self._progress,
            scale=self._scale,
            style=self._style,
            expanded_h=exp_h,
            collapsed_w=round(self._cur_collapsed_w),
        )
        self.setGeometry(x, y, w, h)
        if hasattr(self, "_content_root"):
            self._content_root.setGeometry(0, 0, w, h)

    def _sync_peek_visibility(self) -> None:
        p = self._progress
        show_peek = p >= 0.42
        if hasattr(self, "_content_root"):
            self._content_root.setVisible(show_peek)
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
        self._color_anim.stop()
        self._pulse_anim.stop()
        self._leave_timer.stop()
        self._proactive_timer.stop()
        self._confirm_timer.stop()
        self._fx_timer.stop()
        self._page_poll_timer.stop()
        self._note_clear_timer.stop()
        self._proactive_mode = None
        self._alert_queue.clear()
        self._progress = 0.0
        self._trans_pulse = 0.0
        self._expanded_target = False
        self.hide()

    def closeEvent(self, event) -> None:
        self._closed = True
        self.hide_notch()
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
        _apply_win32_window_policies(hwnd)

    # ── Expand / Collapse Animation ──────────────────────────────────────────

    def expand(self) -> None:
        self._leave_timer.stop()
        if not self._page_poll_timer.isActive() and self._proactive_mode is None:
            self._refresh_pages_async()
            self._page_poll_timer.start()
        if self._expanded_target and self._progress >= 0.99:
            return
        self._expanded_target = True
        self._anim.stop()
        self._anim.setDuration(EXPAND_ANIM_MS)
        curve = QEasingCurve(QEasingCurve.Type.OutBack)
        curve.setOvershoot(0.95)
        self._anim.setEasingCurve(curve)
        self._anim.setStartValue(float(self._progress))
        self._anim.setEndValue(1.0)
        self._anim.start()
        self._trigger_trans_pulse(expanding=True)

    def collapse(self, force: bool = False) -> None:
        if not force and self._proactive_mode in ("confirm", "waiting_approval"):
            return
        self._leave_timer.stop()
        self._page_poll_timer.stop()
        if not self._expanded_target and self._progress <= 0.01:
            return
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
        if self._notch_active or self.isVisible():
            self.expand()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._proactive_mode not in ("confirm", "waiting_approval"):
            self._leave_timer.start()
        super().leaveEvent(event)

    def _on_leave_timeout(self) -> None:
        if self._proactive_mode in ("confirm", "waiting_approval"):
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
        if self._progress >= 0.55 and self._proactive_mode is None and len(self._visible_pages) > 1:
            delta = event.angleDelta().x() or event.angleDelta().y()
            if delta > 0:
                self._step_page(-1)
            elif delta < 0:
                self._step_page(1)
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
            dx = event.position().toPoint().x() - self._drag_origin.x()
            if abs(dx) >= 32:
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
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, (QPushButton, QLineEdit)) and self._proactive_mode not in ("confirm", "waiting_approval"):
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
        self._refresh_header_and_buttons()
        self._update_fx_timer()
        self._animate_state_color()
        self._sync_collapsed_width(animate=True)
        self.update()

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self._refresh_header_and_buttons()
        self._update_fx_timer()
        self._animate_state_color()
        self.update()

    def set_awake(self, awake: bool) -> None:
        self._awake = bool(awake)
        self._restyle_buttons()

    def set_learning_observing(self, observing: bool) -> None:
        self._learning_observing = bool(observing)
        if hasattr(self, "_learning_chip"):
            self._learning_chip.setVisible(self._learning_observing)

    def set_transcript(self, text: str) -> None:
        clean = str(text or "").strip()
        if clean:
            self._transcript = clean
            if clean.lower().startswith("you:"):
                self._speech_text = ""
            else:
                self._speech_text = clean
            if hasattr(self, "_transcript_lbl"):
                self._transcript_lbl.setText(clean[:160])
            if self._state == "SPEAKING" and self._progress < 0.05:
                self._sync_collapsed_width(animate=True)
            self.update()

    def set_audio_level(self, level: float) -> None:
        try:
            raw = max(0.0, min(1.0, float(level)))
            lv = min(1.0, (raw ** 0.72) * 1.50) if raw > 0.0 else 0.0
        except (TypeError, ValueError):
            lv = 0.0
        if lv > self._audio_level:
            self._audio_level = lv
        if lv > 0.01 and self._notch_active and not self._fx_timer.isActive():
            self._fx_timer.start()

    def push_visemes(self, frames, hop: float, at: float) -> None:
        try:
            if not frames:
                return
            self._visemes = (list(frames), max(1e-3, float(hop)), float(at))
            if self._notch_active and not self._fx_timer.isActive():
                self._fx_timer.start()
        except Exception:
            pass

    # ── Proactive Queue & Handlers ───────────────────────────────────────────

    def _switch_to_status_view(self) -> None:
        w = self._ensure_page_widget(self._current_page)
        self._stack.setCurrentWidget(w)
        self._rebuild_page_dots()

    def _show_proactive_item(self, item: dict[str, Any]) -> None:
        mode = item["mode"]
        self._proactive_mode = mode
        self._proactive_timer.stop()
        self._leave_timer.stop()
        self._page_poll_timer.stop()
        self._confirm_timer.stop()

        self._btn_confirm.setVisible(mode == "confirm")
        self._btn_cancel.setVisible(mode == "confirm")
        self._btn_approve.setVisible(mode == "waiting_approval")
        self._btn_reject.setVisible(mode == "waiting_approval")
        self._btn_dismiss.setVisible(mode in ("alert", "task", "timer_finished"))

        if mode == "confirm":
            self._confirm_title = item.get("title", "CONFIRM ACTION")
            self._confirm_detail = item.get("detail", "")
            self._confirm_tier = str(item.get("tier", "MEDIUM")).upper()
            self._confirm_remaining = 60
            self._confirm_button_done = False
            hdr_txt = "⚠ CONFIRM (VOICE + BTN)" if "HIGH" in self._confirm_tier else "⚠ CONFIRM ACTION"
            self._pro_title_lbl.setText(hdr_txt)
            self._pro_title_lbl.setStyleSheet(f"color: {'#ff3344' if 'HIGH' in self._confirm_tier else C.ACC}; background: transparent;")
            self._pro_body_lbl.setText(f"{self._confirm_title}: {self._confirm_detail}" if self._confirm_detail else self._confirm_title)
            self._badge_lbl.setText("60s")
            self._badge_lbl.show()
            self._confirm_timer.start()
        elif mode == "waiting_approval":
            self._approval_task_id = str(item.get("task_id") or "")
            self._pro_title_lbl.setText(item.get("title", "APPROVAL REQUIRED"))
            self._pro_title_lbl.setStyleSheet(f"color: {C.ACC}; background: transparent;")
            self._pro_body_lbl.setText(item.get("message", "Worker paused waiting for approval."))
            self._badge_lbl.hide()
        else:
            self._alert_title = item.get("title", "ALERT")
            self._alert_message = item.get("message", "")
            self._pro_title_lbl.setText(self._alert_title[:38])
            self._pro_title_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
            self._pro_body_lbl.setText(self._alert_message[:160])
            self._badge_lbl.hide()
            self._proactive_timer.start()

        self._stack.setCurrentWidget(self._proactive_page)
        self._rebuild_page_dots()
        self._restyle_buttons()
        self.expand()

    def _advance_queue_or_collapse(self) -> None:
        if self._alert_queue:
            nxt = self._alert_queue.pop(0)
            self._show_proactive_item(nxt)
            return
        self._proactive_mode = None
        self._switch_to_status_view()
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
        if self._proactive_mode in ("confirm", "waiting_approval"):
            return
        try:
            if self.rect().contains(self.mapFromGlobal(QCursor.pos())):
                return
        except Exception:
            pass
        self._advance_queue_or_collapse()

    # ── Header, Theme, FX ────────────────────────────────────────────────────

    def _refresh_header_and_buttons(self) -> None:
        vis = state_visual_spec(self._state, muted=self._muted)
        if hasattr(self, "_state_lbl"):
            self._state_lbl.setText(vis.label)
            self._state_lbl.setStyleSheet(f"color: {vis.dot_color}; background: transparent;")
        self._restyle_buttons()

    def _restyle_buttons(self) -> None:
        if not hasattr(self, "_btn_mute"):
            return
        self._btn_sleep.setText("WAKE" if not self._awake or self._state == "SLEEPING" else "SLEEP")
        self._btn_sleep.setStyleSheet(self._btn_style())
        self._btn_open.setStyleSheet(self._btn_style())
        self._btn_stop.setStyleSheet(self._btn_style(danger=True))
        self._btn_undo.setStyleSheet(self._btn_style())

        if self._muted:
            self._btn_mute.setText("MUTED")
            self._btn_mute.setIcon(get_uicon("microphone-slash", color=C.MUTED_C, size=max(9, round(10.5 * self._scale))))
            self._btn_mute.setStyleSheet(self._btn_style(danger=True))
        else:
            self._btn_mute.setText("MIC")
            self._btn_mute.setIcon(get_uicon("circle-microphone", color=C.PRI, size=max(9, round(10.5 * self._scale))))
            self._btn_mute.setStyleSheet(self._btn_style())

        border_col = "#ff3344" if "HIGH" in self._confirm_tier else C.ACC
        self._btn_confirm.setStyleSheet(
            f"QPushButton {{ background: rgba(255, 107, 0, 0.18); color: {border_col}; "
            f"border: 1px solid {border_col}; border-radius: 4px; padding: 2px 8px; }}"
            f"QPushButton:hover {{ background: rgba(255, 107, 0, 0.35); color: #ffffff; }}"
        )
        self._btn_cancel.setStyleSheet(self._btn_style())
        self._btn_approve.setStyleSheet(
            f"QPushButton {{ background: rgba(0, 255, 170, 0.14); color: {C.GREEN}; "
            f"border: 1px solid {C.GREEN_D}; border-radius: 4px; padding: 2px 8px; }}"
        )
        self._btn_reject.setStyleSheet(self._btn_style(danger=True))
        self._btn_dismiss.setStyleSheet(self._btn_style())

    def retheme(self) -> None:
        """Apply live accent updates from gui/theme.py C."""
        self._animate_state_color()
        self._refresh_header_and_buttons()
        self._rebuild_page_dots()
        if hasattr(self, "_pro_body_card"):
            self._pro_body_card.setStyleSheet(
                f"QFrame {{ background: rgba(255, 255, 255, 0.05); "
                f"border: 1px solid rgba(255, 255, 255, 0.09); "
                f"border-left: 3px solid {C.PRI}; border-radius: 7px; }}"
            )
        if hasattr(self, "_note_input"):
            self._note_input.setStyleSheet(
                f"QLineEdit {{ background: rgba(255,255,255,0.055); color: {C.TEXT}; "
                f"border: 1px solid rgba(255,255,255,0.10); border-left: 3px solid {C.PRI}; "
                f"border-radius: 6px; padding: 2px 8px; }}"
            )
        if hasattr(self, "_note_status_lbl"):
            self._note_status_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent;")
        if hasattr(self, "_engine_chip"):
            self._engine_chip.setStyleSheet(
                f"color: {C.TEXT_DIM}; background: rgba(255, 255, 255, 0.05); "
                f"border: 1px solid rgba(255, 255, 255, 0.09); border-radius: 5px; padding: 1px 5px;"
            )
        if "system" in self._page_widgets:
            self._apply_page_snapshot("system")
        if "timers" in self._page_widgets:
            self._apply_page_snapshot("timers")
        self.update()

    def _update_fx_timer(self) -> None:
        if not self._notch_active:
            self._fx_timer.stop()
            return
        vis = state_visual_spec(self._state, muted=self._muted)
        has_audio = self._audio_level > 0.01 or self._visemes is not None
        if vis.anim_mode in ("pulse", "shimmer", "viseme", "error") or has_audio:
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
        n = len(self._bar_levels)

        for i in range(n):
            u = i / max(1, n - 1)
            if self._muted or vis.anim_mode in ("dim", "muted"):
                target = 0.14
            elif vis.anim_mode == "viseme" or self._visemes is not None:
                band_tilt = 1.0 + 0.45 * self._vis_tilt * (u - 0.5) * 2.0
                formant_bell = 0.65 + 0.55 * self._vis_form * math.exp(-((u - 0.5) ** 2) / 0.12)
                ripple = 0.65 + 0.35 * math.sin(now * 16.0 + i * 1.1)
                target = 0.16 + 0.84 * min(1.0, sound_drive * band_tilt * formant_bell) * ripple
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

        if self.isVisible():
            self.update()
        if vis.anim_mode in ("dim", "muted", "idle", "steady") and self._audio_level < 0.01 and self._visemes is None:
            self._fx_timer.stop()

    # ── Custom Paint ─────────────────────────────────────────────────────────

    def _build_shape_path(self, w: float, h: float) -> QPainterPath:
        sc = self._scale
        path = QPainterPath()
        ear_r = min(10.0 * sc, w * 0.12, h * 0.45)
        bot_r = min((14.0 + 8.0 * min(1.0, max(0.0, self._progress))) * sc, h * 0.65, (w - 2 * ear_r) * 0.45)
        y0 = 0.0
        y1 = h - 1.0

        path.moveTo(0.0, y0)
        path.lineTo(w, y0)
        path.quadTo(w - ear_r, y0, w - ear_r, y0 + ear_r)
        path.lineTo(w - ear_r, y1 - bot_r)
        path.quadTo(w - ear_r, y1, w - ear_r - bot_r, y1)
        path.lineTo(ear_r + bot_r, y1)
        path.quadTo(ear_r, y1, ear_r, y1 - bot_r)
        path.lineTo(ear_r, y0 + ear_r)
        path.quadTo(ear_r, y0, 0.0, y0)
        path.closeSubpath()
        return path

    def paintEvent(self, event) -> None:
        w, h = float(self.width()), float(self.height())
        if w <= 2 or h <= 2:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            path = self._build_shape_path(w, h)
            vis = state_visual_spec(self._state, muted=self._muted)

            state_col = QColor(self._cur_state_col)
            if self._proactive_mode in ("confirm", "waiting_approval"):
                state_col = QColor("#ff3344") if "HIGH" in self._confirm_tier else qcol(C.ACC)

            # Deep obsidian base tinted smoothly by the active state's color
            base_r, base_g, base_b = 8, 8, 12
            if vis.anim_mode in ("dim", "idle"):
                tint_mix = 0.06
            elif vis.anim_mode == "muted":
                tint_mix = 0.08
            else:
                tint_mix = 0.16 if self._progress < 0.4 else 0.11
            tint_mix += 0.07 * self._trans_pulse
            bg_col = QColor(
                min(255, int(base_r + (state_col.red() - base_r) * tint_mix)),
                min(255, int(base_g + (state_col.green() - base_g) * tint_mix)),
                min(255, int(base_b + (state_col.blue() - base_b) * tint_mix)),
                246,
            )

            p.setBrush(bg_col)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawPath(path)

            # Expand / collapse light sweep sheen across the pill
            if self._trans_pulse > 0.01:
                p.save()
                p.setClipPath(path)
                sweep_prog = (1.0 - self._trans_pulse) if self._trans_dir > 0 else self._trans_pulse
                sx = (sweep_prog * 1.4 - 0.2) * w
                grad = QLinearGradient(sx - w * 0.25, 0.0, sx + w * 0.25, h)
                c_mid = QColor(state_col)
                c_mid.setAlpha(int(64 * self._trans_pulse))
                grad.setColorAt(0.0, QColor(0, 0, 0, 0))
                grad.setColorAt(0.5, c_mid)
                grad.setColorAt(1.0, QColor(0, 0, 0, 0))
                p.fillPath(path, grad)
                p.restore()

                halo_col = QColor(state_col)
                halo_col.setAlpha(int(105 * self._trans_pulse))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(halo_col, (3.4 if self._scale >= 1.0 else 2.8) * self._trans_pulse))
                p.drawPath(path)

            border_col = QColor(state_col)
            border_col.setAlpha(225 if self._progress > 0.2 or vis.anim_mode not in ("dim", "idle") else 165)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(border_col, 1.45 + 0.55 * self._trans_pulse))
            p.drawPath(path)

            self._paint_dot_and_bars(p, w, h)
        finally:
            if p.isActive():
                p.end()

    def _paint_dot_and_bars(self, p: QPainter, w: float, h: float) -> None:
        sc = self._scale
        vis = state_visual_spec(self._state, muted=self._muted)
        now = time.time()
        ear_pad = 10.0 * sc

        p_norm = max(0.0, min(1.0, self._progress))
        dot_x = ear_pad + (14.0 - 4.0 * p_norm) * sc
        dot_y = (h * 0.5) + (14.0 * sc - h * 0.5) * p_norm

        dot_col = QColor(vis.dot_color)
        alpha = vis.dot_alpha
        dot_r = (4.0 * sc) * (1.0 + 0.35 * math.sin(math.pi * self._trans_pulse))

        if vis.anim_mode == "pulse":
            pulse = 0.5 + 0.5 * math.sin(now * 4.2)
            alpha = 0.55 + 0.45 * pulse
            dot_r = ((3.6 + 1.1 * pulse) * sc) * (1.0 + 0.30 * math.sin(math.pi * self._trans_pulse))
        elif vis.anim_mode == "shimmer":
            shimmer = 0.5 + 0.5 * math.sin(now * 7.0)
            dot_col = QColor("#7dd3fc") if shimmer > 0.45 else qcol(C.PRI)
            alpha = 0.70 + 0.30 * shimmer
        elif vis.anim_mode == "error":
            alpha = 1.0 if int(now * 4) % 2 == 0 else 0.55

        if self._trans_pulse > 0.02:
            rip_r = dot_r * (1.2 + 2.5 * (1.0 - self._trans_pulse))
            rip_col = QColor(dot_col)
            rip_col.setAlpha(int(145 * self._trans_pulse))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(rip_col, 1.3 * sc))
            p.drawEllipse(QPointF(dot_x, dot_y), rip_r, rip_r)

        if vis.anim_mode != "muted":
            halo = QColor(dot_col)
            halo.setAlpha(int(90 * alpha))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(dot_x, dot_y), dot_r * 1.7, dot_r * 1.7)

        core = QColor(dot_col)
        core.setAlpha(int(255 * alpha))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(core)
        p.drawEllipse(QPointF(dot_x, dot_y), dot_r, dot_r)

        if vis.anim_mode == "muted":
            slash_r = dot_r * 1.25
            p.setPen(QPen(QColor("#d4d4d8"), 1.5 * sc, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(dot_x - slash_r, dot_y + slash_r), QPointF(dot_x + slash_r, dot_y - slash_r))

        collapsed_fade = max(0.0, min(1.0, 1.0 - (p_norm / 0.45)))
        if collapsed_fade > 0.01:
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
            else:
                font = keena_font(max(7, round(8.0 * sc)), True, 1.3)
                p.setFont(font)
                if vis.anim_mode in ("dim", "muted"):
                    txt_col = QColor(getattr(C, "TEXT_DIM", "#8a8a95"))
                elif vis.anim_mode == "idle":
                    txt_col = QColor(getattr(C, "TEXT", "#f4f4f5"))
                else:
                    txt_col = QColor(vis.dot_color)
                txt_col.setAlpha(int(255 * collapsed_fade))
                p.setPen(txt_col)
                title_rect = text_rect if show_bars else QRectF(ear_pad + 18.0 * sc, y_shift, w - 2.0 * (ear_pad + 18.0 * sc), h)
                p.drawText(title_rect, Qt.AlignmentFlag.AlignCenter, self._assistant_name)
