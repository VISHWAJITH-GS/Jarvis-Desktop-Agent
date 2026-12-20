"""
tests/test_notch.py — Comprehensive unit, headless Qt, proactive queue,
lazy pages, start-in-notch, config hot-reload, and thread-boundary tests.
"""

from __future__ import annotations

import json
import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QPointF, QThread, Qt
from PyQt6.QtGui import QMouseEvent, QWheelEvent
from PyQt6.QtWidgets import QApplication

from core import undo as core_undo
from core.confirm import ConfirmationManager
from core.domain.engine import SessionState
from gui.facade import JarvisUI
from gui.notch import (
    COLLAPSED_H,
    COLLAPSED_W,
    CONFIRM_H,
    PEEK_H,
    PEEK_W,
    SPEAKING_COLLAPSED_W,
    NotchWidget,
    compute_notch_geometry,
    state_visual_spec,
)
from gui.overlays import CustomizeOverlay
from gui.theme import C, DEFAULT_UI_COLOR
from gui.window import MainWindow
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


# ── 2. Headless Qt smoke test, middle-click, wheel/swipe ──────────────────────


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

        notch.show_collapsed()
        assert notch.width() == COLLAPSED_W
        assert notch.height() == COLLAPSED_H
        # Pages are lazy: only 'status' built initially
        assert list(notch._page_widgets.keys()) == ["status"]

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

        # Expand animation endpoint
        notch.expand()
        notch._anim.setCurrentTime(notch._anim.duration() + 50)
        notch._anim.stop()
        notch._on_anim_finished()
        assert notch.width() == PEEK_W
        assert notch.height() == PEEK_H

        # Collapse animation endpoint
        notch.collapse()
        notch._anim.setCurrentTime(notch._anim.duration() + 50)
        notch._anim.stop()
        notch._on_anim_finished()
        assert notch.width() == COLLAPSED_W
        assert notch.height() == COLLAPSED_H
    finally:
        notch.hide_notch()
        notch.close()
        notch.deleteLater()


# ── 3. Lazy Pages, Empty Hiding, Status Chips, Wheel & Swipe ──────────────────


