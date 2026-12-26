"""
gui/facade.py — Lightweight Notch-first Qt UI facade (`JarvisUI`) for JARVIS.

Replaces the heavy MainWindow HUD / 3D avatar / telemetry panels with a thin
`QObject` signal bridge (`_NotchHost`) driving `NotchWidget` directly, plus
lazy-loaded floating popups (`SetupOverlay`, `ProvidersOverlay`,
`JarvisDisplayWindow`, etc.) created only when requested.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import QEvent, QObject, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QKeySequence, QShortcut
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from gui.base import (
    API_FILE,
    BASE_DIR,
    CONFIG_DIR,
    _OS,
    _FramelessWindowResizeMixin,
    _load_app_fonts,
    _read_full_config,
    current_palette,
    retheme_all_widgets,
)
from gui.theme import C, DEFAULT_UI_COLOR, _NO_SCROLLBAR_STYLE, apply_ui_accent

logger = logging.getLogger("jarvis_ui")


class _RootShim:
    def __init__(self, app: QApplication, ui=None):
        self._app = app
        self._ui = ui

    def mainloop(self):
        try:
            self._app.exec()
        finally:
            if self._ui is not None:
                self._ui._is_closed = True

    def protocol(self, *_):
        pass


def _auto_ui_scale() -> float:
    """Compute DPI-safe UI scale from primary screen height on Windows."""
    if sys.platform != "win32":
        return 1.0
    try:
        import ctypes

        user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
        hdc = user32.GetDC(0)
        try:
            physical_h = gdi32.GetDeviceCaps(hdc, 117)  # DESKTOPVERTRES
        finally:
            user32.ReleaseDC(0, hdc)
        percent = ctypes.windll.shcore.GetScaleFactorForDevice(0) or 100
        logical_h = physical_h * 100.0 / percent
    except Exception:
        return 1.0
    return max(1.0, min(2.0, round(logical_h / 900.0 * 20) / 20))


def _apply_ui_scale() -> None:
    """Set Qt's global scale factor before QApplication exists."""
    if QApplication.instance() is not None or os.environ.get("QT_SCALE_FACTOR"):
        return
    try:
        from memory.config_manager import get_ui_scale

        scale = get_ui_scale() or _auto_ui_scale()
    except Exception:
        scale = _auto_ui_scale()
    if abs(scale - 1.0) > 0.01:
        os.environ["QT_SCALE_FACTOR"] = f"{scale:.2f}"


class _HistoryLog:
    """Zero-widget in-memory conversation/system log backing NotchSettingsOverlay."""

    def __init__(self, maxlen: int = 400):
        self._lines: list[str] = []
        self._maxlen = maxlen

    def append_log(self, text: str) -> None:
        line = str(text or "").strip()
        if not line:
            return
        self._lines.append(line)
        if len(self._lines) > self._maxlen:
            self._lines = self._lines[-self._maxlen :]

    def toPlainText(self) -> str:
        return "\n".join(self._lines)


class _PopupShell(_FramelessWindowResizeMixin, QWidget):
    """Lightweight frameless floating host for lazy overlays and display windows."""

    def __init__(
        self,
        child: QWidget,
        w: int = 560,
        h: int = 520,
        title: str = "JARVIS",
        display_role: str = "",
        geometry: QRect | None = None,
        maximizable: bool = False,
        drag_handles: tuple[QWidget, ...] = (),
    ):
        super().__init__(None)
        self._display_role = str(display_role or "")
        self._maximizable = bool(maximizable)
        self._is_maximized_disp = False
        self._max_btn: QPushButton | None = None
        self._drag_handles: tuple[QWidget, ...] = tuple(drag_handles or ())
        self.setWindowTitle(title)
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        flags |= Qt.WindowType.Window if self._display_role else Qt.WindowType.Tool
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setMinimumSize(260, 220)
        self._init_frameless_resize()

        if geometry is not None:
            self.setGeometry(geometry)
        else:
            scr = QApplication.primaryScreen()
            avail = scr.availableGeometry() if scr else QRect(0, 0, 1280, 720)
            ww = min(int(w), max(360, avail.width() - 32))
            hh = min(int(h), max(300, avail.height() - 32))
            self.setGeometry(
                avail.left() + (avail.width() - ww) // 2,
                avail.top() + (avail.height() - hh) // 2,
                ww,
                hh,
            )
        self._normal_geom = self.geometry()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        child.setParent(self)
        lay.addWidget(child)

        child.setMouseTracking(True)
        child.installEventFilter(self)
        for dh in self._drag_handles:
            try:
                dh.setMouseTracking(True)
                dh.installEventFilter(self)
            except Exception:
                pass

        # Auto-close shell when overlay hides itself
        self._child = child
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(200)
        self._watch_timer.timeout.connect(self._check_child_hidden)
        self._watch_timer.start()

    def set_maximize_button(self, btn: QPushButton | None) -> None:
        self._max_btn = btn

    def toggle_maximize(self) -> None:
        if not self._maximizable:
            return
        scr = self.screen() or QApplication.primaryScreen()
        avail = scr.availableGeometry() if scr else QRect(0, 0, 1280, 720)
        if not self._is_maximized_disp:
            self._normal_geom = self.geometry()
            self._is_maximized_disp = True
            self.setGeometry(avail)
            if self._max_btn is not None:
                self._max_btn.setText("❐")
                self._max_btn.setToolTip("Restore")
        else:
            self._is_maximized_disp = False
            if self._normal_geom is not None:
                self.setGeometry(self._normal_geom)
            if self._max_btn is not None:
                self._max_btn.setText("□")
                self._max_btn.setToolTip("Maximize")

    def mousePressEvent(self, event) -> None:
        if self._handle_mouse_press(event):
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._handle_mouse_move(event):
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._handle_mouse_release(event)
        super().mouseReleaseEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if self._filter_child_mouse_event(watched, event):
            return True
        if watched in self._drag_handles:
            et = event.type()
            if et == QEvent.Type.MouseButtonDblClick and event.button() == Qt.MouseButton.LeftButton:
                if self._maximizable:
                    self.toggle_maximize()
                    return True
            elif et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                if not getattr(self, "_is_maximized_disp", False):
                    self._drag_start = event.globalPosition().toPoint()
                    self._win_start = self.pos()
                    return True
            elif et == QEvent.Type.MouseMove and (event.buttons() & Qt.MouseButton.LeftButton):
                if getattr(self, "_drag_start", None) is not None and not getattr(self, "_is_maximized_disp", False):
                    delta = event.globalPosition().toPoint() - self._drag_start
                    self.move(self._win_start + delta)
                    return True
            elif et == QEvent.Type.MouseButtonRelease:
                self._handle_mouse_release(event)
        return super().eventFilter(watched, event)

    def _check_child_hidden(self) -> None:
        if self._child is None or (self._child.isHidden() and not self.isMinimized()):
            self._watch_timer.stop()
            self.close()

    def closeEvent(self, event) -> None:
        self._watch_timer.stop()
        super().closeEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)


