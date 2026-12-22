"""
tests/test_notch.py — Comprehensive unit, headless Qt, 8-screen layout,
lazy-loading, focus isolation, proactive queue, and theme retinting tests.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta

import numpy  # noqa: F401 — avoid background thread mid-import race with pytest.approx
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPoint, QPointF, QThread, Qt
from PyQt6.QtGui import QMouseEvent, QWheelEvent
from PyQt6.QtWidgets import QApplication

from core import undo as core_undo
from core.confirm import ConfirmationManager
from core.domain.engine import SessionState
from gui.facade import JarvisUI, _NotchHost
from gui.notch import (
    COLLAPSED_H,
    COLLAPSED_W,
    CONFIRM_H,
    PEEK_H,
    PEEK_W,
    SETTINGS_EXPANDED_H,
    SETTINGS_EXPANDED_W,
    SPEAKING_COLLAPSED_W,
    NotchWidget,
    compute_notch_geometry,
    state_visual_spec,
)
from gui.notch_pages import open_url_in_allowed_browser
from gui.overlays import CustomizeOverlay
from gui.theme import C, DEFAULT_UI_COLOR
from memory import config_manager
from ui.event_bus import get_ui_event_bus


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# ── 1. Pure unit tests (no Qt objects) ────────────────────────────────────────


@pytest.mark.parametrize(
    "state,expected_anim",
    [
        (SessionState.IDLE.value, "idle"),
        (SessionState.LISTENING.value, "pulse"),
        (SessionState.THINKING.value, "shimmer"),
        (SessionState.ACTING.value, "steady"),
        (SessionState.VERIFYING.value, "steady"),
        (SessionState.SPEAKING.value, "viseme"),
        (SessionState.SLEEPING.value, "dim"),
        (SessionState.ERROR.value, "error"),
    ],
)
def test_state_visual_mapping_all_session_states(state, expected_anim):
    vis = state_visual_spec(state, muted=False, accent_hex="#00d4ff", pri_dim_hex="#006680", error_hex="#ff1744")
    assert vis.anim_mode == expected_anim
    if state == SessionState.LISTENING.value:
        assert vis.dot_color == "#00d4ff"
        assert vis.notch_color == "#00d4ff"
        assert vis.bar_reactive is True
    if state == SessionState.THINKING.value:
        assert vis.dot_color == "#38bdf8"
        assert vis.notch_color == "#38bdf8"
    if state in (SessionState.ACTING.value, SessionState.VERIFYING.value):
        assert vis.notch_color == C.GREEN
        assert vis.dot_color == C.GREEN
    if state == SessionState.SPEAKING.value:
        assert vis.dot_color == "#ffd700"
        assert vis.notch_color == "#ffd700"
        assert vis.bar_reactive is False
    if state == SessionState.ERROR.value:
        assert vis.dot_color == "#ff1744"
        assert vis.notch_color == "#ff1744"
    if state == SessionState.SLEEPING.value:
        assert vis.dot_alpha < 0.6


def test_state_visual_mapping_muted_overrides_state():
    vis = state_visual_spec("SPEAKING", muted=True, accent_hex="#00d4ff")
    assert vis.state == "MUTED"
    assert vis.anim_mode == "muted"
    assert vis.dot_color == "#8a8a8a"
    assert vis.bar_reactive is False


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5])
def test_compute_notch_geometry_screens_scales(scale):
    screen_rect = (1920, 120, 2560, 1440)
    cx, cy, cw, ch = compute_notch_geometry(screen_rect, progress=0.0, scale=scale)
    px, py, pw, ph = compute_notch_geometry(screen_rect, progress=1.0, scale=scale)

    assert cw == round(COLLAPSED_W * scale)
    assert ch == round(COLLAPSED_H * scale)
    assert pw == round(PEEK_W * scale)
    assert ph == round(PEEK_H * scale)
    assert cy == 120
    assert py == 120
    assert cx == 1920 + (2560 - cw) // 2
    assert px == 1920 + (2560 - pw) // 2


def test_compute_notch_geometry_confirm_height():
    _, _, pw, ph = compute_notch_geometry((0, 0, 1920, 1080), progress=1.0, scale=1.0, expanded_h=CONFIRM_H)
    assert pw == PEEK_W
    assert ph == CONFIRM_H


# ── 2. Headless Qt smoke test, lazy zero-tab init, Pin/Close, Wheel/Swipe ─────


def test_notch_widget_smoke_animation_flags_and_interactions(qapp):
    notch = NotchWidget(scale=1.0)
    try:
        flags = notch.windowFlags()
        assert bool(flags & Qt.WindowType.Tool)
        assert bool(flags & Qt.WindowType.FramelessWindowHint)
        assert bool(flags & Qt.WindowType.WindowStaysOnTopHint)
        assert notch.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert notch.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        assert notch.focusPolicy() == Qt.FocusPolicy.NoFocus

        # Completely lazy when collapsed: zero page widgets created
        notch.show_collapsed()
        assert notch.width() == COLLAPSED_W
        assert notch.height() == COLLAPSED_H
        assert list(notch._page_widgets.keys()) == []

        # Middle-click emits mute_toggled
        mutes = []
        notch.mute_toggled.connect(lambda: mutes.append(1))
        mid_ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(20, 10),
            QPointF(20, 10),
            Qt.MouseButton.MiddleButton,
            Qt.MouseButton.MiddleButton,
            Qt.KeyboardModifier.NoModifier,
        )
        notch.mousePressEvent(mid_ev)
        assert mutes == [1]

        # Expand animation endpoint -> 640x320 landscape & Home built lazily
        notch.expand()
        notch._anim.setCurrentTime(notch._anim.duration() + 50)
        notch._anim.stop()
        notch._on_anim_finished()
        assert notch.width() == PEEK_W
        assert notch.height() == PEEK_H
        assert "home" in notch._page_widgets
        assert len(notch._page_widgets) == 1

        # Pin disables leave timer; Close unpins and collapses
        notch._toggle_pin()
        assert notch._pinned is True
        notch.leaveEvent(QEvent(QEvent.Type.Leave))
        assert notch._leave_timer.isActive() is False
        notch._on_close_clicked()
        assert notch._pinned is False
        notch._anim.setCurrentTime(notch._anim.duration() + 50)
        notch._anim.stop()
        notch._on_anim_finished()
        assert notch.width() == COLLAPSED_W
        assert notch.height() == COLLAPSED_H
        assert notch._page_widgets["home"]._tick.isActive() is False
    finally:
        notch.hide_notch()
        notch.close()
        notch.deleteLater()


# ── 3. All 8 Screens, Lazy Timers, Navigation & Live Retheme ──────────────────


def test_all_eight_notch_screens_lazy_and_interactive(qapp, tmp_path, monkeypatch):
    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(json.dumps({"gemini_api_key": "test-key", "mini_style": "notch", "assistant_name": "JARVIS", "os_system": "windows"}), encoding="utf-8")
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config_manager, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_manager, "get_user_data_dir", lambda: tmp_path)
    config_manager._CONFIG_CACHE_MTIME_NS = None

    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")
    monkeypatch.setattr("gui.facade._NotchHost._check_config", lambda self: True)
    ui = JarvisUI(face_path="", start_minimized=True)
    win = ui._win
    try:
        n = win._notch
        assert n is not None

        n.expand()
        n._anim.setCurrentTime(n._anim.duration() + 50)
        n._anim.stop()
        n._on_anim_finished()

        # 1. Home: 12h clock, top-right CPU/RAM, Screen Time, Focus, typing -> Conversation History
        home = n._page_widgets["home"]
        assert n._current_page == "home"
        assert "AM" in home._clock_lbl.text() or "PM" in home._clock_lbl.text()
        assert home._mid_stack.currentIndex() == 0
        home.apply_external_system({"cpu": 23.0, "mem": 58.0})
        assert "23%" in home._sys_cpu_ring.text()
        assert "58%" in home._sys_ram_ring.text()
        sent_cmds = []
        win.on_text_command = lambda cmd: sent_cmds.append(cmd)
        # Starting to type switches away from Screen Time & Focus to Conversation History
        home._chat_input.setText("What time is it?")
        assert home._mid_stack.currentIndex() == 1
        assert home._btn_overview.isVisible() is True
        home._btn_chat_send.click()
        time.sleep(0.05)
        qapp.processEvents()
        assert sent_cmds == ["What time is it?"]
        assert ("you", "What time is it?") in home._history_items
        # Clicking Overview switches back to Screen Time & Focus cards
        home._btn_overview.click()
        assert home._mid_stack.currentIndex() == 0
        home._foc_btn.click()
        assert n._ensure_focus_ctrl().running is True
        home._foc_btn.click()
        assert n._ensure_focus_ctrl().running is False

        # Wheel switches cleanly to System (lazy load stops Home tick)
        wev = QWheelEvent(
            QPointF(100, 120),
            QPointF(100, 120),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        n.wheelEvent(wev)
        assert n._current_page == "system"
        assert "system" in n._page_widgets
        assert home._tick.isActive() is False

        # 2. System
        sys_p = n._page_widgets["system"]
        assert sys_p._tick.isActive() is True
        sys_p._apply_snapshot(
            {
                "cpu": 31.0,
                "mem": 62.0,
                "disk": 45.0,
                "bat": 79.0,
                "bat_plugged": True,
                "down_bps": 2_400_000.0,
                "up_bps": 312_000.0,
                "ssid": "Studio 5G",
                "net_meta": "Wi-Fi · 866 Mbps",
                "vol": 64,
                "vol_muted": False,
                "audio_dev": "Realtek Audio",
            }
        )
        assert "31%" in sys_p._sys_cpu_lbl.text()
        assert "62%" in sys_p._sys_ram_lbl.text()
        assert "79%" in sys_p._bat_pct_lbl.text()
        assert sys_p._net_ssid_lbl.text() == "Studio 5G"
        assert sys_p._vol_pct_lbl.text() == "64%"

        # 3. Notes (list + checklist count + confirmation-gated delete)
        sample_notes = [
            {
                "id": 1,
                "title": "Groceries",
                "content": "- [x] Milk\n- [ ] Coffee",
                "tags": "",
                "pinned": True,
                "created_at": time.time(),
                "updated_at": time.time(),
                "is_checklist": True,
                "done_count": 1,
                "total_count": 2,
            }
        ]
        monkeypatch.setattr("plugins.notes_manager.list_notes_detailed", lambda query="", limit=50: sample_notes)
        saved_calls = []
        monkeypatch.setattr("plugins.notes_manager.run", lambda params: saved_calls.append(params) or "ok")

        n.set_page("notes")
        assert sys_p._tick.isActive() is False
        notes_p = n._page_widgets["notes"]
        notes_p._on_notes_loaded(sample_notes)
        assert "1 note" in n._hdr_subtitle.text()

        # Save new note
        notes_p._open_new_note()
        notes_p._note_title_edit.setText("Sprint")
        notes_p._note_input.setPlainText("Buy coffee beans")
        notes_p._btn_note_save.click()
        time.sleep(0.05)
        qapp.processEvents()
        assert any(c.get("action") == "add" and c.get("content") == "Buy coffee beans" for c in saved_calls)

        # Delete note goes through ConfirmationManager gate
        ConfirmationManager.reset_state()
        notes_p._open_note_editor(sample_notes[0])
        notes_p._btn_ed_del.click()
        assert ConfirmationManager.get_pending() is not None
        assert n._proactive_mode == "confirm"
        n._btn_confirm.click()
        time.sleep(0.06)
        qapp.processEvents()
        assert any(c.get("action") == "delete" and c.get("id") == 1 for c in saved_calls)
        ConfirmationManager.reset_state()

        # 4. Timers
        n.set_page("timers")
        tmr_p = n._page_widgets["timers"]
        assert tmr_p._tick.isActive() is True
        tmr_p._select_mode("stopwatch")
        assert tmr_p._mode == "stopwatch"
        tmr_p._select_mode("focus")
        assert tmr_p._mode == "focus"

        # 5. Calendar (header replaces BatteryChip with month/year/controls)
        n.set_page("calendar")
        assert tmr_p._tick.isActive() is False
        assert n._hdr_right_stack.currentIndex() == 1
        cal_p = n._page_widgets["calendar"]
        cal_p._seg.set_current("month", emit_signal=True)
        assert cal_p._stack.currentIndex() == 1
        cal_p._seg.set_current("reminders", emit_signal=True)
        assert cal_p._stack.currentIndex() == 2

        # 6. Clock (12h default + zoneinfo world clocks + toggle to 24h)
        n.set_page("clock")
        assert n._hdr_right_stack.currentIndex() == 0
        clk_p = n._page_widgets["clock"]
        assert clk_p._tick.isActive() is True
        assert clk_p._use_24h is False
        assert "AM" in clk_p._big_time_lbl.text() or "PM" in clk_p._big_time_lbl.text()
        clk_p._toggle_24h()
        assert clk_p._use_24h is True

        # 7. Links (including _render_grid QColor 4-tuple unpack check)
        n.set_page("links")
        assert clk_p._tick.isActive() is False
        lnk_p = n._page_widgets["links"]
        assert len(lnk_p._links) >= 1
        lnk_p._render_grid()

        # 8. Screen Time
        n.set_page("screen_time")
        st_p = n._page_widgets["screen_time"]
        st_p._apply_summary(
            {
                "enabled": True,
                "total_sec": 4 * 3600 + 24 * 60,
                "total_formatted": "4h 24m",
                "limit_sec": 6 * 3600,
                "remaining_formatted": "1h 36m",
                "apps_count": 2,
                "apps": [
                    {"name": "VS Code", "seconds": 6000, "formatted": "1h 40m", "percent": 40},
                    {"name": "Chrome", "seconds": 3000, "formatted": "50m", "percent": 20},
                ],
                "week": [{"label": "Today", "seconds": 4 * 3600, "is_today": True}],
            }
        )
        assert st_p._total_lbl.text() == "4h 24m"
        st_p._seg.set_current("week", emit_signal=True)
        assert st_p._rstack.currentIndex() == 1

        # Dock Customizer + Settings button expands Notch into HUD Settings Matrix + Live Retheme
        n._toggle_customize_overlay()
        assert n._overlay_mode == "customize"
        n._close_popover_overlay()

        win._preview_ui_color("#00d4ff")
        assert C.PRI.lower() != DEFAULT_UI_COLOR
        win._preview_ui_color(DEFAULT_UI_COLOR)

        n._btn_settings.click()
        assert win._notch_active is True
        assert n._overlay_mode == "settings"
        assert n._settings_overlay is not None
        n._size_anim.stop()
        n._on_size_anim_finished()
        assert n.width() == SETTINGS_EXPANDED_W
        assert n.height() == SETTINGS_EXPANDED_H
        for tab_idx, tab_key in enumerate(("settings", "audio", "telemetry", "chat", "tasks")):
            n._settings_overlay._seg.set_current(tab_key, emit_signal=True)
            assert n._settings_overlay._stack.currentIndex() == tab_idx

        # Clicking Settings again collapses Matrix back to standard Notch panel size
        n._btn_settings.click()
        assert n._overlay_mode is None
        n._size_anim.stop()
        n._on_size_anim_finished()
        assert n.width() == PEEK_W
        assert n.height() == PEEK_H
    finally:
        ConfirmationManager.reset_state()
        win.close()
        win.deleteLater()


def test_open_url_never_uses_edge(monkeypatch):
    from actions.browser.provider_manager import BrowserProviderManager

    monkeypatch.setattr("memory.config_manager.get_explicit_allowed_browser", lambda: None)
    monkeypatch.setattr("memory.config_manager.get_allowed_browser", lambda: "chrome")
    monkeypatch.setattr("actions.browser_session.locate_browser_executable", lambda eng="chrome": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

    class _FakePM:
        def open_url(self, *a, **kw):
            return type("_R", (), {"success": False})()

    monkeypatch.setattr(BrowserProviderManager, "get_instance", classmethod(lambda cls: _FakePM()))

    ok, info = open_url_in_allowed_browser("https://github.com")
    assert ok is False
    assert "neither ego lite nor google chrome is available" in info.lower()


# ── 4. Proactive Priority Queue, Confirm Gate, Worker Approval, Timer Done ───


def test_notch_proactive_priority_confirm_approval_timer_and_antigravity_excluded(qapp, monkeypatch):
    ConfirmationManager.reset_state()
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")

    ui = JarvisUI(face_path="", start_minimized=True)
    win = ui._win
    try:
        n = win._notch
        assert n is not None

        # Antigravity status is out of scope -> ignored by notch
        win._show_slide_alert("ANTIGRAVITY: TASK COMPLETED", "Finished")
        assert n._proactive_mode is None

        # 1. Message alert shows first
        win._show_slide_alert("CONTACT MESSAGE ALERT", "From Alice: Hey!")
        assert n._proactive_mode == "alert"

        # 2. Confirmation arrives -> preempts alert (queues alert) and stays highest priority
        ran = []
        ConfirmationManager.save_pending(
            tool="delete_file",
            params={"path": "tmp.txt"},
            run=lambda: ran.append(1) or "deleted",
            title="Delete tmp.txt",
            detail="Permanent action",
            tier="MEDIUM",
        )
        win._show_confirm_banner("Delete tmp.txt", "Permanent action", tier="MEDIUM")
        assert n._proactive_mode == "confirm"
        assert len(n._alert_queue) == 1

        # Model-originated text CANNOT confirm
        win._on_stream_reply("CONFIRM")
        win._on_log_line("JARVIS: confirm")
        qapp.processEvents()
        assert ran == []
        assert ConfirmationManager.get_pending() is not None

        # User clicks CONFIRM -> executes and advances queue to queued alert
        n._btn_confirm.click()
        time.sleep(0.08)
        qapp.processEvents()
        assert ran == [1]
        assert n._proactive_mode == "alert"
        n._btn_dismiss.click()
        assert n._proactive_mode is None

        # 3. Background task WAITING_APPROVAL -> Approve/Reject buttons
        approvals = []
        monkeypatch.setattr(
            "core.dispatcher.BackgroundWorkflowDispatcher.get_instance",
            lambda: type("_D", (), {"resolve_worker_approval": lambda self, tid, ok: approvals.append((tid, ok))})(),
        )
        win._show_code_job({"task_id": "task-42", "folder": "Report", "status": "waiting_approval", "summary": "Send email?"})
        assert n._proactive_mode == "waiting_approval"
        assert n._btn_approve.isHidden() is False
        n._btn_approve.click()
        time.sleep(0.05)
        qapp.processEvents()
        assert approvals == [("task-42", True)]
        assert n._proactive_mode is None

        # 4. Timer finished alert with dismiss
        n.show_alert("TIMER FINISHED", "⏰ Tea", kind="timer_finished")
        assert n._proactive_mode == "timer_finished"
        assert n._btn_dismiss.isHidden() is False
        n._btn_dismiss.click()
        assert n._proactive_mode is None
    finally:
        ConfirmationManager.reset_state()
        win.close()
        win.deleteLater()


# ── 5. Start in Notch Mode + Customize Setting Hot-Reload ────────────────────


def test_jarvis_starts_in_notch_mode_and_switches_live(qapp, tmp_path, monkeypatch):
    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(json.dumps({"gemini_api_key": "test-key", "mini_style": "notch", "assistant_name": "JARVIS", "os_system": "windows"}), encoding="utf-8")
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config_manager, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(_NotchHost, "_check_config", lambda self: True)
    config_manager._CONFIG_CACHE_MTIME_NS = None

    # 'island' legacy config value normalizes cleanly to 'notch'
    cfg_file.write_text(json.dumps({"mini_style": "island", "os_system": "windows"}), encoding="utf-8")
    assert config_manager.get_mini_style() == "notch"

    ui = JarvisUI(face_path="", start_minimized=True)
    win = ui._win
    try:
        assert win._notch_active is True
        assert win._notch is not None

        # CustomizeOverlay has only 'notch' and 'orb'
        ov = CustomizeOverlay(mini_style="notch")
        assert set(ov._mini_style_btns.keys()) == {"notch", "orb"}
        ov.mini_style_selected.connect(win._apply_mini_style_change)
        ov._on_mini_style_pick("orb")
        ov._save()
        assert config_manager.get_mini_style() == "orb"

        # Switch back to notch live without restart
        win._apply_mini_style_change("notch")
        assert config_manager.get_mini_style() == "notch"
        assert win._notch_active is True

        # Live HueWheel retint updates notch
        win._preview_ui_color("#00d4ff")
        assert C.PRI.lower() != DEFAULT_UI_COLOR
        win._preview_ui_color(DEFAULT_UI_COLOR)
    finally:
        win.close()
        win.deleteLater()


# ── 6. Worker-thread boundary & Collapsed Pill Animations ────────────────────


def test_worker_thread_facade_calls_mutate_notch_on_main_thread(qapp, monkeypatch):
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")
    monkeypatch.setattr(_NotchHost, "_check_config", lambda self: True)
    ui = JarvisUI(face_path="", start_minimized=True)
    win = ui._win
    try:
        notch = win._notch
        assert notch is not None

        observed_threads: list[QThread] = []
        orig_set_state = notch.set_state
        orig_show_alert = notch.show_alert
        orig_set_transcript = notch.set_transcript
        orig_set_learning = notch.set_learning_observing

        def _wrap(fn):
            def inner(*args, **kwargs):
                observed_threads.append(QThread.currentThread())
                return fn(*args, **kwargs)
            return inner

        monkeypatch.setattr(notch, "set_state", _wrap(orig_set_state))
        monkeypatch.setattr(notch, "show_alert", _wrap(orig_show_alert))
        monkeypatch.setattr(notch, "set_transcript", _wrap(orig_set_transcript))
        monkeypatch.setattr(notch, "set_learning_observing", _wrap(orig_set_learning))

        def _worker():
            ui.notch_set_state("THINKING")
            ui.notch_set_transcript("Working from background thread")
            ui.notch_set_learning(True)
            ui.notch_alert("CONTACT MESSAGE ALERT", "From Alice: ping")
            get_ui_event_bus().emit("session.state", {"from": "thinking", "to": "speaking"})

        t = threading.Thread(target=_worker)
        t.start()
        t.join(timeout=2.0)

        qapp.processEvents()
        assert len(observed_threads) >= 5
        main_thread = qapp.thread()
        assert all(th is main_thread for th in observed_threads)
        assert notch._state == "SPEAKING"
        assert "Working from background thread" in notch._transcript
        assert notch._learning_observing is True
        assert notch._proactive_mode == "alert"
    finally:
        win.close()
        win.deleteLater()


def test_collapsed_idle_label_listening_equalizer_and_speaking_text(qapp):
    notch = NotchWidget(scale=1.0, assistant_name="JARVIS")
    try:
        notch.show_collapsed()

        # Idle shows JARVIS at standard collapsed width
        notch.set_state("IDLE")
        notch._width_anim.stop()
        notch._on_width_anim_finished()
        assert notch.width() == COLLAPSED_W
        assert notch._assistant_name == "JARVIS"
        notch.repaint()

        # Listening shows equalizer bars that react to audio level
        notch.set_state("LISTENING")
        notch._width_anim.stop()
        notch._on_width_anim_finished()
        assert notch.width() == COLLAPSED_W
        notch.set_audio_level(0.7)
        notch._on_fx_tick()
        assert max(notch._bar_levels) > 0.25
        notch.repaint()

        # Speaking widens collapsed pill smoothly and displays live spoken text
        notch.set_state("SPEAKING")
        notch.set_transcript("Opening Spotify now")
        assert notch._speech_text == "Opening Spotify now"
        notch._width_anim.stop()
        notch._on_width_anim_finished()
        assert notch.width() == SPEAKING_COLLAPSED_W
        notch.repaint()

        # Expand / shrink triggers smooth flare pulse + opacity cross-fade
        notch.expand()
        assert notch._pulse_anim.state() == notch._pulse_anim.State.Running
        notch._on_pulse_anim_value(0.6)
        notch.repaint()
        notch._anim.stop()
        notch._on_anim_finished()
        assert notch._content_opacity.opacity() == pytest.approx(1.0)

        notch.collapse()
        assert notch._pulse_anim.state() == notch._pulse_anim.State.Running
        notch._anim.stop()
        notch._on_anim_finished()
        assert notch._content_opacity.opacity() == pytest.approx(0.0)

        # Returning to IDLE clears transient speech text and restores compact width
        notch.set_state("IDLE")
        assert notch._speech_text == ""
        notch._width_anim.stop()
        notch._on_width_anim_finished()
        assert notch.width() == COLLAPSED_W
        notch.repaint()
    finally:
        notch.hide_notch()
        notch.close()
        notch.deleteLater()


def test_screen_glow_traces_from_notch_to_bottom_center(qapp):
    from gui.overlays import ScreenGlowOverlay

    glow = ScreenGlowOverlay()
    try:
        glow.trigger_glow(800, notch_half_w=90)
        w = float(glow.width())
        h = float(glow.height())
        cx = w * 0.5
        start_off = min(90.0, w * 0.30)

        left_full = [(cx - start_off, 1.0), (1.0, 1.0), (1.0, h - 2.0), (cx, h - 2.0)]
        right_full = [(cx + start_off, 1.0), (w - 2.0, 1.0), (w - 2.0, h - 2.0), (cx, h - 2.0)]
        assert left_full[0] == pytest.approx((cx - start_off, 1.0))
        assert right_full[0] == pytest.approx((cx + start_off, 1.0))
        assert left_full[-1] == right_full[-1] == pytest.approx((cx, h - 2.0))

        total_len = glow._polyline_length(left_full)
        top_seg = glow._slice_polyline(left_full, min(20.0, total_len * 0.08))
        assert top_seg[0] == pytest.approx((cx - start_off, 1.0))
        assert top_seg[-1][1] == pytest.approx(1.0)
        assert top_seg[-1][0] < cx - start_off
        full = glow._slice_polyline(left_full, total_len)
        assert full[-1] == pytest.approx((cx, h - 2.0))

        for p in (0.25, 0.65, 1.0):
            glow._trace_progress = p
            glow.repaint()
    finally:
        glow.hide_glow()
        glow._fade_timer.stop()
        glow._auto_hide_timer.stop()
        glow.close()
        glow.deleteLater()


def test_ego_bookmarks_extraction_and_notch_links_sync(tmp_path, monkeypatch):
    from gui.notch_pages import load_ego_bookmarks, load_saved_links

    ego_prof = tmp_path / "Citro Labs" / "ego lite" / "User Data" / "Profile 1"
    ego_prof.mkdir(parents=True)
    bm_json = {
        "roots": {
            "bookmark_bar": {
                "type": "folder",
                "children": [
                    {"type": "url", "name": "Inbox", "url": "https://mail.google.com/mail/u/0/#inbox"},
                    {"type": "url", "name": "Gemini", "url": "https://gemini.google.com/"},
                    {"type": "url", "name": "Duplicate", "url": "https://gemini.google.com/"},
                ],
            },
            "other": {"type": "folder", "children": []},
        }
    }
    (ego_prof / "Bookmarks").write_text(json.dumps(bm_json), encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("memory.config_manager.get_user_data_dir", lambda: tmp_path / "jarvis_data")

    extracted = load_ego_bookmarks()
    assert len(extracted) == 2
    assert extracted[0]["title"] == "Inbox"
    assert extracted[1]["url"] == "https://gemini.google.com/"

    saved = load_saved_links()
    assert saved == extracted


def test_hud_clock_and_timer_route_to_notch(qapp, monkeypatch):
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")
    ui = JarvisUI("", start_minimized=True)
    win = ui._win
    try:
        qapp.processEvents()
        assert win._notch_active is True
        n = win._notch
        assert n is not None

        # Asking for time (show_clock) opens Notch Clock tab and sets collapsed clock overlay
        ui.show_clock(duration_sec=12, style="digital")
        qapp.processEvents()
        assert n._current_page == "clock"
        assert n._expanded_target is True
        assert n._clock_overlay_until > time.monotonic()

        # Starting a timer (show_timer) opens Notch Timers countdown tab + collapsed timer pill
        ui.show_timer(duration_sec=90, label="Focus Tea")
        qapp.processEvents()
        assert n._current_page == "timers"
        assert n._active_timer is not None
        assert n._active_timer["label"] == "Focus Tea"
        tp = n._page_widgets["timers"]
        assert tp._mode == "countdown"
        assert n._timer_pill_tick.isActive() is True

        # Collapsed pill paints live countdown without error
        n.collapse(force=True)
        n._anim.stop()
        n._on_anim_finished()
        assert n.width() == 240
        n.repaint()

        # Cancelling timer clears Notch timer overlay
        ui.hide_center_overlay()
        qapp.processEvents()
        assert n._active_timer is None
        assert n._timer_pill_tick.isActive() is False

        # Bottom dock shutdown button next to '+' shuts down all JARVIS windows + runtime hook
        from core import platform_hooks

        hook_hits = []
        platform_hooks.register_hook("shutdown_jarvis", lambda: hook_hits.append(True))
        n._dock._shutdown_btn.click()
        qapp.processEvents()
        assert win._is_closed is True
        assert win._notch is None
        assert hook_hits == [True]
    finally:
        win.close()
        win.deleteLater()


def test_media_player_notch_section(qapp, monkeypatch):
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")
    dispatched = []
    monkeypatch.setattr(
        "actions.media_control.media_control",
        lambda params: dispatched.append(dict(params)) or "OK",
    )

    ui = JarvisUI("", start_minimized=True)
    win = ui._win
    try:
        qapp.processEvents()
        n = win._notch
        assert n is not None
        assert "media" in n._visible_pages
        assert "media" in n._dock._btns

        n.expand()
        n._anim.stop()
        n._on_anim_finished()
        n.set_page("media", animate=False)
        qapp.processEvents()

        mp = n._page_widgets["media"]
        assert mp._tick.isActive() is True

        mp._apply_snapshot(
            {
                "sessions": [
                    {"id": "Chrome", "source": "Chrome", "title": "John Doe", "artist": "YouTube", "playing": True},
                    {"id": "Spotify.exe", "source": "Spotify", "title": "Blinding Lights", "artist": "The Weeknd", "playing": False},
                ],
                "vol": 72,
            }
        )
        assert "CHROME" in mp._src_badge.text()
        assert "John Doe" in mp._title_lbl.text()
        assert mp._vol_slider.value() == 72
        assert len(mp._session_btns) == 2

        # Switching to second laptop media session updates view & targets its app_id
        mp._session_btns[1][0].click()
        assert "SPOTIFY" in mp._src_badge.text()
        assert "Blinding Lights" in mp._title_lbl.text()

        mp._btn_toggle.click()
        mp._btn_next.click()
        mp._btn_prev.click()
        mp._play_input.setText("AR Rahman")
        mp._btn_play_query.click()
        time.sleep(0.08)
        qapp.processEvents()

        assert any(d.get("action") == "resume" and d.get("app_id") == "Spotify.exe" for d in dispatched)
        assert any(d.get("action") == "next" and d.get("app_id") == "Spotify.exe" for d in dispatched)
        assert any(d.get("action") == "previous" and d.get("app_id") == "Spotify.exe" for d in dispatched)
        assert any(d.get("action") == "play" and d.get("query") == "AR Rahman" for d in dispatched)

        n.collapse(force=True)
        assert mp._tick.isActive() is False
    finally:
        win.close()
        win.deleteLater()


def test_notch_typing_and_lightweight_updates_performance(qapp, tmp_path, monkeypatch):
    """Verify typing, QPlainTextEdit focus, expanded FX ticks, clock ticks, media pills, and ScreenTime caching are lightweight."""
    from services.screen_time import ScreenTimeTracker

    notch = NotchWidget(scale=1.0, assistant_name="JARVIS")
    try:
        notch.show_collapsed()
        notch.expand()
        notch._anim.setCurrentTime(notch._anim.duration() + 50)
        notch._anim.stop()
        notch._on_anim_finished()

        # 1. Typing in HomePage._chat_input must NOT rebuild history cards on every keystroke
        home = notch._page_widgets["home"]
        notch._record_conv("you", "Hello")
        notch._record_conv("jarvis", "Hi there")
        home._chat_input.setText("a")
        qapp.processEvents()
        first_card = home._hist_lay.itemAt(0).widget()
        assert first_card is not None

        for ch in ("ab", "abc", "abcd", "abcde"):
            home._chat_input.setText(ch)
        qapp.processEvents()
        # Same card instance still alive (not destroyed/recreated per keystroke)
        assert home._hist_lay.itemAt(0).widget() is first_card

        # Streaming transcript chunks (record=False) must NOT spam _conv_history
        before_len = len(notch._conv_history)
        notch.set_transcript("Stream chunk one", record=False)
        notch.set_transcript("Stream chunk one two", record=False)
        assert len(notch._conv_history) == before_len
        assert notch._speech_text == "Stream chunk one two"

        # Appending one committed message inserts only 1 new card without rebuilding existing cards
        notch._record_conv("you", "Follow-up")
        assert home._hist_lay.itemAt(0).widget() is first_card
        assert home._hist_lay.count() == 4  # 3 cards + trailing stretch

        # 2. Clicking QPlainTextEdit.viewport() inside NotesPage must resolve as notch input
        notch.set_page("notes", animate=False)
        notes_p = notch._page_widgets["notes"]
        notes_p._open_new_note()
        vp = notes_p._note_input.viewport()
        assert notch._is_notch_input(vp) is True
        press_ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(10, 10),
            QPointF(10, 10),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        notch.eventFilter(vp, press_ev)
        assert notch._input_focus_active is True

        # 3. Expanded NotchWidget does NOT repaint entire shell on _on_fx_tick when idle/listening
        notch.set_state("LISTENING")
        notch._trans_pulse = 0.0
        notch._color_anim.stop()
        notch._pulse_anim.stop()
        repaints = []
        orig_update = NotchWidget.update
        monkeypatch.setattr(notch, "update", lambda *a, **kw: repaints.append(1))
        notch._on_fx_tick()
        assert repaints == []
        monkeypatch.setattr(notch, "update", lambda *a, **kw: orig_update(notch, *a, **kw))

        # 4. ClockPage updates world clock labels in-place without recreating row widgets
        notch.set_page("clock", animate=False)
        clk_p = notch._page_widgets["clock"]
        clk_p._render_clocks()
        row_0_widget = clk_p._wc_list.itemAt(0).widget()
        clk_p._render_clocks()
        assert clk_p._wc_list.itemAt(0).widget() is row_0_widget

        # 5. MediaPage skips rebuilding unchanged session pills
        notch.set_page("media", animate=False)
        mp = notch._page_widgets["media"]
        snap = {
            "sessions": [
                {"id": "Chrome", "source": "Chrome", "title": "Song A", "artist": "Artist", "playing": True},
                {"id": "Spotify.exe", "source": "Spotify", "title": "Song B", "artist": "Artist", "playing": False},
            ],
            "vol": 50,
        }
        mp._apply_snapshot(snap)
        pill_btn = mp._session_btns[0][0]
        mp._apply_snapshot(snap)
        assert mp._session_btns[0][0] is pill_btn

        # 6. ScreenTimeTracker caches summary and invalidates on write
        tracker = ScreenTimeTracker(db_path=tmp_path / "st.db", enabled_checker=lambda: True)
        tracker.record_app_usage("Code", 60.0)
        s1 = tracker.get_summary()
        s2 = tracker.get_summary()
        assert s1 is s2
        tracker.record_app_usage("Code", 60.0)
        s3 = tracker.get_summary()
        assert s3 is not s1
        assert s3["total_sec"] == pytest.approx(120.0)
    finally:
        notch.hide_notch()
        notch.close()
        notch.deleteLater()


def test_notch_confirm_displays_for_all_tiers_and_accepts_audio_or_button(qapp, tmp_path, monkeypatch):
    from core import confirm

    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(json.dumps({"gemini_api_key": "test-key", "mini_style": "notch", "assistant_name": "JARVIS", "os_system": "windows"}), encoding="utf-8")
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config_manager, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_manager, "get_user_data_dir", lambda: tmp_path)
    config_manager._CONFIG_CACHE_MTIME_NS = None
    monkeypatch.setattr("gui.facade._NotchHost._check_config", lambda self: True)

    ui = JarvisUI(face_path="", start_minimized=True)
    confirm.reset_state()
    confirm.bind(show=ui.show_confirm, hide=ui.hide_confirm, log=ui.write_log)
    try:
        n = ui._win._notch
        assert n is not None

        # 1. Medium confirmation triggers Notch banner with Confirm/Cancel + accepts audio confirm
        ran_audio = []
        prompt1 = confirm.request_action(
            action="windows_control",
            parameters={"action": "set_audio_device", "target": "Speakers"},
            risk_level="confirmation",
            title="Switch Audio Devices",
            detail="Switch speaker to Speakers",
            run=lambda: (ran_audio.append("ok"), "Switched")[1],
        )
        qapp.processEvents()
        assert "[CONFIRMATION_PENDING]" in prompt1
        assert n._proactive_mode == "confirm"
        assert "SPEAK OR CLICK" in n._pro_title_lbl.text()
        assert not n._btn_confirm.isHidden()
        assert not n._btn_cancel.isHidden()

        res = confirm.intercept_confirmation("confirm", turn_id="other-turn")
        qapp.processEvents()
        assert res is not None and res.success is True
        assert ran_audio == ["ok"]
        assert n._proactive_mode is None

        # 2. High-risk confirmation triggers Notch banner + accepts clicking CONFIRM button alone
        ran_btn = []
        prompt2 = confirm.request_action(
            action="delete_file",
            parameters={"path": "tmp.txt"},
            risk_level="high_impact",
            title="Delete File",
            detail="Delete tmp.txt permanently",
            run=lambda: (ran_btn.append("deleted"), "Deleted")[1],
        )
        qapp.processEvents()
        assert "[CONFIRMATION_PENDING]" in prompt2
        assert n._proactive_mode == "confirm"
        assert "SPEAK OR CLICK" in n._pro_title_lbl.text()

        n._btn_confirm.click()
        for _ in range(25):
            qapp.processEvents()
            if ran_btn:
                break
            time.sleep(0.02)
        assert ran_btn == ["deleted"]
        assert confirm.get_pending() is None
        assert n._proactive_mode is None

        # 3. Short indications via show_content route ONLY to Notch (no floating popup window)
        ui.show_content("Bluetooth", "Connected to OPPO Enco Buds2 successfully.")
        qapp.processEvents()
        assert ui._win._popups == []
        assert n._proactive_mode == "alert"
        assert "OPPO Enco Buds2" in n._pro_body_lbl.text()
        n._dismiss_proactive_alert()
        qapp.processEvents()
    finally:
        confirm.reset_state()
        ui._win.close()
        qapp.processEvents()


def test_notch_settings_jarvis_word_similarity_and_strength(qapp, tmp_path, monkeypatch):
    from core import activation_gate
    from gui.notch_pages import NotchSettingsOverlay

    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(
        json.dumps(
            {
                "gemini_api_key": "test-key",
                "mini_style": "notch",
                "assistant_name": "JARVIS",
                "os_system": "windows",
                "wake_word_threshold": 0.20,
                "wake_similarity_threshold": 0.55,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config_manager, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config_manager, "get_user_data_dir", lambda: tmp_path)
    monkeypatch.delenv("JARVIS_WAKE_THRESHOLD", raising=False)
    config_manager._CONFIG_CACHE_MTIME_NS = None

    cb_hits = []

    class _StubWin:
        on_wake_settings_changed = lambda self: cb_hits.append(True)

    ov = NotchSettingsOverlay(main_win=_StubWin(), scale=1.0)
    try:
        assert ov._sl_wake_sim.value() == 55
        assert ov._sl_wake_str.value() == 20

        ov._sl_wake_sim.setValue(78)
        ov._sl_wake_str.setValue(35)
        qapp.processEvents()

        assert ov._val_wake_sim.text() == "78%"
        assert ov._val_wake_str.text() == "35%"
        assert config_manager.get_wake_similarity_threshold() == pytest.approx(0.78)
        assert config_manager.get_wake_word_threshold() == pytest.approx(0.35)
        assert activation_gate._get_wake_threshold() == pytest.approx(0.78)
        assert len(cb_hits) >= 2

        # Startup Actions toggles show explicit ON / OFF state and persist
        assert len(ov._startup_btns) >= 5
        btn_news, key_news, _ = next(t for t in ov._startup_btns if t[1] == "news")
        initial_news = bool(config_manager.get_startup_actions_config().get("news", True))
        assert btn_news.is_on() is initial_news
        assert ("(ON)" if initial_news else "(OFF)") in btn_news.text()
        btn_news.click()
        qapp.processEvents()
        assert bool(config_manager.get_startup_actions_config().get("news")) is (not initial_news)
        assert btn_news.is_on() is (not initial_news)
        assert ("(OFF)" if initial_news else "(ON)") in btn_news.text()

        # System toggles & Screen Time show live ON / OFF state and update immediately
        assert ov._btn_st_tog.text() in ("ON", "OFF")
        sys_btns = {act_id: b for b, act_id in ov._system_toggle_btns}
        assert set(sys_btns.keys()) == {"wake", "ptt", "brief", "autostart"}
        for b in sys_btns.values():
            assert b.text().endswith("(ON)") or b.text().endswith("(OFF)")

        config_manager.save_push_to_talk_enabled(True)
        config_manager.save_wake_word_enabled(False)
        ov.retheme()
        qapp.processEvents()
        assert sys_btns["ptt"].is_on() is True
        assert "(ON)" in sys_btns["ptt"].text()
        assert sys_btns["wake"].is_on() is False
        assert "(OFF)" in sys_btns["wake"].text()

        # Ensure toggle custom paint renders cleanly with no exceptions
        ov.resize(620, 620)
        ov.show()
        ov.grab()
        qapp.processEvents()
    finally:
        ov.close()
        ov.deleteLater()


def test_display_window_placement_search_left_and_normal_center_cascade(qapp, monkeypatch):
    from PyQt6.QtWidgets import QLabel
    from core.domain.display import DisplayPayload, EmailItem
    from gui.email_list import EmailListWidget
    from gui.facade import JarvisUI

    monkeypatch.setattr("gui.facade._NotchHost._check_config", lambda self: True)
    ui = JarvisUI(start_minimized=True)
    host = ui._win
    try:
        avail = host._target_display_screen().availableGeometry()

        # 1. Search display appears on the left side with larger height and medium width, not maximizable
        ui.show_links(
            "SEARCH — Python asyncio",
            [
                {"title": "Python docs", "url": "https://docs.python.org/3/library/asyncio.html", "source": "docs.python.org"},
                {"title": "Real Python", "url": "https://realpython.com/async-io-python/", "source": "realpython.com"},
            ],
            kind="search",
        )
        qapp.processEvents()
        search_popups = [p for p in host._popups if getattr(p, "_display_role", "") == "search"]
        assert len(search_popups) == 1
        sp = search_popups[0]
        assert sp.x() <= avail.left() + 40
        assert sp.x() + sp.width() <= avail.left() + avail.width() // 2
        assert sp.height() >= int(avail.height() * 0.70)
        assert sp.height() > sp.width()
        assert avail.contains(sp.geometry())
        assert sp._maximizable is False
        assert sp._max_btn is None

        # Close search before checking news at exact left anchor
        sp.close()
        qapp.processEvents()

        # 2. News display appears on the left side (same tall/medium profile), not maximizable
        ui.show_links(
            "Tech & Regional News",
            [
                {"title": "News Story 1", "url": "https://example.com/1", "source": "reuters.com"},
                {"title": "News Story 2", "url": "https://example.com/2", "source": "bbc.com"},
            ],
            kind="news",
        )
        qapp.processEvents()
        news_popups = [p for p in host._popups if getattr(p, "_display_role", "") == "news"]
        assert len(news_popups) == 1
        np = news_popups[0]
        assert np.x() <= avail.left() + 40
        assert np.x() + np.width() <= avail.left() + avail.width() // 2
        assert np.height() >= int(avail.height() * 0.70)
        assert np._maximizable is False
        assert np._max_btn is None

        # 3. Email display appears on the right side with longer height and shorter width, no outlines
        emails = [
            EmailItem(
                account="user@example.com",
                sender_name="Alice",
                sender_email="alice@example.com",
                subject="Quarterly Review",
                snippet="Please find the updated notes.",
                received_at="2026-12-21T10:00:00Z",
                unread=True,
            )
        ]
        ui.show_content("Latest Emails", payload=DisplayPayload(kind="emails", title="Latest Emails", items=emails, raw=""))
        qapp.processEvents()
        email_popups = [p for p in host._popups if getattr(p, "_display_role", "") == "email"]
        assert len(email_popups) == 1
        ep = email_popups[0]
        assert ep.x() >= avail.left() + avail.width() // 2
        assert ep.x() + ep.width() >= avail.right() - 40
        assert ep.height() >= int(avail.height() * 0.70)
        assert ep.width() < np.width()
        assert ep._maximizable is False
        assert ep._max_btn is None
        assert avail.contains(ep.geometry())

        # Email display inner components must have no border outlines
        email_w = ep.findChild(EmailListWidget)
        assert email_w is not None
        for child_lbl in email_w.findChildren(QLabel):
            assert "border: none" in child_lbl.styleSheet()

        # Any display is movable (via frameless drag) & minimizable & closeable
        orig_pos = ep.pos()
        ep._drag_start = orig_pos
        ep._win_start = orig_pos
        assert ep.isMinimized() is False
        ep.move(orig_pos.x() - 10, orig_pos.y() + 10)
        assert ep.pos() != orig_pos
        ep.showMinimized()
        qapp.processEvents()
        assert ep.isMinimized() is True

        # 4. First normal display opens centered; text-content display IS maximizable
        d1 = ui.open_display("text", "First normal display body", title="Architecture Notes")
        qapp.processEvents()
        win1 = host._displays[d1]
        assert getattr(win1, "_display_role", "") == "normal"
        assert win1._maximizable is True
        assert win1._max_btn.isHidden() is False
        center_avail_x = avail.left() + avail.width() // 2
        win1_center_x = win1.x() + win1.width() // 2
        assert abs(win1_center_x - center_avail_x) <= 4
        assert avail.contains(win1.geometry())

        # 5. Second normal display opens slightly moved right of the current display
        d2 = ui.open_display("text", "Second normal display body", title="Design Spec")
        qapp.processEvents()
        win2 = host._displays[d2]
        assert win2.x() > win1.x()
        assert (win2.x() - win1.x()) <= 80
        assert win2.y() == win1.y()
        assert avail.contains(win2.geometry())

        # 6. Rich non-search show_content text popup also cascades right from win2 and IS maximizable
        long_report = "Detailed metrics summary line. " * 15
        ui.show_content("Weekly Metrics", long_report)
        qapp.processEvents()
        norm_popups = [p for p in host._popups if getattr(p, "_display_role", "") == "normal"]
        assert len(norm_popups) == 1
        npop = norm_popups[0]
        assert npop.x() > win2.x()
        assert (npop.x() - win2.x()) <= 80
        assert npop._maximizable is True
        assert npop._max_btn is not None
        assert avail.contains(npop.geometry())
        # Normal text-content display can actually maximize and restore
        pre_max_geom = npop.geometry()
        npop.toggle_maximize()
        qapp.processEvents()
        assert npop.geometry() == avail
        npop.toggle_maximize()
        qapp.processEvents()
        assert npop.geometry() == pre_max_geom

        # 7. Normal non-text display (e.g. image/task) opens centered after others close, and is NOT maximizable
        win1.close()
        win2.close()
        npop.close()
        qapp.processEvents()

        d_task = ui.open_display("task", '{"folder": "proj", "steps": []}', title="Build Progress")
        qapp.processEvents()
        win_task = host._displays[d_task]
        assert abs((win_task.x() + win_task.width() // 2) - center_avail_x) <= 4
        assert win_task._maximizable is False
        assert win_task._max_btn.isHidden() is True

        # 8. Closing a display window must NOT quit the QApplication event loop
        assert qapp.quitOnLastWindowClosed() is False
        ep.close()
        win_task.close()
        qapp.processEvents()
        assert host._is_closed is False
    finally:
        host.shutdown_application()
        qapp.processEvents()

