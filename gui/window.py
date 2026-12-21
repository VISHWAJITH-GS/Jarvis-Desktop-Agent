from __future__ import annotations
from PyQt6.QtCore import *
from PyQt6.QtGui import *
from PyQt6.QtWidgets import *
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
from gui.base import *
from gui.base import (
    _WIN_HIDE,
    _base_dir,
    BASE_DIR,
    CONFIG_DIR,
    API_FILE,
    _read_full_config,
    _DEFAULT_W,
    _DEFAULT_H,
    _MIN_W,
    _MIN_H,
    _LEFT_W,
    _RIGHT_W,
    _OS,
    _ResizeEdge,
    _detect_resize_edge,
    _cursor_for_edge,
    _FramelessWindowResizeMixin,
    _SysMetrics,
    _metrics,
    _nvml_gpu_windows,
    _load_app_fonts,
    keena_font,
    HAVE_VIDEO,
    HoloAvatar,
    get_uicon,
    QGraphicsVideoItem,
    QAudioOutput,
    QMediaPlayer,
)
from gui.theme import *
from gui.theme import _RESIZE_MARGIN, _NO_SCROLLBAR_STYLE, _HUE_LINKED, _PALETTE_DEFAULTS, _lerp_color

from gui.hud import *
from gui.widgets import *
from gui.overlays import *
from gui.providers_panel import *
from gui.settings_overlays import *
from gui.docks import *
from gui.display_windows import *
from gui.telemetry_and_displays import *
from gui.window_media import WindowMediaMixin
from gui.window_audio import WindowAudioMixin
from gui.window_panels import WindowPanelsMixin
from gui.window_controls import WindowControlsMixin