class _NotchHost(QObject):
    """Lightweight Qt main-thread host owning NotchWidget and lazy popups (no MainWindow HUD)."""

    _log_sig = pyqtSignal(str)
    _state_sig = pyqtSignal(str)
    _content_sig = pyqtSignal(object)
    _codejob_sig = pyqtSignal(object)
    _reconfig_sig = pyqtSignal()
    _video_close_sig = pyqtSignal()
    _video_mute_sig = pyqtSignal(bool)
    _mute_sig = pyqtSignal(bool)
    _mute_state_sig = pyqtSignal(bool, str)
    _confirm_sig = pyqtSignal(str, str, str)
    _confirm_hide_sig = pyqtSignal()
    _quiz_sig = pyqtSignal(str, object, object)
    _quiz_hide_sig = pyqtSignal()
    _review_sig = pyqtSignal(str, str, object, object)
    _open_display_sig = pyqtSignal(str, str, str)
    _focus_display_sig = pyqtSignal(int)
    _maximize_display_sig = pyqtSignal(int)
    _minimize_display_sig = pyqtSignal(int)
    _close_display_sig = pyqtSignal(int)
    _stream_user_sig = pyqtSignal(str)
    _stream_reply_sig = pyqtSignal(str)
    _jarvis_window_sig = pyqtSignal(str)
    _jarvis_window_ctrl_sig = pyqtSignal(str)
    _slide_alert_sig = pyqtSignal(str, str)
    _reminders_sig = pyqtSignal(str)
    _tasks_sig = pyqtSignal(str)
    _memory_actions_sig = pyqtSignal(str)
    _screen_glow_sig = pyqtSignal(int)
    _guided_cursor_sig = pyqtSignal(object)
    _guided_cursor_hide_sig = pyqtSignal()
    _refresh_audio_sig = pyqtSignal()
    _audio_status_sig = pyqtSignal(object)
    _model_picker_sig = pyqtSignal()
    _watcher_badge_sig = pyqtSignal(str, bool)
    _gesture_state_sig = pyqtSignal(bool)
    _telemetry_sig = pyqtSignal()
    _phone_link_controls_sig = pyqtSignal()
    _show_clock_sig = pyqtSignal(int, str)
    _show_timer_sig = pyqtSignal(float, str)
    _hide_center_sig = pyqtSignal()
    _search_dock_min_sig = pyqtSignal()
    _notch_state_sig = pyqtSignal(str)
    _notch_alert_sig = pyqtSignal(str, str, str)
    _notch_transcript_sig = pyqtSignal(str)
    _notch_visemes_sig = pyqtSignal(object, float, float)
    _notch_audio_sig = pyqtSignal(float)
    _notch_learning_sig = pyqtSignal(bool)

    def __init__(self, start_minimized: bool = True):
        super().__init__(None)
        _cfg = _read_full_config()
        self._assistant_name: str = (_cfg.get("assistant_name") or "JARVIS").strip()
        _ui_color = (_cfg.get("ui_color") or "").strip()
        if _ui_color and _ui_color.lower() != DEFAULT_UI_COLOR:
            apply_ui_accent(_ui_color)

        self._is_closed = False
        self._muted = False
        self._state = "LISTENING"
        self._notch_active = True
        self._is_minimized_top = True
        self._log = _HistoryLog()
        self._notch = None
        self._popups: list[QWidget] = []
        self._displays: dict[int, Any] = {}
        self._display_counter = 0
        self._display_order_counter = 0
        self._reserved_display_ids: set[int] = set()
        self._minimized_display_ids: set[int] = set()
        self._screen_glow_overlay = None
        self._guided_cursor_overlay = None
        self._reminders_dock = None
        self._tasks_dock = None
        self._memory_actions_dock = None
        self._remote_overlay = None
        self._tray = None
        self._pilot_pill = None

        # Callbacks wired by JarvisLive
        self.on_text_command = None
        self.on_remote_clicked = None
        self.on_interrupt = None
        self.on_mute_toggle = None
        self.on_voice_change = None
        self.on_audio_device_change = None
        self.on_engine_change = None
        self.request_engine_switch = None
        self.get_plugins = None
        self.get_plugin_settings = None
        self.on_wake_toggle = None
        self.on_wake_manual = None
        self.on_wake_install = None
        self.on_wake_settings_changed = None
        self.wake_is_ready = None
        self.wake_get_state = None
        self.on_auto_sleep_toggle = None
        self.auto_sleep_is_enabled = None
        self.on_routing_mode_change = None
        self.get_routing_mode = None
        self.on_push_to_talk = None
        self.ptt_hold = None
        self.request_say = None

        # Connect signals
        self._log_sig.connect(self._on_log_line)
        self._state_sig.connect(self._apply_state)
        self._content_sig.connect(self._show_content)
        self._codejob_sig.connect(self._show_code_job)
        self._reconfig_sig.connect(self._show_setup)
        self._confirm_sig.connect(self._show_confirm_banner)
        self._confirm_hide_sig.connect(self._hide_confirm_banner)
        self._quiz_sig.connect(self._show_quiz)
        self._quiz_hide_sig.connect(self._hide_quiz)
        self._review_sig.connect(self._show_review)
        self._open_display_sig.connect(self._on_open_display)
        self._focus_display_sig.connect(self._on_focus_display)
        self._maximize_display_sig.connect(self._on_maximize_display_win)
        self._minimize_display_sig.connect(self._on_minimize_display_win)
        self._close_display_sig.connect(self._on_close_display_win)
        self._stream_user_sig.connect(self._on_stream_user)
        self._stream_reply_sig.connect(self._on_stream_reply)
        self._jarvis_window_sig.connect(self._on_jarvis_window_control)
        self._jarvis_window_ctrl_sig.connect(self._on_jarvis_window_control)
        self._slide_alert_sig.connect(self._show_slide_alert)
        self._reminders_sig.connect(self._show_reminders)
        self._tasks_sig.connect(self._show_tasks)
        self._memory_actions_sig.connect(self._show_memory_actions)
        self._screen_glow_sig.connect(self._on_screen_glow)
        self._guided_cursor_sig.connect(self._on_guided_cursor)
        self._guided_cursor_hide_sig.connect(self._on_guided_cursor_hide)
        try:
            from actions import desktop_input

            desktop_input.set_cursor_observer(
                lambda st: self._guided_cursor_hide_sig.emit() if st is None else self._guided_cursor_sig.emit(dict(st))
            )
        except Exception:
            pass
        self._model_picker_sig.connect(self._open_local_model_picker)
        self._telemetry_sig.connect(self._show_telemetry)
        self._phone_link_controls_sig.connect(self._open_phone_link_settings)
        self._show_clock_sig.connect(self._on_show_clock)
        self._show_timer_sig.connect(self._on_show_timer)
        self._hide_center_sig.connect(self._on_hide_center_overlay)
        self._mute_sig.connect(self._set_muted)
        self._mute_state_sig.connect(self._sync_mute_state)
        self._notch_state_sig.connect(self._on_notch_state)
        self._notch_alert_sig.connect(self._on_notch_alert)
        self._notch_transcript_sig.connect(self._on_notch_transcript)
        self._notch_visemes_sig.connect(self._on_notch_visemes)
        self._notch_audio_sig.connect(self._on_notch_audio)
        self._notch_learning_sig.connect(self._on_notch_learning)

        self._bus_session_state_cb = None
        try:
            from ui.event_bus import get_ui_event_bus

            def _on_bus_state(data):
                if self._is_closed:
                    return
                st = str(data.get("to") or data.get("state") or "") if isinstance(data, dict) else str(data or "")
                if st:
                    try:
                        self._notch_state_sig.emit(st)
                    except RuntimeError:
                        pass

            self._bus_session_state_cb = _on_bus_state
            get_ui_event_bus().subscribe("session.state", _on_bus_state)
        except Exception:
            pass

        self._screen_time_svc = None
        try:
            app_inst = QApplication.instance()
            if app_inst is not None and app_inst.platformName() != "offscreen":
                from services.screen_time import get_screen_time_tracker

                self._screen_time_svc = get_screen_time_tracker()
                self._screen_time_svc.start()
        except Exception:
            pass

        self._ready = self._check_config()
        notch = self._ensure_notch()
        try:
            from gui.pilot_pill import init_pilot_pill_host

            init_pilot_pill_host()
        except Exception:
            pass
        try:
            from gui.tray import create_tray_if_available

            self._tray = create_tray_if_available(
                assistant_name=self._assistant_name,
                on_toggle_notch=self._on_notch_restore,
                on_expand_notch=notch.expand,
                on_collapse_notch=lambda: notch.collapse(force=True),
                on_toggle_mute=self._toggle_mute,
                on_wake=self._tap_wake_manual,
                on_interrupt=self._do_interrupt,
                on_open_settings=self._expand_settings_matrix,
                on_toggle_pilot=self._toggle_pilot_from_tray,
                on_quit=self.shutdown_application,
            )
        except Exception:
            self._tray = None
        if not self._ready:
            self._show_setup()
        elif start_minimized:
            notch.show_collapsed()
        else:
            notch.show_collapsed()
            notch.expand()

    def _ensure_notch(self):
        if self._notch is None:
            from gui.notch import NotchWidget

            notch = NotchWidget(
                main_win=self,
                style="notch",
                assistant_name=self._assistant_name,
            )
            notch.restore_requested.connect(self._on_notch_restore)
            notch.expand_hud_requested.connect(self._expand_settings_matrix)
            notch.mute_toggled.connect(self._toggle_mute)
            notch.sleep_wake_requested.connect(self._tap_wake_manual)
            notch.stop_requested.connect(self._do_interrupt)
            notch.shutdown_requested.connect(self.shutdown_application)
            notch.confirm_answered.connect(self._on_confirm_answered)
            notch.worker_approval_answered.connect(self._on_notch_worker_approval)
            notch.mini_style_selected.connect(self._apply_mini_style_change)

            sc_mute = QShortcut(QKeySequence("F4"), notch)
            sc_mute.activated.connect(self._toggle_mute)
            sc_intr = QShortcut(QKeySequence("Escape"), notch)
            sc_intr.activated.connect(self._do_interrupt)

            self._notch = notch
        return self._notch

    def _on_notch_restore(self) -> None:
        notch = self._ensure_notch()
        if notch._progress < 0.35:
            notch.expand()
        else:
            notch.collapse()

    def _expand_settings_matrix(self) -> None:
        notch = self._ensure_notch()
        notch.expand()
        if notch._overlay_mode != "settings":
            notch._toggle_settings_overlay()

    def _check_config(self) -> bool:
        try:
            from memory.config_manager import is_configured

            if is_configured():
                return True
        except Exception:
            pass
        if not API_FILE.exists():
            return False
        try:
            d = json.loads(API_FILE.read_text(encoding="utf-8"))
            return bool(d.get("gemini_api_key")) and bool(d.get("os_system"))
        except Exception:
            return False

    def _track_popup(self, w: QWidget) -> None:
        self._popups.append(w)
        try:
            w.destroyed.connect(lambda: self._popups.remove(w) if w in self._popups else None)
        except Exception:
            pass

    def _open_overlay_popup(
        self,
        ov: QWidget,
        w: int = 560,
        h: int = 520,
        title: str = "JARVIS",
        display_role: str = "",
        maximizable: bool = False,
        drag_handles: tuple[QWidget, ...] = (),
    ) -> _PopupShell:
        positioned_roles = ("search", "news", "email", "normal")
        geom = self._compute_display_geometry(display_role, w, h) if display_role in positioned_roles else None
        shell = _PopupShell(
            ov,
            w=w,
            h=h,
            title=title,
            display_role=display_role,
            geometry=geom,
            maximizable=maximizable,
            drag_handles=drag_handles,
        )
        if display_role in positioned_roles:
            shell._display_order = self._next_display_order()
        self._track_popup(shell)
        ov.show()
        shell.show()
        shell.raise_()
        shell.activateWindow()
        return shell

    # ── Notch Signal Slots ──────────────────────────────────────────────────

    def _toggle_pilot_from_tray(self) -> None:
        try:
            from gui.pilot_pill import toggle_pilot_pill

            toggle_pilot_pill()
        except Exception:
            pass

    def _on_notch_state(self, state: str) -> None:
        if self._is_closed:
            return
        self._state = str(state or "IDLE").upper()
        if self._notch is not None:
            self._notch.set_state(self._state)
        if self._tray is not None:
            self._tray.set_state(self._state, self._muted)

    def _on_notch_alert(self, title: str, message: str, kind: str) -> None:
        if not self._is_closed:
            self._ensure_notch().show_alert(title, message, kind=kind)

    def _on_notch_transcript(self, text: str) -> None:
        if not self._is_closed and self._notch is not None:
            self._notch.set_transcript(text)

    def _on_notch_visemes(self, frames: object, hop: float, at: float) -> None:
        if not self._is_closed and self._notch is not None:
            self._notch.push_visemes(frames, hop, at)

    def _on_notch_audio(self, level: float) -> None:
        if not self._is_closed and self._notch is not None:
            self._notch.set_audio_level(level)

    def _on_notch_learning(self, observing: bool) -> None:
        if not self._is_closed and self._notch is not None:
            self._notch.set_learning_observing(bool(observing))

    def _on_show_clock(self, duration_sec: int, style: str) -> None:
        if not self._is_closed:
            self._ensure_notch().show_clock(duration_sec=duration_sec, style=style)

    def _on_show_timer(self, duration_sec: float, label: str) -> None:
        if not self._is_closed:
            self._ensure_notch().show_timer(duration_sec=duration_sec, label=label)

    def _on_hide_center_overlay(self) -> None:
        if not self._is_closed and self._notch is not None:
            self._notch.clear_timer_overlay()

    def _on_log_line(self, text: str) -> None:
        self._log.append_log(text)
        asst = self._assistant_name.upper()
        if text.startswith("You: "):
            clean_u = text[5:].strip()
            if self._notch is not None and clean_u:
                self._notch.set_transcript(f"You: {clean_u}")
        elif text.startswith(f"{asst}: ") or text.startswith("JARVIS: "):
            idx = text.find(": ")
            clean_r = text[idx + 2 :].strip()
            if self._notch is not None and clean_r:
                self._notch.set_transcript(clean_r)

    def _on_stream_user(self, text: str) -> None:
        if self._notch is not None and str(text or "").strip():
            self._notch.set_transcript(f"You: {str(text).strip()}", record=False)

    def _on_stream_reply(self, text: str) -> None:
        if self._notch is not None and str(text or "").strip():
            self._notch.set_transcript(str(text).strip(), record=False)

    def _apply_state(self, state: str) -> None:
        st = str(state or "IDLE").upper()
        self._state = st
        if self._notch is not None:
            self._notch.set_state(st)
        if self._tray is not None:
            self._tray.set_state(st, self._muted)
        try:
            from core.telemetry_service import get_event_bus

            get_event_bus().emit_status_pill(agent_state=st)
            get_event_bus().emit_event("STATE", f"state -> {st.lower()}", level="info")
        except Exception:
            pass

    def _do_interrupt(self) -> None:
        if self.on_interrupt:
            self.on_interrupt()

    def _toggle_mute(self) -> None:
        if self.on_mute_toggle:
            try:
                self.on_mute_toggle()
                return
            except Exception:
                pass
        self._set_muted(not self._muted)

    def _sync_mute_state(self, muted: bool, hud_state: str = "") -> None:
        self._muted = bool(muted)
        target = (hud_state or ("MUTED" if self._muted else "LISTENING")).upper()
        self._apply_state(target)
        if self._notch is not None:
            self._notch.set_muted(self._muted)

    def _set_muted(self, muted: bool, note: str = "") -> None:
        muted = bool(muted)
        if muted == self._muted:
            return
        self._muted = muted
        if self._notch is not None:
            self._notch.set_muted(muted)
        if muted:
            self._apply_state("MUTED")
            self._log.append_log("SYS: Microphone muted." + (f" {note}" if note else ""))
        else:
            self._apply_state("LISTENING")
            self._log.append_log("SYS: Microphone active." + (f" {note}" if note else ""))

    def _tap_wake_manual(self) -> None:
        if self.on_wake_manual:
            try:
                self.on_wake_manual()
            except Exception:
                pass

    # ── Confirmation & Approvals ────────────────────────────────────────────

    def _show_confirm_banner(self, title: str, detail: str, tier: str = "MEDIUM") -> None:
        self._ensure_notch().show_confirm(title, detail, tier=tier)

    def _hide_confirm_banner(self) -> None:
        if self._notch is not None and getattr(self._notch, "_proactive_mode", None) == "confirm":
            self._notch.hide_confirm()

    def _on_confirm_answered(self, accepted: bool) -> None:
        from core.confirm import ConfirmationManager, resolve_ui_confirm

        try:
            if ConfirmationManager.get_pending() is None and resolve_ui_confirm(accepted):
                self._hide_confirm_banner()
                return
            if not accepted:
                self._hide_confirm_banner()
                ConfirmationManager.resolve_by_button(False)
            else:
                executed, _msg = ConfirmationManager.resolve_by_button(True, player=self)
                if executed:
                    self._hide_confirm_banner()
                else:
                    if self._notch is not None and getattr(self._notch, "_proactive_mode", None) == "confirm":
                        self._notch.set_confirm_button_confirmed(True)
                    self._log.append_log("SYS: Button confirmed. Please speak confirmation to execute.")
        except Exception as exc:
            self._hide_confirm_banner()
            self._log.append_log(f"ERR: Confirmation failed — {exc}")

    def _on_notch_worker_approval(self, task_id: str, approved: bool) -> None:
        def _work():
            try:
                from core.dispatcher import BackgroundWorkflowDispatcher

                BackgroundWorkflowDispatcher.get_instance().resolve_worker_approval(task_id, bool(approved))
            except Exception:
                pass

        threading.Thread(target=_work, daemon=True, name="notch-worker-approval").start()

    def _show_slide_alert(self, title: str, message: str) -> None:
        if str(title or "").strip().upper().startswith("ANTIGRAVITY"):
            return
        self._ensure_notch().show_alert(title, message, kind="alert")

    def _show_code_job(self, job: dict) -> None:
        if job:
            self._ensure_notch().show_task_progress(job)

    # ── Settings & Popups (Lazy) ────────────────────────────────────────────

    def _apply_mini_style_change(self, style: str) -> None:
        from memory.config_manager import save_mini_style

        norm = save_mini_style(style)
        if self._notch is not None:
            self._notch.set_style(norm)

    def _preview_ui_color(self, hex_color: str) -> None:
        old = current_palette()
        if apply_ui_accent(hex_color):
            retheme_all_widgets(old, current_palette())
            if self._notch is not None:
                self._notch.retheme()

    def _show_setup(self) -> None:
        from gui.overlays import SetupOverlay

        ov = SetupOverlay()
        ov.done.connect(self._on_setup_done)
        self._open_overlay_popup(ov, w=460, h=390, title="JARVIS Initialisation")

    def _on_setup_done(self, key: str, os_name: str) -> None:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        API_FILE.write_text(
            json.dumps({"gemini_api_key": key, "os_system": os_name}, indent=4),
            encoding="utf-8",
        )
        self._ready = True
        self._apply_state("LISTENING")
        self._assistant_name = _read_full_config().get("assistant_name", "JARVIS") or "JARVIS"
        self._log.append_log(f"SYS: Initialised. OS={os_name.upper()}. {self._assistant_name} online.")
        self._ensure_notch().show_collapsed()

    def _open_customize(self) -> None:
        from gui.overlays import CustomizeOverlay
        from memory.config_manager import get_mini_style

        cfg = _read_full_config()
        ov = CustomizeOverlay(
            cfg.get("assistant_name", "JARVIS") or "JARVIS",
            cfg.get("user_name", ""),
            cfg.get("ui_color", "") or DEFAULT_UI_COLOR,
            cfg.get("voice_name", ""),
            mini_style=get_mini_style(),
        )
        ov.on_preview = self._preview_ui_color
        ov.mini_style_selected.connect(self._apply_mini_style_change)
        ov.saved.connect(self._apply_name_update)
        self._open_overlay_popup(ov, w=CustomizeOverlay._OW, h=CustomizeOverlay._OH, title="Customize JARVIS")

    def _apply_name_update(self, name: str, user_name: str, ui_color: str = "", voice: str = "") -> None:
        self._assistant_name = name.strip() or "JARVIS"
        if self._notch is not None:
            self._notch._assistant_name = self._assistant_name.upper()
            self._notch.update()
        if ui_color:
            self._preview_ui_color(ui_color)
        voice_changed = False
        if voice:
            from memory.config_manager import get_voice, save_voice

            if voice != get_voice():
                save_voice(voice)
                voice_changed = True
        try:
            data = _read_full_config()
            data["assistant_name"] = self._assistant_name
            data["user_name"] = user_name.strip()
            if ui_color:
                data["ui_color"] = ui_color.strip().lower()
            API_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")
        except Exception as exc:
            self._log.append_log(f"ERR: Config save failed — {exc}")
        if voice_changed and self.on_voice_change:
            self.on_voice_change()

    def _open_providers(self) -> None:
        from gui.providers_panel import ProvidersOverlay

        ov = ProvidersOverlay()
        ov.changed.connect(self._on_providers_applied)
        ov.adjustSize()
        self._open_overlay_popup(ov, w=max(560, ov.width()), h=max(480, ov.height()), title="Providers")

    def _on_providers_applied(self) -> None:
        if self.on_engine_change:
            self.on_engine_change()
        elif self.request_engine_switch:
            from memory import config_manager

            self.request_engine_switch(config_manager.get_active_engine())
        elif self.on_audio_device_change:
            self.on_audio_device_change()

    def _open_plugin_manager(self) -> None:
        from gui.overlays import PluginManagerOverlay

        plugins = self.get_plugins() if self.get_plugins else []
        ov = PluginManagerOverlay(plugins)
        ov.adjustSize()
        self._open_overlay_popup(ov, w=max(540, ov.width()), h=max(460, ov.height()), title="Plugins")

    def _open_plugin_settings(self) -> None:
        from gui.settings_overlays import PluginSettingsOverlay

        sections = self.get_plugin_settings() if self.get_plugin_settings else []
        ov = PluginSettingsOverlay(sections)
        self._open_overlay_popup(ov, w=max(480, getattr(PluginSettingsOverlay, "_OW", 460)), h=520, title="Plugin Settings")

    def _open_confirmation_tiers(self) -> None:
        from gui.overlays import ConfirmationTiersOverlay

        ov = ConfirmationTiersOverlay()
        self._open_overlay_popup(
            ov, w=getattr(ConfirmationTiersOverlay, "_OW", 540), h=580, title="Confirmation Tiers"
        )

    def _open_permissions_drawer(self) -> None:
        from gui.settings_overlays import PermissionsDrawerOverlay

        ov = PermissionsDrawerOverlay()
        self._open_overlay_popup(
            ov, w=getattr(PermissionsDrawerOverlay, "_OW", 640), h=600, title="Permissions"
        )

    def _open_memory_panel(self) -> None:
        from gui.overlays import MemoryOverlay

        ov = MemoryOverlay()
        ov.adjustSize()
        self._open_overlay_popup(ov, w=max(520, ov.width()), h=max(460, ov.height()), title="Memory")

    def _open_remote(self) -> None:
        if not self.on_remote_clicked:
            self._log.append_log("SYS: Dashboard not running — remote unavailable.")
            return
        res = self.on_remote_clicked()
        if not res:
            return
        from gui.settings_overlays import RemoteKeyOverlay

        url = res[0]
        key = res[1]
        auto = res[2] if len(res) >= 3 else ""
        manual = res[3] if len(res) >= 4 else url
        berr = res[4] if len(res) >= 5 else ""
        ov = RemoteKeyOverlay(url, key, auto_login_url=auto, manual_url=manual, expiry_secs=600, bind_error=berr)
        ov.set_new_key_callback(self.on_remote_clicked)
        self._remote_overlay = ov
        self._open_overlay_popup(ov, w=RemoteKeyOverlay._OW, h=RemoteKeyOverlay._OH, title="Remote Access")

    def _open_phone_link_settings(self) -> None:
        from gui.settings_overlays import PhoneLinkControlsOverlay

        ov = PhoneLinkControlsOverlay()
        self._open_overlay_popup(ov, w=480, h=420, title="Phone Link")

    def _open_local_model_picker(self, can_switch_to_gemini: bool = False) -> None:
        from gui.overlays import LocalModelPickerOverlay

        ov = LocalModelPickerOverlay(can_switch_to_gemini=can_switch_to_gemini)
        ov.model_selected.connect(self._on_local_model_chosen)
        ov.switch_to_gemini.connect(self._on_switch_to_gemini)
        ov.adjustSize()
        self._open_overlay_popup(ov, w=max(480, ov.width()), h=max(360, ov.height()), title="Select Model")

    def _on_local_model_chosen(self, model_name: str) -> None:
        from memory import config_manager

        config_manager.configure_local_ollama_model(model_name)
        config_manager.set_active_engine(config_manager.ENGINE_LOCAL)
        if self.request_engine_switch:
            self.request_engine_switch(config_manager.ENGINE_LOCAL)
        elif self.on_engine_change:
            self.on_engine_change()

    def _on_switch_to_gemini(self) -> None:
        from memory import config_manager

        config_manager.set_active_engine(config_manager.ENGINE_GEMINI_LIVE)
        if self.request_engine_switch:
            self.request_engine_switch(config_manager.ENGINE_GEMINI_LIVE)
        elif self.on_engine_change:
            self.on_engine_change()

    def _toggle_brain_engine(self) -> None:
        from memory import config_manager

        cur = config_manager.get_active_engine()
        self._open_local_model_picker(can_switch_to_gemini=(cur == config_manager.ENGINE_LOCAL))

    def _toggle_wake_word(self) -> None:
        from memory.config_manager import get_wake_word_enabled, save_wake_word_enabled

        nxt = not get_wake_word_enabled()
        save_wake_word_enabled(nxt)
        if self.on_wake_toggle:
            threading.Thread(target=lambda: self.on_wake_toggle(nxt), daemon=True, name="wake-toggle").start()

    def _toggle_ptt(self) -> None:
        from memory.config_manager import get_push_to_talk_enabled, save_push_to_talk_enabled

        nxt = not get_push_to_talk_enabled()
        save_push_to_talk_enabled(nxt)
        if self.on_push_to_talk:
            try:
                self.on_push_to_talk(nxt)
            except Exception:
                pass

    def _toggle_brief(self) -> None:
        from memory.config_manager import get_brief_enabled, save_brief_enabled

        save_brief_enabled(not get_brief_enabled())

    def _toggle_autostart(self) -> None:
        try:
            if _OS == "Windows":
                import winreg

                script = str(BASE_DIR / "main.py")
                reg = winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run",
                    0,
                    winreg.KEY_ALL_ACCESS,
                )
                try:
                    winreg.QueryValueEx(reg, "JARVIS_AI")
                    winreg.DeleteValue(reg, "JARVIS_AI")
                except FileNotFoundError:
                    pythonw = Path(sys.executable).parent / "pythonw.exe"
                    exe = str(pythonw if pythonw.exists() else sys.executable)
                    winreg.SetValueEx(reg, "JARVIS_AI", 0, winreg.REG_SZ, f'"{exe}" "{script}"')
                winreg.CloseKey(reg)
        except Exception:
            pass

    def _on_mic_combo_changed(self, text: str) -> None:
        from core.audio_devices import DEFAULT_LABEL, DEFAULT_VALUE
        from memory.config_manager import save_conversation_microphone

        val = DEFAULT_VALUE if (not text or text == DEFAULT_LABEL) else text
        save_conversation_microphone(val)
        if self.on_audio_device_change:
            threading.Thread(target=self.on_audio_device_change, daemon=True, name="ui-mic-apply").start()

    def _on_spk_combo_changed(self, text: str) -> None:
        from core.audio_devices import DEFAULT_LABEL, DEFAULT_VALUE
        from memory.config_manager import save_output_device

        val = DEFAULT_VALUE if (not text or text == DEFAULT_LABEL) else text
        save_output_device(val)
        if self.on_audio_device_change:
            threading.Thread(target=self.on_audio_device_change, daemon=True, name="ui-spk-apply").start()

    def _on_voice_combo_changed(self, text: str) -> None:
        from memory.config_manager import get_voice, save_voice

        if text and text != get_voice():
            save_voice(text)
            if self.on_voice_change:
                threading.Thread(target=self.on_voice_change, daemon=True, name="ui-voice-apply").start()

    # ── Display & Floating Content Windows (Lazy) ───────────────────────────

    def _get_next_display_id(self, reserve: bool = False) -> int:
        self._display_counter += 1
        while self._display_counter in self._displays or self._display_counter in self._reserved_display_ids:
            self._display_counter += 1
        if reserve:
            self._reserved_display_ids.add(self._display_counter)
        return self._display_counter

    def _next_display_order(self) -> int:
        self._display_order_counter += 1
        return self._display_order_counter

    @staticmethod
    def _classify_display_role(payload=None, title: str = "") -> str:
        kind = str(getattr(payload, "kind", "") or "").strip().lower()
        t_low = str(title or "").strip().lower()
        if kind == "emails" or (
            re.search(r"\b(emails?|gmail|inbox)\b", t_low) and "reply" not in t_low
        ):
            return "email"
        if kind == "search" or re.search(r"\bsearch\b", t_low):
            return "search"
        if kind == "news" or re.search(r"\bnews\b", t_low):
            return "news"
        return "normal"

    def _target_display_screen(self):
        if self._notch is not None:
            try:
                return self._notch._target_screen()
            except Exception:
                pass
        return QApplication.primaryScreen()

    def _visible_display_windows(self, roles: tuple[str, ...] | str, exclude: QWidget | None = None) -> list[QWidget]:
        role_set = (roles,) if isinstance(roles, str) else tuple(roles)
        candidates = list(self._displays.values()) + [
            p for p in self._popups if getattr(p, "_display_role", "") in ("search", "news", "email", "normal")
        ]
        out: list[QWidget] = []
        for w in candidates:
            if w is None or w is exclude:
                continue
            if getattr(w, "_display_role", "normal") not in role_set:
                continue
            try:
                if not w.isVisible() or w.isMinimized():
                    continue
            except RuntimeError:
                continue
            out.append(w)
        out.sort(key=lambda w: int(getattr(w, "_display_order", 0)))
        return out

    def _compute_display_geometry(
        self,
        role: str,
        base_w: int,
        base_h: int,
        exclude: QWidget | None = None,
    ) -> QRect:
        scr = self._target_display_screen()
        avail = scr.availableGeometry() if scr else QRect(0, 0, 1280, 720)
        margin = 18
        top_clearance = 28

        if role in ("search", "news"):
            # Search & News appear on the left side with medium width and larger height.
            max_w = max(320, avail.width() - margin * 2)
            max_h = max(300, avail.height() - top_clearance - margin)
            w = min(max_w, max(320, min(520, int(round(avail.width() * 0.34)))))
            h = min(max_h, max(460, int(round(avail.height() * 0.84))))
            base_x = avail.left() + margin
            base_y = avail.top() + max(top_clearance, (avail.height() - h) // 2)

            existing = self._visible_display_windows(("search", "news"), exclude=exclude)
            if not existing:
                return QRect(base_x, base_y, w, h)

            cur = existing[-1]
            step = 24
            x = cur.x() + step
            y = cur.y() + step
            max_left_x = avail.left() + max(margin, (avail.width() // 2) - w)
            if x > max_left_x:
                x = base_x
            if y + h > avail.bottom() - margin:
                y = avail.top() + top_clearance
            return QRect(x, y, w, h)

        if role == "email":
            # Email displays appear on the right side with shorter width and longer height.
            half_limit = max(240, (avail.width() // 2) - margin * 2)
            max_h = max(320, avail.height() - top_clearance - margin)
            target_w = min(410, max(280, int(round(avail.width() * 0.23))))
            w = min(half_limit, target_w)
            h = min(max_h, max(480, int(round(avail.height() * 0.86))))
            base_x = avail.right() - w - margin + 1
            base_y = avail.top() + max(top_clearance, (avail.height() - h) // 2)

            existing = self._visible_display_windows("email", exclude=exclude)
            if not existing:
                return QRect(base_x, base_y, w, h)

            cur = existing[-1]
            step = 24
            x = cur.x() - step
            y = cur.y() + step
            min_right_x = avail.left() + max(margin, avail.width() // 2)
            if x < min_right_x:
                x = base_x
            if y + h > avail.bottom() - margin:
                y = avail.top() + top_clearance
            return QRect(x, y, w, h)

        # Normal display: only normal displays open at center, cascading slightly right for next.
        max_w = max(320, avail.width() - margin * 2)
        max_h = max(240, avail.height() - top_clearance - margin)
        w = min(max_w, max(320, int(base_w)))
        h = min(max_h, max(240, int(base_h)))
        center_x = avail.left() + max(margin, (avail.width() - w) // 2)
        center_y = avail.top() + max(top_clearance, (avail.height() - h) // 2)

        existing = self._visible_display_windows("normal", exclude=exclude)
        if not existing:
            return QRect(center_x, center_y, w, h)

        cur = existing[-1]
        if getattr(cur, "_is_maximized_disp", False):
            return QRect(center_x, center_y, w, h)

        step_x = 44
        max_x = avail.right() - w - margin
        x = cur.x() + step_x
        if x > max_x:
            x = max_x if cur.x() < max_x else center_x
        min_y = avail.top() + top_clearance
        max_y = max(min_y, avail.bottom() - h - margin)
        y = max(min_y, min(int(cur.y()), max_y))
        return QRect(x, y, w, h)

    def _on_open_display(self, content_type: str, source, encoded_title: str) -> int:
        from gui.display_windows import JarvisDisplayWindow

        disp_id = None
        title = encoded_title
        if isinstance(encoded_title, str) and ":" in encoded_title:
            head, rest = encoded_title.split(":", 1)
            if head.isdigit():
                disp_id = int(head)
                title = rest
        if disp_id is None:
            disp_id = self._get_next_display_id(reserve=False)
        self._reserved_display_ids.discard(disp_id)

        win = JarvisDisplayWindow(disp_id, f"DISPLAY {disp_id}", content_type, source, title=title)
        role = self._classify_display_role(title=title)
        win._display_role = role
        win._display_order = self._next_display_order()
        win.set_maximizable(role == "normal" and win.content_type == "text")
        win.setGeometry(self._compute_display_geometry(role, win.width(), win.height(), exclude=win))
        win.closed.connect(self._on_display_closed)
        self._displays[disp_id] = win
        try:
            from gui import display_registry

            display_registry.register_display(
                disp_id,
                title=getattr(win, "title_text", title) or title,
                kind=win.content_type,
                qt_window_ref=win,
            )
        except Exception:
            pass
        win.show()
        win.raise_()
        return disp_id

    def _on_display_closed(self, disp_id: int) -> None:
        self._displays.pop(disp_id, None)
        self._minimized_display_ids.discard(disp_id)
        try:
            from gui import display_registry

            display_registry.unregister_display(disp_id)
        except Exception:
            pass

    def _all_display_windows(self) -> list[tuple[int, QWidget]]:
        items: list[tuple[int, QWidget]] = list(self._displays.items())
        for p in list(self._popups):
            did = getattr(p, "_display_id", None)
            if did is not None:
                items.append((int(did), p))
        return items

    def _on_focus_display(self, display_id: int) -> None:
        target = None
        if display_id:
            target = self._displays.get(display_id)
            if target is None:
                target = next((w for did, w in self._all_display_windows() if did == display_id), None)
        else:
            wins = self._all_display_windows()
            target = wins[-1][1] if wins else None
        if target is not None:
            target.show()
            target.raise_()
            target.activateWindow()

    def _on_maximize_display_win(self, display_id: int) -> None:
        wins = self._all_display_windows()
        targets = [w for did, w in wins if did == display_id] if display_id else [w for _, w in wins]
        for w in targets:
            if hasattr(w, "maximize_window"):
                w.maximize_window()
            elif hasattr(w, "toggle_maximize"):
                w.toggle_maximize()

    def _on_minimize_display_win(self, display_id: int) -> None:
        wins = self._all_display_windows()
        targets = [w for did, w in wins if did == display_id] if display_id else [w for _, w in wins]
        for w in targets:
            if hasattr(w, "minimize_to_dock"):
                w.minimize_to_dock()
            else:
                w.showMinimized()

    def _on_close_display_win(self, display_id: int) -> None:
        from gui import display_registry

        if display_id == 0:
            for d_id, w in self._all_display_windows():
                try:
                    display_registry.unregister_display(d_id)
                except Exception:
                    pass
                try:
                    w.close()
                except Exception:
                    pass
                if w in self._popups:
                    self._popups.remove(w)
            self._displays.clear()
        else:
            for d_id, w in self._all_display_windows():
                if d_id != display_id:
                    continue
                try:
                    display_registry.unregister_display(d_id)
                except Exception:
                    pass
                try:
                    w.close()
                except Exception:
                    pass
                if w in self._popups:
                    self._popups.remove(w)

    @staticmethod
    def _extract_indication_text(payload) -> Optional[str]:
        """Return compact single-paragraph text if payload is a status/indication, else None."""
        kind = str(getattr(payload, "kind", "") or "").strip().lower()
        if kind not in ("", "prose", "text", "briefing"):
            return None
        raw = str(getattr(payload, "raw", "") or "").strip()
        if not raw:
            items = getattr(payload, "items", None) or []
            if items and all(isinstance(b, tuple) and len(b) >= 2 and b[0] == "prose" for b in items):
                raw = "\n".join(str(b[1] or "") for b in items).strip()
            elif items and all(isinstance(b, str) for b in items):
                raw = "\n".join(items).strip()
        if not raw or len(raw) > 240 or raw.count("\n") > 3 or "```" in raw or "|" in raw:
            return None
        return raw

    def _show_content(self, payload) -> None:
        from core.domain.display import DisplayPayload
        from gui.display_renderers import build_content_widget
        from ui.display_parse import sniff

        if not isinstance(payload, DisplayPayload):
            payload = sniff(str(payload or ""), title="")
        title = (payload.title or "BRIEFING")[:48]

        # Short status/indication messages belong ONLY in the Notch, never a floating box.
        indication_body = self._extract_indication_text(payload)
        if indication_body is not None:
            self._ensure_notch().show_alert(title, indication_body, kind="alert")
            return

        host = QWidget()
        host.setObjectName("PopupContentHost")
        host.setStyleSheet(
            f"QWidget#PopupContentHost {{ background: {C.DARK}; border: 1px solid {C.BORDER}; border-radius: 8px; }}"
        )
        lay = QVBoxLayout(host)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(6)

        hdr_bar = QWidget(host)
        hdr_bar.setStyleSheet("background: transparent; border: none;")
        hdr_bar.setCursor(Qt.CursorShape.SizeAllCursor)
        hdr = QHBoxLayout(hdr_bar)
        hdr.setContentsMargins(2, 0, 2, 0)
        lbl = QLabel(title, hdr_bar)
        lbl.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        lbl.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        hdr.addWidget(lbl, 1)

        btn_css = (
            f"QPushButton {{ background: transparent; color: {C.TEXT_DIM}; border: 1px solid {C.BORDER}; "
            f"border-radius: 4px; padding: 2px 8px; }}"
            f"QPushButton:hover {{ color: {C.TEXT}; border-color: {C.PRI}; }}"
        )
        role = self._classify_display_role(payload=payload, title=title)
        payload_kind = str(getattr(payload, "kind", "") or "").strip().lower()
        maximizable = role == "normal" and payload_kind in ("text", "code")

        btn_min = QPushButton("—", hdr_bar)
        btn_min.setFixedSize(26, 22)
        btn_min.setToolTip("Minimize")
        btn_min.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_min.setStyleSheet(btn_css)
        hdr.addWidget(btn_min)

        btn_max: QPushButton | None = None
        if maximizable:
            btn_max = QPushButton("□", hdr_bar)
            btn_max.setFixedSize(26, 22)
            btn_max.setToolTip("Maximize")
            btn_max.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_max.setStyleSheet(btn_css)
            hdr.addWidget(btn_max)

        btn_close = QPushButton("✕", hdr_bar)
        btn_close.setFixedSize(26, 22)
        btn_close.setToolTip("Close")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setStyleSheet(btn_css)
        hdr.addWidget(btn_close)
        lay.addWidget(hdr_bar)

        w = build_content_widget(payload, host)
        lay.addWidget(w, 1)

        scr = self._target_display_screen()
        avail = scr.availableGeometry() if scr else QRect(0, 0, 1280, 720)
        raw_text = str(getattr(payload, "raw", "") or "")
        word_cnt = len(raw_text.split())
        if payload_kind in ("table", "code") or word_cnt >= 220:
            pop_w = min(avail.width() - 36, max(560, min(960, int(round(avail.width() * 0.62)))))
            pop_h = min(avail.height() - 48, max(460, min(780, int(round(avail.height() * 0.72)))))
        elif word_cnt >= 80:
            pop_w = min(avail.width() - 36, max(520, min(840, int(round(avail.width() * 0.54)))))
            pop_h = min(avail.height() - 48, max(420, min(680, int(round(avail.height() * 0.62)))))
        else:
            pop_w = min(avail.width() - 36, max(460, min(680, int(round(avail.width() * 0.46)))))
            pop_h = min(avail.height() - 48, max(360, min(540, int(round(avail.height() * 0.54)))))

        shell = self._open_overlay_popup(
            host,
            w=pop_w,
            h=pop_h,
            title=title,
            display_role=role,
            maximizable=maximizable,
            drag_handles=(hdr_bar, lbl),
        )
        disp_id = self._get_next_display_id(reserve=False)
        shell._display_id = disp_id
        try:
            from gui import display_registry

            display_registry.register_display(
                disp_id,
                title=title,
                kind=payload_kind or "text",
                qt_window_ref=shell,
            )
            shell.destroyed.connect(lambda _=None, did=disp_id: display_registry.unregister_display(did))
        except Exception:
            pass
        shell.set_maximize_button(btn_max)
        btn_min.clicked.connect(shell.showMinimized)
        if btn_max is not None:
            btn_max.clicked.connect(shell.toggle_maximize)
        btn_close.clicked.connect(shell.close)

    def _show_review(self, title: str, summary: str, findings, unclear) -> None:
        lines = [summary] if summary else []
        for f in findings or []:
            lines.append(f"• {f.get('heading', '')}: {f.get('detail', '')}")
        if unclear:
            lines.append("Unclear: " + "; ".join(str(u) for u in unclear))
        self._show_content("\n\n".join(lines) or title)

    def _show_quiz(self, topic: str, questions, grader=None) -> None:
        if questions:
            self._ensure_notch().show_alert(f"QUIZ · {topic or 'Session'}", f"{len(questions)} question(s) ready.", kind="alert")

    def _hide_quiz(self) -> None:
        pass

    def _show_reminders(self, scope: str = "upcoming") -> None:
        from gui.display_windows import RemindersDisplayWindow

        if self._reminders_dock is None:
            self._reminders_dock = RemindersDisplayWindow()
        self._reminders_dock.popup(scope)

    def _show_tasks(self, scope: str = "all") -> None:
        from gui.display_windows import TasksDisplayWindow

        if self._tasks_dock is None:
            self._tasks_dock = TasksDisplayWindow()
        self._tasks_dock.popup(scope)

    def _show_memory_actions(self, tab: str = "memory") -> None:
        from gui.display_windows import MemoryActionsDisplayWindow

        if self._memory_actions_dock is None:
            self._memory_actions_dock = MemoryActionsDisplayWindow()
        self._memory_actions_dock.popup(tab)

    def _show_telemetry(self) -> None:
        notch = self._ensure_notch()
        notch.expand()
        if notch._overlay_mode != "settings":
            notch._toggle_settings_overlay()
        if notch._settings_overlay is not None:
            notch._settings_overlay._seg.set_current("telemetry", emit_signal=True)

    def _on_screen_glow(self, duration_ms: int = 2500) -> None:
        from gui.overlays import ScreenGlowOverlay

        if self._screen_glow_overlay is None:
            self._screen_glow_overlay = ScreenGlowOverlay()
        scr = self._notch._target_screen() if self._notch is not None else None
        half_w = (self._notch.width() * 0.5) if (self._notch is not None and self._notch.isVisible()) else 90.0
        self._screen_glow_overlay.trigger_glow(int(duration_ms), target_screen=scr, notch_half_w=half_w)

    def _on_guided_cursor(self, state: dict) -> None:
        from gui.overlays import GuidedCursorOverlay

        if self._guided_cursor_overlay is None:
            self._guided_cursor_overlay = GuidedCursorOverlay()
        self._guided_cursor_overlay.update_state(state)

    def _on_guided_cursor_hide(self) -> None:
        if self._guided_cursor_overlay is not None:
            self._guided_cursor_overlay.hide_cursor()

    def _on_jarvis_window_control(self, action: str) -> None:
        act = (action or "").lower().strip()
        notch = self._ensure_notch()
        if act == "minimize":
            notch.collapse(force=True)
        elif act in ("maximize", "restore"):
            notch.expand()

    def shutdown_application(self) -> None:
        if self._is_closed:
            return
        self._is_closed = True
        try:
            if self._bus_session_state_cb is not None:
                from ui.event_bus import get_ui_event_bus

                get_ui_event_bus().unsubscribe("session.state", self._bus_session_state_cb)
                self._bus_session_state_cb = None
        except Exception:
            pass
        if self._screen_time_svc is not None:
            try:
                self._screen_time_svc.stop()
            except Exception:
                pass
        try:
            from actions import desktop_input

            desktop_input.set_cursor_observer(None)
        except Exception:
            pass
        if self._guided_cursor_overlay is not None:
            try:
                self._guided_cursor_overlay.hide_cursor()
                self._guided_cursor_overlay.close()
            except Exception:
                pass
        if self._screen_glow_overlay is not None:
            try:
                self._screen_glow_overlay.hide_glow()
                self._screen_glow_overlay.close()
            except Exception:
                pass
        for w in list(self._popups) + list(self._displays.values()):
            try:
                w.close()
            except Exception:
                pass
        self._popups.clear()
        self._displays.clear()
        try:
            from gui import display_registry

            display_registry.clear()
        except Exception:
            pass
        for dock in (self._reminders_dock, self._tasks_dock, self._memory_actions_dock):
            if dock is not None:
                try:
                    dock.close()
                except Exception:
                    pass
        if self._tray is not None:
            try:
                self._tray.hide()
                self._tray.deleteLater()
            except Exception:
                pass
            self._tray = None
        if self._notch is not None:
            try:
                self._notch.hide_notch()
                self._notch.close()
                self._notch.deleteLater()
            except Exception:
                pass
            self._notch = None
        try:
            from core import platform_hooks

            platform_hooks.call_hook("shutdown_jarvis")
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None and app.platformName() != "offscreen":
            app.quit()

    def close(self) -> None:
        self.shutdown_application()

    def deleteLater(self) -> None:
        self.close()
        super().deleteLater()


class JarvisUI:
    def __init__(self, face_path: str = "", size=None, start_minimized: bool = True):
        _apply_ui_scale()
        self._is_closed = False
        self._app = QApplication.instance() or QApplication(sys.argv)
        self._app.setQuitOnLastWindowClosed(False)
        self._app.setStyle("Fusion")
        self._app.setStyleSheet((self._app.styleSheet() or "") + "\n" + _NO_SCROLLBAR_STYLE)
        _load_app_fonts()
        self._win = _NotchHost(start_minimized=start_minimized)
        self.root = _RootShim(self._app, self)

    def _is_alive(self) -> bool:
        if getattr(self, "_is_closed", False):
            return False
        try:
            return self._win is not None and not getattr(self._win, "_is_closed", False)
        except (RuntimeError, AttributeError):
            return False

    @property
    def muted(self) -> bool:
        try:
            return True if not self._is_alive() else self._win._muted
        except (RuntimeError, AttributeError):
            return True

    @muted.setter
    def muted(self, v: bool):
        try:
            if self._is_alive():
                self._win._mute_sig.emit(bool(v))
        except (RuntimeError, AttributeError):
            pass

    @property
    def speaker_muted(self) -> bool:
        return self.muted

    @speaker_muted.setter
    def speaker_muted(self, v: bool):
        self.muted = bool(v)

    @property
    def mic_muted(self) -> bool:
        return getattr(self, "_mic_muted", False)

    @mic_muted.setter
    def mic_muted(self, v: bool):
        self._mic_muted = bool(v)

    def mute_speaker(self) -> None:
        self.speaker_muted = True

    def unmute_speaker(self) -> None:
        self.speaker_muted = False

    def mute_mic(self) -> None:
        self.mic_muted = True

    def unmute_mic(self) -> None:
        self.mic_muted = False

    def restore_jarvis(self) -> None:
        try:
            if self._is_alive():
                self._win._jarvis_window_sig.emit("restore")
        except (RuntimeError, AttributeError):
            pass

    def open_confirmation_tiers(self) -> None:
        try:
            if self._is_alive():
                QTimer.singleShot(0, self._win._open_confirmation_tiers)
        except (RuntimeError, AttributeError):
            pass

    def open_permissions_drawer(self) -> None:
        try:
            if self._is_alive():
                QTimer.singleShot(0, self._win._open_permissions_drawer)
        except (RuntimeError, AttributeError):
            pass

    def open_phone_link_controls(self) -> None:
        try:
            if self._is_alive():
                self._win._phone_link_controls_sig.emit()
        except (RuntimeError, AttributeError):
            pass

    def sync_mute_state(self, muted: bool, hud_state: str = "") -> None:
        try:
            if self._is_alive():
                self._win._mute_state_sig.emit(bool(muted), str(hud_state or ""))
        except (RuntimeError, AttributeError):
            pass

    @property
    def on_mute_toggle(self):
        return self._win.on_mute_toggle

    @on_mute_toggle.setter
    def on_mute_toggle(self, cb):
        self._win.on_mute_toggle = cb

    @property
    def current_file(self) -> str | None:
        return None

    @property
    def on_text_command(self):
        return self._win.on_text_command

    @on_text_command.setter
    def on_text_command(self, cb):
        self._win.on_text_command = cb

    @property
    def on_remote_clicked(self):
        return self._win.on_remote_clicked

    @on_remote_clicked.setter
    def on_remote_clicked(self, cb):
        self._win.on_remote_clicked = cb

    @property
    def on_interrupt(self):
        return self._win.on_interrupt

    @on_interrupt.setter
    def on_interrupt(self, cb):
        self._win.on_interrupt = cb

    @property
    def on_voice_change(self):
        return self._win.on_voice_change

    @on_voice_change.setter
    def on_voice_change(self, cb):
        self._win.on_voice_change = cb

    @property
    def on_audio_device_change(self):
        return self._win.on_audio_device_change

    @on_audio_device_change.setter
    def on_audio_device_change(self, cb):
        self._win.on_audio_device_change = cb

    @property
    def on_engine_change(self):
        return getattr(self._win, "on_engine_change", None)

    @on_engine_change.setter
    def on_engine_change(self, cb):
        self._win.on_engine_change = cb

    @property
    def request_engine_switch(self):
        return getattr(self, "_request_engine_switch_cb", None) or getattr(self._win, "request_engine_switch", None)

    @request_engine_switch.setter
    def request_engine_switch(self, cb):
        self._request_engine_switch_cb = cb
        self._win.request_engine_switch = cb

    def show_local_model_picker(self):
        sig = getattr(self._win, "_model_picker_sig", None)
        if sig is not None:
            sig.emit()

    def show_confirm(self, title: str, detail: str, tier: str = "MEDIUM") -> None:
        self._win._confirm_sig.emit(str(title)[:120], str(detail)[:300], str(tier))

    def hide_confirm(self) -> None:
        self._win._confirm_hide_sig.emit()

    @property
    def get_plugins(self):
        return self._win.get_plugins

    @get_plugins.setter
    def get_plugins(self, cb):
        self._win.get_plugins = cb

    @property
    def get_plugin_settings(self):
        return self._win.get_plugin_settings

    @get_plugin_settings.setter
    def get_plugin_settings(self, cb):
        self._win.get_plugin_settings = cb

    @property
    def on_wake_toggle(self):
        return self._win.on_wake_toggle

    @on_wake_toggle.setter
    def on_wake_toggle(self, cb):
        self._win.on_wake_toggle = cb

    @property
    def on_wake_manual(self):
        return self._win.on_wake_manual

    @on_wake_manual.setter
    def on_wake_manual(self, cb):
        self._win.on_wake_manual = cb

    @property
    def on_wake_settings_changed(self):
        return self._win.on_wake_settings_changed

    @on_wake_settings_changed.setter
    def on_wake_settings_changed(self, cb):
        self._win.on_wake_settings_changed = cb

    @property
    def wake_get_state(self):
        return self._win.wake_get_state

    @wake_get_state.setter
    def wake_get_state(self, cb):
        self._win.wake_get_state = cb

    @property
    def on_auto_sleep_toggle(self):
        return self._win.on_auto_sleep_toggle

    @on_auto_sleep_toggle.setter
    def on_auto_sleep_toggle(self, cb):
        self._win.on_auto_sleep_toggle = cb

    @property
    def auto_sleep_is_enabled(self):
        return self._win.auto_sleep_is_enabled

    @auto_sleep_is_enabled.setter
    def auto_sleep_is_enabled(self, cb):
        self._win.auto_sleep_is_enabled = cb

    @property
    def on_routing_mode_change(self):
        return self._win.on_routing_mode_change

    @on_routing_mode_change.setter
    def on_routing_mode_change(self, cb):
        self._win.on_routing_mode_change = cb

    @property
    def get_routing_mode(self):
        return self._win.get_routing_mode

    @get_routing_mode.setter
    def get_routing_mode(self, cb):
        self._win.get_routing_mode = cb

    def set_audio_level(self, level: float) -> None:
        try:
            if getattr(self._win, "_notch_active", False):
                self._win._notch_audio_sig.emit(float(level))
        except Exception:
            pass

    def glance(self, dx: float, dy: float, hold: float = 1.1) -> None:
        pass

    @property
    def ptt_hold(self):
        return self._win.ptt_hold

    @ptt_hold.setter
    def ptt_hold(self, cb):
        self._win.ptt_hold = cb

    @property
    def on_push_to_talk(self):
        return self._win.on_push_to_talk

    @on_push_to_talk.setter
    def on_push_to_talk(self, cb):
        self._win.on_push_to_talk = cb

    def push_visemes(self, frames, hop: float, at: float) -> None:
        try:
            if getattr(self._win, "_notch_active", False) and frames:
                self._win._notch_visemes_sig.emit(list(frames), float(hop), float(at))
        except Exception:
            pass

    def notify_phone_connected(self) -> None:
        try:
            if self._is_alive() and self._win._remote_overlay and self._win._remote_overlay.isVisible():
                self._win._remote_overlay.mark_connected()
        except (RuntimeError, AttributeError):
            pass

    def set_state(self, state: str):
        try:
            if self._is_alive():
                self._win._state_sig.emit(state)
        except (RuntimeError, AttributeError):
            pass

    def notch_set_state(self, state: str) -> None:
        try:
            if self._is_alive():
                self._win._notch_state_sig.emit(str(state or ""))
        except (RuntimeError, AttributeError):
            pass

    def notch_alert(self, title: str, message: str, kind: str = "alert") -> None:
        try:
            if self._is_alive():
                self._win._notch_alert_sig.emit(str(title or ""), str(message or ""), str(kind or "alert"))
        except (RuntimeError, AttributeError):
            pass

    def notch_set_transcript(self, text: str) -> None:
        try:
            if self._is_alive():
                self._win._notch_transcript_sig.emit(str(text or ""))
        except (RuntimeError, AttributeError):
            pass

    def notch_set_learning(self, observing: bool) -> None:
        try:
            if self._is_alive():
                self._win._notch_learning_sig.emit(bool(observing))
        except (RuntimeError, AttributeError):
            pass

    def write_log(self, text: str):
        try:
            if self._is_alive():
                self._win._log_sig.emit(text)
        except (RuntimeError, AttributeError):
            pass

    def stream_user_text(self, text: str):
        try:
            if self._is_alive():
                self._win._stream_user_sig.emit(str(text or ""))
        except (RuntimeError, AttributeError):
            pass

    def stream_reply_text(self, text: str):
        try:
            if self._is_alive():
                self._win._stream_reply_sig.emit(str(text or ""))
        except (RuntimeError, AttributeError):
            pass

    def wait_for_api_key(self):
        while not self._is_alive() or not self._win._ready:
            time.sleep(0.1)

    def show_content(
        self,
        title: str,
        text: str = "",
        payload=None,
        content_type: str | None = None,
        language: str | None = None,
    ):
        try:
            if not self._is_alive():
                return
            if payload is None:
                from ui.display_parse import sniff

                payload = sniff(
                    str(text or ""),
                    title=str(title or "")[:48],
                    content_type=content_type,
                    language=language,
                )
            self._win._content_sig.emit(payload)
        except (RuntimeError, AttributeError):
            pass

    def show_links(self, title: str, links: list, kind: str = "search") -> None:
        from core.domain.display import DisplayPayload, Link

        norm_links = [
            item if isinstance(item, Link) else Link(
                title=str(item.get("title", "")),
                url=str(item.get("url", "")),
                source=str(item.get("source", "")),
                snippet=str(item.get("snippet", "")),
                published=str(item.get("published", "")),
            )
            for item in (links or [])
        ]
        raw = "\n".join(f"{i}. {l.title} [{l.source}]\n{l.url}" for i, l in enumerate(norm_links, 1))
        self.show_content(title, payload=DisplayPayload(kind=kind, title=title[:48], items=norm_links, raw=raw))

    def show_code(self, title: str, code: str, language: str = "") -> None:
        from core.domain.display import DisplayPayload

        self.show_content(
            title,
            payload=DisplayPayload(kind="code", title=title[:48], items=[code], language=language, raw=code),
        )

    def show_table(self, title: str, columns: list[str], rows: list[list]) -> None:
        from core.domain.display import DisplayPayload

        raw_lines = ["\t".join(str(c) for c in columns)] + ["\t".join(str(v) for v in r) for r in rows]
        self.show_content(
            title,
            payload=DisplayPayload(
                kind="table", title=title[:48], columns=list(columns), items=list(rows), raw="\n".join(raw_lines)
            ),
        )

    def show_images(self, title: str, paths: list[str]) -> None:
        from core.domain.display import DisplayPayload

        self.show_content(
            title,
            payload=DisplayPayload(kind="images", title=title[:48], items=list(paths or []), raw="\n".join(paths or [])),
        )

    def show_code_job(self, job: dict) -> None:
        try:
            if self._is_alive():
                self._win._codejob_sig.emit(dict(job))
        except (RuntimeError, AttributeError):
            pass

    def show_quiz(self, topic: str, questions, grade=None) -> None:
        try:
            if self._is_alive():
                self._win._quiz_sig.emit(str(topic or ""), list(questions or []), grade)
        except (RuntimeError, AttributeError):
            pass

    def hide_quiz(self) -> None:
        try:
            if self._is_alive():
                self._win._quiz_hide_sig.emit()
        except (RuntimeError, AttributeError):
            pass

    def show_review(self, title: str, summary: str, findings, unclear=None) -> None:
        try:
            if self._is_alive():
                self._win._review_sig.emit(str(title or ""), str(summary or ""), list(findings or []), list(unclear or []))
        except (RuntimeError, AttributeError):
            pass

    def prompt_reconfig(self):
        try:
            if self._is_alive():
                self._win._ready = False
                self._win._reconfig_sig.emit()
        except (RuntimeError, AttributeError):
            pass

    def show_video(self, source: str, title: str = "", muted: bool = True, audio_source: str = "") -> None:
        try:
            s = str(source or "")
            if os.path.exists(s):
                os.startfile(s)
            elif s.startswith(("http://", "https://")):
                def _open():
                    try:
                        from actions.browser import get_browser_provider_manager

                        get_browser_provider_manager().open_url(s, foreground=True, purpose="media")
                    except Exception:
                        pass

                threading.Thread(target=_open, daemon=True, name="gui-open-url").start()
            self.write_log(f"▶ Opened video '{title or s}' in external player.")
        except Exception:
            pass

    def stop_video(self) -> None:
        pass

    def set_video_muted(self, muted: bool) -> None:
        pass

    def video_is_playing(self) -> bool:
        return False

    @property
    def assistant_name(self) -> str:
        try:
            return "JARVIS" if not self._is_alive() else self._win._assistant_name
        except (RuntimeError, AttributeError):
            return "JARVIS"

    def start_speaking(self):
        self.set_state("SPEAKING")

    def stop_speaking(self):
        if not self.muted:
            self.set_state("LISTENING")

    def show_task_progress(self, task_data: dict) -> int:
        try:
            if self._is_alive():
                self._win._codejob_sig.emit(task_data)
                return 1
        except (RuntimeError, AttributeError):
            pass
        return 0

    def show_plan(self, title: str, plan_data: dict) -> int:
        data = dict(plan_data or {})
        data.setdefault("folder", title)
        data.setdefault("request", title)
        return self.show_task_progress(data)

    def open_display(self, content_type: str, source: str, title: str = "") -> int:
        try:
            if not self._is_alive():
                return 0
            disp_id = self._win._get_next_display_id(reserve=True)
            payload_src = json.dumps(source, ensure_ascii=False) if isinstance(source, dict) else str(source)
            self._win._open_display_sig.emit(str(content_type), payload_src, f"{disp_id}:{title}")
            return disp_id
        except (RuntimeError, AttributeError):
            return 0

    def focus_display(self, display_id: int = 0) -> bool:
        try:
            if not self._is_alive():
                return False
            self._win._focus_display_sig.emit(int(display_id))
            return True
        except (RuntimeError, AttributeError):
            return False

    def maximize_display_window(self, display_id: int = 0) -> bool:
        try:
            if not self._is_alive():
                return False
            self._win._maximize_display_sig.emit(int(display_id))
            return True
        except (RuntimeError, AttributeError):
            return False

    def minimize_display_window(self, display_id: int = 0) -> bool:
        try:
            if not self._is_alive():
                return False
            self._win._minimize_display_sig.emit(int(display_id))
            return True
        except (RuntimeError, AttributeError):
            return False

    def close_display_window(self, display_id: int = 0) -> bool:
        try:
            if not self._is_alive():
                return False
            self._win._close_display_sig.emit(int(display_id))
            return True
        except (RuntimeError, AttributeError):
            return False

    def get_open_displays(self) -> list[dict]:
        try:
            if not self._is_alive():
                return []
            res = []
            seen: set[int] = set()
            for d_id, w in self._win._all_display_windows():
                if d_id in seen:
                    continue
                seen.add(d_id)
                res.append(
                    {
                        "display_id": d_id,
                        "name": getattr(w, "display_name", f"DISPLAY {d_id}"),
                        "type": getattr(w, "content_type", getattr(w, "_display_role", "text")),
                        "title": getattr(w, "title_text", "") or w.windowTitle(),
                        "minimized": bool(w.isMinimized()) or (d_id in getattr(self._win, "_minimized_display_ids", set())),
                        "maximized": getattr(w, "_is_maximized_disp", False),
                    }
                )
            return res
        except (RuntimeError, AttributeError):
            return []

    def show_screen_glow(self, duration_ms: int = 2500):
        try:
            if self._is_alive():
                self._win._screen_glow_sig.emit(int(duration_ms))
        except (RuntimeError, AttributeError):
            pass

    def show_guided_cursor(self, state: dict):
        try:
            if self._is_alive():
                self._win._guided_cursor_sig.emit(dict(state or {}))
        except (RuntimeError, AttributeError):
            pass

    def hide_guided_cursor(self):
        try:
            if self._is_alive():
                self._win._guided_cursor_hide_sig.emit()
        except (RuntimeError, AttributeError):
            pass

    def show_memory_actions_display(self, tab: str = "memory"):
        try:
            if self._is_alive():
                self._win._memory_actions_sig.emit(str(tab))
        except (RuntimeError, AttributeError):
            pass

    def show_slide_alert(self, message: str, title: str = "SYSTEM ALERT"):
        try:
            if self._is_alive():
                self._win._slide_alert_sig.emit(str(title), str(message))
        except (RuntimeError, AttributeError):
            pass

    def set_watcher_badge(self, text: str, active: bool = True):
        pass

    def set_gesture_state(self, enabled: bool):
        pass

    def show_reminders(self, scope: str = "upcoming"):
        try:
            if self._is_alive():
                self._win._reminders_sig.emit(str(scope))
        except (RuntimeError, AttributeError):
            pass

    def show_tasks(self, scope: str = "all"):
        try:
            if self._is_alive():
                self._win._tasks_sig.emit(str(scope or "all"))
        except (RuntimeError, AttributeError):
            pass

    def show_telemetry(self):
        try:
            if self._is_alive():
                self._win._telemetry_sig.emit()
        except (RuntimeError, AttributeError):
            pass

    def show_clock(self, duration_sec: int = 15, style: str = "") -> None:
        try:
            if self._is_alive():
                self._win._show_clock_sig.emit(int(duration_sec), str(style or ""))
        except (RuntimeError, AttributeError):
            pass

    def show_timer(self, duration_sec: float, label: str = "Timer") -> None:
        try:
            if self._is_alive():
                self._win._show_timer_sig.emit(float(duration_sec), str(label or "Timer"))
        except (RuntimeError, AttributeError):
            pass

    def hide_center_overlay(self) -> None:
        try:
            if self._is_alive():
                self._win._hide_center_sig.emit()
        except (RuntimeError, AttributeError):
            pass

    def show_todo_list(self, scope: str = "all"):
        self.show_tasks(scope=scope)

    def toggle_search_dock_minimize(self):
        pass

    def jarvis_window_control(self, action: str):
        try:
            if self._is_alive():
                self._win._jarvis_window_ctrl_sig.emit(str(action))
        except (RuntimeError, AttributeError):
            pass

    def minimize_jarvis(self):
        self.jarvis_window_control("minimize")

    def refresh_audio_devices(self):
        pass

    def update_audio_status(self, status: dict) -> None:
        pass

    def maximize_jarvis(self):
        self.jarvis_window_control("maximize")

    def is_jarvis_minimized(self) -> bool:
        try:
            if not self._is_alive():
                return False
            n = self._win._notch
            return bool(n is not None and n._progress < 0.35)
        except (RuntimeError, AttributeError):
            return False
