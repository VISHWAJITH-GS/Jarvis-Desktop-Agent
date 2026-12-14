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


class WindowAudioMixin:
    """Cyber drawer and audio management for MainWindow."""

    def _build_hud_controls_bar(self) -> QWidget:
        bar = QWidget()
        bar.setFixedHeight(36)
        bar.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(6, 0, 6, 4)
        lay.setSpacing(4)

        def _btn(txt, tip, icon_name=None):
            btn_txt = txt.strip()
            b = QPushButton(btn_txt)
            b.setFont(keena_font(8, True))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            if icon_name:
                b.setIcon(get_uicon(icon_name, color=C.PRI, size=13))
                b.setIconSize(QSize(13, 13))
            b.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(24, 4, 8, 220);
                    color: {C.TEXT};
                    border: 1px solid {C.BORDER_B};
                    border-radius: 4px;
                    padding: 3px 8px;
                }}
                QPushButton:hover {{
                    background: rgba(255, 23, 68, 0.25);
                    border: 1px solid {C.PRI};
                    color: #ffffff;
                }}
                QPushButton:pressed {{
                    background: rgba(255, 23, 68, 0.45);
                }}
            """)
            return b

        self._hud_mute_btn = _btn("MIC", "Mute/Unmute microphone (F4)", "circle-microphone")
        self._hud_mute_btn.clicked.connect(self._toggle_mute)
        lay.addWidget(self._hud_mute_btn)

        self._hud_exp_btn = _btn("EXPAND", "Expand attached JARVIS Intelligence Matrix", "angle-small-down")
        self._hud_exp_btn.clicked.connect(lambda: self._toggle_expanded())
        lay.addWidget(self._hud_exp_btn)

        self._hud_chat_btn = _btn("CHAT", "Toggle Bottom Chat Log Dock", "comment")
        self._hud_chat_btn.clicked.connect(self.toggle_chat_dock)
        lay.addWidget(self._hud_chat_btn)

        self._hud_mini_btn = _btn("MINI", "Minimize Arc Reactor to bottom-left (Favicon size)", "mini")
        self._hud_mini_btn.clicked.connect(lambda _checked=False: self.toggle_minimize_top())
        lay.addWidget(self._hud_mini_btn)

        self._hud_close_btn = _btn("CLOSE", "Close JARVIS Display", "cross")
        self._hud_close_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(35, 6, 10, 210);
                color: #ff5252;
                border: 1px solid rgba(255, 23, 68, 0.4);
                border-radius: 4px;
                padding: 3px 8px;
            }}
            QPushButton:hover {{
                background: rgba(255, 23, 68, 0.45);
                color: #ffffff;
                border-color: #ff1744;
            }}
        """)
        self._hud_close_btn.clicked.connect(self.close_display)
        lay.addWidget(self._hud_close_btn)

        return bar

    def _tab_btn_style(self, active: bool) -> str:
        if active:
            return f"""
                QPushButton {{
                    background: rgba(255, 23, 68, 0.15);
                    color: #ffffff;
                    border: none;
                    border-bottom: 2px solid {C.PRI};
                    border-radius: 0px;
                    padding: 5px 8px;
                    font-weight: bold;
                }}
            """
        return f"""
            QPushButton {{
                background: transparent;
                color: {C.TEXT_DIM};
                border: none;
                border-bottom: 2px solid transparent;
                border-radius: 0px;
                padding: 5px 8px;
            }}
            QPushButton:hover {{
                background: rgba(255, 23, 68, 0.08);
                color: {C.TEXT};
            }}
        """

    def _build_cyber_drawer(self) -> QWidget:
        w = QWidget()
        w.setMinimumWidth(380)
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        w.setStyleSheet(f"""
            QWidget#CyberDrawer {{
                background: rgba(10, 4, 6, 0.96);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        w.setObjectName("CyberDrawer")

        v = QVBoxLayout(w)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)
        title = QLabel("JARVIS INTELLIGENCE MATRIX")
        title.setFont(keena_font(9, True, 2))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        title.setMaximumWidth(260)
        hdr.addWidget(title)
        hdr.addStretch()

        def _drawer_btn(txt, tip, cb, icon_name=None):
            btn_txt = f" {txt.strip()}" if icon_name and txt.strip() else txt
            b = QPushButton(btn_txt)
            b.setFont(keena_font(8, True))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            if icon_name:
                b.setIcon(get_uicon(icon_name, color=C.PRI, size=13))
                b.setIconSize(QSize(13, 13))
            b.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(24, 4, 8, 220);
                    color: {C.TEXT};
                    border: 1px solid {C.BORDER_B};
                    border-radius: 3px;
                    padding: 3px 8px;
                }}
                QPushButton:hover {{
                    background: rgba(255, 23, 68, 0.25);
                    border: 1px solid {C.PRI};
                    color: #ffffff;
                }}
            """)
            b.clicked.connect(cb)
            return b

        self._drawer_rem_btn = _drawer_btn(
            "TO-DO", "Open To-Do Matrix", lambda: self._show_tasks("all"), "calendar"
        )
        self._hud_rem_btn = self._drawer_rem_btn
        hdr.addWidget(self._drawer_rem_btn)

        self._drawer_mem_btn = _drawer_btn(
            "MEM/ACT", "Open Memory & Actions Platform", lambda: self._show_memory_actions("memory"), "database"
        )
        self._hud_mem_btn = self._drawer_mem_btn
        hdr.addWidget(self._drawer_mem_btn)

        # Pop-out / Detach current tab into independent floating window
        btn_detach = QPushButton("⧉")
        btn_detach.setFont(keena_font(10, True))
        btn_detach.setFixedSize(24, 24)
        btn_detach.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_detach.setToolTip("Detach active tab into floating window")
        btn_detach.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI}; }}
        """)
        btn_detach.clicked.connect(self._detach_current_tab)
        hdr.addWidget(btn_detach)

        btn_close = QPushButton("")
        btn_close.setIcon(get_uicon("angle-small-up", color=C.TEXT_DIM, size=14))
        btn_close.setIconSize(QSize(14, 14))
        btn_close.setFont(keena_font(10, True))
        btn_close.setFixedSize(24, 24)
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.setToolTip("Collapse drawer into compact HUD")
        btn_close.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI}; }}
        """)
        btn_close.clicked.connect(lambda: self._toggle_expanded(False))
        hdr.addWidget(btn_close)
        v.addLayout(hdr)

        # Tabs row
        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(4)
        self._drawer_tabs = QStackedWidget()

        tab_names = [("CHAT LOG", 0), ("TELEMETRY", 1), ("AUDIO CORE", 2), ("SETTINGS", 3), ("TASKS", 4), ("AGENTS", 5)]
        self._tab_btns = []

        def _make_tab_btn(name, idx):
            btn = QPushButton(name)
            btn.setFont(keena_font(8, True, 1))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setCheckable(True)
            if idx == 0:
                btn.setChecked(True)

            def _on_click():
                for b in self._tab_btns:
                    b.setChecked(False)
                    b.setStyleSheet(self._tab_btn_style(False))
                btn.setChecked(True)
                btn.setStyleSheet(self._tab_btn_style(True))
                self._drawer_tabs.setCurrentIndex(idx)
                if hasattr(self, "hud"):
                    self.hud.set_suppress_transcript(idx == 0 and self._expanded)
                if idx == 2:
                    self._refresh_audio_tab()
                elif idx == 3:
                    self._refresh_brain_btn()
                elif idx == 4:
                    self._refresh_tasks_tab()
                elif idx == 5 and hasattr(self, "_agents_tab"):
                    self._agents_tab.refresh()

            btn.clicked.connect(_on_click)
            btn.setStyleSheet(self._tab_btn_style(idx == 0))
            return btn

        for name, idx in tab_names:
            b = _make_tab_btn(name, idx)
            self._tab_btns.append(b)
            tabs_row.addWidget(b)
        v.addLayout(tabs_row)

        # Tab 0: Chat & Log
        p0 = QWidget()
        p0.setStyleSheet("background: transparent;")
        p0_v = QVBoxLayout(p0)
        p0_v.setContentsMargins(0, 4, 0, 0)
        p0_v.setSpacing(6)

        # Full conversation and activity chat log
        self._log.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._log.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._log.setStyleSheet(f"""
            QTextEdit {{
                background: rgba(12, 3, 11, 220);
                color: {C.TEXT};
                border: 1px solid {C.BORDER_B};
                border-radius: 4px;
                padding: 6px 8px;
            }}
            QScrollBar:vertical, QScrollBar:horizontal {{
                background: transparent;
                width: 0px;
                height: 0px;
                border: none;
            }}
            QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
                background: transparent;
                width: 0px;
                height: 0px;
            }}
        """)
        p0_v.addWidget(self._log, stretch=1)
        p0_v.addLayout(self._build_input_row())
        p0_v.addWidget(self._drop_zone)
        p0_v.addWidget(self._file_hint)
        self._drawer_tabs.addWidget(p0)

        # Tab 1: Telemetry (Full command-center telemetry suite)
        p1 = QWidget()
        p1.setStyleSheet("background: transparent;")
        p1_v = QVBoxLayout(p1)
        p1_v.setContentsMargins(0, 2, 0, 2)
        p1_v.setSpacing(4)
        self._armoury_telemetry = MasterTelemetryPanel(self)
        p1_v.addWidget(self._armoury_telemetry, stretch=1)
        self._drawer_tabs.addWidget(p1)

        # Tab 2: Audio Core
        p2 = self._build_audio_tab()
        self._drawer_tabs.addWidget(p2)

        # Tab 3: Settings
        p3 = self._build_settings_tab()
        self._drawer_tabs.addWidget(p3)

        # Tab 4: Tasks & Habits
        p4 = self._build_tasks_tab()
        self._drawer_tabs.addWidget(p4)

        from gui.agents_panel import AgentsTabWidget
        self._agents_tab = AgentsTabWidget()
        self._drawer_tabs.addWidget(self._agents_tab)

        v.addWidget(self._drawer_tabs, stretch=1)
        return w

    def _detach_current_tab(self):
        cur_idx = self._drawer_tabs.currentIndex()
        if not hasattr(self, "_detached_windows"):
            self._detached_windows = {}
        if cur_idx in self._detached_windows:
            det_win = self._detached_windows[cur_idx][0]
            det_win.show()
            det_win.raise_()
            det_win.activateWindow()
            return

        w = self._drawer_tabs.widget(cur_idx)
        if not w:
            return

        tab_title = ["CHAT LOG", "TELEMETRY", "AUDIO CORE", "SETTINGS", "TASKS", "AGENTS"][cur_idx] if cur_idx < 6 else f"TAB {cur_idx}"

        # Create sleek placeholder inside the matrix
        placeholder = QWidget()
        p_lay = QVBoxLayout(placeholder)
        p_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        p_lay.setSpacing(10)

        p_lbl = QLabel(f"◈  {tab_title} DETACHED AS FLOATING DISPLAY")
        p_lbl.setFont(keena_font(8, True))
        p_lbl.setStyleSheet(f"color: {C.TEXT_DIM};")
        p_lay.addWidget(p_lbl, alignment=Qt.AlignmentFlag.AlignCenter)

        redock_btn = QPushButton("↙  RE-DOCK TO MATRIX")
        redock_btn.setFont(keena_font(8, True))
        redock_btn.setFixedHeight(28)
        redock_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        redock_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 23, 68, 0.2);
                color: #ffffff;
                border: 1px solid {C.PRI};
                border-radius: 4px;
                padding: 4px 14px;
            }}
            QPushButton:hover {{
                background: rgba(255, 23, 68, 0.45);
            }}
        """)
        redock_btn.clicked.connect(lambda _, idx=cur_idx: self._redock_tab(idx))
        p_lay.addWidget(redock_btn, alignment=Qt.AlignmentFlag.AlignCenter)

        self._drawer_tabs.removeWidget(w)
        self._drawer_tabs.insertWidget(cur_idx, placeholder)
        self._drawer_tabs.setCurrentIndex(cur_idx)

        # Build detached window
        from gui.base import DetachedTabWindow
        det_win = DetachedTabWindow(cur_idx, tab_title, w, parent=self)
        det_win.re_dock_requested.connect(self._on_tab_redock_signal)
        self._detached_windows[cur_idx] = (det_win, w, placeholder)
        det_win.show()
        det_win.raise_()
        det_win.activateWindow()

        if cur_idx == 0 and hasattr(self, "hud"):
            self.hud.set_suppress_transcript(True)

    def _on_tab_redock_signal(self, tab_idx: int, widget):
        self._redock_tab(tab_idx)

    def _redock_tab(self, tab_idx: int):
        if not hasattr(self, "_detached_windows") or tab_idx not in self._detached_windows:
            return
        det_win, orig_widget, placeholder = self._detached_windows.pop(tab_idx)
        self._drawer_tabs.removeWidget(placeholder)
        placeholder.deleteLater()
        self._drawer_tabs.insertWidget(tab_idx, orig_widget)
        self._drawer_tabs.setCurrentIndex(tab_idx)
        try:
            det_win.close()
        except Exception:
            pass
        if tab_idx == 0 and hasattr(self, "hud"):
            self.hud.set_suppress_transcript(getattr(self, "_expanded", False))

    def _build_tasks_tab(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.setSpacing(8)

        # Header with Refresh button
        top = QHBoxLayout()
        hdr_lbl = QLabel("TODAY'S TASKS & HABITS")
        hdr_lbl.setFont(keena_font(8, True))
        hdr_lbl.setStyleSheet(f"color: {C.PRI}; letter-spacing: 1.5px;")
        top.addWidget(hdr_lbl, stretch=1)

        ref_btn = QPushButton("↻ REFRESH")
        ref_btn.setFont(keena_font(8, True))
        ref_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        ref_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 255, 255, 0.05); color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER_B}; border-radius: 4px; padding: 2px 8px;
            }}
            QPushButton:hover {{ background: rgba(99, 102, 241, 0.2); color: {C.TEXT}; }}
        """)
        ref_btn.clicked.connect(self._refresh_tasks_tab)
        top.addWidget(ref_btn)
        lay.addLayout(top)

        # Scroll area for items
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("background: transparent; border: none;")
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._tasks_scroll_content = QWidget()
        self._tasks_scroll_content.setStyleSheet("background: transparent;")
        self._tasks_layout = QVBoxLayout(self._tasks_scroll_content)
        self._tasks_layout.setContentsMargins(0, 0, 0, 0)
        self._tasks_layout.setSpacing(6)
        scroll.setWidget(self._tasks_scroll_content)

        lay.addWidget(scroll, stretch=1)
        return w

    def _refresh_tasks_tab(self) -> None:
        if not hasattr(self, "_tasks_layout"):
            return

        # Clear existing items
        while self._tasks_layout.count() > 0:
            item = self._tasks_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        try:
            from plugins.productivity import get_store
            from datetime import datetime as _dt
            store = get_store()
            data = store.load()
            tasks = list(data.get("tasks", {}).values())
            habits = list(data.get("habits", {}).values())
            now_str = _dt.now().strftime("%Y-%m-%d")

            today_tasks = [
                t for t in tasks
                if t.get("status") == "pending"
                and (not t.get("due") or t["due"].startswith(now_str) or t["due"].split("T")[0] < now_str)
            ]
            active_habits = [h for h in habits if not h.get("archived", False)]

            # Section: Tasks
            t_hdr = QLabel(f"PENDING TASKS ({len(today_tasks)})")
            t_hdr.setFont(keena_font(7, True))
            t_hdr.setStyleSheet(f"color: {C.TEXT_DIM}; letter-spacing: 1px;")
            self._tasks_layout.addWidget(t_hdr)

            if not today_tasks:
                empty_lbl = QLabel("No pending tasks due today.")
                empty_lbl.setFont(QFont("Montserrat", 9))
                empty_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; padding: 4px;")
                self._tasks_layout.addWidget(empty_lbl)
            else:
                for t in today_tasks:
                    row = QWidget()
                    row.setStyleSheet(f"background: rgba(255, 255, 255, 0.03); border: 1px solid {C.BORDER_B}; border-radius: 4px; padding: 4px;")
                    r_lay = QHBoxLayout(row)
                    r_lay.setContentsMargins(6, 4, 6, 4)

                    due_txt = t.get('due', 'None')[:16].replace('T', ' ')
                    info = QLabel(f"{t['title']}<br><span style='color:{C.TEXT_DIM};font-size:8pt;'>Due: {due_txt}</span>")
                    info.setTextFormat(Qt.TextFormat.RichText)
                    info.setFont(QFont("Montserrat", 9))
                    info.setStyleSheet(f"color: {C.TEXT};")
                    r_lay.addWidget(info, stretch=1)

                    done_btn = QPushButton("✓")
                    done_btn.setFixedSize(24, 24)
                    done_btn.setFont(QFont("Montserrat", 10, QFont.Weight.Bold))
                    done_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    done_btn.setToolTip("Mark completed")
                    done_btn.setStyleSheet(f"""
                        QPushButton {{
                            background: rgba(34, 197, 94, 0.15); color: #22c55e;
                            border: 1px solid rgba(34, 197, 94, 0.3); border-radius: 4px;
                        }}
                        QPushButton:hover {{ background: rgba(34, 197, 94, 0.35); }}
                    """)
                    task_id = t["id"]
                    done_btn.clicked.connect(lambda _, tid=task_id: self._ui_complete_task(tid))
                    r_lay.addWidget(done_btn)
                    self._tasks_layout.addWidget(row)

            # Section: Habits
            h_hdr = QLabel(f"ACTIVE HABITS ({len(active_habits)})")
            h_hdr.setFont(keena_font(7, True))
            h_hdr.setStyleSheet(f"color: {C.TEXT_DIM}; letter-spacing: 1px; margin-top: 8px;")
            self._tasks_layout.addWidget(h_hdr)

            if not active_habits:
                empty_h = QLabel("No active habits tracked.")
                empty_h.setFont(QFont("Montserrat", 9))
                empty_h.setStyleSheet(f"color: {C.TEXT_DIM}; padding: 4px;")
                self._tasks_layout.addWidget(empty_h)
            else:
                for h in active_habits:
                    row = QWidget()
                    row.setStyleSheet(f"background: rgba(255, 255, 255, 0.03); border: 1px solid {C.BORDER_B}; border-radius: 4px; padding: 4px;")
                    r_lay = QHBoxLayout(row)
                    r_lay.setContentsMargins(6, 4, 6, 4)

                    logged_today = now_str in h.get("log", [])
                    info = QLabel(f"{h['name']}<br><span style='color:{C.TEXT_DIM};font-size:8pt;'>Streak: {h.get('streak', 0)}d | Target: {h.get('target', 'daily')}</span>")
                    info.setTextFormat(Qt.TextFormat.RichText)
                    info.setFont(QFont("Montserrat", 9))
                    info.setStyleSheet(f"color: {C.TEXT};")
                    r_lay.addWidget(info, stretch=1)

                    if logged_today:
                        badge = QLabel("✓ DONE")
                        badge.setFont(keena_font(7, True))
                        badge.setStyleSheet("color: #22c55e; padding: 2px 6px;")
                        r_lay.addWidget(badge)
                    else:
                        log_btn = QPushButton("✓")
                        log_btn.setFixedSize(24, 24)
                        log_btn.setFont(QFont("Montserrat", 10, QFont.Weight.Bold))
                        log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                        log_btn.setToolTip("Log habit completion today")
                        log_btn.setStyleSheet(f"""
                            QPushButton {{
                                background: rgba(99, 102, 241, 0.15); color: #818cf8;
                                border: 1px solid rgba(99, 102, 241, 0.3); border-radius: 4px;
                            }}
                            QPushButton:hover {{ background: rgba(99, 102, 241, 0.35); }}
                        """)
                        hid = h["id"]
                        log_btn.clicked.connect(lambda _, hid=hid: self._ui_log_habit(hid))
                        r_lay.addWidget(log_btn)

                    self._tasks_layout.addWidget(row)

            self._tasks_layout.addStretch(1)
        except Exception as e:
            card = QWidget()
            card.setStyleSheet(f"background: {C.PANEL2}; border: 1px solid {C.BORDER}; border-radius: 6px; padding: 12px;")
            c_lay = QVBoxLayout(card)
            c_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
            c_lay.setSpacing(8)

            err_lbl = QLabel("PRODUCTIVITY PLUGIN NOT LOADED")
            err_lbl.setFont(keena_font(8, True))
            err_lbl.setStyleSheet(f"color: {C.TEXT_DIM};")
            c_lay.addWidget(err_lbl, alignment=Qt.AlignmentFlag.AlignCenter)

            enable_btn = QPushButton("[ + ENABLE PRODUCTIVITY PLUGIN ]")
            enable_btn.setFont(keena_font(8, True))
            enable_btn.setFixedHeight(28)
            enable_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            enable_btn.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(255, 23, 68, 0.2);
                    color: #ffffff;
                    border: 1px solid {C.PRI};
                    border-radius: 4px;
                    padding: 4px 14px;
                }}
                QPushButton:hover {{
                    background: rgba(255, 23, 68, 0.45);
                }}
            """)
            enable_btn.clicked.connect(self._ui_enable_productivity)
            c_lay.addWidget(enable_btn, alignment=Qt.AlignmentFlag.AlignCenter)
            self._tasks_layout.addWidget(card)

    def _ui_enable_productivity(self) -> None:
        try:
            import plugins.productivity
            self._refresh_tasks_tab()
            if hasattr(self, "write_log"):
                self.write_log("SYS: Productivity plugin refreshed.")
        except Exception as exc:
            if hasattr(self, "write_log"):
                self.write_log(f"SYS: Productivity plugin setup: {exc}")

    def _ui_complete_task(self, task_id: str) -> None:
        try:
            from plugins.productivity import complete_task, get_store
            complete_task(get_store(), {"task_id": task_id})
            self._refresh_tasks_tab()
        except Exception as e:
            pass

    def _ui_log_habit(self, habit_id: str) -> None:
        try:
            from plugins.productivity import log_habit, get_store
            log_habit(get_store(), {"habit_id": habit_id})
            self._refresh_tasks_tab()
        except Exception as e:
            pass

    def _build_audio_tab(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.setSpacing(10)

        def _hdr(txt):
            l = QLabel(txt)
            l.setFont(keena_font(8, True))
            l.setStyleSheet(f"color: {C.PRI}; border-bottom: 1px solid {C.BORDER}; padding-bottom: 3px;")
            return l

        lay.addWidget(_hdr("AUDIO STATUS"))
        self._audio_status_card = QFrame()
        self._audio_status_card.setStyleSheet(f"""
            QFrame {{
                background: {C.PANEL2};
                border: 1px solid {C.BORDER};
                border-radius: 4px;
                padding: 4px;
            }}
        """)
        st_lay = QVBoxLayout(self._audio_status_card)
        st_lay.setContentsMargins(6, 5, 6, 5)
        st_lay.setSpacing(3)

        def _st_lbl(txt: str) -> QLabel:
            lbl = QLabel(txt)
            lbl.setFont(keena_font(7))
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color: {C.TEXT_DIM}; border: none; background: transparent;")
            st_lay.addWidget(lbl)
            return lbl

        self._lbl_audio_mic = _st_lbl("MIC: Initializing...")
        self._lbl_audio_spk = _st_lbl("SPK: Initializing...")
        self._lbl_audio_bt = _st_lbl("BLUETOOTH: Disconnected")
        self._lbl_audio_rates = _st_lbl("RATES: IN 16000 Hz · OUT 24000 Hz")
        self._lbl_audio_state = _st_lbl("STATUS: Initializing · Switch: Idle")
        self._lbl_audio_routing = _st_lbl("ROUTING: Automatic Hybrid · A2DP Stereo: Restored")
        self._lbl_audio_dest = _st_lbl("AUDIO DESTINATION: Initializing...")
        self._lbl_audio_profile = _st_lbl("PROFILE: Local Stereo · LE Audio: No · Latency: -- ms")
        self._lbl_audio_level = _st_lbl("MIC LEVEL: [..........] 0%")
        self._waveform_viz = AudioWaveformVisualizer(self._audio_status_card)
        st_lay.addWidget(self._waveform_viz)

        self._btn_test_stereo = QPushButton("Test Stereo Playback")
        self._btn_test_stereo.setFont(keena_font(7, True))
        self._btn_test_stereo.setStyleSheet(
            f"QPushButton {{ background: {C.PANEL}; color: {C.TEXT}; border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
            f"QPushButton:hover {{ border-color: {C.PRI}; color: #ffffff; }}"
        )
        self._btn_test_stereo.clicked.connect(self._on_test_stereo_clicked)
        st_lay.addWidget(self._btn_test_stereo)
        self._lbl_stereo_test = _st_lbl("")
        st_lay.addWidget(self._lbl_stereo_test)
        lay.addWidget(self._audio_status_card)

        combo_style = f"""
            QComboBox {{
                background: {C.PANEL2}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                padding: 5px 24px 5px 8px;
                font-family: 'Montserrat', sans-serif;
                font-size: 8pt;
            }}
            QComboBox::drop-down {{
                subcontrol-origin: padding;
                subcontrol-position: top right;
                width: 20px;
                border-left: 1px solid {C.BORDER};
            }}
            QComboBox QAbstractItemView {{
                background: #0d0205; color: #ffffff;
                selection-background-color: {C.PRI};
            }}
        """

        lay.addWidget(_hdr("AUDIO ROUTING ARCHITECTURE"))
        self._combo_routing = QComboBox()
        self._combo_routing.setStyleSheet(combo_style)
        from memory.config_manager import (
            get_audio_routing_mode,
            ROUTING_MODE_STEREO_PRIORITY,
            ROUTING_MODE_INTELLIGENT_HYBRID,
            ROUTING_MODE_HANDS_FREE,
        )

        self._combo_routing.addItem("Stereo Priority — Default (Built-in Mic + Stereo Output)", ROUTING_MODE_STEREO_PRIORITY)
        self._combo_routing.addItem("Intelligent Hybrid (LE Audio if supported, else Stereo Priority)", ROUTING_MODE_INTELLIGENT_HYBRID)
        self._combo_routing.addItem("Hands-Free Mode (Bluetooth Mic — Reduced Quality)", ROUTING_MODE_HANDS_FREE)
        cur_rm = get_audio_routing_mode()
        idx_rm = self._combo_routing.findData(cur_rm)
        self._combo_routing.setCurrentIndex(idx_rm if idx_rm >= 0 else 0)
        self._combo_routing.currentIndexChanged.connect(self._on_routing_tab_changed)
        lay.addWidget(self._combo_routing)

        lay.addWidget(_hdr("MICROPHONE FOR WAKEUP WORD"))
        self._combo_wake_mic = QComboBox()
        self._combo_wake_mic.setStyleSheet(combo_style)
        try:
            from core.audio_devices import DEFAULT_LABEL
            from memory.config_manager import get_wake_microphone

            cur_wake = get_wake_microphone() or DEFAULT_LABEL
            self._combo_wake_mic.addItem(DEFAULT_LABEL)
            if cur_wake != DEFAULT_LABEL:
                self._combo_wake_mic.addItem(cur_wake)
                self._combo_wake_mic.setCurrentText(cur_wake)
        except Exception:
            self._combo_wake_mic.addItem("System default")
        self._combo_wake_mic.currentTextChanged.connect(self._on_wake_mic_combo_changed)
        lay.addWidget(self._combo_wake_mic)

        lay.addWidget(_hdr("MICROPHONE FOR CONVERSATION"))
        self._combo_conv_mic = QComboBox()
        self._combo_mic = self._combo_conv_mic
        self._combo_conv_mic.setStyleSheet(combo_style)
        try:
            from core.audio_devices import DEFAULT_LABEL
            from memory.config_manager import get_conversation_microphone

            cur_in = get_conversation_microphone() or DEFAULT_LABEL
            self._combo_conv_mic.addItem(DEFAULT_LABEL)
            if cur_in != DEFAULT_LABEL:
                self._combo_conv_mic.addItem(cur_in)
                self._combo_conv_mic.setCurrentText(cur_in)
        except Exception:
            self._combo_conv_mic.addItem("System default")
        self._combo_conv_mic.currentTextChanged.connect(self._on_mic_combo_changed)
        lay.addWidget(self._combo_conv_mic)

        lay.addWidget(_hdr("AUDIO OUTPUT (SPEAKERS)"))
        self._combo_spk = QComboBox()
        self._combo_spk.setStyleSheet(combo_style)
        try:
            from core.audio_devices import DEFAULT_LABEL
            from memory.config_manager import get_output_device

            cur_out = get_output_device() or DEFAULT_LABEL
            self._combo_spk.addItem(DEFAULT_LABEL)
            if cur_out != DEFAULT_LABEL:
                self._combo_spk.addItem(cur_out)
                self._combo_spk.setCurrentText(cur_out)
        except Exception:
            self._combo_spk.addItem("System default")
        self._combo_spk.currentTextChanged.connect(self._on_spk_combo_changed)
        lay.addWidget(self._combo_spk)

        lay.addWidget(_hdr("VOICE PERSONA"))
        self._combo_voice = QComboBox()
        self._combo_voice.setStyleSheet(combo_style)
        self._combo_voice.addItems(["Puck", "Charon", "Kore", "Fenrir", "Aoede"])
        self._combo_voice.currentTextChanged.connect(self._on_voice_combo_changed)
        lay.addWidget(self._combo_voice)

        lay.addWidget(_hdr("AUDIO CONTROLS & SHORTCUTS"))

        def _make_switch_row(label_txt: str, init_val: bool, toggle_fn):
            row = QWidget()
            row.setStyleSheet(f"background: {C.PANEL2}; border: 1px solid {C.BORDER}; border-radius: 4px;")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(8, 4, 8, 4)
            lbl = QLabel(label_txt)
            lbl.setFont(keena_font(8, True))
            lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
            rl.addWidget(lbl, stretch=1)
            sw = PillToggleSwitch(checked=init_val)
            sw.toggled.connect(toggle_fn)
            rl.addWidget(sw)
            return row, sw

        r_mute, self._mute_pill = _make_switch_row("MICROPHONE MUTE (F4)", getattr(self, "_muted", False), lambda val: self._toggle_mute())
        lay.addWidget(r_mute)

        self._wake_toggle_btn = QPushButton("WAKE WORD")
        self._wake_toggle_btn.setVisible(False)
        self._auto_sleep_toggle_btn = QPushButton("AUTO-SLEEP")
        self._auto_sleep_toggle_btn.setVisible(False)

        ptt_info = QLabel("PUSH-TO-TALK: Hold Space or Alt to speak")
        ptt_info.setFont(keena_font(8))
        ptt_info.setStyleSheet(f"color: {C.TEXT_DIM};")
        lay.addWidget(ptt_info)
        lay.addWidget(ptt_info)

        lay.addStretch()
        return w

    def _on_voice_combo_changed(self, voice_name: str):
        try:
            from memory import config_manager

            config_manager.save_voice(voice_name)
        except Exception as exc:
            print(f"[UI] Voice save failed: {exc}")
        if self.on_voice_change:
            self.on_voice_change()

    def _on_wake_mic_combo_changed(self, mic_name: str):
        from core.audio_devices import DEFAULT_LABEL

        val = "" if mic_name == DEFAULT_LABEL else mic_name

        def _apply():
            try:
                from memory import config_manager
                from core.audio_manager import get_audio_manager

                config_manager.save_wake_microphone(val)
                mgr = get_audio_manager()
                if mgr is not None:
                    mgr.set_wake_microphone(val)
                    if mgr.active_input_role in ("builtin", "sleep") or (
                        hasattr(self, "voice_state") and getattr(self.voice_state, "is_sleeping", False)
                    ):
                        mgr.switch_to_sleep_input(val or None)
            except Exception as exc:
                print(f"[UI] Wake mic save failed: {exc}")

        threading.Thread(target=_apply, daemon=True, name="ui-wake-mic-switch").start()

    def _on_mic_combo_changed(self, mic_name: str):
        from core.audio_devices import DEFAULT_LABEL

        val = "" if mic_name == DEFAULT_LABEL else mic_name

        def _apply():
            try:
                from core.audio_manager import get_audio_manager
                from memory import config_manager

                config_manager.save_conversation_microphone(val)
                mgr = get_audio_manager()
                if mgr is not None:
                    mgr.switch_input(val, persist=True, set_os_default=False)
                else:
                    if self.on_audio_device_change:
                        self.on_audio_device_change()
            except Exception as exc:
                print(f"[UI] Mic switch failed: {exc}")

        threading.Thread(target=_apply, daemon=True, name="ui-mic-switch").start()

    def _on_spk_combo_changed(self, spk_name: str):
        from core.audio_devices import DEFAULT_LABEL

        val = "" if spk_name == DEFAULT_LABEL else spk_name

        def _apply():
            try:
                from core.audio_manager import get_audio_manager
                from memory import config_manager

                mgr = get_audio_manager()
                if mgr is not None:
                    mgr.switch_output(val, persist=True, set_os_default=bool(val))
                else:
                    config_manager.save_output_device(val)
                    if self.on_audio_device_change:
                        self.on_audio_device_change()
            except Exception as exc:
                print(f"[UI] Speaker switch failed: {exc}")

        threading.Thread(target=_apply, daemon=True, name="ui-spk-switch").start()

    def _apply_audio_status(self, status: dict):
        """Update the UI audio status indicators immediately after a verified stream event."""
        if not isinstance(status, dict):
            return
        self._last_audio_status = dict(status)

        def _badge_color(st: str) -> str:
            low = str(st or "").lower()
            if "failed" in low:
                return C.MUTED_C
            if "disconnected" in low:
                return "#f4b942"
            if "switching" in low or "initializing" in low:
                return "#38BDF8"
            if "default" in low:
                return "#f4b942"
            return C.GREEN

        in_dev = status.get("input_device", "System default")
        out_dev = status.get("output_device", "System default")
        in_st = status.get("input_status", "Initializing")
        out_st = status.get("output_status", "Initializing")
        bt_st = status.get("bluetooth_status", "Disconnected")
        in_sr = status.get("input_sample_rate", 16000)
        out_sr = status.get("output_sample_rate", 48000)
        out_ch = status.get("output_channels", 2)
        lat_ms = int(round(float(status.get("output_latency", 0.0) or 0.0) * 1000))
        init_st = status.get("init_status", "Initializing")
        sw_st = status.get("switching_status", "Idle")
        bt_profile = status.get("bt_profile", "Local Stereo")
        le_ok = "Yes" if status.get("le_audio_supported") else "No"
        protected = bool(status.get("stereo_protected", True))
        lvl = float(status.get("input_level", 0.0) or 0.0)

        if hasattr(self, "_lbl_audio_mic") and self._lbl_audio_mic:
            self._lbl_audio_mic.setText(f"MIC: {in_dev}  [{in_st}]")
            self._lbl_audio_mic.setStyleSheet(f"color: {_badge_color(in_st)}; border: none; background: transparent;")
        if hasattr(self, "_lbl_audio_spk") and self._lbl_audio_spk:
            self._lbl_audio_spk.setText(f"SPK: {out_dev}  [{out_st}]")
            self._lbl_audio_spk.setStyleSheet(f"color: {_badge_color(out_st)}; border: none; background: transparent;")
        if hasattr(self, "_lbl_audio_bt") and self._lbl_audio_bt:
            bt_col = C.GREEN if status.get("bluetooth_connected") else C.TEXT_DIM
            self._lbl_audio_bt.setText(f"BLUETOOTH: {bt_st}")
            self._lbl_audio_bt.setStyleSheet(f"color: {bt_col}; border: none; background: transparent;")
        if hasattr(self, "_lbl_audio_rates") and self._lbl_audio_rates:
            self._lbl_audio_rates.setText(f"RATES: IN {in_sr} Hz · OUT {out_sr} Hz ({out_ch}ch) · HEALTH: {init_st}")
        if hasattr(self, "_lbl_audio_profile") and self._lbl_audio_profile:
            self._lbl_audio_profile.setText(f"PROFILE: {bt_profile} · LE Audio: {le_ok} · Latency: {lat_ms} ms")
        if hasattr(self, "_lbl_audio_level") and self._lbl_audio_level:
            bars = int(round(min(1.0, max(0.0, lvl)) * 10))
            meter = "#" * bars + "." * (10 - bars)
            self._lbl_audio_level.setText(f"MIC LEVEL: [{meter}] {int(round(lvl * 100))}%")
        if hasattr(self, "_lbl_audio_state") and self._lbl_audio_state:
            self._lbl_audio_state.setText(f"INIT: {init_st} · SWITCH: {sw_st}")
        if hasattr(self, "_lbl_audio_routing") and self._lbl_audio_routing:
            rmode = status.get("routing_mode", "stereo_priority")
            role = status.get("active_input_role", "builtin")
            trans = status.get("transition_state", "idle")
            mode_lbl = (
                "Stereo Priority"
                if rmode in ("stereo_priority", "built_in_only")
                else ("Intelligent Hybrid" if rmode in ("intelligent_hybrid", "auto_hybrid") else "Hands-Free")
            )
            role_lbl = "Built-in Mic" if role == "builtin" else "Bluetooth Mic"
            stereo_lbl = "Stereo Protected" if protected else "HFP Active (Reduced Quality)"
            trans_lbl = f" · Transition: {trans}" if trans != "idle" else ""
            self._lbl_audio_routing.setText(f"ROUTING: {mode_lbl} ({role_lbl}) · {stereo_lbl}{trans_lbl}")
            self._lbl_audio_routing.setStyleSheet(
                f"color: {C.GREEN if protected else '#f4b942'}; border: none; background: transparent;"
            )
        if hasattr(self, "_lbl_audio_dest") and self._lbl_audio_dest:
            try:
                from memory import config_manager
                eng = config_manager.get_active_engine().replace('_', ' ').title()
                dest = config_manager.get_audio_destination_label()
                self._lbl_audio_dest.setText(f"AUDIO: {eng} · {dest}")
                self._lbl_audio_dest.setStyleSheet(f"color: {C.PRI if eng.lower().startswith('gemini') else '#38BDF8'}; border: none; background: transparent;")
            except Exception:
                pass

    def _on_test_stereo_clicked(self):
        if hasattr(self, "_lbl_stereo_test") and self._lbl_stereo_test:
            self._lbl_stereo_test.setText("Testing Left -> Right stereo...")

        def _worker():
            try:
                from core.audio_manager import AudioManager

                res = AudioManager.get_instance().test_stereo_playback()
                msg = str(res.get("verdict") or ("Stereo test passed." if res.get("ok") else "Stereo test failed."))
            except Exception as e:
                msg = f"Stereo test error: {e}"
            try:
                self.write_log(f"SYS: {msg}")
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True, name="stereo-test").start()

    def _on_routing_tab_changed(self, idx: int):
        if not hasattr(self, "_combo_routing"):
            return
        mode = self._combo_routing.currentData()
        if not mode:
            return
        from memory import config_manager

        config_manager.save_audio_routing_mode(mode)
        if hasattr(self, "on_routing_mode_change") and self.on_routing_mode_change:
            try:
                self.on_routing_mode_change(mode)
            except Exception as e:
                print(f"[UI] on_routing_mode_change error: {e}")
        self._refresh_routing_btn()

    def _refresh_audio_tab(self):
        try:
            from core.audio_devices import get_input_devices, get_output_devices, DEFAULT_LABEL
            from memory.config_manager import (
                get_wake_microphone,
                get_conversation_microphone,
                get_output_device,
            )

            cur_wake = get_wake_microphone() or DEFAULT_LABEL
            cur_in = get_conversation_microphone() or DEFAULT_LABEL
            cur_out = get_output_device() or DEFAULT_LABEL

            # Never trigger a PortAudio reset from the Qt UI thread!
            in_devs = get_input_devices(refresh=False)
            out_devs = get_output_devices(refresh=False)

            if hasattr(self, "_combo_wake_mic") and self._combo_wake_mic:
                self._combo_wake_mic.blockSignals(True)
                self._combo_wake_mic.clear()
                for dev in in_devs:
                    self._combo_wake_mic.addItem(dev)
                idx_w = self._combo_wake_mic.findText(cur_wake)
                self._combo_wake_mic.setCurrentIndex(idx_w if idx_w >= 0 else 0)
                self._combo_wake_mic.blockSignals(False)

            if hasattr(self, "_combo_mic") and self._combo_mic:
                self._combo_mic.blockSignals(True)
                self._combo_mic.clear()
                for dev in in_devs:
                    self._combo_mic.addItem(dev)
                idx_in = self._combo_mic.findText(cur_in)
                self._combo_mic.setCurrentIndex(idx_in if idx_in >= 0 else 0)
                self._combo_mic.blockSignals(False)

            if hasattr(self, "_combo_spk") and self._combo_spk:
                self._combo_spk.blockSignals(True)
                self._combo_spk.clear()
                for dev in out_devs:
                    self._combo_spk.addItem(dev)
                idx_out = self._combo_spk.findText(cur_out)
                self._combo_spk.setCurrentIndex(idx_out if idx_out >= 0 else 0)
                self._combo_spk.blockSignals(False)

            if hasattr(self, "_combo_routing") and self._combo_routing:
                from memory.config_manager import get_audio_routing_mode

                cur_rm = get_audio_routing_mode()
                self._combo_routing.blockSignals(True)
                idx_rm = self._combo_routing.findData(cur_rm)
                if idx_rm >= 0:
                    self._combo_routing.setCurrentIndex(idx_rm)
                self._combo_routing.blockSignals(False)
        except Exception as exc:
            print(f"[UI] Refresh audio tab error: {exc}")

    def _build_settings_tab(self) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 6, 4, 6)
        lay.setSpacing(6)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("background: transparent; border: none;")
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        content.setStyleSheet("background: transparent;")
        c_lay = QVBoxLayout(content)
        c_lay.setContentsMargins(0, 0, 4, 0)
        c_lay.setSpacing(8)

        def _sec_header(txt):
            l = QLabel(f"◈  {txt}")
            l.setFont(keena_font(8, True, 1))
            l.setStyleSheet(f"color: {C.PRI}; border-bottom: 1px solid {C.BORDER}; padding-bottom: 3px; letter-spacing: 1.2px;")
            return l

        def _action_btn(txt, cb, icon_name=None):
            btn_txt = f"  {txt.strip()}" if icon_name and txt.strip() else txt
            b = QPushButton()
            b.setFont(keena_font(8, True))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet("""
                QPushButton {
                    background: #14070B; color: #F2E9EC;
                    border: 1px solid #4A1522; border-radius: 4px; padding: 7px 10px;
                    text-align: left;
                }
                QPushButton:hover {
                    background: #220B12;
                    border: 1px solid #FF1E42; color: #FFFFFF;
                }
                QPushButton:disabled {
                    background: #0E0508; color: #7A5C64;
                    border: 1px solid #2A0D14;
                }
                QPushButton QLabel {
                    color: #F2E9EC; background: transparent; border: none;
                }
                QPushButton:hover QLabel {
                    color: #FFFFFF;
                }
                QPushButton:disabled QLabel {
                    color: #7A5C64;
                }
            """)
            b_lay = QHBoxLayout(b)
            b_lay.setContentsMargins(6, 0, 6, 0)
            b_lay.setSpacing(6)
            ic = None
            if icon_name:
                ic = QLabel()
                ic.setPixmap(get_uicon(icon_name, color=C.PRI, size=14).pixmap(14, 14))
                ic.setStyleSheet("background: transparent; border: none;")
                b_lay.addWidget(ic)
            t_lbl = QLabel(btn_txt)
            t_lbl.setFont(keena_font(8, True))
            t_lbl.setStyleSheet("color: #F2E9EC; background: transparent; border: none;")
            b_lay.addWidget(t_lbl, stretch=1)
            arr = QLabel("›")
            arr.setFont(QFont("Montserrat", 12, QFont.Weight.Bold))
            arr.setStyleSheet("color: #D69DA4; background: transparent; border: none;")
            b_lay.addWidget(arr)
            b._title_label = t_lbl
            b._icon_label = ic
            b._arrow_label = arr
            b.clicked.connect(cb)
            return b

        # Section 1: Intelligence & Models
        c_lay.addWidget(_sec_header("INTELLIGENCE & MODELS"))
        self._settings_brain_btn = _action_btn(
            "BRAIN: GEMINI LIVE / LOCAL",
            self._toggle_brain_engine,
            "cpu",
        )
        c_lay.addWidget(self._settings_brain_btn)
        c_lay.addWidget(
            _action_btn("CONFIGURE ENGINE & PROVIDERS", self._open_providers, "settings")
        )
        c_lay.addWidget(_action_btn("CONFIGURE GEMINI API KEY", self._show_setup, "settings"))

        # Section 2: Security & Permissions
        c_lay.addWidget(_sec_header("SECURITY & PERMISSIONS"))
        c_lay.addWidget(_action_btn("ACTION CONFIRMATION TIERS", self._open_confirmation_tiers, "shield"))
        c_lay.addWidget(_action_btn("ACTION PERMISSIONS DRAWER", self._open_permissions_drawer, "shield"))

        # Section 3: Modules & Interface
        c_lay.addWidget(_sec_header("MODULES & INTERFACE"))

        # Clock style selector (Digital / Analog)
        clock_row = QFrame()
        clock_row.setStyleSheet(f"QFrame {{ background: #14070B; border: 1px solid #4A1522; border-radius: 4px; }}")
        cl_lay = QHBoxLayout(clock_row)
        cl_lay.setContentsMargins(10, 6, 10, 6)
        cl_lay.setSpacing(8)
        cl_lbl = QLabel("HUD CENTER CLOCK STYLE")
        cl_lbl.setFont(keena_font(8, True))
        cl_lbl.setStyleSheet("color: #F2E9EC; background: transparent; border: none;")
        cl_lay.addWidget(cl_lbl, stretch=1)
        self._combo_clock_style = QComboBox()
        self._combo_clock_style.setStyleSheet(f"""
            QComboBox {{
                background: #0A0406; color: #F2E9EC;
                border: 1px solid #4A1522; border-radius: 3px;
                padding: 3px 18px 3px 8px;
                font-family: 'Montserrat', sans-serif; font-size: 8pt;
            }}
            QComboBox QAbstractItemView {{
                background: #0d0205; color: #ffffff;
                selection-background-color: {C.PRI};
            }}
        """)
        self._combo_clock_style.addItem("Digital", "digital")
        self._combo_clock_style.addItem("Analog", "analog")
        try:
            from memory.config_manager import get_clock_style
            cur_cs = get_clock_style()
            idx_cs = self._combo_clock_style.findData(cur_cs)
            self._combo_clock_style.setCurrentIndex(idx_cs if idx_cs >= 0 else 0)
        except Exception:
            pass

        def _on_clock_style_changed(idx: int):
            sty = self._combo_clock_style.currentData() or "digital"
            try:
                from memory.config_manager import save_clock_style
                save_clock_style(sty)
            except Exception:
                pass
            if hasattr(self, "hud") and self.hud:
                self.hud.set_clock_style(sty)

        self._combo_clock_style.currentIndexChanged.connect(_on_clock_style_changed)
        cl_lay.addWidget(self._combo_clock_style)
        c_lay.addWidget(clock_row)

        # Allowed Browser selector (Ego / Chrome)
        browser_row = QFrame()
        browser_row.setStyleSheet("QFrame { background: #14070B; border: 1px solid #4A1522; border-radius: 4px; }")
        br_lay = QHBoxLayout(browser_row)
        br_lay.setContentsMargins(10, 6, 10, 6)
        br_lay.setSpacing(8)
        br_lbl = QLabel("ALLOWED BROWSER")
        br_lbl.setFont(keena_font(8, True))
        br_lbl.setStyleSheet("color: #F2E9EC; background: transparent; border: none;")
        br_lay.addWidget(br_lbl, stretch=1)
        self._combo_allowed_browser = QComboBox()
        self._combo_allowed_browser.setStyleSheet(f"""
            QComboBox {{
                background: #0A0406; color: #F2E9EC;
                border: 1px solid #4A1522; border-radius: 3px;
                padding: 3px 18px 3px 8px;
                font-family: 'Montserrat', sans-serif; font-size: 8pt;
            }}
            QComboBox QAbstractItemView {{
                background: #0d0205; color: #ffffff;
                selection-background-color: {C.PRI};
            }}
        """)
        self._combo_allowed_browser.addItem("Ego", "ego")
        self._combo_allowed_browser.addItem("Chrome", "chrome")
        try:
            from memory.config_manager import get_allowed_browser
            cur_br = get_allowed_browser()
            idx_br = self._combo_allowed_browser.findData(cur_br)
            self._combo_allowed_browser.setCurrentIndex(idx_br if idx_br >= 0 else 0)
        except Exception:
            pass

        def _on_allowed_browser_changed(idx: int):
            br = self._combo_allowed_browser.currentData() or "ego"
            try:
                from memory.config_manager import save_allowed_browser
                selected = save_allowed_browser(br)
                if hasattr(self, "_refresh_browser_btns"):
                    self._refresh_browser_btns(selected)
                if hasattr(self, "_log"):
                    self._log.append_log(f"SYS: Allowed browser set to {selected.upper()} ONLY.")
            except Exception as exc:
                print(f"[UI] Save allowed browser error: {exc}")

        self._combo_allowed_browser.currentIndexChanged.connect(_on_allowed_browser_changed)
        br_lay.addWidget(self._combo_allowed_browser)
        c_lay.addWidget(browser_row)

        c_lay.addWidget(_action_btn("TO-DO MATRIX", lambda: self._show_tasks("all"), "calendar"))
        c_lay.addWidget(
            _action_btn("MEMORY & ACTIONS PLATFORM", lambda: self._show_memory_actions("memory"), "database")
        )
        c_lay.addWidget(_action_btn("PLUGIN & EXTENSIONS MANAGER", self._open_plugin_manager))
        c_lay.addWidget(_action_btn("APPEARANCE & IDENTITY CUSTOMIZATION", self._open_customize, "palette"))
        c_lay.addWidget(_action_btn("PAIR PHONE WEB DASHBOARD", self._open_remote))
        c_lay.addWidget(_action_btn("PHONE LINK (WINDOWS) CONTROLS", self._open_phone_link_settings, "settings"))
        c_lay.addWidget(_action_btn("START UP ACTIONS", self._open_startup_actions_settings, "settings"))
        c_lay.addWidget(_action_btn("BIG SCREEN HUD MODE (F11)", self._toggle_fullscreen, "expand"))

        c_lay.addStretch(1)
        scroll.setWidget(content)
        lay.addWidget(scroll, stretch=1)
        return w

    def _open_startup_actions_settings(self):
        from memory import config_manager

        dlg = QDialog(self)
        dlg.setWindowTitle("Start up actions")
        dlg.setMinimumWidth(380)
        dlg.setStyleSheet("""
            QDialog { background: #0A0406; color: #F2E9EC; border: 1px solid #4A1522; }
            QLabel { color: #F2E9EC; background: transparent; }
            QCheckBox { color: #F2E9EC; spacing: 8px; padding: 4px; }
            QPushButton {
                background: #14070B; color: #F2E9EC;
                border: 1px solid #4A1522; border-radius: 4px; padding: 6px 14px;
            }
            QPushButton:hover { border-color: #FF1744; }
        """)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(8)

        from PyQt6.QtWidgets import QAbstractItemView, QListWidget, QListWidgetItem
        from PyQt6.QtCore import Qt as _Qt

        cfg = config_manager.get_startup_actions_config()
        _LABELS = {
            "greeting": "Startup Greeting",
            "task_reminder": "Uncompleted Tasks in To-Do Matrix",
            "classroom_assessments": "Uncompleted Assessments in Student Account (Classroom)",
            "check_gmail": "Check Gmail on Startup",
            "news": "Latest News (Tech & Regional)",
        }

        hint = QLabel("Drag and drop to reorder, check/uncheck to enable:")
        hint.setStyleSheet("color: #A89096; font-size: 11px;")
        lay.addWidget(hint)

        order_list = QListWidget()
        order_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        order_list.setDefaultDropAction(_Qt.DropAction.MoveAction)
        order_list.setStyleSheet(
            "QListWidget { background: #14070B; color: #F2E9EC; border: 1px solid #4A1522; border-radius: 4px; padding: 4px; }"
            "QListWidget::item { padding: 6px; }"
        )
        saved_order = list(cfg.get("order") or list(_LABELS.keys()))
        for k in _LABELS:
            if k not in saved_order:
                saved_order.append(k)

        for k in saved_order:
            if k not in _LABELS:
                continue
            item = QListWidgetItem(_LABELS[k])
            item.setData(_Qt.ItemDataRole.UserRole, k)
            item.setFlags(item.flags() | _Qt.ItemFlag.ItemIsUserCheckable | _Qt.ItemFlag.ItemIsDragEnabled)
            item.setCheckState(_Qt.CheckState.Checked if cfg.get(k, True) else _Qt.CheckState.Unchecked)
            order_list.addItem(item)
        lay.addWidget(order_list)

        gmail_lbl = QLabel("Gmail Accounts to Check:")
        lay.addWidget(gmail_lbl)
        selected_gmails = set(cfg.get("gmail_accounts") or [])
        gmail_cbs: dict[str, QCheckBox] = {}
        for email, meta in config_manager.GOOGLE_ACCOUNTS_METADATA.items():
            gcb = QCheckBox(f"  {email} ({meta['role']} — {meta['access']})")
            gcb.setChecked(email in selected_gmails)
            lay.addWidget(gcb)
            gmail_cbs[email] = gcb

        btns = QHBoxLayout()
        btns.addStretch(1)
        save_btn = QPushButton("Save")
        cancel_btn = QPushButton("Cancel")
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        lay.addLayout(btns)

        def _save():
            payload: dict[str, Any] = {
                "gmail_accounts": [e for e, c in gmail_cbs.items() if c.isChecked()],
            }
            new_order: list[str] = []
            for i in range(order_list.count()):
                it = order_list.item(i)
                key = it.data(_Qt.ItemDataRole.UserRole)
                new_order.append(key)
                payload[key] = it.checkState() == _Qt.CheckState.Checked
            payload["order"] = new_order
            config_manager.save_startup_actions_config(payload)
            dlg.accept()

        save_btn.clicked.connect(_save)
        cancel_btn.clicked.connect(dlg.reject)
        dlg.exec()

    def _open_phone_link_settings(self):
        from memory import config_manager

        dlg = QDialog(self)
        dlg.setWindowTitle("Phone Link (Windows) Feature Toggles")
        dlg.setMinimumWidth(420)
        dlg.setStyleSheet("""
            QDialog { background: #0A0406; color: #F2E9EC; border: 1px solid #4A1522; }
            QLabel { color: #F2E9EC; background: transparent; }
            QCheckBox { color: #F2E9EC; spacing: 8px; padding: 4px; }
            QPushButton {
                background: #14070B; color: #F2E9EC;
                border: 1px solid #4A1522; border-radius: 4px; padding: 6px 14px;
            }
            QPushButton:hover { background: #220B12; border-color: #FF1E42; color: #FFFFFF; }
        """)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        hdr = QLabel("MICROSOFT PHONE LINK — FEATURE GROUPS (ALL OFF BY DEFAULT)")
        hdr.setFont(keena_font(9, True))
        hdr.setStyleSheet(f"color: {C.PRI};")
        lay.addWidget(hdr)

        cur = config_manager.get_phone_link_settings()
        toggles = [
            ("calls", "Calls (dial, answer, decline, end, recent calls)"),
            ("messages", "Messages (read/list SMS, send SMS/MMS)"),
            ("notifications", "Notifications & Phone Controls (list, dismiss, DND, mute)"),
            ("photos", "Photos (Android: list, copy, save)"),
            ("apps", "Apps & Phone Screen (Android: list, open, mirror)"),
            ("watcher", "Incoming Call / Message Watcher (low-CPU UIA polling)"),
            ("share_photo", "Share Photo (disabled by default; SENSITIVE)"),
            ("delete_photo", "Delete Photo (disabled by default; DESTRUCTIVE)"),
            ("dial_via_tel_uri", "Experimental tel: URI fallback (disabled by default)"),
        ]
        boxes = {}
        for key, label in toggles:
            cb = QCheckBox(label)
            cb.setChecked(bool(cur.get(key, False)))
            boxes[key] = cb
            lay.addWidget(cb)

        btns = QHBoxLayout()
        btns.addStretch(1)
        btn_cancel = QPushButton("CANCEL")
        btn_cancel.clicked.connect(dlg.reject)
        btn_save = QPushButton("SAVE")
        def _save():
            config_manager.save_phone_link_settings({k: b.isChecked() for k, b in boxes.items()})
            dlg.accept()
        btn_save.clicked.connect(_save)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_save)
        lay.addLayout(btns)
        dlg.exec()

    def _ui_toggle_wake_val(self, val: bool):
        if self.on_wake_toggle:
            self.on_wake_toggle(val)
        if hasattr(self, "_wake_toggle_btn"):
            self._wake_toggle_btn.setText(f"WAKE WORD: {'ENABLED' if val else 'DISABLED'}")

    def _toggle_auto_sleep_val(self, val: bool):
        if self.on_auto_sleep_toggle:
            self.on_auto_sleep_toggle(val)
        if hasattr(self, "_auto_sleep_toggle_btn"):
            self._auto_sleep_toggle_btn.setText(f"AUTO-SLEEP: {'ENABLED' if val else 'DISABLED'}")

    def _ui_toggle_wake(self):
        if self.on_wake_toggle:
            st = self.wake_get_state() if self.wake_get_state else {}
            curr = st.get("enabled", False)
            self._ui_toggle_wake_val(not curr)
            if hasattr(self, "_wake_pill"):
                self._wake_pill.setChecked(not curr)

    def _toggle_expanded(self, state: bool | None = None):
        if state is None:
            self._expanded = not self._expanded
        else:
            self._expanded = bool(state)

        if hasattr(self, "_drawer"):
            self._drawer.setVisible(self._expanded)

        screen = QApplication.primaryScreen().availableGeometry()
        curr = self.geometry()

        if self._expanded:
            if not getattr(self, "_is_fullscreen", False):
                new_w = min(1040, screen.width() - 40)
                new_h = max(580, curr.height())
                right_anchor = curr.x() + curr.width()
                new_x = max(screen.left() + 20, right_anchor - new_w)
                self.setGeometry(new_x, curr.y(), new_w, new_h)
            if hasattr(self, "_hud_exp_btn"):
                self._hud_exp_btn.setText(" COLLAPSE")
                self._hud_exp_btn.setIcon(get_uicon("angle-small-up", color=C.PRI, size=13))
                self._hud_exp_btn.setToolTip("Collapse drawer into compact HUD")
        else:
            if not getattr(self, "_is_fullscreen", False):
                new_w = 420
                new_h = 580
                right_anchor = curr.x() + curr.width()
                new_x = max(screen.left() + 20, right_anchor - new_w)
                self.setGeometry(new_x, curr.y(), new_w, new_h)
                self.resize(new_w, new_h)
            if hasattr(self, "_hud_exp_btn"):
                self._hud_exp_btn.setText(" EXPAND")
                self._hud_exp_btn.setIcon(get_uicon("angle-small-down", color=C.PRI, size=13))
                self._hud_exp_btn.setToolTip("Expand attached JARVIS Intelligence Matrix")
