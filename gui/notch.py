"""
gui/notch.py — macOS Notch / Dynamic Island minimized mode for JARVIS (PyQt6).

Hard invariants:
- Created and mutated ONLY on the Qt main thread.
- Never steals focus (WA_ShowWithoutActivating + WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW).
- Excluded from screen capture on Windows (WDA_EXCLUDEFROMCAPTURE = 0x11).
- No OpenGL, no new dependencies, no blocking I/O in paint/hover handlers.
- Lazy-imported only when `mini_style != "orb"`.
"""

from __future__ import annotations

import math
import os
import sys
import time
from dataclasses import dataclass
from typing import Optional, Tuple

from PyQt6.QtCore import (
    QEasingCurve,
    QPointF,
    QRect,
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
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from gui.base import get_uicon, keena_font, qcol
from gui.theme import C


# ── Constants ────────────────────────────────────────────────────────────────

COLLAPSED_W = 180
COLLAPSED_H = 30
PEEK_W = 380
PEEK_H = 110
CONFIRM_H = 132
EXPANDED_DEFAULT_W = 860
EXPANDED_DEFAULT_H = 540
ISLAND_TOP_GAP = 6

EXPAND_ANIM_MS = 250
COLLAPSE_ANIM_MS = 220
LEAVE_DEBOUNCE_MS = 400
PROACTIVE_IDLE_MS = 4000

VALID_NOTCH_STYLES = ("notch", "island")

# Windows API constants
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_WDA_EXCLUDEFROMCAPTURE = 0x00000011

# SHQueryUserNotificationState values indicating fullscreen app/game
_QUNS_BUSY = 2
_QUNS_RUNNING_D3D_FULL_SCREEN = 3
_QUNS_PRESENTATION_MODE = 4


# ── Pure Data & Mapping Functions (No Qt Objects) ────────────────────────────


@dataclass(frozen=True)
class StateVisual:
    state: str
    label: str
    notch_color: str
    dot_color: str
    bar_color: str
    anim_mode: str  # "pulse" | "shimmer" | "steady" | "viseme" | "dim" | "error" | "idle"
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
            label="MUTED",
            notch_color="#8a8a8a",
            dot_color="#8a8a8a",
            bar_color="#6e6e6e",
            anim_mode="dim",
            dot_alpha=0.55,
            bar_reactive=False,
        )

    if st == "LISTENING":
        return StateVisual(
            state="LISTENING",
            label="LISTENING",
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
            label=st,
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
            label=st,
            notch_color=accent,
            dot_color=accent,
            bar_color=accent,
            anim_mode="steady",
            dot_alpha=1.0,
            bar_reactive=False,
        )

    if st == "SPEAKING":
        return StateVisual(
            state="SPEAKING",
            label="SPEAKING",
            notch_color="#ffd700",
            dot_color="#ffd700",
            bar_color="#ffd700",
            anim_mode="viseme",
            dot_alpha=1.0,
            bar_reactive=True,
        )

    if st == "SLEEPING":
        return StateVisual(
            state="SLEEPING",
            label="SLEEPING",
            notch_color="#6366f1",
            dot_color="#6366f1",
            bar_color="#4f46e5",
            anim_mode="dim",
            dot_alpha=0.45,
            bar_reactive=False,
        )

    if st in ("ERROR", "INTERRUPTED"):
        return StateVisual(
            state=st,
            label=st,
            notch_color=err,
            dot_color=err,
            bar_color=err,
            anim_mode="error",
            dot_alpha=1.0,
            bar_reactive=False,
        )

    # IDLE / STANDBY / RECONNECTING / unknown
    return StateVisual(
        state=st if st in ("IDLE", "STANDBY", "RECONNECTING") else "IDLE",
        label=st if st in ("IDLE", "STANDBY", "RECONNECTING") else "IDLE",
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
    expanded_w: Optional[int] = None,
) -> Tuple[int, int, int, int]:
    """Pure geometry calculator returning (x, y, w, h) for the notch/island.

    Args:
        screen_rect: (left, top, width, height) of target monitor.
        progress: 0.0 (collapsed) to 1.0 (expanded peek/matrix); OutBack may overshoot >1.0 slightly.
        scale: UI scale factor (>0).
        style: "notch" (top-attached, 0 gap) or "island" (floating, 6 px * scale gap).
        expanded_h: Optional expanded base height (defaults to PEEK_H=110).
        expanded_w: Optional expanded base width (defaults to PEEK_W=380).
    """
    sx, sy, sw, _sh = screen_rect
    sc = max(0.5, float(scale or 1.0))
    t = max(0.0, float(progress))
    norm_style = str(style or "notch").strip().lower()
    if norm_style not in VALID_NOTCH_STYLES:
        norm_style = "notch"

    cw = round(COLLAPSED_W * sc)
    ch = round(COLLAPSED_H * sc)
    pw = round((expanded_w if expanded_w is not None else PEEK_W) * sc)
    ph = round((expanded_h if expanded_h is not None else PEEK_H) * sc)

    w = max(round(120 * sc), round(cw + (pw - cw) * t))
    h = max(round(24 * sc), round(ch + (ph - ch) * t))

    x = int(sx + (sw - w) // 2)
    gap = round(ISLAND_TOP_GAP * sc) if norm_style == "island" else 0
    y = int(sy + gap)
    return (x, y, w, h)


def is_fullscreen_foreground() -> bool:
    """Return True if a Windows fullscreen app, game, or presentation is foreground."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        state = ctypes.c_int(0)
        rc = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
        if rc == 0 and state.value in (_QUNS_BUSY, _QUNS_RUNNING_D3D_FULL_SCREEN, _QUNS_PRESENTATION_MODE):
            return True
    except Exception:
        pass
    return False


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


# ── Notch / Dynamic Island Widget ────────────────────────────────────────────


class NotchWidget(QWidget):
    """Top-center macOS Notch / Dynamic Island widget for minimized JARVIS.

    Must only be created and mutated on the Qt main thread.
    """

    restore_requested = pyqtSignal()
    mute_toggled = pyqtSignal()
    expand_toggled = pyqtSignal(bool)
    sleep_wake_requested = pyqtSignal()
    stop_requested = pyqtSignal()
    confirm_answered = pyqtSignal(bool)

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
        self._style = style if style in VALID_NOTCH_STYLES else "notch"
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
        self._progress = 0.0
        self._expanded_target = False
        self._matrix_expanded = False
        self._hidden_for_fullscreen = False
        self._notch_active = False

        # Proactive / Confirm state
        self._proactive_mode: Optional[str] = None  # None | "alert" | "task" | "confirm"
        self._alert_title = ""
        self._alert_message = ""
        self._confirm_title = ""
        self._confirm_detail = ""
        self._confirm_tier = "MEDIUM"
        self._confirm_remaining = 60
        self._confirm_button_done = False

        # Audio & viseme state for volume frequency radar
        self._audio_level = 0.0
        self._visemes = None  # (frames, t0, hop)
        self._vis_openness = 0.0
        self._vis_form = 0.0
        self._vis_tilt = 0.0
        self._radar_phase = 0.0
        self._wave = [0.0] * 12
        self._bar_levels = [0.15] * 12

        # Single spring animation (0 -> 1)
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(0.0)
        self._anim.valueChanged.connect(self._on_anim_value)
        self._anim.finished.connect(self._on_anim_finished)

        # Debounce timer for mouse leave (no flicker)
        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(LEAVE_DEBOUNCE_MS)
        self._leave_timer.timeout.connect(self._on_leave_timeout)

        # Auto-collapse timer for proactive non-confirm alerts
        self._proactive_timer = QTimer(self)
        self._proactive_timer.setSingleShot(True)
        self._proactive_timer.setInterval(PROACTIVE_IDLE_MS)
        self._proactive_timer.timeout.connect(self._on_proactive_timeout)

        # 1-second confirm countdown timer
        self._confirm_timer = QTimer(self)
        self._confirm_timer.setInterval(1000)
        self._confirm_timer.timeout.connect(self._on_confirm_tick)

        # Animation tick timer for state dot pulse / shimmer / viseme bars
        self._fx_timer = QTimer(self)
        self._fx_timer.setInterval(33)
        self._fx_timer.timeout.connect(self._on_fx_tick)

        # Fullscreen foreground monitor timer (only runs while notch is active)
        self._fs_timer = QTimer(self)
        self._fs_timer.setInterval(1000)
        self._fs_timer.timeout.connect(self._check_fullscreen)

        self._screen_conn_screen = None
        self._pinned_screen = None
        self._win_handle_connected = False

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

    def _build_peek_ui(self) -> None:
        sc = self._scale
        self._content_root = QWidget(self)
        self._content_root.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._content_root.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        root_lay = QVBoxLayout(self._content_root)
        m_h = round(16 * sc)
        m_top = round(8 * sc)
        m_bot = round(10 * sc)
        root_lay.setContentsMargins(m_h, m_top, m_h, m_bot)
        root_lay.setSpacing(round(5 * sc))

        # Top row: state label (left) + countdown/close badge (right, leaving room for dot & bars)
        hdr = QHBoxLayout()
        hdr.setContentsMargins(round(16 * sc), 0, round(38 * sc), 0)
        hdr.setSpacing(round(6 * sc))

        self._state_lbl = QLabel("LISTENING")
        self._state_lbl.setFont(keena_font(max(7, round(8 * sc)), True, 1.0))
        self._state_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._state_lbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        hdr.addWidget(self._state_lbl, stretch=1)

        self._badge_lbl = QLabel("")
        self._badge_lbl.setFont(QFont("Montserrat", max(7, round(8 * sc)), QFont.Weight.Bold))
        self._badge_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._badge_lbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._badge_lbl.hide()
        hdr.addWidget(self._badge_lbl)
        root_lay.addLayout(hdr)

        # Middle: transcript / alert / confirm detail line
        self._body_lbl = QLabel("Ready")
        self._body_lbl.setFont(QFont("Montserrat", max(8, round(9 * sc))))
        self._body_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")
        self._body_lbl.setWordWrap(True)
        self._body_lbl.setMaximumHeight(round(40 * sc))
        self._body_lbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        root_lay.addWidget(self._body_lbl, stretch=0)

        # Bottom row 1: Standard Peek Controls
        self._controls_row = QWidget(self._content_root)
        self._controls_row.setStyleSheet("background: transparent;")
        c_lay = QHBoxLayout(self._controls_row)
        c_lay.setContentsMargins(0, 0, 0, 0)
        c_lay.setSpacing(round(5 * sc))

        def _mk_btn(text: str, tip: str, icon_name: str = "") -> QPushButton:
            b = QPushButton(text)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            b.setFixedHeight(round(24 * sc))
            b.setFont(QFont("Montserrat", max(7, round(7.5 * sc)), QFont.Weight.Bold))
            if icon_name:
                b.setIcon(get_uicon(icon_name, color=C.PRI, size=max(10, round(11 * sc))))
                b.setIconSize(QSize(max(10, round(11 * sc)), max(10, round(11 * sc))))
            c_lay.addWidget(b)
            return b

        self._btn_mute = _mk_btn("MIC", "Mute / Unmute microphone", "circle-microphone")
        self._btn_mute.clicked.connect(self.mute_toggled.emit)

        self._btn_expand = _mk_btn("EXPAND", "Expand JARVIS Intelligence Matrix", "angle-small-down")
        self._btn_expand.clicked.connect(self.toggle_matrix_expanded)

        self._btn_stop = _mk_btn("STOP", "Stop / Interrupt")
        self._btn_stop.clicked.connect(self.stop_requested.emit)

        self._btn_open = _mk_btn("HUD", "Open full JARVIS HUD")
        self._btn_open.clicked.connect(self.restore_requested.emit)

        root_lay.addWidget(self._controls_row)

        # Matrix host container (populated when EXPAND is clicked)
        self._matrix_host = QWidget(self._content_root)
        self._matrix_host.setStyleSheet("background: transparent;")
        self._matrix_layout = QVBoxLayout(self._matrix_host)
        self._matrix_layout.setContentsMargins(0, round(4 * sc), 0, 0)
        self._matrix_layout.setSpacing(0)
        self._matrix_host.hide()
        root_lay.addWidget(self._matrix_host, stretch=1)

        # Bottom row 2: Confirm Controls (shown ONLY during pending confirmation)
        self._confirm_row = QWidget(self._content_root)
        self._confirm_row.setStyleSheet("background: transparent;")
        cf_lay = QHBoxLayout(self._confirm_row)
        cf_lay.setContentsMargins(0, 0, 0, 0)
        cf_lay.setSpacing(round(8 * sc))

        self._btn_confirm = QPushButton("CONFIRM")
        self._btn_confirm.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_confirm.setFixedHeight(round(26 * sc))
        self._btn_confirm.setFont(QFont("Montserrat", max(7, round(8 * sc)), QFont.Weight.Bold))
        self._btn_confirm.clicked.connect(lambda: self._on_user_confirm_click(True))
        cf_lay.addWidget(self._btn_confirm, stretch=1)

        self._btn_cancel = QPushButton("CANCEL")
        self._btn_cancel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_cancel.setFixedHeight(round(26 * sc))
        self._btn_cancel.setFont(QFont("Montserrat", max(7, round(8 * sc)), QFont.Weight.Bold))
        self._btn_cancel.clicked.connect(lambda: self._on_user_confirm_click(False))
        cf_lay.addWidget(self._btn_cancel, stretch=1)

        self._confirm_row.hide()
        root_lay.addWidget(self._confirm_row)

        self._restyle_buttons()

    def _restyle_buttons(self) -> None:
        vis = state_visual_spec(self._state, muted=self._muted)
        st_col = vis.notch_color
        base_btn = (
            f"QPushButton {{ background: rgba(255, 255, 255, 0.06); color: {C.TEXT}; "
            f"border: 1px solid {C.BORDER_B}; border-radius: 5px; padding: 2px 7px; }}"
            f"QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {st_col}; color: #ffffff; }}"
        )
        self._btn_open.setStyleSheet(base_btn)

        if self._matrix_expanded:
            self._btn_expand.setText("COLLAPSE")
            self._btn_expand.setIcon(get_uicon("angle-small-up", color=st_col, size=max(10, round(11 * self._scale))))
            self._btn_expand.setStyleSheet(
                f"QPushButton {{ background: {C.PRI_GHO}; color: #ffffff; "
                f"border: 1px solid {st_col}; border-radius: 5px; padding: 2px 7px; }}"
            )
        else:
            self._btn_expand.setText("EXPAND")
            self._btn_expand.setIcon(get_uicon("angle-small-down", color=st_col, size=max(10, round(11 * self._scale))))
            self._btn_expand.setStyleSheet(base_btn)

        self._btn_stop.setStyleSheet(
            f"QPushButton {{ background: rgba(255, 23, 68, 0.14); color: {C.MUTED_C}; "
            f"border: 1px solid {C.MUTED_C}; border-radius: 5px; padding: 2px 7px; }}"
            f"QPushButton:hover {{ background: rgba(255, 23, 68, 0.30); color: #ffffff; }}"
        )

        if self._muted:
            self._btn_mute.setText("MUTED")
            self._btn_mute.setIcon(get_uicon("microphone-slash", color=C.MUTED_C, size=max(10, round(11 * self._scale))))
            self._btn_mute.setStyleSheet(
                f"QPushButton {{ background: rgba(80, 10, 20, 210); color: {C.MUTED_C}; "
                f"border: 1px solid {C.MUTED_C}; border-radius: 5px; padding: 2px 7px; }}"
            )
        else:
            self._btn_mute.setText("MIC")
            self._btn_mute.setIcon(get_uicon("circle-microphone", color=st_col, size=max(10, round(11 * self._scale))))
            self._btn_mute.setStyleSheet(base_btn)

        border_col = "#ff3344" if "HIGH" in self._confirm_tier else C.ACC
        self._btn_confirm.setStyleSheet(
            f"QPushButton {{ background: rgba(255, 107, 0, 0.18); color: {border_col}; "
            f"border: 1px solid {border_col}; border-radius: 5px; padding: 2px 10px; }}"
            f"QPushButton:hover {{ background: rgba(255, 107, 0, 0.35); color: #ffffff; }}"
        )
        self._btn_cancel.setStyleSheet(base_btn)

    # ── Screen & Geometry Management ─────────────────────────────────────────

    def _target_screen(self):
        app = QApplication.instance()
        if app is None:
            return None
        scr = None
        if self._pinned_screen is not None and scr is None:
            try:
                if self._pinned_screen in app.screens():
                    scr = self._pinned_screen
            except Exception:
                scr = None
        if scr is None and self._main_win is not None:
            try:
                center = self._main_win.frameGeometry().center()
                scr = app.screenAt(center)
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
                try:
                    self._screen_conn_screen.geometryChanged.disconnect(self._apply_geometry)
                except Exception:
                    pass
                try:
                    self._screen_conn_screen.logicalDotsPerInchChanged.disconnect(self._on_dpi_changed)
                except Exception:
                    pass
            self._screen_conn_screen = scr
            try:
                scr.geometryChanged.connect(self._apply_geometry)
            except Exception:
                pass
            try:
                scr.logicalDotsPerInchChanged.connect(self._on_dpi_changed)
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

    def _on_dpi_changed(self, *_args) -> None:
        self._apply_geometry()

    def _apply_geometry(self, *_args) -> None:
        scr = self._target_screen()
        if scr is not None:
            self._wire_screen_signals(scr)
            g = scr.geometry()
            srect = (g.left(), g.top(), g.width(), g.height())
        else:
            srect = (0, 0, 1920, 1080)

        if self._matrix_expanded:
            sw_l = srect[2] / self._scale
            sh_l = srect[3] / self._scale
            exp_w = min(EXPANDED_DEFAULT_W, max(540, round(sw_l - 48)))
            exp_h = min(EXPANDED_DEFAULT_H, max(440, round(sh_l - 60)))
        else:
            exp_w = None
            exp_h = CONFIRM_H if self._proactive_mode == "confirm" else PEEK_H
        x, y, w, h = compute_notch_geometry(
            srect,
            self._progress,
            scale=self._scale,
            style=self._style,
            expanded_h=exp_h,
            expanded_w=exp_w,
        )
        self.setGeometry(x, y, w, h)
        if hasattr(self, "_content_root"):
            self._content_root.setGeometry(0, 0, w, h)

    def _sync_peek_visibility(self) -> None:
        show_peek = self._progress >= 0.55
        if hasattr(self, "_content_root"):
            self._content_root.setVisible(show_peek)

    # ── Lifecycle & Show / Hide ──────────────────────────────────────────────

    def show_collapsed(self) -> None:
        self._pinned_screen = None
        self._pinned_screen = self._target_screen()
        self._notch_active = True
        self._hidden_for_fullscreen = False
        self._progress = 0.0
        self._expanded_target = False
        self._apply_geometry()
        self._sync_peek_visibility()
        if not is_fullscreen_foreground():
            self.show()
            self.raise_()
        else:
            self._hidden_for_fullscreen = True
        self._update_fx_timer()
        self._fs_timer.start()

    def hide_notch(self) -> None:
        if self._matrix_expanded:
            self.set_matrix_expanded(False, animate=False)
        self._notch_active = False
        self._pinned_screen = None
        self._hidden_for_fullscreen = False
        self._anim.stop()
        self._leave_timer.stop()
        self._proactive_timer.stop()
        self._confirm_timer.stop()
        self._fx_timer.stop()
        self._fs_timer.stop()
        self._proactive_mode = None
        self._progress = 0.0
        self._expanded_target = False
        self.hide()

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
        if self._expanded_target and self._progress >= 0.99:
            return
        self._expanded_target = True
        self._anim.stop()
        self._anim.setDuration(EXPAND_ANIM_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutBack)
        self._anim.setStartValue(float(self._progress))
        self._anim.setEndValue(1.0)
        self._anim.start()

    def toggle_matrix_expanded(self) -> None:
        self.set_matrix_expanded(not self._matrix_expanded)

    def set_matrix_expanded(self, expanded: bool, animate: bool = True) -> None:
        want = bool(expanded)
        if want == self._matrix_expanded:
            return
        self._leave_timer.stop()
        self._proactive_timer.stop()
        self._matrix_expanded = want

        if want:
            self._proactive_mode = None
            if hasattr(self, "_body_lbl"):
                self._body_lbl.hide()
            if hasattr(self, "_matrix_host"):
                self._matrix_host.show()
            if self._main_win is not None and hasattr(self._main_win, "attach_drawer_to_notch"):
                self._main_win.attach_drawer_to_notch(self._matrix_layout)
            self._expanded_target = True
            self._progress = 1.0
            self._sync_peek_visibility()
            self._restyle_buttons()
            self._apply_geometry()
            self.expand_toggled.emit(True)
            self.update()
        else:
            if hasattr(self, "_matrix_host"):
                self._matrix_host.hide()
            if hasattr(self, "_body_lbl"):
                self._body_lbl.show()
            if self._main_win is not None and hasattr(self._main_win, "restore_drawer_to_window"):
                self._main_win.restore_drawer_to_window()
            self._restyle_buttons()
            self.expand_toggled.emit(False)
            self._apply_geometry()
            if not animate:
                self._progress = 0.0
                self._expanded_target = False
                self._apply_geometry()
                self._sync_peek_visibility()
            else:
                try:
                    hovered = self.rect().contains(self.mapFromGlobal(QCursor.pos()))
                except Exception:
                    hovered = False
                if not hovered:
                    self.collapse(force=True)
            self.update()

    def collapse(self, force: bool = False) -> None:
        if not force and (self._proactive_mode == "confirm" or self._matrix_expanded):
            return
        if force and self._matrix_expanded:
            self.set_matrix_expanded(False, animate=False)
        self._leave_timer.stop()
        if not self._expanded_target and self._progress <= 0.01:
            return
        self._expanded_target = False
        self._anim.stop()
        self._anim.setDuration(COLLAPSE_ANIM_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(float(self._progress))
        self._anim.setEndValue(0.0)
        self._anim.start()

    def _on_anim_value(self, val) -> None:
        self._progress = float(val)
        self._apply_geometry()
        self._sync_peek_visibility()
        self.update()

    def _on_anim_finished(self) -> None:
        self._progress = 1.0 if self._expanded_target else 0.0
        self._apply_geometry()
        self._sync_peek_visibility()
        self.update()

    # ── Hover / Mouse Events ─────────────────────────────────────────────────

    def enterEvent(self, event) -> None:
        self._leave_timer.stop()
        self._proactive_timer.stop()
        if self._notch_active or self.isVisible():
            self.expand()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._proactive_mode != "confirm" and not self._matrix_expanded:
            self._leave_timer.start()
        super().leaveEvent(event)

    def _on_leave_timeout(self) -> None:
        if self._proactive_mode == "confirm" or self._matrix_expanded:
            return
        try:
            pos = self.mapFromGlobal(QCursor.pos())
            if self.rect().contains(pos):
                return
        except Exception:
            pass
        self._proactive_mode = None
        self._refresh_body_text()
        self.collapse()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            # Clicking empty notch surface (not a button, not confirm/matrix mode) restores full HUD
            if child is None and self._proactive_mode != "confirm" and not self._matrix_expanded:
                self.restore_requested.emit()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    # ── State, Audio, Visemes, Transcript, Proactive Alerts ──────────────────

    def set_style(self, style: str) -> None:
        norm = str(style or "notch").strip().lower()
        if norm not in VALID_NOTCH_STYLES:
            norm = "notch"
        if norm != self._style:
            self._style = norm
            self._apply_geometry()
            self.update()

    def set_state(self, state: str) -> None:
        self._state = str(state or "IDLE").strip().upper()
        if self._state != "SLEEPING":
            self._awake = True
        self._refresh_header_and_buttons()
        self._update_fx_timer()
        self.update()

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        self._refresh_header_and_buttons()
        self._update_fx_timer()
        self.update()

    def set_awake(self, awake: bool) -> None:
        self._awake = bool(awake)
        self._restyle_buttons()

    def set_transcript(self, text: str) -> None:
        clean = str(text or "").strip()
        if clean:
            self._transcript = clean
            self._refresh_body_text()

    def set_audio_level(self, level: float) -> None:
        try:
            raw = max(0.0, min(1.0, float(level)))
            # Perceptual compression so normal speech visibly drives the radar
            lv = min(1.0, (raw ** 0.72) * 1.55) if raw > 0.0 else 0.0
        except (TypeError, ValueError):
            lv = 0.0
        if lv > self._audio_level:
            self._audio_level = lv
        if lv > 0.01:
            self._wave = self._wave[1:] + [lv]
            if self._notch_active and not self._fx_timer.isActive():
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

    def show_alert(self, title: str, message: str, kind: str = "alert") -> None:
        if self._proactive_mode == "confirm":
            return
        self._proactive_mode = kind or "alert"
        self._alert_title = str(title or "ALERT").strip().upper()
        self._alert_message = str(message or "").strip()
        self._refresh_header_and_buttons()
        self._refresh_body_text()
        self.expand()
        self._proactive_timer.start()

    def show_task_progress(self, job: dict) -> None:
        if not job or self._proactive_mode == "confirm":
            return
        folder = str(job.get("folder") or "TASK").upper()
        status = str(job.get("status") or "").upper()
        summary = str(job.get("summary") or job.get("request") or "").strip()
        if status == "WAITING_APPROVAL":
            title = f"APPROVAL REQUIRED · {folder}"
        else:
            title = f"WORKFLOW · {folder} ({status or 'RUNNING'})"
        self.show_alert(title, summary or status, kind="task")

    def show_confirm(self, title: str, detail: str, tier: str = "MEDIUM") -> None:
        self._proactive_timer.stop()
        self._leave_timer.stop()
        self._proactive_mode = "confirm"
        self._confirm_title = str(title or "CONFIRM ACTION").strip()
        self._confirm_detail = str(detail or "").strip()
        self._confirm_tier = str(tier or "MEDIUM").strip().upper()
        self._confirm_remaining = 60
        self._confirm_button_done = False

        self._controls_row.hide()
        self._confirm_row.show()
        self._badge_lbl.setText("60s")
        self._badge_lbl.show()
        self._refresh_header_and_buttons()
        self._refresh_body_text()
        self._confirm_timer.start()
        self.expand()

    def set_confirm_button_confirmed(self, confirmed: bool = True) -> None:
        self._confirm_button_done = bool(confirmed)
        self._refresh_body_text()

    def hide_confirm(self) -> None:
        self._confirm_timer.stop()
        if self._proactive_mode == "confirm":
            self._proactive_mode = None
        self._confirm_row.hide()
        self._controls_row.show()
        self._badge_lbl.hide()
        self._refresh_header_and_buttons()
        self._refresh_body_text()
        self.collapse(force=True)

    def _on_user_confirm_click(self, accepted: bool) -> None:
        self.confirm_answered.emit(bool(accepted))

    def _on_confirm_tick(self) -> None:
        self._confirm_remaining -= 1
        if self._confirm_remaining <= 0:
            self._confirm_timer.stop()
            self.confirm_answered.emit(False)
            self.hide_confirm()
        else:
            self._badge_lbl.setText(f"{self._confirm_remaining}s")

    def _on_proactive_timeout(self) -> None:
        if self._proactive_mode == "confirm":
            return
        try:
            if self.rect().contains(self.mapFromGlobal(QCursor.pos())):
                return
        except Exception:
            pass
        self._proactive_mode = None
        self._refresh_header_and_buttons()
        self._refresh_body_text()
        self.collapse()

    def _refresh_header_and_buttons(self) -> None:
        vis = state_visual_spec(self._state, muted=self._muted)
        if self._proactive_mode == "confirm":
            hdr_txt = "⚠ CONFIRM (VOICE + BTN)" if "HIGH" in self._confirm_tier else "⚠ CONFIRM ACTION"
            self._state_lbl.setText(hdr_txt)
            self._state_lbl.setStyleSheet(f"color: {'#ff3344' if 'HIGH' in self._confirm_tier else C.ACC}; background: transparent;")
        elif self._proactive_mode in ("alert", "task") and self._alert_title:
            self._state_lbl.setText(self._alert_title[:36])
            self._state_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        else:
            self._state_lbl.setText(vis.label)
            self._state_lbl.setStyleSheet(f"color: {vis.notch_color}; background: transparent;")
        self._restyle_buttons()

    def _refresh_body_text(self) -> None:
        if self._proactive_mode == "confirm":
            if self._confirm_button_done:
                txt = f"{self._confirm_title} — Button confirmed. Speak confirmation."
            elif self._confirm_detail:
                txt = f"{self._confirm_title}: {self._confirm_detail}"
            else:
                txt = self._confirm_title
        elif self._proactive_mode in ("alert", "task"):
            txt = self._alert_message or self._alert_title
        else:
            txt = self._transcript or f"{self._assistant_name} ready"
        self._body_lbl.setText(txt[:160])
        self._body_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent;")

    def retheme(self) -> None:
        """Apply live palette updates from gui/theme.py C."""
        self._refresh_header_and_buttons()
        self._refresh_body_text()
        self.update()

    # ── FX & Fullscreen Timers ───────────────────────────────────────────────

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
        # Sample viseme energy, openness, formant, tilt if speaking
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
        self._radar_phase = (self._radar_phase + 0.24) % (2.0 * math.pi)
        vis = state_visual_spec(self._state, muted=self._muted)
        n = len(self._bar_levels)
        sound_drive = max(self._audio_level, self._vis_openness)

        if self._audio_level > 0.01:
            self._wave = self._wave[1:] + [sound_drive]
        else:
            self._wave = self._wave[1:] + [0.0]

        for i in range(n):
            u = i / max(1, n - 1)  # 0=low freq, 0.5=mid, 1=high freq
            if self._muted or vis.anim_mode == "dim":
                target = 0.14
            elif vis.anim_mode == "viseme" or self._visemes is not None:
                # Spectral balance from viseme openness (low-mid), form (mid), tilt (high-low)
                band_tilt = 1.0 + 0.45 * self._vis_tilt * (u - 0.5) * 2.0
                formant_bell = 0.65 + 0.55 * self._vis_form * math.exp(-((u - 0.5) ** 2) / 0.12)
                ripple = 0.65 + 0.35 * math.sin(now * 16.0 + i * 1.1)
                target = 0.15 + 0.85 * min(1.0, sound_drive * band_tilt * formant_bell) * ripple
            elif sound_drive > 0.015:
                # Reactive audio volume/frequency radar for mic speech or live audio
                hist_val = self._wave[(i * len(self._wave)) // n]
                bell = 1.0 - 0.30 * abs(u - 0.5)
                harmonic = 0.62 + 0.38 * abs(math.sin(now * 13.0 + i * 0.95))
                target = 0.16 + 0.84 * min(1.0, max(sound_drive, hist_val) * bell * 1.15) * harmonic
            elif vis.anim_mode == "pulse":
                wave = 0.45 + 0.55 * math.sin(now * 4.5 + i * 0.75)
                target = 0.16 + 0.24 * wave
            elif vis.anim_mode == "shimmer":
                target = 0.18 + 0.62 * (0.5 + 0.5 * math.sin(now * 7.5 - i * 0.85))
            elif vis.anim_mode == "error":
                target = 0.62 if (i + int(now * 6)) % 2 == 0 else 0.22
            elif vis.anim_mode == "steady":
                target = 0.38
            else:
                target = 0.16
            self._bar_levels[i] += (target - self._bar_levels[i]) * 0.52

        if self.isVisible():
            self.update()
        if vis.anim_mode in ("dim", "idle", "steady") and self._audio_level < 0.01 and self._visemes is None:
            self._fx_timer.stop()

    def _check_fullscreen(self) -> None:
        if not self._notch_active:
            return
        fs = is_fullscreen_foreground()
        if fs and not self._hidden_for_fullscreen:
            self._hidden_for_fullscreen = True
            self.hide()
        elif not fs and self._hidden_for_fullscreen:
            self._hidden_for_fullscreen = False
            self.show()
            self.raise_()

    # ── Custom Paint ─────────────────────────────────────────────────────────

    def _build_shape_path(self, w: float, h: float) -> QPainterPath:
        sc = self._scale
        path = QPainterPath()
        if self._style == "island":
            rad = (15.0 + 7.0 * min(1.0, max(0.0, self._progress))) * sc
            rad = min(rad, h * 0.48, w * 0.48)
            path.addRoundedRect(QRectF(1.0, 1.0, max(4.0, w - 2.0), max(4.0, h - 2.0)), rad, rad)
            return path

        # "notch" style: flush top edge with concave outer top-corner ears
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
            state_col = QColor(vis.notch_color)
            if self._proactive_mode == "confirm":
                state_col = QColor("#ff3344") if "HIGH" in self._confirm_tier else qcol(C.ACC)

            # State-tinted dark glass gradient so notch color visibly shifts with state
            base_bg = qcol(C.BG, 244)
            tint_top = QColor(
                min(255, int(base_bg.red() * 0.78 + state_col.red() * 0.22)),
                min(255, int(base_bg.green() * 0.78 + state_col.green() * 0.22)),
                min(255, int(base_bg.blue() * 0.78 + state_col.blue() * 0.22)),
                244,
            )
            tint_bot = QColor(
                min(255, int(base_bg.red() * 0.90 + state_col.red() * 0.10)),
                min(255, int(base_bg.green() * 0.90 + state_col.green() * 0.10)),
                min(255, int(base_bg.blue() * 0.90 + state_col.blue() * 0.10)),
                244,
            )
            grad = QLinearGradient(0.0, 0.0, 0.0, h)
            grad.setColorAt(0.0, tint_top)
            grad.setColorAt(1.0, tint_bot)

            p.setBrush(grad)
            border_alpha = int(235 if (self._progress > 0.2 or vis.anim_mode not in ("dim", "idle")) else 165)
            border_col = QColor(state_col)
            border_col.setAlpha(border_alpha)
            p.setPen(QPen(border_col, 1.5))
            p.drawPath(path)

            # Soft inner state glow
            glow_col = QColor(state_col)
            glow_col.setAlpha(45)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(glow_col, 3.0))
            p.drawPath(path)

            self._paint_dot_and_bars(p, w, h)
        finally:
            if p.isActive():
                p.end()

    def _paint_dot_and_bars(self, p: QPainter, w: float, h: float) -> None:
        sc = self._scale
        vis = state_visual_spec(self._state, muted=self._muted)
        now = time.time()
        sound_drive = max(self._audio_level, self._vis_openness)

        # Dot / Radar core geometry
        ear_pad = (10.0 * sc) if self._style == "notch" else (6.0 * sc)
        if self._progress < 0.55:
            dot_x = ear_pad + 13.0 * sc
            dot_y = h * 0.5
        else:
            dot_x = ear_pad + 11.0 * sc
            dot_y = 17.0 * sc

        dot_col = QColor(vis.dot_color)
        alpha = vis.dot_alpha
        dot_r = (3.8 + 1.4 * sound_drive) * sc

        if vis.anim_mode == "pulse":
            pulse = 0.5 + 0.5 * math.sin(now * 4.5)
            alpha = 0.60 + 0.40 * pulse
            dot_r = (3.5 + 1.0 * pulse + 1.6 * sound_drive) * sc
        elif vis.anim_mode == "shimmer":
            shimmer = 0.5 + 0.5 * math.sin(now * 7.0)
            dot_col = QColor("#7dd3fc") if shimmer > 0.45 else QColor(vis.notch_color)
            alpha = 0.72 + 0.28 * shimmer
        elif vis.anim_mode == "error":
            alpha = 1.0 if int(now * 4) % 2 == 0 else 0.55

        # Audio-reactive concentric radar ring around the dot
        radar_r = (6.5 + 4.5 * sound_drive) * sc
        radar_col = QColor(dot_col)
        radar_col.setAlpha(int((75 + 140 * sound_drive) * alpha))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(radar_col, 1.15 * sc))
        p.drawEllipse(QPointF(dot_x, dot_y), radar_r, radar_r)

        if vis.anim_mode in ("pulse", "shimmer", "viseme") or sound_drive > 0.03:
            sweep_col = QColor(dot_col)
            sweep_col.setAlpha(int(210 * alpha))
            p.setPen(QPen(sweep_col, 1.6 * sc, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            arc_r = radar_r + 1.6 * sc
            start_deg = math.degrees(self._radar_phase)
            p.drawArc(
                QRectF(dot_x - arc_r, dot_y - arc_r, arc_r * 2.0, arc_r * 2.0),
                int(start_deg * 16),
                int(110 * 16),
            )

        # Soft halo
        halo = QColor(dot_col)
        halo.setAlpha(int(95 * alpha))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QPointF(dot_x, dot_y), dot_r * 1.6, dot_r * 1.6)

        # Core dot
        core = QColor(dot_col)
        core.setAlpha(int(255 * alpha))
        p.setBrush(core)
        p.drawEllipse(QPointF(dot_x, dot_y), dot_r, dot_r)

        # Collapsed mini label (centered) when collapsed
        n_bars = 8 if self._progress < 0.45 else len(self._bar_levels)
        bar_w = (2.1 if self._progress < 0.45 else 2.2) * sc
        bar_gap = (1.8 if self._progress < 0.45 else 2.0) * sc
        total_bw = n_bars * bar_w + (n_bars - 1) * bar_gap

        if self._progress < 0.45:
            lbl_col = qcol(C.TEXT if not self._muted else "#8a8a8a", int(220 * (1.0 - self._progress / 0.45)))
            p.setPen(lbl_col)
            p.setFont(keena_font(max(6, round(7.0 * sc)), True, 1.1))
            p.drawText(
                QRectF(dot_x + 11.0 * sc, 0.0, w - (dot_x + 11.0 * sc) - (ear_pad + total_bw + 14.0 * sc), h),
                Qt.AlignmentFlag.AlignCenter,
                self._assistant_name[:10],
            )

        # Volume Frequency Radar bars on the right
        bar_col = QColor(vis.bar_color)
        bar_col.setAlpha(int(240 * (0.45 if vis.anim_mode == "dim" else 1.0)))
        p.setBrush(bar_col)
        p.setPen(Qt.PenStyle.NoPen)

        right_edge = w - ear_pad - 10.0 * sc
        bx0 = right_edge - total_bw
        center_y = h * 0.5 if self._progress < 0.55 else 17.0 * sc
        max_bh = (16.0 if self._progress < 0.55 else 18.0) * sc

        for i in range(n_bars):
            lv = self._bar_levels[i % len(self._bar_levels)]
            if self._muted or vis.anim_mode == "dim":
                frac = 0.14
            elif vis.anim_mode == "idle" and sound_drive <= 0.015:
                frac = 0.16
            elif vis.anim_mode == "steady" and sound_drive <= 0.015:
                frac = 0.36
            else:
                frac = max(0.16, min(1.0, float(lv)))
            bh = max(3.0 * sc, max_bh * frac)
            bx = bx0 + i * (bar_w + bar_gap)
            by = center_y - bh * 0.5
            p.drawRoundedRect(QRectF(bx, by, bar_w, bh), bar_w * 0.5, bar_w * 0.5)