def test_notch_pages_lazy_visibility_scroll_swipe_and_chips(qapp, monkeypatch):
    core_undo.clear()
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")
    win = MainWindow("")
    try:
        win.show()
        win.toggle_mini_mode(True)
        n = win._notch
        assert n is not None

        n.expand()
        n._anim.setCurrentTime(n._anim.duration() + 50)
        n._anim.stop()
        n._on_anim_finished()

        # Simulate empty music & timers -> hidden from page dots
        n._on_page_data_ready(
            {
                "engine": "gemini_live",
                "can_undo": False,
                "music": {"playing": False, "track": "", "artist": ""},
                "timers": {"active": [], "stopwatch": None},
                "system": {"cpu": 24.0, "mem": 51.0, "bat": 88.0},
            }
        )
        assert "music" not in n._visible_pages
        assert "timers" not in n._visible_pages
        assert n._visible_pages == ["status", "system", "notes"]
        assert n._engine_chip.text() == "GEMINI"
        assert n._btn_undo.isVisible() is False

        # Learning mode red dot & undo chip
        n.set_learning_observing(True)
        assert n._learning_chip.isHidden() is False
        undone = []
        core_undo.push_undo("test action", lambda: undone.append(1) or "reverted")
        n._on_page_data_ready({"engine": "local", "can_undo": True})
        assert n._engine_chip.text() == "LOCAL"
        assert n._btn_undo.isHidden() is False
        n._btn_undo.click()
        time.sleep(0.05)
        qapp.processEvents()
        assert undone == [1]

        # Simulate active music & running timer -> appear in dots & lazy-load on open
        n._on_page_data_ready(
            {
                "music": {"playing": True, "track": "Time", "artist": "Hans Zimmer"},
                "timers": {
                    "active": [{"id": "t1", "label": "Tea", "remaining_sec": 95.0}],
                    "stopwatch": None,
                },
                "system": {"cpu": 31.0, "mem": 62.0, "bat": 79.0},
            }
        )
        assert n._visible_pages == ["status", "music", "timers", "system", "notes"]
        assert "music" not in n._page_widgets  # still lazy until opened

        # Wheel scroll switches to 'music' and lazily constructs it
        wev = QWheelEvent(
            QPointF(100, 40),
            QPointF(100, 40),
            QPoint(0, 0),
            QPoint(0, -120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        n.wheelEvent(wev)
        assert n._current_page == "music"
        assert "music" in n._page_widgets
        assert n._music_track_lbl.text() == "Time"
        assert n._music_artist_lbl.text() == "Hans Zimmer"

        # Horizontal swipe switches to 'timers' and lazily constructs it
        n.mousePressEvent(
            QMouseEvent(
                QMouseEvent.Type.MouseButtonPress,
                QPointF(200, 50),
                QPointF(200, 50),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        n.mouseMoveEvent(
            QMouseEvent(
                QMouseEvent.Type.MouseMove,
                QPointF(140, 50),
                QPointF(140, 50),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        n.mouseReleaseEvent(
            QMouseEvent(
                QMouseEvent.Type.MouseButtonRelease,
                QPointF(140, 50),
                QPointF(140, 50),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
        )
        assert n._current_page == "timers"
        assert "timers" in n._page_widgets

        # Open system & notes pages
        n.set_page("system")
        assert "31%" in n._sys_cpu_lbl.text()
        assert "62%" in n._sys_ram_lbl.text()
        assert "79%" in n._sys_bat_lbl.text()

        saved_calls = []
        monkeypatch.setattr("plugins.notes_manager.run", lambda params: saved_calls.append(params) or "Saved note #1")
        n.set_page("notes")
        n._note_input.setText("Buy coffee beans")
        n._btn_note_save.click()
        time.sleep(0.05)
        qapp.processEvents()
        assert saved_calls == [{"action": "add", "content": "Buy coffee beans"}]
    finally:
        core_undo.clear()
        win.close()
        win.deleteLater()


# ── 4. Proactive Priority Queue, Confirm Gate, Worker Approval, Timer Done ───


def test_notch_proactive_priority_confirm_approval_timer_and_antigravity_excluded(qapp, monkeypatch):
    ConfirmationManager.reset_state()
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")

    win = MainWindow("")
    try:
        win.show()
        win.toggle_mini_mode(True)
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
            classmethod(lambda cls: type("_D", (), {"resolve_worker_approval": lambda self, tid, ok: approvals.append((tid, ok))})())
            if False
            else (lambda: type("_D", (), {"resolve_worker_approval": lambda self, tid, ok: approvals.append((tid, ok))})()),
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
    cfg_file.write_text(json.dumps({"mini_style": "notch", "assistant_name": "JARVIS", "os_system": "windows"}), encoding="utf-8")
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config_manager, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(MainWindow, "_check_config", lambda self: True)
    config_manager._CONFIG_CACHE_MTIME_NS = None

    # 'island' legacy config value normalizes cleanly to 'notch'
    cfg_file.write_text(json.dumps({"mini_style": "island", "os_system": "windows"}), encoding="utf-8")
    assert config_manager.get_mini_style() == "notch"

    ui = JarvisUI(face_path="", start_minimized=True)
    win = ui._win
    try:
        assert win._notch_active is True
        assert win.isVisible() is False
        assert win._notch is not None
        assert win.hud._tmr.isActive() is False

        # CustomizeOverlay has only 'notch' and 'orb'
        ov = CustomizeOverlay(mini_style="notch", parent=win.centralWidget())
        assert set(ov._mini_style_btns.keys()) == {"notch", "orb"}
        ov.mini_style_selected.connect(win._apply_mini_style_change)
        ov._on_mini_style_pick("orb")
        ov._save()
        assert config_manager.get_mini_style() == "orb"
        assert win._notch_active is False
        assert win.hud._mini_mode is True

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


# ── 6. Worker-thread boundary runtime verification ────────────────────────────


def test_worker_thread_facade_calls_mutate_notch_on_main_thread(qapp, monkeypatch):
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")
    monkeypatch.setattr(MainWindow, "_check_config", lambda self: True)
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