class MainWindow(
    WindowMediaMixin,
    WindowAudioMixin,
    WindowPanelsMixin,
    WindowControlsMixin,
    _FramelessWindowResizeMixin,
    QMainWindow,
):
    _log_sig = pyqtSignal(str)
    _state_sig = pyqtSignal(str)
    _content_sig = pyqtSignal(object)  # DisplayPayload — thread-safe content display
    _codejob_sig = pyqtSignal(object)  # dev_agent job state — live coding panel
    _reconfig_sig = pyqtSignal()  # trigger setup overlay from any thread
    _video_open_sig = pyqtSignal(str, str, bool, str)  # video, title, muted, audio
    _wake_btns_sig = pyqtSignal()  # wake state resolved off-thread
    _video_close_sig = pyqtSignal()
    _video_mute_sig = pyqtSignal(bool)
    _clipboard_sig = pyqtSignal(str)  # clipboard text changed (thread-safe)
    _mute_sig = pyqtSignal(bool)  # thread-safe mute state toggle
    _mute_state_sig = pyqtSignal(bool, str)  # thread-safe atomic (muted, hud_state) sync
    _confirm_sig = pyqtSignal([str, str], [str, str, str])  # (title, detail, [tier]) — irreversible-action gate
    _confirm_hide_sig = pyqtSignal()
    _wake_dl_sig = pyqtSignal(bool, str)  # wake-word install finished (ok, message)
    _quiz_sig = pyqtSignal(str, object, object)  # (topic, questions, grader)
    _quiz_hide_sig = pyqtSignal()
    _review_sig = pyqtSignal(str, str, object, object)  # document review payload
    _open_display_sig = pyqtSignal(str, str, str)  # (content_type, source, encoded_title)
    _focus_display_sig = pyqtSignal(int)  # (display_id)
    _maximize_display_sig = pyqtSignal(int)  # (display_id: 0 = all)
    _minimize_display_sig = pyqtSignal(int)  # (display_id: 0 = all)
    _close_display_sig = pyqtSignal(int)  # (display_id)
    _stream_user_sig = pyqtSignal(str)  # (streamed user transcript)
    _stream_reply_sig = pyqtSignal(str)  # (streamed assistant transcript)
    _jarvis_window_sig = pyqtSignal(str)  # ("minimize" | "maximize" | "restore")
    _slide_alert_sig = pyqtSignal(str, str)  # (title, message)
    _reminders_sig = pyqtSignal(str)  # (scope)
    _tasks_sig = pyqtSignal(str)  # (scope)
    _memory_actions_sig = pyqtSignal(str)  # (tab: "memory" | "actions")
    _screen_glow_sig = pyqtSignal(int)  # (duration_ms)
    _refresh_audio_sig = pyqtSignal()  # Trigger audio device dropdown refresh
    _audio_status_sig = pyqtSignal(object)  # Thread-safe AudioManager status snapshot
    _model_picker_sig = pyqtSignal()  # Thread-safe local brain model picker request
    _watcher_badge_sig = pyqtSignal(str, bool)  # (text, active) — HUD active watcher badge
    _gesture_state_sig = pyqtSignal(bool)  # (enabled) — Settings Drawer gesture control state
    _telemetry_sig = pyqtSignal()  # Thread-safe telemetry command center display request
    _phone_link_controls_sig = pyqtSignal()  # Thread-safe Phone Link feature toggles dialog
    _show_clock_sig = pyqtSignal(int, str)  # (duration_sec, style)
    _show_timer_sig = pyqtSignal(float, str)  # (duration_sec, label)
    _hide_center_sig = pyqtSignal()  # Restore Arc Reactor animation
    _notch_state_sig = pyqtSignal(str)  # Thread-safe notch state update
    _notch_alert_sig = pyqtSignal(str, str, str)  # (title, message, kind)
    _notch_transcript_sig = pyqtSignal(str)  # Thread-safe notch transcript line
    _notch_visemes_sig = pyqtSignal(object, float, float)  # (frames, hop, at)
    _notch_audio_sig = pyqtSignal(float)  # Thread-safe audio level for notch bars
    _notch_learning_sig = pyqtSignal(bool)  # Thread-safe skill learning observing indicator

    def __init__(self, face_path: str):
        super().__init__()
        _load_app_fonts()
        self._face_path = face_path
        app = QApplication.instance()
        if app:
            app.setStyleSheet((app.styleSheet() or "") + "\n" + _NO_SCROLLBAR_STYLE)

        # Load customization from config
        _cfg = _read_full_config()
        self._assistant_name: str = (_cfg.get("assistant_name") or "JARVIS").strip()
        _display = self._assistant_name.upper()

        # Apply the saved UI colour BEFORE panels/stylesheets are built
        _ui_color = (_cfg.get("ui_color") or "").strip()
        if _ui_color and _ui_color.lower() != DEFAULT_UI_COLOR:
            apply_ui_accent(_ui_color)

        self.setWindowTitle(f"{_display} — {APP_VERSION}")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(420, 580)
        self._init_frameless_resize()
        self._is_closed: bool = False
        self._expanded: bool = False
        self._is_fullscreen: bool = False
        self._normal_geometry: QRect | None = None

        screen = QApplication.primaryScreen().availableGeometry()
        hud_w, hud_h = 420, 580
        init_x = max(screen.left() + 20, screen.right() - hud_w - 24)
        init_y = max(screen.top() + 20, screen.bottom() - hud_h - 24)
        self.setGeometry(init_x, init_y, hud_w, hud_h)

        self.on_text_command = None
        self.on_remote_clicked = None  # callable: () -> (url, key) | None
        self.on_interrupt = None  # callable: () -> None — stop JARVIS mid-speech
        self.on_mute_toggle = None  # callable: () -> None — central VoiceStateManager mute toggle
        self.on_voice_change = None  # callable: () -> None — rebuild session with new voice
        self.on_audio_device_change = None  # callable: () -> None — reopen audio streams
        self._confirm_overlay = None  # live ConfirmBanner, if one is on screen
        self.get_plugins = None  # callable: () -> list[dict], set by JarvisLive
        self.get_plugin_settings = None  # callable: () -> list[dict] settings schemas, set by JarvisLive
        self.on_wake_toggle = None  # callable: (enable: bool) -> str, set by JarvisLive
        self.on_wake_manual = None  # callable: () -> None — manual sleep/wake
        self.on_auto_sleep_toggle = None  # callable: (enable: bool) -> bool, set by JarvisLive
        self.auto_sleep_is_enabled = None  # callable: () -> bool, set by JarvisLive
        self.on_routing_mode_change = None  # callable: (mode: str) -> None, set by JarvisLive
        self.get_routing_mode = None  # callable: () -> str, set by JarvisLive
        self.on_push_to_talk = None  # callable: (enable: bool) -> str scope
        self.ptt_hold = None  # callable: (held: bool) -> None — windowed chord
        self.wake_get_state = None  # callable: () -> dict {enabled, awake, ready}
        self._muted = False
        self._current_file: str | None = None
        self._remote_overlay: RemoteKeyOverlay | None = None
        self._customize_overlay: CustomizeOverlay | None = None

        self._left_panel = self._build_left_panel()
        self._right_panel = self._build_right_panel()

        # Center column: HUD + resizable content panel via QSplitter
        self.hud = HudCanvas(face_path, _display)
        self.hud.reactor_clicked.connect(self.toggle_minimize_top)
        self._content_panel = self._build_content_panel()
        self._quiz_panel = self._build_quiz_panel()

        # ── Video surface ────────────────────────────────────────────────
        self._video_split = False  # is the sound a separate stream?
        self._video_auto_muted = False  # did JARVIS close the mic, or the user?
        self._video_on = False
        self._video_cont = QWidget()
        self._video_cont.setStyleSheet(f"background: {C.BG};")
        _vid_v = QVBoxLayout(self._video_cont)
        _vid_v.setContentsMargins(8, 6, 8, 8)
        _vid_v.setSpacing(4)

        _vid_hdr = QHBoxLayout()
        self._video_title = QLabel("▶  VIDEO")
        self._video_title.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        self._video_title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _vid_hdr.addWidget(self._video_title)
        _vid_hdr.addStretch()

        def _vid_btn(text: str) -> QPushButton:
            b = QPushButton(text)
            b.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(f"""
                QPushButton {{
                    color: {C.TEXT_DIM}; background: transparent;
                    border: none; padding: 2px 6px;
                }}
                QPushButton:hover {{ color: {C.PRI}; }}
            """)
            return b

        self._video_mute_btn = _vid_btn("🔇  SOUND OFF")
        self._video_mute_btn.clicked.connect(self._toggle_video_mute)
        _vid_hdr.addWidget(self._video_mute_btn)

        _vid_x = _vid_btn("✕  CLOSE")
        _vid_x.clicked.connect(self.stop_video)
        _vid_hdr.addWidget(_vid_x)
        _vid_v.addLayout(_vid_hdr)

        if HAVE_VIDEO:
            self._video_scene = QGraphicsScene(self)
            self._video_item = QGraphicsVideoItem()
            self._video_scene.addItem(self._video_item)
            self._video_widget = QGraphicsView(self._video_scene)
            self._video_widget.setStyleSheet("background: #000; border: none;")
            self._video_widget.setFrameShape(QGraphicsView.Shape.NoFrame)
            self._video_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._video_widget.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._video_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            _vid_v.addWidget(self._video_widget, stretch=1)

            # Multimedia player and audio outputs are allocated lazily on first playback
            self._video_audio = None
            self._video_player = None
            self._video_sound = None
            self._video_sound_out = None
            self._video_sync = None
        else:
            self._video_scene = None
            self._video_item = None
            self._video_widget = None
            self._video_player = None
            self._video_audio = None
            self._video_sound = None
            self._video_sound_out = None
            self._video_sync = None
            _miss = QLabel("Video playback is not available in this Qt install.")
            _miss.setAlignment(Qt.AlignmentFlag.AlignCenter)
            _miss.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            _vid_v.addWidget(_miss, stretch=1)

        # Stack: 0 = animated HUD, 1 = video
        self._hud_cam_stack = QStackedWidget()
        self._hud_cam_stack.addWidget(self.hud)
        self._hud_cam_stack.addWidget(self._video_cont)

        # ── Compact HUD container (only the compact HUD!)
        self.hud_box = QWidget()
        self.hud_box.setMinimumWidth(380)
        self.hud_box.setFixedWidth(420)
        self.hud_box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.hud_box.setStyleSheet("background: transparent;")
        self.hud_box.setMouseTracking(True)
        self.hud_box.installEventFilter(self)
        self.hud.setMouseTracking(True)
        self.hud.installEventFilter(self)
        hud_v = QVBoxLayout(self.hud_box)
        hud_v.setContentsMargins(0, 0, 0, 0)
        hud_v.setSpacing(0)
        hud_v.addWidget(self._hud_cam_stack, stretch=1)
        self.hud_ctrl_bar = self._build_hud_controls_bar()
        hud_v.addWidget(self.hud_ctrl_bar, stretch=0)

        # ── Expanded Cyber Drawer (attached directly to JARVIS window)
        self._drawer = self._build_cyber_drawer()
        self._drawer.setVisible(False)
        self._drawer.setMouseTracking(True)
        self._drawer.installEventFilter(self)

        central = QWidget()
        central.setStyleSheet("background: transparent;")
        central.setMouseTracking(True)
        central.installEventFilter(self)
        self.setCentralWidget(central)

        self._main_h = QHBoxLayout(central)
        self._main_h.setContentsMargins(0, 0, 0, 0)
        self._main_h.setSpacing(8)
        self._main_h.addWidget(self._drawer, stretch=1)
        self._main_h.addWidget(self.hud_box, stretch=0)

        # Edge-docked components:
        # 1. Chat log at bottom center of screen (long width, short height)
        self.bottom_chat_dock = BottomChatDock(self)

        # 2. Search display popping up from left edge
        self.left_search_dock = LeftSearchDock(self)

        # Arc Reactor / Notch minimize tracking
        self._is_minimized_top = False
        self._notch = None
        self._notch_active = False
        self._normal_geom = self.geometry()
        self._active_corner = "BR"

        # Dummy compatibility references
        self._center_split = QSplitter(Qt.Orientation.Vertical)
        self._quick_drawer = self._build_quick_drawer()
        self._ctrl_drawer = self._build_controls_drawer()
        self._warm_wake_state()
        self._refresh_brain_btn()
        self._update_autostart_btn(self._check_autostart())
        from memory.config_manager import get_brief_enabled as _gbe

        self._update_brief_btn(_gbe())

        self._clock_tmr = QTimer(self)
        self._clock_tmr.timeout.connect(self._tick_clock)
        self._clock_tmr.start(1000)
        self._tick_clock()

        # Metric update timer
        self._metric_tmr = QTimer(self)
        self._metric_tmr.timeout.connect(self._update_metrics)
        self._metric_tmr.start(2000)
        self._update_metrics()

        self._log_sig.connect(self._on_log_line)
        self._state_sig.connect(self._apply_state)
        self._content_sig.connect(self._show_content)
        self._codejob_sig.connect(self._show_code_job)
        self._reconfig_sig.connect(self._show_setup)
        self._confirm_sig.connect(self._show_confirm_banner)
        self._confirm_hide_sig.connect(self._hide_confirm_banner)
        self._wake_btns_sig.connect(self._refresh_wake_btns)
        self._video_open_sig.connect(self._on_video_open)
        self._video_close_sig.connect(self._on_video_close)
        self._video_mute_sig.connect(self._on_video_mute)
        self._mute_sig.connect(self._set_muted)
        self._mute_state_sig.connect(self._sync_mute_state)
        self._clipboard_sig.connect(self._show_clipboard_panel)
        self._wake_dl_sig.connect(self._on_wake_install_done)
        self._quiz_sig.connect(self._show_quiz)
        self._quiz_hide_sig.connect(self._hide_quiz)
        self._review_sig.connect(self._show_review)
        self._stream_user_sig.connect(self._on_stream_user)
        self._stream_reply_sig.connect(self._on_stream_reply)
        self._jarvis_window_sig.connect(self._on_jarvis_window_control)
        self._slide_alert_sig.connect(self._show_slide_alert)
        self._reminders_sig.connect(self._show_reminders)
        self._tasks_sig.connect(self._show_tasks)
        self._memory_actions_sig.connect(self._show_memory_actions)
        self._screen_glow_sig.connect(self._on_screen_glow)
        self._refresh_audio_sig.connect(self._refresh_audio_tab)
        self._audio_status_sig.connect(self._apply_audio_status)
        self._model_picker_sig.connect(self._open_local_model_picker)
        self._watcher_badge_sig.connect(self._set_watcher_badge)
        self._gesture_state_sig.connect(self._refresh_gesture_btn)
        self._telemetry_sig.connect(self._show_telemetry)
        self._phone_link_controls_sig.connect(self._open_phone_link_settings)
        self._show_clock_sig.connect(self._on_show_clock)
        self._show_timer_sig.connect(self._on_show_timer)
        self._hide_center_sig.connect(self._on_hide_center_overlay)
        self._notch_state_sig.connect(self._on_notch_state)
        self._notch_alert_sig.connect(self._on_notch_alert)
        self._notch_transcript_sig.connect(self._on_notch_transcript)
        self._notch_visemes_sig.connect(self._on_notch_visemes)
        self._notch_audio_sig.connect(self._on_notch_audio)
        self._notch_learning_sig.connect(self._on_notch_learning)
        self._start_minimized_after_setup = False
        self._bus_session_state_cb = None
        try:
            from ui.event_bus import get_ui_event_bus

            def _on_bus_state(data):
                if getattr(self, "_is_closed", False):
                    return
                if isinstance(data, dict):
                    st = str(data.get("to") or data.get("state") or "")
                else:
                    st = str(data or "")
                if st:
                    try:
                        self._notch_state_sig.emit(st)
                    except RuntimeError:
                        pass

            self._bus_session_state_cb = _on_bus_state
            get_ui_event_bus().subscribe("session.state", _on_bus_state)
        except Exception:
            pass
        try:
            from core.telemetry_service import get_telemetry_service, get_event_bus
            self._telemetry_svc = get_telemetry_service()
            self._telemetry_svc.start()
            get_event_bus().error_alert.connect(lambda err: self.write_log(f"ERR: {err}") if hasattr(self, "write_log") else None)
        except Exception as e:
            print(f"[Telemetry] Service init note: {e}")
        self._screen_time_svc = None
        try:
            app_inst = QApplication.instance()
            if app_inst is not None and app_inst.platformName() != "offscreen":
                from services.screen_time import get_screen_time_tracker

                self._screen_time_svc = get_screen_time_tracker()
                self._screen_time_svc.start()
        except Exception:
            pass
        self._screen_glow_overlay = ScreenGlowOverlay(self)
        self._search_dock_minimized_to_bar = False
        self._reminders_dock_minimized_to_bar = False
        self._tasks_dock_minimized_to_bar = False
        self._memory_actions_dock_minimized_to_bar = False
        self._slide_alert = None
        self._reminders_dock = None
        self._tasks_dock = None
        self._memory_actions_dock = None
        self._displays: dict[int, JarvisDisplayWindow] = {}
        self._display_counter: int = 0
        self._reserved_display_ids: set[int] = set()
        self._minimized_display_ids: set[int] = set()
        self._dots_overlay = MinimizedDisplaysDock(self)
        self._dots_overlay.dot_clicked.connect(self._on_restore_display)
        self._open_display_sig.connect(self._on_open_display)
        self._focus_display_sig.connect(self._on_focus_display)
        self._maximize_display_sig.connect(self._on_maximize_display_win)
        self._minimize_display_sig.connect(self._on_minimize_display_win)
        self._close_display_sig.connect(self._on_close_display_win)

        # Clipboard triggers removed per user request
        self._clipboard_panel = None

        self._overlay: SetupOverlay | None = None
        self._ready = self._check_config()
        if not self._ready:
            self._show_setup()

        sc_mute = QShortcut(QKeySequence("F4"), self)
        sc_mute.activated.connect(self._toggle_mute)
        sc_full = QShortcut(QKeySequence("F11"), self)
        sc_full.activated.connect(self._toggle_fullscreen)
        sc_intr = QShortcut(QKeySequence("Escape"), self)
        sc_intr.activated.connect(self._do_interrupt)

    def showEvent(self, event):
        super().showEvent(event)
        # Capture canonical default normal geometry on first showEvent
        if getattr(self, "_normal_geometry", None) is None:
            geom = self.geometry()
            if geom.width() >= 420 and geom.height() >= 540:
                self._normal_geometry = geom
            else:
                screen = QApplication.primaryScreen().availableGeometry()
                hud_w, hud_h = 420, 580
                init_x = max(screen.left() + 20, screen.right() - hud_w - 24)
                init_y = max(screen.top() + 20, screen.bottom() - hud_h - 24)
                self._normal_geometry = QRect(init_x, init_y, hud_w, hud_h)
            self._normal_geom = self._normal_geometry

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange:
            if self.isMinimized():
                if not getattr(self, "_is_minimized_top", False):
                    cur = self.geometry()
                    if cur.width() >= 380 and cur.height() >= 480:
                        self._normal_geometry = cur
                        self._normal_geom = cur
            elif not self.isMinimized() and not getattr(self, "_is_minimized_top", False):
                target = getattr(self, "_normal_geometry", None) or getattr(self, "_normal_geom", None)
                if target:
                    self.setMinimumSize(0, 0)
                    self.setMaximumSize(16777215, 16777215)
                    if hasattr(self, "hud_box"):
                        self.hud_box.setMinimumWidth(380)
                        self.hud_box.setMaximumWidth(16777215)
                        self.hud_box.setFixedWidth(420)
                    if hasattr(self, "hud_ctrl_bar"):
                        self.hud_ctrl_bar.setVisible(True)
                    self.setGeometry(target)
                    self.setMinimumSize(420, 580)
                    if self.layout():
                        self.layout().activate()
                    if hasattr(self, "hud"):
                        self.hud._update_conversation_geometry()
                        self.hud.update()
                    self.update()
        super().changeEvent(event)

    def closeEvent(self, event):
        self._is_closed = True
        if hasattr(self, "_telemetry_svc") and self._telemetry_svc:
            try:
                self._telemetry_svc.stop()
            except Exception:
                pass
        if getattr(self, "_screen_time_svc", None) is not None:
            try:
                self._screen_time_svc.stop()
            except Exception:
                pass
        if getattr(self, "_clipboard_panel", None) is not None:
            try:
                self._clipboard_panel.close()
            except Exception:
                pass
        if hasattr(self, "_dots_overlay"):
            self._dots_overlay.close()
        if hasattr(self, "_screen_glow_overlay"):
            try:
                self._screen_glow_overlay.hide_glow()
                self._screen_glow_overlay.close()
            except Exception:
                pass
        if hasattr(self, "_displays"):
            for w in list(self._displays.values()):
                try:
                    w.close()
                except Exception:
                    pass
            self._displays.clear()
            self._minimized_display_ids.clear()
            self._reserved_display_ids.clear()
            self._display_counter = 0
        if hasattr(self, "bottom_chat_dock"):
            self.bottom_chat_dock.close()
        if hasattr(self, "left_search_dock"):
            self.left_search_dock.close()
        if getattr(self, "_bus_session_state_cb", None) is not None:
            try:
                from ui.event_bus import get_ui_event_bus
                get_ui_event_bus().unsubscribe("session.state", self._bus_session_state_cb)
            except Exception:
                pass
            self._bus_session_state_cb = None
        if getattr(self, "_notch", None) is not None:
            try:
                self._notch.hide_notch()
                self._notch.close()
                self._notch.deleteLater()
            except Exception:
                pass
            self._notch = None
        super().closeEvent(event)

    def _on_notch_state(self, state: str) -> None:
        st = str(state or "").strip()
        if not st:
            return
        if getattr(self, "_notch", None) is not None:
            self._notch.set_state(st)

    def _on_notch_alert(self, title: str, message: str, kind: str = "alert") -> None:
        if getattr(self, "_notch_active", False):
            notch = self._ensure_notch()
            notch.show_alert(title, message, kind=kind)

    def _on_notch_transcript(self, text: str) -> None:
        if getattr(self, "_notch", None) is not None:
            self._notch.set_transcript(text)

    def _on_notch_visemes(self, frames, hop: float, at: float) -> None:
        if getattr(self, "_notch", None) is not None and getattr(self, "_notch_active", False):
            self._notch.push_visemes(frames, hop, at)

    def _on_notch_audio(self, level: float) -> None:
        if getattr(self, "_notch", None) is not None and getattr(self, "_notch_active", False):
            self._notch.set_audio_level(level)

    def _on_notch_learning(self, observing: bool) -> None:
        if getattr(self, "_notch", None) is not None:
            self._notch.set_learning_observing(observing)

    def _on_show_clock(self, duration_sec: int, style: str = "") -> None:
        self.hud.show_clock(duration_sec, style)
        if getattr(self, "_notch_active", False):
            self._ensure_notch().show_clock(duration_sec, style)

    def _on_show_timer(self, duration_sec: float, label: str = "Timer") -> None:
        self.hud.show_timer(duration_sec, label)
        if getattr(self, "_notch_active", False):
            self._ensure_notch().show_timer(duration_sec, label)

    def _on_hide_center_overlay(self) -> None:
        self.hud.hide_center_overlay()
        if getattr(self, "_notch", None) is not None and getattr(self, "_notch_active", False):
            self._notch.clear_timer_overlay()

    def _on_notch_worker_approval(self, task_id: str, approved: bool) -> None:
        """Resolve background worker WAITING_APPROVAL from user notch button click."""
        if not task_id:
            return
        def _work():
            try:
                from core.dispatcher import BackgroundWorkflowDispatcher
                BackgroundWorkflowDispatcher.get_instance().resolve_worker_approval(task_id, bool(approved))
            except Exception:
                pass
        threading.Thread(target=_work, daemon=True, name="notch-worker-approval").start()

    def _get_mini_style(self) -> str:
        try:
            from memory.config_manager import get_mini_style
            return get_mini_style()
        except Exception:
            return "notch"

    def _ensure_notch(self):
        """Lazy-import gui/notch.py and create NotchWidget only when mini_style != 'orb'."""
        if getattr(self, "_notch", None) is None:
            from gui.notch import NotchWidget

            style = self._get_mini_style()
            if style == "orb":
                style = "notch"
            notch = NotchWidget(
                main_win=self,
                style=style,
                assistant_name=getattr(self, "_assistant_name", "JARVIS"),
            )
            notch.restore_requested.connect(lambda: self.toggle_minimize_top(False))
            notch.expand_hud_requested.connect(self._expand_hud_from_notch)
            notch.mute_toggled.connect(self._toggle_mute)
            notch.sleep_wake_requested.connect(self._tap_wake_manual)
            notch.stop_requested.connect(self._do_interrupt)
            notch.shutdown_requested.connect(self.shutdown_application)
            notch.confirm_answered.connect(self._on_confirm_answered)
            notch.worker_approval_answered.connect(self._on_notch_worker_approval)
            notch.mini_style_selected.connect(self._apply_mini_style_change)
            self._notch = notch
        return self._notch

    def _restore_from_notch(self) -> None:
        """Hide the notch and restore MainWindow to its previous normal geometry."""
        screen = QApplication.primaryScreen().availableGeometry()
        target = getattr(self, "_normal_geometry", None) or getattr(self, "_normal_geom", None)
        if not target or target.width() < 380 or target.height() < 480:
            init_x = max(screen.left() + 20, screen.right() - 420 - 24)
            init_y = max(screen.top() + 20, screen.bottom() - 580 - 24)
            target = QRect(init_x, init_y, 420, 580)
            self._normal_geometry = target
            self._normal_geom = target

        if getattr(self, "_notch", None) is not None:
            self._notch.hide_notch()

        self._notch_active = False
        self._is_minimized_top = False

        if hasattr(self, "_hud_mini_btn"):
            self._hud_mini_btn.setText("MINI")
            self._hud_mini_btn.setToolTip("Minimize JARVIS to Notch / Mini mode")

        if hasattr(self, "hud"):
            self.hud.set_mini_mode(False)
            if hasattr(self.hud, "set_paint_paused"):
                self.hud.set_paint_paused(False)
        if hasattr(self, "hud_ctrl_bar"):
            self.hud_ctrl_bar.setVisible(True)
        if hasattr(self, "_hud_cam_stack"):
            self._hud_cam_stack.setVisible(True)

        self.setMinimumSize(420, 580)
        self.setMaximumSize(16777215, 16777215)
        if hasattr(self, "hud_box"):
            self.hud_box.setMinimumWidth(380)
            self.hud_box.setMaximumWidth(16777215)
            self.hud_box.setFixedWidth(420)
        self.setGeometry(target)
        self.showNormal()
        self.raise_()
        if hasattr(self, "hud"):
            self.hud._update_conversation_geometry()
            self.hud.update()
        self.update()

    def _expand_hud_from_notch(self) -> None:
        """Restore full JARVIS HUD and expand its Intelligence Matrix drawer."""
        self.toggle_minimize_top(False)
        if hasattr(self, "_toggle_expanded"):
            self._toggle_expanded(True)

    def toggle_minimize_top(self, mini: bool | None = None):
        """
        Minimizes JARVIS to either Notch/Dynamic Island mode (default) or the
        legacy 58x58 Arc Reactor orb at bottom-left (`mini_style == 'orb'`),
        or restores it back to normal position.
        Triggered by clicking the Arc Reactor, the MINI button, or the notch.
        """
        screen = QApplication.primaryScreen().availableGeometry()
        MINI_SIZE = 58  # Favicon-sized circular orb

        entering_mini = not getattr(self, "_is_minimized_top", False) if mini is None else bool(mini)

        if not entering_mini:
            if getattr(self, "_notch_active", False):
                self._restore_from_notch()
                return
            # ── Restore from orb to normal position at bottom-right ──
            target = getattr(self, "_normal_geometry", None) or getattr(self, "_normal_geom", None)
            if not target or target.width() < 380 or target.height() < 480:
                init_x = max(screen.left() + 20, screen.right() - 420 - 24)
                init_y = max(screen.top() + 20, screen.bottom() - 580 - 24)
                target = QRect(init_x, init_y, 420, 580)
                self._normal_geometry = target
                self._normal_geom = target

            # Reset any temporary size locks before resizing
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
            if hasattr(self, "hud_box"):
                self.hud_box.setMinimumWidth(380)
                self.hud_box.setMaximumWidth(16777215)
                self.hud_box.setFixedWidth(420)
                self.hud_box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)

            # Restore visibility of all normal-mode child containers before resizing
            self.hud.set_mini_mode(False)
            if hasattr(self, "hud_ctrl_bar"):
                self.hud_ctrl_bar.setVisible(True)
            if hasattr(self, "_hud_cam_stack"):
                self._hud_cam_stack.setVisible(True)
            if hasattr(self.hud, "_update_conversation_geometry"):
                self.hud._update_conversation_geometry()

            self._is_minimized_top = False
            if hasattr(self, "_hud_mini_btn"):
                self._hud_mini_btn.setText("MINI")
                self._hud_mini_btn.setToolTip("Minimize Arc Reactor circle to bottom-left (Favicon size)")

            self._geom_anim = QPropertyAnimation(self, b"geometry")
            self._geom_anim.setDuration(300)
            self._geom_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._geom_anim.setStartValue(self.geometry())
            self._geom_anim.setEndValue(target)

            def _on_restore_finished():
                self.setGeometry(target)
                self.setMinimumSize(420, 580)
                if hasattr(self, "hud_box"):
                    self.hud_box.setFixedWidth(420)
                if self.layout():
                    self.layout().activate()
                if hasattr(self, "hud"):
                    self.hud._update_conversation_geometry()
                    self.hud.update()
                self.update()

            self._geom_anim.finished.connect(_on_restore_finished)
            self._geom_anim.start()

        else:
            # ── Enter MINI mode ──
            if getattr(self, "_expanded", False):
                self._toggle_expanded(False)

            cur = self.geometry()
            if cur.width() >= 380 and cur.height() >= 480:
                self._normal_geometry = cur
                self._normal_geom = cur
            elif getattr(self, "_normal_geometry", None) is None:
                init_x = max(screen.left() + 20, screen.right() - 420 - 24)
                init_y = max(screen.top() + 20, screen.bottom() - 580 - 24)
                self._normal_geometry = QRect(init_x, init_y, 420, 580)
                self._normal_geom = self._normal_geometry

            mini_style = self._get_mini_style()
            if mini_style != "orb":
                notch = self._ensure_notch()
                notch.set_style(mini_style)
                notch.set_muted(bool(getattr(self, "_muted", False)))
                notch.set_state(getattr(self.hud, "state", "LISTENING"))
                last_txt = (getattr(self.hud, "reply_text", "") or getattr(self.hud, "user_text", "") or "").strip()
                if last_txt:
                    notch.set_transcript(last_txt)
                if hasattr(self.hud, "set_paint_paused"):
                    self.hud.set_paint_paused(True)
                self._is_minimized_top = True
                self._notch_active = True
                self.hide()
                notch.show_collapsed()
                return

            self.hud.set_mini_mode(True)
            if hasattr(self, "hud_ctrl_bar"):
                self.hud_ctrl_bar.setVisible(False)
            if hasattr(self.hud, "conversation"):
                self.hud.conversation.hide()
            if hasattr(self, "hud_box"):
                self.hud_box.setFixedWidth(MINI_SIZE)
            self.setMinimumSize(MINI_SIZE, MINI_SIZE)
            self.setMaximumSize(MINI_SIZE, MINI_SIZE)

            target_x = screen.left() + 24
            target_y = screen.bottom() - MINI_SIZE - 24
            target = QRect(target_x, target_y, MINI_SIZE, MINI_SIZE)

            self._is_minimized_top = True
            if hasattr(self, "_hud_mini_btn"):
                self._hud_mini_btn.setText("NORM")
                self._hud_mini_btn.setToolTip("Restore Arc Reactor to normal position")

            self._geom_anim = QPropertyAnimation(self, b"geometry")
            self._geom_anim.setDuration(300)
            self._geom_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._geom_anim.setStartValue(self.geometry())
            self._geom_anim.setEndValue(target)
            self._geom_anim.start()

    toggle_mini_mode = toggle_minimize_top

    def snap_to_corner(self, corner: str):
        """
        Smoothly moves JARVIS to one of the 4 screen corners:
        'TL' (Top-Left), 'TR' (Top-Right), 'BL' (Bottom-Left), 'BR' (Bottom-Right).
        """
        screen = QApplication.primaryScreen().availableGeometry()
        pad = 24
        w = self.width()
        h = self.height()
        corner = corner.upper().strip()

        if corner == "TL":
            target_x = screen.left() + pad
            target_y = screen.top() + pad
        elif corner == "TR":
            target_x = screen.right() - w - pad
            target_y = screen.top() + pad
        elif corner == "BL":
            target_x = screen.left() + pad
            target_y = screen.bottom() - h - pad
        else:  # 'BR' default
            target_x = screen.right() - w - pad
            target_y = screen.bottom() - h - pad

        self._active_corner = corner
        target_pos = QPoint(target_x, target_y)

        self._pos_anim = QPropertyAnimation(self, b"pos")
        self._pos_anim.setDuration(280)
        self._pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pos_anim.setStartValue(self.pos())
        self._pos_anim.setEndValue(target_pos)
        self._pos_anim.start()

    def cycle_corners(self):
        """Cycles smoothly through the 4 corners: BR -> BL -> TL -> TR -> BR."""
        order = ["BR", "BL", "TL", "TR"]
        curr = getattr(self, "_active_corner", "BR")
        try:
            next_idx = (order.index(curr) + 1) % len(order)
        except ValueError:
            next_idx = 0
        self.snap_to_corner(order[next_idx])

    def maximize_display(self):
        """Maximizes JARVIS to fullscreen mode or restores it."""
        self._toggle_fullscreen()

    def expand_display(self):
        """Expands the attached Cyber Drawer."""
        self._toggle_expanded(True)

    def collapse_display(self):
        """Collapses the Cyber Drawer into the compact HUD."""
        self._toggle_expanded(False)

    def close_display(self):
        """Closes the JARVIS display and quits the application cleanly."""
        self.shutdown_application()

    def shutdown_application(self) -> None:
        """Close all JARVIS windows/overlays, stop runtime listeners, and quit the Qt event loop."""
        self._is_closed = True
        try:
            self.close()
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None:
            for w in list(app.topLevelWidgets()):
                if w is not self:
                    try:
                        w.close()
                    except Exception:
                        pass
        try:
            wm = sys.modules.get("actions._windows_media")
            if wm is not None and hasattr(wm, "shutdown_worker"):
                wm.shutdown_worker()
        except Exception:
            pass
        try:
            from core import platform_hooks

            platform_hooks.call_hook("shutdown_jarvis")
        except Exception:
            pass
        if app is not None and app.platformName() != "offscreen":
            try:
                app.quit()
            except Exception:
                pass

    def toggle_chat_dock(self):
        """Toggle bottom chat dock visibility."""
        if hasattr(self, "bottom_chat_dock"):
            if self.bottom_chat_dock.isVisible():
                self.bottom_chat_dock.hide()
            else:
                self.bottom_chat_dock.show()
                self.bottom_chat_dock.raise_()

    def _get_next_display_id(self, reserve: bool = False) -> int:
        """Calculate the next sequential display ID starting from 1 based on active displays."""
        if not self._displays and not self._reserved_display_ids:
            self._display_counter = 0
            if reserve:
                self._reserved_display_ids.add(1)
            return 1
        d_id = 1
        while d_id in self._displays or d_id in self._reserved_display_ids:
            d_id += 1
        if reserve:
            self._reserved_display_ids.add(d_id)
        return d_id

    def _on_open_display(self, content_type: str, source: str, encoded_title: str):
        disp_id = None
        title = encoded_title
        if ":" in encoded_title:
            id_str, t = encoded_title.split(":", 1)
            try:
                candidate_id = int(id_str)
                if candidate_id > 0 and candidate_id not in self._displays:
                    disp_id = candidate_id
                    title = t
            except ValueError:
                pass

        if disp_id is None:
            disp_id = self._get_next_display_id(reserve=False)

        self._reserved_display_ids.discard(disp_id)
        self._display_counter = max(self._display_counter, disp_id)

        name = f"DISPLAY {disp_id}"
        win = JarvisDisplayWindow(disp_id, name, content_type, source, title)
        self._displays[disp_id] = win
        win.closed.connect(self._on_display_closed)
        win.minimized_requested.connect(self._on_display_minimized)
        try:
            from gui import display_registry
            display_registry.register_display(disp_id, title=title or name, kind=content_type, qt_window_ref=win)
        except Exception:
            pass

        screen = QApplication.primaryScreen().availableGeometry()
        offset = ((disp_id - 1) % 6) * 36
        x = max(
            screen.left() + 20, min(screen.right() - win.width() - 20, screen.center().x() - win.width() // 2 + offset)
        )
        y = max(
            screen.top() + 20,
            min(screen.bottom() - win.height() - 20, screen.center().y() - win.height() // 2 + offset),
        )
        win.move(x, y)
        win.show()
        win.raise_()
        win.activateWindow()
        self._on_log_line(f"SYS: Opened {name} ({content_type.upper()})")
        return disp_id

    def _on_display_minimized(self, d_id: int):
        self._minimized_display_ids.add(d_id)
        try:
            from gui import display_registry
            display_registry.update_state(d_id, is_minimized=True)
        except Exception:
            pass
        self._update_dots_overlay()

    def _on_restore_display(self, d_id):
        if d_id == "search":
            self._search_dock_minimized_to_bar = False
            self._update_dots_overlay()
            if hasattr(self, "left_search_dock") and self.left_search_dock:
                self.left_search_dock.restore_from_dock()
            return

        if d_id == "reminders":
            self._reminders_dock_minimized_to_bar = False
            self._update_dots_overlay()
            if hasattr(self, "_reminders_dock") and self._reminders_dock:
                self._reminders_dock.restore_from_dock()
            return

        if d_id == "tasks":
            self._tasks_dock_minimized_to_bar = False
            self._update_dots_overlay()
            if hasattr(self, "_tasks_dock") and self._tasks_dock:
                self._tasks_dock.restore_from_dock()
            return

        if d_id == "memory_actions":
            self._memory_actions_dock_minimized_to_bar = False
            self._update_dots_overlay()
            if hasattr(self, "_memory_actions_dock") and self._memory_actions_dock:
                self._memory_actions_dock.restore_from_dock()
            return

        self._minimized_display_ids.discard(d_id)
        try:
            from gui import display_registry
            display_registry.update_state(d_id, is_minimized=False)
        except Exception:
            pass
        win = self._displays.get(d_id)
        if win:
            win.setWindowState(Qt.WindowState.WindowNoState)
            win.show()
            win.raise_()
            win.activateWindow()
        self._update_dots_overlay()

    def _on_display_closed(self, d_id: int):
        self._reserved_display_ids.discard(d_id)
        self._minimized_display_ids.discard(d_id)
        self._displays.pop(d_id, None)
        try:
            from gui import display_registry
            display_registry.unregister_display(d_id)
        except Exception:
            pass
        if not self._displays:
            self._display_counter = 0
            self._reserved_display_ids.clear()
        self._update_dots_overlay()


    def _update_dots_overlay(self):
        items = []
        for did in sorted(list(self._minimized_display_ids)):
            win = self._displays.get(did)
            title = win.title_text if win else f"Display {did}"
            c_type = win.content_type if win else "image"
            items.append((did, title, c_type))

        if getattr(self, "_search_dock_minimized_to_bar", False):
            s_title = self._content_title_lbl.text() if hasattr(self, "_content_title_lbl") else "Search Intel"
            items.append(("search", s_title, "search"))

        if getattr(self, "_reminders_dock_minimized_to_bar", False):
            items.append(("reminders", "Reminders Matrix", "reminders"))

        if getattr(self, "_tasks_dock_minimized_to_bar", False):
            items.append(("tasks", "To-Do Matrix", "tasks"))

        if getattr(self, "_memory_actions_dock_minimized_to_bar", False):
            items.append(("memory_actions", "Memory & Actions Matrix", "memory_actions"))

        self._dots_overlay.update_displays(items)

    def _on_screen_glow(self, duration_ms: int = 2500):
        if hasattr(self, "_screen_glow_overlay"):
            notch = getattr(self, "_notch", None)
            if getattr(self, "_notch_active", False) and notch is not None:
                scr = notch._target_screen()
                half_w = max(40.0, float(notch.width()) * 0.5 - 6.0)
                self._screen_glow_overlay.trigger_glow(duration_ms, target_screen=scr, notch_half_w=half_w)
            else:
                self._screen_glow_overlay.trigger_glow(duration_ms)

    def _update_dots_overlay_position(self):
        if hasattr(self, "_dots_overlay") and self._dots_overlay.isVisible():
            self._dots_overlay.reposition()

    def _on_focus_display(self, display_id: int = 0):
        if not self._displays:
            self._on_log_line("SYS: No active displays to focus")
            return False
        if display_id == 0:
            display_id = max(self._displays.keys())
        if display_id in self._displays:
            self._minimized_display_ids.discard(display_id)
            self._update_dots_overlay()
            win = self._displays[display_id]
            screen = QApplication.primaryScreen().availableGeometry()
            cx = max(screen.left() + 20, screen.center().x() - win.width() // 2)
            cy = max(screen.top() + 20, screen.center().y() - win.height() // 2)
            win.move(cx, cy)
            win.setWindowState(Qt.WindowState.WindowNoState)
            win.show()
            win.raise_()
            win.activateWindow()
            self._on_log_line(f"SYS: Focused DISPLAY {display_id} in center of screen")
            return True
        self._on_log_line(f"SYS: DISPLAY {display_id} not found")
        return False

    def _on_maximize_display_win(self, display_id: int = 0) -> bool:
        if not self._displays:
            self._on_log_line("SYS: No active displays to maximize")
            return False
        if display_id == 0:
            for w in list(self._displays.values()):
                self._minimized_display_ids.discard(w.display_id)
                w.maximize_window()
            self._update_dots_overlay()
            self._on_log_line("SYS: Maximized all displays")
            return True
        elif display_id in self._displays:
            self._minimized_display_ids.discard(display_id)
            self._update_dots_overlay()
            self._displays[display_id].maximize_window()
            self._on_log_line(f"SYS: Maximized DISPLAY {display_id}")
            return True
        self._on_log_line(f"SYS: DISPLAY {display_id} not found to maximize")
        return False

    def _on_minimize_display_win(self, display_id: int = 0) -> bool:
        if not self._displays:
            self._on_log_line("SYS: No active displays to minimize")
            return False
        if display_id == 0:
            for did, w in list(self._displays.items()):
                self._minimized_display_ids.add(did)
                w.hide()
            self._update_dots_overlay()
            self._on_log_line("SYS: Minimized all displays to left edge dock")
            return True
        elif display_id in self._displays:
            self._minimized_display_ids.add(display_id)
            self._displays[display_id].hide()
            self._update_dots_overlay()
            self._on_log_line(f"SYS: Minimized DISPLAY {display_id} to left edge dock")
            return True
        self._on_log_line(f"SYS: DISPLAY {display_id} not found to minimize")
        return False

    def _on_close_display_win(self, display_id: int):
        if display_id == 0:
            for w in list(self._displays.values()):
                try:
                    w.close()
                except Exception:
                    pass
            self._displays.clear()
            self._minimized_display_ids.clear()
            self._reserved_display_ids.clear()
            self._display_counter = 0
            self._update_dots_overlay()
            self._on_log_line("SYS: Closed all display windows")
            return True
        elif display_id in self._displays:
            self._reserved_display_ids.discard(display_id)
            self._minimized_display_ids.discard(display_id)
            try:
                self._displays[display_id].close()
            except Exception:
                pass
            if not self._displays:
                self._display_counter = 0
                self._reserved_display_ids.clear()
            self._update_dots_overlay()
            self._on_log_line(f"SYS: Closed DISPLAY {display_id}")
            return True
        return False

    def _toggle_fullscreen(self):
        self._is_fullscreen = not getattr(self, "_is_fullscreen", False)
        if self._is_fullscreen:
            self._prev_geom = self.geometry()
            self._was_expanded = self._expanded
            if not self._expanded:
                self._toggle_expanded(True)
            if hasattr(self, "hud_ctrl_bar"):
                self.hud_ctrl_bar.setVisible(False)
            if hasattr(self, "hud_box"):
                self.hud_box.setFixedWidth(420)
                self.hud_box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
            screen = QApplication.primaryScreen().geometry()
            self.setGeometry(screen)
            self.hud.set_big_mode(True)
        else:
            if hasattr(self, "hud_ctrl_bar"):
                self.hud_ctrl_bar.setVisible(True)
            if hasattr(self, "hud_box"):
                self.hud_box.setFixedWidth(420)
                self.hud_box.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
            self.hud.set_big_mode(False)
            was_expanded = bool(getattr(self, "_was_expanded", False))
            self._toggle_expanded(was_expanded)
            target = getattr(self, "_normal_geom", None) or getattr(self, "_prev_geom", None)
            if not target:
                screen = QApplication.primaryScreen().availableGeometry()
                target = QRect(screen.right() - 440, screen.bottom() - 610, 420, 580)
            self.setGeometry(target)

    def _on_log_line(self, text: str):
        self._log.append_log(text)
        if hasattr(self, "bottom_chat_dock") and hasattr(self.bottom_chat_dock, "_dock_log"):
            self.bottom_chat_dock._dock_log.append_log(text)
        asst = getattr(self, "_assistant_name", "JARVIS").upper()
        if text.startswith("You: "):
            clean_u = text[5:].strip()
            self.hud.set_user_text(clean_u)
            if getattr(self, "_notch", None) is not None and clean_u:
                self._notch.set_transcript(f"You: {clean_u}")
        elif text.startswith(f"{asst}: ") or text.startswith("JARVIS: "):
            idx = text.find(": ")
            clean_r = text[idx + 2 :].strip()
            self.hud.set_reply_text(clean_r)
            if getattr(self, "_notch", None) is not None and clean_r:
                self._notch.set_transcript(clean_r)
        elif any(text.startswith(p) for p in ("SYS: ", "ACT: ", "TOOL: ", "ERR: ")):
            parts = text.split(":", 1)
            if len(parts) > 1:
                clean = parts[1].strip().lstrip("▶ 🎤 🔊 🛑 🔇 🎙 ").strip()
                if clean and len(clean) < 64:
                    self.hud.add_card(clean[:48])

    def _on_stream_user(self, text: str):
        if hasattr(self, "hud") and hasattr(self.hud, "stream_user_text"):
            self.hud.stream_user_text(text)
        if getattr(self, "_notch", None) is not None and str(text or "").strip():
            self._notch.set_transcript(f"You: {str(text).strip()}", record=False)

    def _on_stream_reply(self, text: str):
        if hasattr(self, "hud") and hasattr(self.hud, "stream_reply_text"):
            self.hud.stream_reply_text(text)
        if getattr(self, "_notch", None) is not None and str(text or "").strip():
            self._notch.set_transcript(str(text).strip(), record=False)

    def mousePressEvent(self, e):
        if self._handle_mouse_press(e):
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._handle_mouse_move(e):
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._handle_mouse_release(e)
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and e.position().toPoint().y() <= 40:
            self.maximize_display()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def eventFilter(self, watched, event):
        targets = (
            getattr(self, "centralWidget", lambda: None)(),
            getattr(self, "_drawer", None),
            getattr(self, "hud_box", None),
            getattr(self, "hud", None),
        )
        if watched in targets and watched is not None:
            if self._filter_child_mouse_event(watched, event):
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            if getattr(self, "_is_fullscreen", False):
                self._toggle_fullscreen()
                return
            elif self._expanded:
                self._toggle_expanded(False)
                return
            elif self.on_interrupt:
                self.on_interrupt()
                return
        super().keyPressEvent(e)

    # --- Video in the HUD area ---------------------------------------------
    #
    # Everything below runs on the Qt thread. Plugins and the assistant reach it
    # through the signals above, the same way every other panel is driven, so a
    # background thread never touches a widget.
    def resizeEvent(self, event):
        super().resizeEvent(event)
        cw = self.centralWidget()
        if getattr(self, "_overlay", None) and self._overlay.isVisible():
            ow, oh = 460, 390
            self._overlay.setGeometry(
                (cw.width() - ow) // 2,
                (cw.height() - oh) // 2,
                ow,
                oh,
            )
        if getattr(self, "_remote_overlay", None) and self._remote_overlay.isVisible():
            ow, oh = RemoteKeyOverlay._OW, RemoteKeyOverlay._OH
            self._remote_overlay.setGeometry(
                (cw.width() - ow) // 2,
                (cw.height() - oh) // 2,
                ow,
                oh,
            )
        if getattr(self, "_customize_overlay", None) and self._customize_overlay.isVisible():
            ow, oh = CustomizeOverlay._OW, CustomizeOverlay._OH
            self._customize_overlay.setGeometry(
                (cw.width() - ow) // 2,
                (cw.height() - oh) // 2,
                ow,
                oh,
            )
        if getattr(self, "_confirm_overlay", None) and self._confirm_overlay.isVisible():
            ov = self._confirm_overlay
            ov.setGeometry(
                max(0, (cw.width() - ov.width()) // 2),
                max(0, (cw.height() - ov.height()) // 2),
                ov.width(),
                ov.height(),
            )
        # Clipboard panel — bottom-center (triggers removed)
        if getattr(self, "_clipboard_panel", None) is not None and self._clipboard_panel.isVisible():
            self._position_clipboard_panel()
        # Quick drawer — reposition if open
        if hasattr(self, "_quick_drawer") and self._quick_drawer.isVisible():
            self._position_quick_drawer()
        if hasattr(self, "_ctrl_drawer") and self._ctrl_drawer.isVisible():
            self._position_ctrl_drawer()
        self._fit_video()

    def _update_metrics(self):
        snap = _metrics.snapshot()

        # CPU
        cpu = snap["cpu"]
        self._bar_cpu.set_value(cpu, f"{cpu:.0f}%")

        # MEM
        mem = snap["mem"]
        self._bar_mem.set_value(mem, f"{mem:.0f}%")

        # NET
        net = snap["net"]
        if net < 1.0:
            net_str = f"{net * 1024:.0f}KB/s"
        else:
            net_str = f"{net:.1f}MB/s"
        net_pct = min(100, net * 10)  # 10 MB/s = %100
        self._bar_net.set_value(net_pct, net_str)

        # GPU
        gpu = snap["gpu"]
        if gpu >= 0:
            self._bar_gpu.set_value(gpu, f"{gpu:.0f}%")
        else:
            self._bar_gpu.set_value(0, "N/A")

        # TMP
        tmp = snap["tmp"]
        if tmp >= 0:
            tmp_pct = min(100, (tmp / 100) * 100)
            self._bar_tmp.set_value(tmp_pct, f"{tmp:.0f}°C")
        else:
            self._bar_tmp.set_value(0, "N/A")

        try:
            boot_t = psutil.boot_time()
            elapsed = time.time() - boot_t
            h = int(elapsed // 3600)
            m = int((elapsed % 3600) // 60)
            self._uptime_lbl.setText(f"UP  {h:02d}:{m:02d}")
        except Exception:
            self._uptime_lbl.setText("UP  --:--")

        try:
            proc_count = len(psutil.pids())
            self._proc_lbl.setText(f"PROC  {proc_count}")
        except Exception:
            self._proc_lbl.setText("PROC  --")

        try:
            self.hud.set_metrics(cpu, mem, "LIVE" if getattr(self, "_ready", True) else "OFFLINE")
        except Exception:
            pass

        if hasattr(self, "_armoury_telemetry") and self._armoury_telemetry:
            try:
                self._armoury_telemetry.update_metrics(snap)
            except Exception:
                pass

    def _build_header(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(54)
        w.setStyleSheet(f"background: {C.DARK}; border-bottom: 1px solid {C.BORDER_B};")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(16, 0, 16, 0)

        def _badge(txt, color=C.TEXT_MED):
            l = QLabel(txt)
            l.setFont(QFont("Montserrat", 8))
            l.setStyleSheet(f"color: {color}; background: transparent;")
            return l

        lay.addWidget(_badge(APP_VERSION, C.PRI_DIM))
        lay.addSpacing(8)
        self._drawer_btn = QPushButton("⚙")
        self._drawer_btn.setFixedSize(26, 26)
        self._drawer_btn.setFont(QFont("Montserrat", 11))
        self._drawer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._drawer_btn.setToolTip("Settings & Controls")
        self._drawer_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 4px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI_DIM}; }}
            QPushButton:checked {{ color: {C.PRI}; border-color: {C.PRI}; background: {C.PRI_GHO}; }}
        """)
        self._drawer_btn.setCheckable(True)
        self._drawer_btn.setToolTip("Setup — things you set once")
        self._drawer_btn.clicked.connect(self._toggle_drawer)
        lay.addWidget(self._drawer_btn)

        # A SECOND drawer, and the split is by how often a thing is touched.
        #
        # One panel held twelve buttons: the ones you press once when you set
        # the assistant up sitting next to the ones you flick on and off every
        # day. Separating them by that — setup behind ⚙, everyday behind 🎛 —
        # is what makes each list short enough to read at a glance.
        self._ctrl_btn = QPushButton("🎛")
        self._ctrl_btn.setFixedSize(26, 26)
        self._ctrl_btn.setFont(QFont("Montserrat", 11))
        self._ctrl_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ctrl_btn.setToolTip("Controls — the everyday switches")
        self._ctrl_btn.setStyleSheet(self._drawer_btn.styleSheet())
        self._ctrl_btn.setCheckable(True)
        self._ctrl_btn.clicked.connect(self._toggle_controls)
        lay.addSpacing(4)
        lay.addWidget(self._ctrl_btn)
        lay.addSpacing(6)
        self._watcher_badge = QLabel("")
        self._watcher_badge.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        self._watcher_badge.setStyleSheet(f"""
            QLabel {{
                color: #00d2ff;
                background: rgba(0, 210, 255, 0.12);
                border: 1px solid rgba(0, 210, 255, 0.4);
                border-radius: 4px;
                padding: 2px 7px;
            }}
        """)
        self._watcher_badge.setVisible(False)
        lay.addWidget(self._watcher_badge)
        lay.addStretch()

        mid = QVBoxLayout()
        mid.setSpacing(1)
        _disp = self._assistant_name.upper()
        self._title_lbl = QLabel(_disp)
        self._title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title_lbl.setFont(QFont("Montserrat", 17, QFont.Weight.Bold))
        self._title_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        mid.addWidget(self._title_lbl)
        _sub_text = "A Friendly Assistant" if _disp in ("JARVIS", "J.A.R.V.I.S") else "Personal AI Assistant"
        self._sub_lbl = QLabel(_sub_text)
        self._sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._sub_lbl.setFont(QFont("Montserrat", 7))
        self._sub_lbl.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        mid.addWidget(self._sub_lbl)
        lay.addLayout(mid)
        lay.addStretch()

        right_col = QVBoxLayout()
        right_col.setSpacing(2)
        self._clock_lbl = QLabel("00:00:00")
        self._clock_lbl.setFont(QFont("Montserrat", 14, QFont.Weight.Bold))
        self._clock_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._clock_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self._clock_lbl)
        self._date_lbl = QLabel("")
        self._date_lbl.setFont(QFont("Montserrat", 7))
        self._date_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._date_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self._date_lbl)
        lay.addLayout(right_col)
        return w

    def _tick_clock(self):
        if hasattr(self, "_clock_lbl"):
            self._clock_lbl.setText(time.strftime("%I:%M:%S %p"))
        if hasattr(self, "_date_lbl"):
            self._date_lbl.setText(time.strftime("%a %d %b %Y"))

    def _set_watcher_badge(self, text: str, active: bool):
        """Thread-safe slot: update or hide active watcher badge in HUD header."""
        if hasattr(self, "_watcher_badge"):
            if active and text:
                self._watcher_badge.setText(str(text))
                self._watcher_badge.setVisible(True)
            else:
                self._watcher_badge.setVisible(False)
                self._watcher_badge.setText("")

    def _toggle_gesture_mode(self):
        try:
            from actions.gesture_control import GestureControlService
            svc = GestureControlService.get_instance(player=getattr(self, "facade", None))
            if svc.is_enabled():
                svc.disable()
                self._refresh_gesture_btn(False)
            else:
                svc.enable()
                self._refresh_gesture_btn(True)
        except Exception as e:
            print(f"[JARVIS] Gesture toggle note: {e}")

    def _refresh_gesture_btn(self, enabled: bool):
        if hasattr(self, "_gesture_btn"):
            if enabled:
                self._gesture_btn.setText("🖐  GESTURE CONTROL: ON")
                if hasattr(self, "_BTN_PRI"):
                    self._gesture_btn.setStyleSheet(self._BTN_PRI)
            else:
                self._gesture_btn.setText("🖐  GESTURE CONTROL: OFF")
                if hasattr(self, "_BTN_DIM"):
                    self._gesture_btn.setStyleSheet(self._BTN_DIM)

    def _set_allowed_browser(self, browser: str):
        try:
            from memory import config_manager
            selected = config_manager.save_allowed_browser(browser)
            self._refresh_browser_btns(selected)
            combo = getattr(self, "_combo_allowed_browser", None)
            if combo is not None:
                idx = combo.findData(selected)
                if idx >= 0 and combo.currentIndex() != idx:
                    combo.blockSignals(True)
                    combo.setCurrentIndex(idx)
                    combo.blockSignals(False)
            if hasattr(self, "_log"):
                self._log.append_log(f"SYS: Allowed browser set to {selected.upper()} ONLY.")
        except Exception as e:
            print(f"[JARVIS] Browser setting error: {e}")

    def _refresh_browser_btns(self, selected: str):
        sel = (selected or "ego").strip().lower()
        for name, btn in getattr(self, "_browser_btns", {}).items():
            on = name == sel
            btn.setChecked(on)
            if on:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {C.PRI_GHO}; color: {C.PRI}; "
                    f"border: 1px solid {C.PRI}; border-radius: 3px; }}"
                )
            elif hasattr(self, "_BTN_DIM"):
                btn.setStyleSheet(self._BTN_DIM)

    def _build_left_panel(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(_LEFT_W)
        w.setStyleSheet(f"background: {C.DARK}; border-right: 1px solid {C.BORDER};")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 10, 8, 10)
        lay.setSpacing(6)

        hdr = QLabel("◈ SYS MONITOR")
        hdr.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        hdr.setStyleSheet(
            f"color: {C.PRI}; background: transparent; border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;"
        )
        lay.addWidget(hdr)
        lay.addSpacing(2)

        self._bar_cpu = MetricBar("CPU", C.PRI)
        self._bar_mem = MetricBar("MEM", C.ACC2)
        self._bar_net = MetricBar("NET", C.GREEN)
        self._bar_gpu = MetricBar("GPU", C.ACC)
        self._bar_tmp = MetricBar("TMP", "#ff4444")

        for bar in [self._bar_cpu, self._bar_mem, self._bar_net, self._bar_gpu, self._bar_tmp]:
            lay.addWidget(bar)

        lay.addSpacing(4)

        info_panel = QWidget()
        info_panel.setStyleSheet(f"background: {C.PANEL2}; border: 1px solid {C.BORDER}; border-radius: 4px;")
        ip_lay = QVBoxLayout(info_panel)
        ip_lay.setContentsMargins(6, 5, 6, 5)
        ip_lay.setSpacing(3)

        self._uptime_lbl = QLabel("UP  --:--")
        self._uptime_lbl.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        self._uptime_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent; border: none;")
        ip_lay.addWidget(self._uptime_lbl)

        self._proc_lbl = QLabel("PROC  --")
        self._proc_lbl.setFont(QFont("Montserrat", 8))
        self._proc_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent; border: none;")
        ip_lay.addWidget(self._proc_lbl)

        os_name = {"Windows": "WIN", "Darwin": "macOS", "Linux": "LINUX"}.get(_OS, _OS.upper())
        os_lbl = QLabel(f"OS  {os_name}")
        os_lbl.setFont(QFont("Montserrat", 8))
        os_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent; border: none;")
        ip_lay.addWidget(os_lbl)

        lay.addWidget(info_panel)
        lay.addSpacing(4)

        lay.addStretch()

        for txt, col in [
            ("AI CORE\nACTIVE", C.GREEN),
            ("SEC\nCLEARED", C.PRI),
            ("PROTOCOL\n" + APP_PROTOCOL, C.TEXT_DIM),
        ]:
            lbl = QLabel(txt)
            lbl.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(
                f"color: {col}; background: {C.PANEL2};"
                f"border: 1px solid {C.BORDER_A}; border-radius: 3px; padding: 4px;"
            )
            lay.addWidget(lbl)

        return w

    def _build_right_panel(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(_RIGHT_W)
        w.setStyleSheet(f"background: {C.DARK}; border-left: 1px solid {C.BORDER};")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        def _sec(txt):
            l = QLabel(f"▸ {txt}")
            l.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
            l.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
            return l

        lay.addWidget(_sec("ACTIVITY LOG"))
        self._log = LogWidget()
        lay.addWidget(self._log, stretch=1)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        lay.addWidget(_sec("FILE UPLOAD"))
        self._drop_zone = FileDropZone()
        self._drop_zone.file_selected.connect(self._on_file_selected)
        lay.addWidget(self._drop_zone)

        self._file_hint = QLabel("No file loaded — drop or click above to upload")
        self._file_hint.setFont(QFont("Montserrat", 7))
        self._file_hint.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._file_hint.setWordWrap(True)
        lay.addWidget(self._file_hint)

        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep2)

        lay.addWidget(_sec("COMMAND INPUT"))
        lay.addLayout(self._build_input_row())

        self._interrupt_btn = QPushButton("✋  INTERRUPT  [ESC]")
        self._interrupt_btn.setFixedHeight(34)
        self._interrupt_btn.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        self._interrupt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._interrupt_btn.setStyleSheet(f"""
            QPushButton {{
                background: #140008; color: {C.MUTED_C};
                border: 1px solid {C.MUTED_C}; border-radius: 3px;
            }}
            QPushButton:hover {{
                background: #180204; border: 1px solid #ff1744;
            }}
            QPushButton:pressed {{
                background: #300018;
            }}
        """)
        self._interrupt_btn.clicked.connect(self._do_interrupt)
        lay.addWidget(self._interrupt_btn)

        self._mute_btn = QPushButton("🎙  MICROPHONE ACTIVE")
        self._mute_btn.setFixedHeight(30)
        self._mute_btn.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        self._mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mute_btn.clicked.connect(self._toggle_mute)
        self._style_mute_btn()
        lay.addWidget(self._mute_btn)

        return w

    def _build_quick_drawer(self) -> QWidget:
        """Floating overlay panel shown when the ⚙ header button is toggled."""
        _BTN_STYLE_PRI = f"""
            QPushButton {{
                background: #00091a; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
                text-align: left; padding: 0 8px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
        """
        _BTN_STYLE_DIM = f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B}; }}
        """

        self._BTN_PRI, self._BTN_DIM = _BTN_STYLE_PRI, _BTN_STYLE_DIM
        w = QWidget(self.centralWidget())
        w.setObjectName("QuickDrawer")
        w.setStyleSheet(f"""
            QWidget#QuickDrawer {{
                background: {C.DARK};
                border: 1px solid {C.BORDER_B};
                border-top: none;
                border-radius: 0 0 6px 6px;
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(5)

        hdr = QLabel("◈ SETUP")
        hdr.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        hdr.setStyleSheet(
            f"color: {C.PRI_DIM}; background: transparent; border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;"
        )
        lay.addWidget(hdr)

        self._brain_btn = QPushButton("🧠  BRAIN: ☁ GEMINI LIVE")
        self._brain_btn.setFixedHeight(30)
        self._brain_btn.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        self._brain_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._brain_btn.clicked.connect(self._toggle_brain_engine)
        lay.addWidget(self._brain_btn)

        remote_btn = QPushButton("◉  REMOTE CONTROL")
        remote_btn.setFixedHeight(30)
        remote_btn.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        remote_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remote_btn.setStyleSheet(_BTN_STYLE_PRI)
        remote_btn.clicked.connect(self._open_remote)
        lay.addWidget(remote_btn)

        sc_btn = QPushButton("⊞  CREATE DESKTOP SHORTCUT")
        sc_btn.setFixedHeight(26)
        sc_btn.setFont(QFont("Montserrat", 7))
        sc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        sc_btn.setStyleSheet(_BTN_STYLE_DIM)
        sc_btn.clicked.connect(self._create_desktop_shortcut)
        lay.addWidget(sc_btn)

        self._autostart_btn = QPushButton("◉  AUTO-START: OFF")
        self._autostart_btn.setFixedHeight(26)
        self._autostart_btn.setFont(QFont("Montserrat", 7))
        self._autostart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._autostart_btn.clicked.connect(self._toggle_autostart)
        lay.addWidget(self._autostart_btn)

        cust_btn = QPushButton("⚙  CUSTOMISE ASSISTANT")
        cust_btn.setFixedHeight(26)
        cust_btn.setFont(QFont("Montserrat", 7))
        cust_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cust_btn.setStyleSheet(_BTN_STYLE_DIM)
        cust_btn.clicked.connect(self._open_customize)
        lay.addWidget(cust_btn)

        audio_btn = QPushButton("🎧  AUDIO DEVICES")
        audio_btn.setFixedHeight(26)
        audio_btn.setFont(QFont("Montserrat", 7))
        audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        audio_btn.setStyleSheet(_BTN_STYLE_DIM)
        audio_btn.clicked.connect(self._open_audio_devices)
        lay.addWidget(audio_btn)

        mem_btn = QPushButton("🧠  MEMORY")
        mem_btn.setFixedHeight(26)
        mem_btn.setFont(QFont("Montserrat", 7))
        mem_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        mem_btn.setStyleSheet(_BTN_STYLE_DIM)
        mem_btn.clicked.connect(self._open_memory_panel)
        lay.addWidget(mem_btn)

        plugin_btn = QPushButton("🧩  PLUGINS")
        plugin_btn.setFixedHeight(26)
        plugin_btn.setFont(QFont("Montserrat", 7))
        plugin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        plugin_btn.setStyleSheet(_BTN_STYLE_DIM)
        plugin_btn.clicked.connect(self._open_plugin_manager)
        lay.addWidget(plugin_btn)

        settings_btn = QPushButton("⚙  PLUGIN SETTINGS")
        settings_btn.setFixedHeight(26)
        settings_btn.setFont(QFont("Montserrat", 7))
        settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        settings_btn.setStyleSheet(_BTN_STYLE_DIM)
        settings_btn.clicked.connect(self._open_plugin_settings)
        lay.addWidget(settings_btn)

        perm_btn = QPushButton("🛡  PERMISSIONS")
        perm_btn.setFixedHeight(26)
        perm_btn.setFont(QFont("Montserrat", 7))
        perm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        perm_btn.setStyleSheet(_BTN_STYLE_DIM)
        perm_btn.clicked.connect(self._open_permissions_drawer)
        lay.addWidget(perm_btn)

        # The button is built here with the rest of the drawer; the panel behind
        # it — and the whole providers package — is imported on the click. The
        # drawer used to stutter for a measured 2.104 seconds because a state
        # check imported openwakeword while it was being built, and adding a
        # second thing that does that would undo the fix rather than repeat it.
        prov_btn = QPushButton("🔌  ENGINE && PROVIDERS")
        prov_btn.setFixedHeight(26)
        prov_btn.setFont(QFont("Montserrat", 7))
        prov_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        prov_btn.setStyleSheet(_BTN_STYLE_DIM)
        prov_btn.clicked.connect(self._open_providers)
        lay.addWidget(prov_btn)

        self._gesture_btn = QPushButton("🖐  GESTURE CONTROL: OFF")
        self._gesture_btn.setFixedHeight(26)
        self._gesture_btn.setFont(QFont("Montserrat", 7))
        self._gesture_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._gesture_btn.setStyleSheet(_BTN_STYLE_DIM)
        self._gesture_btn.clicked.connect(self._toggle_gesture_mode)
        lay.addWidget(self._gesture_btn)

        # ── Allowed Browser (Ego or Chrome only) ────────────────────────────
        br_lbl = QLabel("🌐  ALLOWED BROWSER")
        br_lbl.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        br_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; padding-top: 3px;")
        lay.addWidget(br_lbl)

        self._browser_btns: dict[str, QPushButton] = {}
        br_row = QHBoxLayout()
        br_row.setSpacing(4)
        for _b_key, _b_label in (("ego", "EGO"), ("chrome", "CHROME")):
            b = QPushButton(_b_label)
            b.setCheckable(True)
            b.setFixedHeight(26)
            b.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, bk=_b_key: self._set_allowed_browser(bk))
            self._browser_btns[_b_key] = b
            br_row.addWidget(b)
        lay.addLayout(br_row)
        try:
            from memory import config_manager
            self._refresh_browser_btns(config_manager.get_allowed_browser())
        except Exception:
            self._refresh_browser_btns("ego")

        w.adjustSize()
        return w

    def _build_controls_drawer(self) -> QWidget:
        """The switches that get flicked every day, in their own panel."""
        w = QWidget(self.centralWidget())
        w.setObjectName("QuickDrawer")
        w.setStyleSheet(self._quick_drawer.styleSheet())
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(5)

        hdr = QLabel("◈ CONTROLS")
        hdr.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        hdr.setStyleSheet(
            f"color: {C.PRI_DIM}; background: transparent; border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;"
        )
        lay.addWidget(hdr)

        def _row(button, style=None, height=26):
            button.setFixedHeight(height)
            button.setFont(QFont("Montserrat", 7))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if style:
                button.setStyleSheet(style)
            lay.addWidget(button)
            return button

        self._controls_brain_btn = _row(QPushButton(), height=28)
        self._controls_brain_btn.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        self._controls_brain_btn.clicked.connect(self._toggle_brain_engine)

        fs_btn = _row(QPushButton("⛶  FULLSCREEN  [F11]"), self._BTN_DIM)
        fs_btn.clicked.connect(self._toggle_fullscreen)

        self._brief_btn = _row(QPushButton())
        self._brief_btn.clicked.connect(self._toggle_brief)

        self._wake_btn = _row(QPushButton())
        self._wake_btn.clicked.connect(self._toggle_wake_word)
        self._wake_sleep_btn = _row(QPushButton())
        self._wake_sleep_btn.clicked.connect(self._tap_wake_manual)
        # Neutral until the real state lands from the background warm-up.
        self._wake_btn.setText("🎙  WAKE WORD")
        self._wake_btn.setStyleSheet(self._BTN_DIM)
        self._wake_sleep_btn.hide()

        self._auto_sleep_btn = _row(QPushButton())
        self._auto_sleep_btn.clicked.connect(self._toggle_auto_sleep)
        self._auto_sleep_btn.setText("💤  AUTO-SLEEP")
        self._auto_sleep_btn.setStyleSheet(self._BTN_DIM)

        self._routing_btn = _row(QPushButton())
        self._routing_btn.clicked.connect(self._cycle_routing_mode)
        self._refresh_routing_btn()

        self._ptt_btn = _row(QPushButton())
        self._ptt_btn.clicked.connect(self._toggle_ptt)
        self._refresh_talk_btns()

        self._hud_btn = _row(QPushButton())
        self._hud_btn.clicked.connect(self._toggle_hud_style)
        self._refresh_hud_btn()

        w.adjustSize()
        return w

    def _warm_wake_state(self) -> None:
        """Work out the wake-word state off the UI thread, once.

        It used to be resolved when the drawer opened, and that made opening the
        drawer take two seconds the first time — measured at 2.10s, all of it
        `import openwakeword` dragging in onnxruntime behind it. The button
        count had nothing to do with it; the Qt thread was simply waiting on an
        import. Afterwards the same check costs about a millisecond, so it only
        ever needed to happen somewhere other than in front of the user.
        """

        def work():
            try:
                self._wake_state()
                self._wake_btns_sig.emit()
            except Exception:
                pass

        threading.Thread(target=work, daemon=True, name="wake-state-warm").start()

    def _toggle_drawer(self, checked: bool):
        if checked:
            self._close_controls()
            self._position_quick_drawer()
            self._refresh_brain_btn()
            self._quick_drawer.show()
            self._quick_drawer.raise_()
        else:
            self._quick_drawer.hide()

    def _toggle_controls(self, checked: bool):
        if checked:
            self._close_setup()
            self._refresh_brain_btn()
            self._refresh_wake_btns()  # cheap now: the state was warmed at boot
            self._position_ctrl_drawer()
            self._ctrl_drawer.show()
            self._ctrl_drawer.raise_()
        else:
            self._ctrl_drawer.hide()

    def _close_setup(self):
        if hasattr(self, "_quick_drawer"):
            self._quick_drawer.hide()
        if hasattr(self, "_drawer_btn"):
            self._drawer_btn.setChecked(False)

    def _close_controls(self):
        if hasattr(self, "_ctrl_drawer"):
            self._ctrl_drawer.hide()
        if hasattr(self, "_ctrl_btn"):
            self._ctrl_btn.setChecked(False)

    def _place_drawer(self, drawer, left: int):
        _W = 220
        drawer.setFixedWidth(_W)
        drawer.adjustSize()
        drawer.setGeometry(left, 54, _W, drawer.sizeHint().height())

    def _position_quick_drawer(self):
        if hasattr(self, "_quick_drawer"):
            self._place_drawer(self._quick_drawer, 12)

    def _position_ctrl_drawer(self):
        # Under its own header button rather than under the other one's.
        if hasattr(self, "_ctrl_drawer"):
            left = 12
            try:
                left = max(12, self._ctrl_btn.mapTo(self.centralWidget(), QPoint(0, 0)).x() - 8)
            except Exception:
                pass
            self._place_drawer(self._ctrl_drawer, left)
