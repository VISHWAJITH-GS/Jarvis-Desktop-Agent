"""
tests/test_notch.py — Unit, headless Qt smoke, proactive confirm/alert,
config/overlay hot-reload, and worker-thread boundary tests for gui/notch.py.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from unittest.mock import patch

import pytest

# Force offscreen Qt if not already set in CI/headless shells
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QRect, QThread, Qt
from PyQt6.QtWidgets import QApplication

from core.confirm import ConfirmationManager
from core.domain.engine import SessionState
from gui.facade import JarvisUI
from gui.notch import (
    COLLAPSED_H,
    COLLAPSED_W,
    CONFIRM_H,
    ISLAND_TOP_GAP,
    PEEK_H,
    PEEK_W,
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
    assert vis.label == state.upper()
    if expected_anim in ("pulse", "steady"):
        assert vis.dot_color == "#00d4ff"
        assert vis.notch_color == "#00d4ff"
    if state == SessionState.SPEAKING.value:
        assert vis.bar_reactive is True
        assert vis.notch_color == "#ffd700"
    if state == SessionState.THINKING.value:
        assert vis.notch_color == "#38bdf8"
    if state == SessionState.ERROR.value:
        assert vis.dot_color == "#ff1744"
        assert vis.notch_color == "#ff1744"
    if state == SessionState.SLEEPING.value:
        assert vis.dot_alpha < 0.6
        assert vis.notch_color == "#6366f1"


def test_state_visual_mapping_muted_overrides_state():
    vis = state_visual_spec("SPEAKING", muted=True, accent_hex="#00d4ff")
    assert vis.state == "MUTED"
    assert vis.anim_mode == "dim"
    assert vis.bar_reactive is False


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5])
@pytest.mark.parametrize("style", ["notch", "island"])
def test_compute_notch_geometry_screens_scales_styles(scale, style):
    # Secondary monitor offset at (1920, 120) with 2560x1440 size
    screen_rect = (1920, 120, 2560, 1440)
    cx, cy, cw, ch = compute_notch_geometry(screen_rect, progress=0.0, scale=scale, style=style)
    px, py, pw, ph = compute_notch_geometry(screen_rect, progress=1.0, scale=scale, style=style)

    assert cw == round(COLLAPSED_W * scale)
    assert ch == round(COLLAPSED_H * scale)
    assert pw == round(PEEK_W * scale)
    assert ph == round(PEEK_H * scale)

    expected_gap = round(ISLAND_TOP_GAP * scale) if style == "island" else 0
    assert cy == 120 + expected_gap
    assert py == 120 + expected_gap
    # Horizontally centered on secondary monitor
    assert cx == 1920 + (2560 - cw) // 2
    assert px == 1920 + (2560 - pw) // 2


def test_compute_notch_geometry_confirm_height():
    _, _, pw, ph = compute_notch_geometry((0, 0, 1920, 1080), progress=1.0, scale=1.0, style="notch", expanded_h=CONFIRM_H)
    assert pw == PEEK_W
    assert ph == CONFIRM_H


# ── 2. Headless Qt smoke test & animation endpoints ───────────────────────────


def test_notch_widget_smoke_animation_and_flags(qapp):
    notch = NotchWidget(style="notch", scale=1.0)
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

        # Drive expand spring animation to endpoint
        notch.expand()
        notch._anim.setCurrentTime(notch._anim.duration() + 50)
        notch._anim.stop()
        notch._on_anim_finished()
        assert notch.width() == PEEK_W
        assert notch.height() == PEEK_H

        # Drive collapse animation back to endpoint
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


def test_notch_fullscreen_hide_and_reshow(qapp, monkeypatch):
    state = {"fs": False}
    monkeypatch.setattr("gui.notch.is_fullscreen_foreground", lambda: state["fs"])

    notch = NotchWidget(style="island", scale=1.0)
    try:
        notch.show_collapsed()
        assert notch.isVisible() is True

        state["fs"] = True
        notch._check_fullscreen()
        assert notch.isVisible() is False
        assert notch._hidden_for_fullscreen is True

        state["fs"] = False
        notch._check_fullscreen()
        assert notch.isVisible() is True
        assert notch._hidden_for_fullscreen is False
    finally:
        notch.hide_notch()
        notch.close()
        notch.deleteLater()


# ── 3. MainWindow integration, proactive alerts, confirm gate, retinting ─────


def test_mainwindow_notch_confirm_and_model_text_cannot_confirm(qapp, monkeypatch):
    ConfirmationManager.reset_state()
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")

    win = MainWindow("")
    try:
        win.show()
        assert win._notch is None  # lazy-import invariant before mini mode
        win.toggle_mini_mode(True)
        n = win._notch
        assert n is not None
        assert win._notch_active is True
        assert win.hud._tmr.isActive() is False  # avatar/HUD timer paused when collapsed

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
        assert n._badge_lbl.text() == "60s"

        # Model-originated transcript text MUST NOT confirm
        win._on_stream_reply("CONFIRM")
        win._on_log_line("JARVIS: confirm")
        qapp.processEvents()
        assert ran == []
        assert ConfirmationManager.get_pending() is not None

        # User clicking CONFIRM executes the pending action
        n._btn_confirm.click()
        time.sleep(0.1)
        qapp.processEvents()
        assert ran == [1]
        assert ConfirmationManager.get_pending() is None
    finally:
        ConfirmationManager.reset_state()
        win.close()
        win.deleteLater()


def test_mainwindow_customize_overlay_and_hot_reload(qapp, tmp_path, monkeypatch):
    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(json.dumps({"mini_style": "notch", "assistant_name": "JARVIS"}), encoding="utf-8")
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(config_manager, "CONFIG_DIR", tmp_path)
    config_manager._CONFIG_CACHE_MTIME_NS = None

    assert config_manager.get_mini_style() == "notch"

    # External edit hot-reloads via mtime cache without restart
    time.sleep(0.01)
    cfg_file.write_text(json.dumps({"mini_style": "island", "assistant_name": "JARVIS"}), encoding="utf-8")
    assert config_manager.get_mini_style() == "island"

    win = MainWindow("")
    try:
        win.show()
        win.toggle_mini_mode(True)
        assert win._notch._style == "island"

        # Switch live via CustomizeOverlay -> saves & updates without restart
        ov = CustomizeOverlay(mini_style="island", parent=win.centralWidget())
        ov.mini_style_selected.connect(win._apply_mini_style_change)
        ov._on_mini_style_pick("notch")
        ov._save()
        assert config_manager.get_mini_style() == "notch"
        assert win._notch._style == "notch"

        # Live HueWheel retint updates notch
        win._preview_ui_color("#00d4ff")
        assert C.PRI.lower() != DEFAULT_UI_COLOR
        win._preview_ui_color(DEFAULT_UI_COLOR)
    finally:
        win.close()
        win.deleteLater()


def test_notch_expand_hosts_hud_matrix_and_radar_reacts_to_audio(qapp, monkeypatch):
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")
    win = MainWindow("")
    try:
        win.show()
        win.toggle_mini_mode(True)
        notch = win._notch
        assert notch is not None
        assert hasattr(notch, "_btn_expand")
        assert not hasattr(notch, "_btn_sleep")
        assert notch._btn_expand.text() == "EXPAND"

        # 1. Expand button hosts MainWindow._drawer (same Intelligence Matrix as HUD expanded mode)
        notch.expand()
        notch._anim.setCurrentTime(notch._anim.duration() + 50)
        notch._anim.stop()
        notch._on_anim_finished()

        notch._btn_expand.click()
        qapp.processEvents()
        assert notch._matrix_expanded is True
        assert notch._btn_expand.text() == "COLLAPSE"
        assert notch._matrix_host.isVisible() is True
        assert win._drawer.isVisible() is True
        assert win._drawer.parentWidget() is notch._matrix_host
        assert notch.width() >= 540
        assert notch.height() >= 440

        # Drawer's own collapse button (_toggle_expanded(False)) collapses the notch matrix cleanly
        win._toggle_expanded(False)
        qapp.processEvents()
        assert notch._matrix_expanded is False
        assert notch._btn_expand.text() == "EXPAND"
        assert win._drawer.isVisible() is False

        # 2. Volume frequency radar reacts to sound levels (LISTENING) and visemes (SPEAKING)
        win._apply_state("LISTENING")
        notch._audio_level = 0.0
        notch._bar_levels = [0.15] * len(notch._bar_levels)
        notch.set_audio_level(0.75)
        notch._on_fx_tick()
        assert max(notch._bar_levels) > 0.40

        win._apply_state("SPEAKING")
        notch.push_visemes([(0.85, 0.92, 0.80, 0.35)], 0.02, time.time() - 0.005)
        notch._on_fx_tick()
        assert notch._vis_openness > 0.8
        assert max(notch._bar_levels) > 0.45

        # 3. Restore returns _drawer cleanly to MainWindow
        notch._btn_expand.click()
        qapp.processEvents()
        assert notch._matrix_expanded is True
        notch.restore_requested.emit()
        qapp.processEvents()
        assert win.isVisible() is True
        assert win._main_h.indexOf(win._drawer) == 0
    finally:
        win.close()
        win.deleteLater()


# ── 4. Worker-thread boundary runtime verification ────────────────────────────


def test_worker_thread_facade_calls_mutate_notch_on_main_thread(qapp, monkeypatch):
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")
    ui = JarvisUI(face_path="")
    win = ui._win
    try:
        win.toggle_mini_mode(True)
        notch = win._notch
        assert notch is not None

        observed_threads: list[QThread] = []
        orig_set_state = notch.set_state
        orig_show_alert = notch.show_alert
        orig_set_transcript = notch.set_transcript

        def _wrap(fn):
            def inner(*args, **kwargs):
                observed_threads.append(QThread.currentThread())
                return fn(*args, **kwargs)
            return inner

        monkeypatch.setattr(notch, "set_state", _wrap(orig_set_state))
        monkeypatch.setattr(notch, "show_alert", _wrap(orig_show_alert))
        monkeypatch.setattr(notch, "set_transcript", _wrap(orig_set_transcript))

        def _worker():
            ui.notch_set_state("THINKING")
            ui.notch_set_transcript("Working from background thread")
            ui.notch_alert("CONTACT MESSAGE ALERT", "From Alice: ping")
            get_ui_event_bus().emit("session.state", {"from": "thinking", "to": "speaking"})

        t = threading.Thread(target=_worker)
        t.start()
        t.join(timeout=2.0)

        qapp.processEvents()
        assert len(observed_threads) >= 4
        main_thread = qapp.thread()
        assert all(th is main_thread for th in observed_threads)
        assert notch._state == "SPEAKING"
        assert "Working from background thread" in notch._transcript
        assert notch._proactive_mode == "alert"
    finally:
        win.close()
        win.deleteLater()


def test_notch_expand_hosts_hud_matrix_and_radar_reacts_to_audio(qapp, monkeypatch):
    monkeypatch.setattr("memory.config_manager.get_mini_style", lambda: "notch")
    win = MainWindow("")
    try:
        win.show()
        win.toggle_mini_mode(True)
        notch = win._notch
        assert notch is not None
        assert hasattr(notch, "_btn_expand")
        assert not hasattr(notch, "_btn_sleep")
        assert notch._btn_expand.text() == "EXPAND"

        # 1. Expand button hosts MainWindow._drawer (same Intelligence Matrix as HUD expanded mode)
        notch.expand()
        notch._anim.setCurrentTime(notch._anim.duration() + 50)
        notch._anim.stop()
        notch._on_anim_finished()

        notch._btn_expand.click()
        qapp.processEvents()
        assert notch._matrix_expanded is True
        assert notch._btn_expand.text() == "COLLAPSE"
        assert notch._matrix_host.isVisible() is True
        assert win._drawer.isVisible() is True
        assert win._drawer.parentWidget() is notch._matrix_host
        assert notch.width() >= 540
        assert notch.height() >= 440

        # Drawer's own collapse button (_toggle_expanded(False)) collapses the notch matrix cleanly
        win._toggle_expanded(False)
        qapp.processEvents()
        assert notch._matrix_expanded is False
        assert notch._btn_expand.text() == "EXPAND"
        assert win._drawer.isVisible() is False

        # 2. Volume frequency radar reacts to sound levels (LISTENING) and visemes (SPEAKING)
        win._apply_state("LISTENING")
        notch._audio_level = 0.0
        notch._bar_levels = [0.15] * len(notch._bar_levels)
        notch.set_audio_level(0.75)
        notch._on_fx_tick()
        assert max(notch._bar_levels) > 0.40

        win._apply_state("SPEAKING")
        notch.push_visemes([(0.85, 0.92, 0.80, 0.35)], 0.02, time.time() - 0.005)
        notch._on_fx_tick()
        assert notch._vis_openness > 0.8
        assert max(notch._bar_levels) > 0.45

        # 3. Restore returns _drawer cleanly to MainWindow
        notch._btn_expand.click()
        qapp.processEvents()
        assert notch._matrix_expanded is True
        notch.restore_requested.emit()
        qapp.processEvents()
        assert win.isVisible() is True
        assert win._main_h.indexOf(win._drawer) == 0
    finally:
        win.close()
        win.deleteLater()
