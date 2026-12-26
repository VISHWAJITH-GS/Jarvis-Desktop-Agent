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
    get_uicon,
    QGraphicsVideoItem,
    QAudioOutput,
    QMediaPlayer,
)
from gui.theme import *
from gui.theme import _RESIZE_MARGIN, _NO_SCROLLBAR_STYLE, _HUE_LINKED, _PALETTE_DEFAULTS, _lerp_color


class RemindersDisplayWindow(_FramelessWindowResizeMixin, QWidget):
    """
    Dedicated floating display window for effectively managing and interpreting reminders.
    Features:
      - Interactive cards with due time, relative time badges, and recurrence labels
      - Filter scopes: Upcoming, Today, All, Completed
      - Action buttons on each card to Complete or Delete
      - Quick-add input bar to create new reminders on the fly
      - Collapsible to a sleek header bar with minimize/restore toggle
    """

    def __init__(self, main_win: "MainWindow" = None, parent=None):
        super().__init__(parent)
        self._main_win = main_win
        self.setWindowTitle("JARVIS Reminders Matrix")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(420, 360)
        self._init_frameless_resize()

        self._active_scope = "upcoming"
        self._collapsed = False

        screen = QApplication.primaryScreen().availableGeometry()
        w = min(540, max(440, screen.width() // 3))
        h = min(640, screen.height() - 120)
        self._normal_h = h
        x = max(screen.left() + 20, screen.center().x() - w // 2)
        y = screen.top() + (screen.height() - h) // 2
        self.setGeometry(x, y, w, h)

        self._build_ui()

    def _build_ui(self):
        self._outer = QFrame(self)
        self._outer.setObjectName("RemindersOuter")
        self._outer.setStyleSheet(f"""
            QFrame#RemindersOuter {{
                background: {getattr(C, 'PANEL_BG_ALPHA', 'rgba(10, 4, 6, 0.94)')};
                border: 1px solid rgba(255, 23, 68, 0.45);
                border-radius: 8px;
            }}
        """)
        self._outer.setMouseTracking(True)
        self._outer.installEventFilter(self)
        v_outer = QVBoxLayout(self)
        v_outer.setContentsMargins(0, 0, 0, 0)
        v_outer.addWidget(self._outer)

        self._main_lay = QVBoxLayout(self._outer)
        self._main_lay.setContentsMargins(12, 10, 12, 10)
        self._main_lay.setSpacing(8)

        # ── Header bar ──────────────────────────────────────────────────────
        hdr = QHBoxLayout()
        hdr.setSpacing(6)

        dot = QLabel("◈")
        dot.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        dot.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(dot)

        title_lbl = QLabel("REMINDER MATRIX - SCHEDULE & TASKS")
        title_lbl.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        title_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent; letter-spacing: 1px;")
        hdr.addWidget(title_lbl)

        hdr.addStretch()

        self._count_lbl = QLabel("[ 0 ACTIVE ]")
        self._count_lbl.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        self._count_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        hdr.addWidget(self._count_lbl)

        self._ref_btn = QPushButton("")
        self._ref_btn.setIcon(get_uicon("refresh", color=C.PRI, size=13))
        self._ref_btn.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        self._ref_btn.setFixedSize(22, 18)
        self._ref_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ref_btn.setToolTip("Refresh reminders")
        self._ref_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 23, 68, 0.12); color: {C.TEXT_DIM};
                border: 1px solid rgba(255, 23, 68, 0.35); border-radius: 2px;
            }}
            QPushButton:hover {{ color: #ffffff; background: rgba(255, 23, 68, 0.35); border-color: {C.PRI}; }}
        """)
        self._ref_btn.clicked.connect(self.load_reminders)
        hdr.addWidget(self._ref_btn)

        from gui.base import StandardTitleBarControls
        self.controls = StandardTitleBarControls(
            self,
            on_minimize=self.toggle_collapse,
            on_close=self.hide,
        )
        self._min_btn = self.controls._min_btn
        self._max_btn = self.controls._max_btn
        self._close_btn = self.controls._close_btn
        hdr.addWidget(self.controls)

        self._main_lay.addLayout(hdr)

        # ── Body container (hidden when collapsed) ───────────────────────────
        self._body_widget = QWidget()
        self._body_widget.setStyleSheet("background: transparent;")
        b_lay = QVBoxLayout(self._body_widget)
        b_lay.setContentsMargins(0, 0, 0, 0)
        b_lay.setSpacing(8)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};")
        b_lay.addWidget(sep)

        # ── Filter Tabs ──────────────────────────────────────────────────────
        tab_row = QHBoxLayout()
        tab_row.setSpacing(6)

        self._tab_btns = {}
        for scope_name in ("UPCOMING", "TODAY", "ALL", "COMPLETED"):
            btn = QPushButton(scope_name)
            btn.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
            btn.setFixedHeight(22)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, s=scope_name.lower(): self._set_scope(s))
            tab_row.addWidget(btn)
            self._tab_btns[scope_name.lower()] = btn

        b_lay.addLayout(tab_row)

        # ── Scroll Area for Reminder Cards ───────────────────────────────────
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(f"""
            QScrollArea {{
                background: transparent;
                border: 1px solid {C.BORDER};
                border-radius: 4px;
            }}
            QScrollBar:vertical, QScrollBar:horizontal {{
                background: transparent; width: 0px; height: 0px; border: none;
            }}
            QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
                background: transparent; width: 0px; height: 0px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                width: 0; height: 0; border: none;
            }}
        """)

        self._cards_widget = QWidget()
        self._cards_widget.setStyleSheet("background: transparent;")
        self._cards_lay = QVBoxLayout(self._cards_widget)
        self._cards_lay.setContentsMargins(6, 6, 6, 6)
        self._cards_lay.setSpacing(6)
        self._cards_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._scroll.setWidget(self._cards_widget)

        b_lay.addWidget(self._scroll, stretch=1)

        # ── Quick-Add Bar ────────────────────────────────────────────────────
        add_frame = QFrame()
        add_frame.setStyleSheet(f"""
            QFrame {{
                background: rgba(18, 4, 8, 220);
                border: 1px solid rgba(255, 23, 68, 0.3);
                border-radius: 4px;
                padding: 4px;
            }}
        """)
        add_lay = QHBoxLayout(add_frame)
        add_lay.setContentsMargins(4, 2, 4, 2)
        add_lay.setSpacing(6)

        self._in_msg = QLineEdit()
        self._in_msg.setPlaceholderText("Reminder note (e.g. Call client)...")
        self._in_msg.setFont(QFont("Montserrat", 8))
        self._in_msg.setStyleSheet(f"""
            QLineEdit {{
                background: {C.DARK}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 6px;
            }}
        """)
        add_lay.addWidget(self._in_msg, stretch=3)

        self._in_when = QLineEdit()
        self._in_when.setPlaceholderText("When (e.g. 5pm, tomorrow 10am)...")
        self._in_when.setFont(QFont("Montserrat", 8))
        self._in_when.setStyleSheet(f"""
            QLineEdit {{
                background: {C.DARK}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 6px;
            }}
        """)
        self._in_when.returnPressed.connect(self._on_quick_add)
        self._in_msg.returnPressed.connect(self._on_quick_add)
        add_lay.addWidget(self._in_when, stretch=2)

        self._add_btn = QPushButton("+ ADD")
        self._add_btn.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        self._add_btn.setFixedHeight(26)
        self._add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 23, 68, 0.25); color: #ffffff;
                border: 1px solid {C.PRI}; border-radius: 3px; padding: 0 10px;
            }}
            QPushButton:hover {{ background: rgba(255, 23, 68, 0.55); }}
        """)
        self._add_btn.clicked.connect(self._on_quick_add)
        add_lay.addWidget(self._add_btn)

        b_lay.addWidget(add_frame)

        self._main_lay.addWidget(self._body_widget, stretch=1)

    def _set_scope(self, scope: str):
        self._active_scope = scope
        self.load_reminders()

    def _update_tab_styles(self):
        for s_name, btn in self._tab_btns.items():
            if s_name == self._active_scope:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: rgba(255, 23, 68, 0.35); color: #ffffff;
                        border: 1px solid {C.PRI}; border-radius: 3px;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: rgba(20, 4, 8, 200); color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px;
                    }}
                    QPushButton:hover {{
                        color: #ffffff; border-color: {C.PRI};
                    }}
                """)

    def load_reminders(self):
        self._update_tab_styles()

        # Clear existing cards
        while self._cards_lay.count():
            item = self._cards_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        from datetime import datetime, timedelta
        from actions.reminder import _load_db

        reminders = _load_db()
        now = datetime.now()
        today_date = now.date()
        tomorrow_date = today_date + timedelta(days=1)

        filtered = []
        for r in reminders:
            status = r.get("status", "pending")
            if self._active_scope == "completed":
                if status == "completed":
                    filtered.append(r)
                continue

            if status != "pending" and self._active_scope != "all":
                continue

            try:
                due = datetime.strptime(r.get("due_time", ""), "%Y-%m-%dT%H:%M:%S")
            except Exception:
                continue

            if self._active_scope == "today":
                if due.date() == today_date:
                    filtered.append(r)
            elif self._active_scope == "tomorrow":
                if due.date() == tomorrow_date:
                    filtered.append(r)
            elif self._active_scope == "upcoming":
                if due >= now or r.get("recurrence", "none") != "none":
                    filtered.append(r)
            else:  # all
                filtered.append(r)

        filtered.sort(key=lambda x: x.get("due_time", ""))

        active_count = sum(1 for r in reminders if r.get("status") == "pending")
        self._count_lbl.setText(f"[ {active_count} ACTIVE ]")

        if not filtered:
            empty_lbl = QLabel(
                f"◈ NO REMINDERS IN '{self._active_scope.upper()}' VIEW ◈\nAdd one below or ask JARVIS to schedule."
            )
            empty_lbl.setFont(QFont("Montserrat", 8))
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; padding: 30px 10px;")
            self._cards_lay.addWidget(empty_lbl)
            return

        for r in filtered:
            card = self._create_reminder_card(r)
            self._cards_lay.addWidget(card)

    def _create_reminder_card(self, r: dict) -> QFrame:
        from datetime import datetime, timedelta

        card = QFrame()
        status = r.get("status", "pending")
        recurrence = r.get("recurrence", "none")
        due_iso = r.get("due_time", "")
        msg = r.get("message", "Reminder")
        rem_id = r.get("id", "")

        is_completed = status == "completed"
        border_accent = "#00e676" if is_completed else ("#ff9100" if recurrence != "none" else "#ff1744")

        card.setStyleSheet(f"""
            QFrame {{
                background: rgba(22, 5, 10, 230);
                border: 1px solid rgba(255, 23, 68, 0.25);
                border-left: 4px solid {border_accent};
                border-radius: 5px;
            }}
        """)

        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(10, 8, 10, 8)
        c_lay.setSpacing(4)

        # Top row: Time + badge + countdown
        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        try:
            dt = datetime.strptime(due_iso, "%Y-%m-%dT%H:%M:%S")
            now = datetime.now()
            today = now.date()

            if dt.date() == today:
                time_label = f"Today at {dt.strftime('%I:%M %p')}"
            elif dt.date() == today + timedelta(days=1):
                time_label = f"Tomorrow at {dt.strftime('%I:%M %p')}"
            else:
                time_label = dt.strftime("%b %d, %Y at %I:%M %p")

            if is_completed:
                countdown = "(Completed)"
                c_color = "#00e676"
            elif dt < now:
                countdown = "(Overdue)"
                c_color = "#ff1744"
            else:
                diff = dt - now
                if diff.days > 0:
                    countdown = f"(in {diff.days}d {diff.seconds // 3600}h)"
                elif diff.seconds >= 3600:
                    countdown = f"(in {diff.seconds // 3600}h {(diff.seconds % 3600) // 60}m)"
                else:
                    countdown = f"(in {max(1, diff.seconds // 60)}m)"
                c_color = "#ff9100"
        except Exception:
            time_label = due_iso
            countdown = ""
            c_color = C.TEXT_DIM

        t_lbl = QLabel(time_label)
        t_lbl.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        t_lbl.setStyleSheet("color: #ffffff; background: transparent; border: none;")
        top_row.addWidget(t_lbl)

        if countdown:
            cd_lbl = QLabel(countdown)
            cd_lbl.setFont(QFont("Montserrat", 7))
            cd_lbl.setStyleSheet(f"color: {c_color}; background: transparent; border: none;")
            top_row.addWidget(cd_lbl)

        if recurrence != "none":
            rec_lbl = QLabel(f"[{recurrence.upper()}]")
            rec_lbl.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
            rec_lbl.setStyleSheet("color: #ff9100; background: transparent; border: none;")
            top_row.addWidget(rec_lbl)

        top_row.addStretch()

        if not is_completed:
            done_btn = QPushButton(" DONE")
            done_btn.setIcon(get_uicon("check-circle", color="#00e676", size=12))
            done_btn.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
            done_btn.setFixedHeight(18)
            done_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            done_btn.setStyleSheet("""
                QPushButton {
                    background: rgba(0, 230, 118, 0.15); color: #00e676;
                    border: 1px solid rgba(0, 230, 118, 0.4); border-radius: 2px; padding: 0 5px;
                }
                QPushButton:hover { background: rgba(0, 230, 118, 0.45); color: #ffffff; }
            """)
            done_btn.clicked.connect(lambda _, rid=rem_id: self._on_complete(rid))
            top_row.addWidget(done_btn)

        del_btn = QPushButton("")
        del_btn.setIcon(get_uicon("cross", color=C.TEXT_DIM, size=11))
        del_btn.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        del_btn.setFixedSize(18, 18)
        del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        del_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 23, 68, 0.12); color: {C.TEXT_DIM};
                border: 1px solid rgba(255, 23, 68, 0.35); border-radius: 2px;
            }}
            QPushButton:hover {{ color: #ffffff; background: rgba(255, 23, 68, 0.45); border-color: {C.PRI}; }}
        """)
        del_btn.clicked.connect(lambda _, rid=rem_id: self._on_delete(rid))
        top_row.addWidget(del_btn)

        c_lay.addLayout(top_row)

        m_lbl = QLabel(msg)
        m_lbl.setFont(QFont("Montserrat", 9))
        m_lbl.setStyleSheet(
            f"color: {'#aaaaaa' if is_completed else '#ffffff'}; background: transparent; border: none;"
        )
        m_lbl.setWordWrap(True)
        c_lay.addWidget(m_lbl)

        return card

    def _on_complete(self, rem_id: str):
        from actions.reminder import complete_reminder

        res = complete_reminder(rem_id)
        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log(f"SYS: Reminder marked completed.")
        self.load_reminders()

    def _on_delete(self, rem_id: str):
        from actions.reminder import delete_reminder

        res = delete_reminder(rem_id)
        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log(f"SYS: Reminder deleted.")
        self.load_reminders()

    def _on_quick_add(self):
        msg = self._in_msg.text().strip()
        when = self._in_when.text().strip()
        if not msg:
            self._in_msg.setPlaceholderText("Please specify what to remember!")
            return
        if not when:
            self._in_when.setPlaceholderText("Please specify when (e.g. 5pm)!")
            return

        from actions.reminder import parse_datetime, create_reminder

        target_dt, _ = parse_datetime(date_str="", time_str=when, natural_text=when)
        if not target_dt:
            self._in_when.clear()
            self._in_when.setPlaceholderText("Could not parse time! Try '5pm' or 'tomorrow 10am'")
            return

        res = create_reminder(message=msg, target_dt=target_dt)
        self._in_msg.clear()
        self._in_when.clear()
        self._in_msg.setPlaceholderText("Reminder note (e.g. Call client)...")
        self._in_when.setPlaceholderText("When (e.g. 5pm, tomorrow 10am)...")

        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log(f"SYS: Reminder added for {target_dt.strftime('%I:%M %p')}.")
        self.load_reminders()

    def popup(self, scope: str = "upcoming"):
        if self._main_win and hasattr(self._main_win, "_reminders_dock_minimized_to_bar"):
            self._main_win._reminders_dock_minimized_to_bar = False
            if hasattr(self._main_win, "_update_dots_overlay"):
                self._main_win._update_dots_overlay()
        self._active_scope = (scope or "upcoming").lower()
        self._collapsed = False
        self._body_widget.show()
        screen = QApplication.primaryScreen().availableGeometry()
        h = getattr(self, "_normal_h", min(640, screen.height() - 120))
        self.setFixedHeight(h)
        self._min_btn.setText("MIN  —")
        self.load_reminders()
        self.show()
        self.raise_()

    def minimize_to_dock(self):
        self._collapsed = True
        self._body_widget.hide()
        self.setFixedHeight(46)
        self._min_btn.setText(" RESTORE")
        self._min_btn.setIcon(get_uicon("restore", color=C.PRI, size=11))
        self._min_btn.setToolTip("Restore reminders display")
        self.hide()
        if self._main_win:
            self._main_win._reminders_dock_minimized_to_bar = True
            if hasattr(self._main_win, "_update_dots_overlay"):
                self._main_win._update_dots_overlay()
            if hasattr(self._main_win, "write_log"):
                self._main_win.write_log("SYS: Reminders display minimized to left dock.")

    def restore_from_dock(self):
        self._collapsed = False
        self._body_widget.show()
        screen = QApplication.primaryScreen().availableGeometry()
        h = getattr(self, "_normal_h", min(640, screen.height() - 120))
        self.setFixedHeight(h)
        self._min_btn.setText(" MIN")
        self._min_btn.setIcon(get_uicon("minus", color=C.PRI, size=11))
        self._min_btn.setToolTip("Minimize reminders display")
        if self._main_win:
            self._main_win._reminders_dock_minimized_to_bar = False
            if hasattr(self._main_win, "_update_dots_overlay"):
                self._main_win._update_dots_overlay()
        self.show()
        self.raise_()
        self.activateWindow()
        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log("SYS: Reminders display restored.")

    def toggle_collapse(self):
        if self.isVisible():
            self.minimize_to_dock()
        else:
            self.restore_from_dock()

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

    def eventFilter(self, watched, event):
        if watched == getattr(self, "_outer", None):
            if self._filter_child_mouse_event(watched, event):
                return True
        return super().eventFilter(watched, event)


class MemoryActionsDisplayWindow(_FramelessWindowResizeMixin, QWidget):
    """
    Dedicated interactive management platform for inspecting, managing, editing,
    and deleting JARVIS's long-term memory and viewing/controlling registered actions and permissions.
    """

    def __init__(self, main_win: "MainWindow" = None, parent=None):
        super().__init__(parent)
        self._main_win = main_win
        self.setWindowTitle("JARVIS Memory & Actions Platform")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(560, 500)
        self._init_frameless_resize()

        self._active_tab = "memory"  # "memory" or "actions"
        self._active_category = "all"  # "all" or specific category
        self._active_risk = "all"  # "all" or specific risk level
        self._collapsed = False

        screen = QApplication.primaryScreen().availableGeometry()
        w = min(700, max(560, screen.width() // 2))
        h = min(740, screen.height() - 100)
        self._normal_h = h
        x = max(screen.left() + 20, screen.center().x() - w // 2)
        y = screen.top() + (screen.height() - h) // 2
        self.setGeometry(x, y, w, h)

        self._build_ui()

    def _build_ui(self):
        self._outer = QFrame(self)
        self._outer.setObjectName("MemActOuter")
        self._outer.setStyleSheet(f"""
            QFrame#MemActOuter {{
                background: rgba(12, 3, 6, 250);
                border: 1px solid rgba(255, 23, 68, 0.45);
                border-radius: 8px;
            }}
        """)
        self._outer.setMouseTracking(True)
        self._outer.installEventFilter(self)
        v_outer = QVBoxLayout(self)
        v_outer.setContentsMargins(0, 0, 0, 0)
        v_outer.addWidget(self._outer)

        self._main_lay = QVBoxLayout(self._outer)
        self._main_lay.setContentsMargins(14, 10, 14, 10)
        self._main_lay.setSpacing(8)

        # ── Header bar ──────────────────────────────────────────────────────
        hdr = QHBoxLayout()
        hdr.setSpacing(6)

        dot = QLabel("◈")
        dot.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        dot.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(dot)

        title_lbl = QLabel("CORE MATRIX - MEMORY & ACTIONS PLATFORM")
        title_lbl.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        title_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent; letter-spacing: 1px;")
        hdr.addWidget(title_lbl)

        hdr.addStretch()

        self._count_lbl = QLabel("[ READY ]")
        self._count_lbl.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        self._count_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        hdr.addWidget(self._count_lbl)

        self._ref_btn = QPushButton("")
        self._ref_btn.setIcon(get_uicon("refresh", color=C.PRI, size=13))
        self._ref_btn.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        self._ref_btn.setFixedSize(22, 18)
        self._ref_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ref_btn.setToolTip("Refresh data")
        self._ref_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 23, 68, 0.12); color: {C.TEXT_DIM};
                border: 1px solid rgba(255, 23, 68, 0.35); border-radius: 2px;
            }}
            QPushButton:hover {{ color: #ffffff; background: rgba(255, 23, 68, 0.35); border-color: {C.PRI}; }}
        """)
        self._ref_btn.clicked.connect(self.load_data)
        hdr.addWidget(self._ref_btn)

        self._min_btn = QPushButton(" MIN")
        self._min_btn.setIcon(get_uicon("minus", color=C.PRI, size=11))
        self._min_btn.setFont(QFont("Montserrat", 7))
        self._min_btn.setFixedHeight(18)
        self._min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._min_btn.setToolTip("Minimize platform display")
        self._min_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 23, 68, 0.12); color: {C.TEXT_DIM};
                border: 1px solid rgba(255, 23, 68, 0.35); border-radius: 2px; padding: 0 5px;
            }}
            QPushButton:hover {{ color: #ffffff; background: rgba(255, 23, 68, 0.35); border-color: {C.PRI}; }}
        """)
        self._min_btn.clicked.connect(self.toggle_collapse)
        hdr.addWidget(self._min_btn)

        close_btn = QPushButton(" DISMISS")
        close_btn.setIcon(get_uicon("cross", color=C.TEXT_DIM, size=11))
        close_btn.setFont(QFont("Montserrat", 7))
        close_btn.setFixedHeight(18)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 23, 68, 0.12); color: {C.TEXT_DIM};
                border: 1px solid rgba(255, 23, 68, 0.35); border-radius: 2px; padding: 0 5px;
            }}
            QPushButton:hover {{ color: #ffffff; background: rgba(255, 23, 68, 0.35); border-color: {C.PRI}; }}
        """)
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(close_btn)

        self._main_lay.addLayout(hdr)

        # ── Body container (hidden when collapsed) ───────────────────────────
        self._body_widget = QWidget()
        self._body_widget.setStyleSheet("background: transparent;")
        b_lay = QVBoxLayout(self._body_widget)
        b_lay.setContentsMargins(0, 0, 0, 0)
        b_lay.setSpacing(8)

        # ── Top Tab Switcher ────────────────────────────────────────────────
        top_tabs = QHBoxLayout()
        top_tabs.setSpacing(8)

        self._btn_tab_mem = QPushButton(" MEMORY MATRIX")
        self._btn_tab_mem.setIcon(get_uicon("database", color=C.PRI, size=14))
        self._btn_tab_mem.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        self._btn_tab_mem.setFixedHeight(26)
        self._btn_tab_mem.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_tab_mem.clicked.connect(lambda: self._switch_tab("memory"))
        top_tabs.addWidget(self._btn_tab_mem, stretch=1)

        self._btn_tab_act = QPushButton(" ACTION REGISTRY & PERMISSIONS")
        self._btn_tab_act.setIcon(get_uicon("shield", color=C.PRI, size=14))
        self._btn_tab_act.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        self._btn_tab_act.setFixedHeight(26)
        self._btn_tab_act.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_tab_act.clicked.connect(lambda: self._switch_tab("actions"))
        top_tabs.addWidget(self._btn_tab_act, stretch=1)

        b_lay.addLayout(top_tabs)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};")
        b_lay.addWidget(sep)

        # ── Stacked Pages ───────────────────────────────────────────────────
        self._stack = QStackedWidget()
        self._stack.setStyleSheet("background: transparent;")

        # Page 0: Memory Platform
        self._mem_page = QWidget()
        self._mem_page.setStyleSheet("background: transparent;")
        m_page_lay = QVBoxLayout(self._mem_page)
        m_page_lay.setContentsMargins(0, 0, 0, 0)
        m_page_lay.setSpacing(8)

        # Memory Search and Category Filters
        m_filter_lay = QVBoxLayout()
        m_filter_lay.setSpacing(6)

        self._mem_search = QLineEdit()
        self._mem_search.setPlaceholderText("Search memory (e.g. name, preferences, project, exam)...")
        self._mem_search.setFont(QFont("Montserrat", 8))
        self._mem_search.setStyleSheet(f"""
            QLineEdit {{
                background: {C.DARK}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
            }}
            QLineEdit:focus {{ border-color: {C.PRI}; }}
        """)
        self._mem_search.textChanged.connect(self.load_memory)
        m_filter_lay.addWidget(self._mem_search)

        m_cats_lay = QHBoxLayout()
        m_cats_lay.setSpacing(4)
        self._cat_btns = {}
        for c in ("ALL", "IDENTITY", "PREFERENCES", "PROJECTS", "RELATIONSHIPS", "WISHES", "NOTES"):
            btn = QPushButton(c)
            btn.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
            btn.setFixedHeight(20)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, cat=c.lower(): self._set_category(cat))
            m_cats_lay.addWidget(btn)
            self._cat_btns[c.lower()] = btn
        m_filter_lay.addLayout(m_cats_lay)
        m_page_lay.addLayout(m_filter_lay)

        # Memory Cards Scroll Area
        self._mem_scroll = QScrollArea()
        self._mem_scroll.setWidgetResizable(True)
        self._mem_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._mem_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._mem_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._mem_scroll.setStyleSheet(f"""
            QScrollArea {{
                background: transparent;
                border: 1px solid {C.BORDER};
                border-radius: 4px;
            }}
            QScrollBar:vertical, QScrollBar:horizontal {{
                background: transparent; width: 0px; height: 0px; border: none;
            }}
            QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
                background: transparent; width: 0px; height: 0px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                width: 0; height: 0; border: none;
            }}
        """)
        self._mem_cards_widget = QWidget()
        self._mem_cards_widget.setStyleSheet("background: transparent;")
        self._mem_cards_lay = QVBoxLayout(self._mem_cards_widget)
        self._mem_cards_lay.setContentsMargins(6, 6, 6, 6)
        self._mem_cards_lay.setSpacing(6)
        self._mem_cards_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._mem_scroll.setWidget(self._mem_cards_widget)
        m_page_lay.addWidget(self._mem_scroll, stretch=1)

        # Memory Quick Add Bar
        add_frame = QFrame()
        add_frame.setStyleSheet(f"""
            QFrame {{
                background: rgba(18, 4, 8, 220);
                border: 1px solid rgba(255, 23, 68, 0.3);
                border-radius: 4px;
                padding: 4px;
            }}
        """)
        add_lay = QHBoxLayout(add_frame)
        add_lay.setContentsMargins(4, 2, 4, 2)
        add_lay.setSpacing(6)

        self._add_cat_combo = QComboBox()
        self._add_cat_combo.addItems(["notes", "preferences", "projects", "relationships", "wishes", "identity"])
        self._add_cat_combo.setFont(QFont("Montserrat", 8))
        self._add_cat_combo.setFixedWidth(115)
        self._add_cat_combo.setStyleSheet(f"""
            QComboBox {{
                background: {C.DARK}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 2px 4px;
            }}
            QComboBox QAbstractItemView {{
                background: #0d0205; color: #ffffff; selection-background-color: {C.PRI};
            }}
        """)
        add_lay.addWidget(self._add_cat_combo)

        self._add_key_in = QLineEdit()
        self._add_key_in.setPlaceholderText("key (e.g. favorite_ide)...")
        self._add_key_in.setFont(QFont("Montserrat", 8))
        self._add_key_in.setStyleSheet(f"""
            QLineEdit {{
                background: {C.DARK}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 6px;
            }}
        """)
        add_lay.addWidget(self._add_key_in, stretch=2)

        self._add_val_in = QLineEdit()
        self._add_val_in.setPlaceholderText("value (e.g. Antigravity IDE)...")
        self._add_val_in.setFont(QFont("Montserrat", 8))
        self._add_val_in.setStyleSheet(f"""
            QLineEdit {{
                background: {C.DARK}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 6px;
            }}
        """)
        self._add_key_in.returnPressed.connect(self._on_add_memory)
        self._add_val_in.returnPressed.connect(self._on_add_memory)
        add_lay.addWidget(self._add_val_in, stretch=3)

        self._add_mem_btn = QPushButton("+ REMEMBER")
        self._add_mem_btn.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        self._add_mem_btn.setFixedHeight(26)
        self._add_mem_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_mem_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 23, 68, 0.25); color: #ffffff;
                border: 1px solid {C.PRI}; border-radius: 3px; padding: 0 8px;
            }}
            QPushButton:hover {{ background: rgba(255, 23, 68, 0.55); }}
        """)
        self._add_mem_btn.clicked.connect(self._on_add_memory)
        add_lay.addWidget(self._add_mem_btn)

        m_page_lay.addWidget(add_frame)
        self._stack.addWidget(self._mem_page)

        # Page 1: Action Registry Platform
        self._act_page = QWidget()
        self._act_page.setStyleSheet("background: transparent;")
        a_page_lay = QVBoxLayout(self._act_page)
        a_page_lay.setContentsMargins(0, 0, 0, 0)
        a_page_lay.setSpacing(8)

        # Action Filters
        a_filter_lay = QVBoxLayout()
        a_filter_lay.setSpacing(6)

        self._act_search = QLineEdit()
        self._act_search.setPlaceholderText("Filter actions by name, keyword, or tool...")
        self._act_search.setFont(QFont("Montserrat", 8))
        self._act_search.setStyleSheet(f"""
            QLineEdit {{
                background: {C.DARK}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
            }}
            QLineEdit:focus {{ border-color: {C.PRI}; }}
        """)
        self._act_search.textChanged.connect(self.load_actions)
        a_filter_lay.addWidget(self._act_search)

        a_risk_lay = QHBoxLayout()
        a_risk_lay.setSpacing(4)
        self._risk_btns = {}
        for r in ("ALL", "IMMEDIATE", "CONFIRMATION", "HIGH_IMPACT", "FORBIDDEN"):
            btn = QPushButton(r.replace("_", " "))
            btn.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
            btn.setFixedHeight(20)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, risk=r.lower(): self._set_risk(risk))
            a_risk_lay.addWidget(btn)
            self._risk_btns[r.lower()] = btn
        a_filter_lay.addLayout(a_risk_lay)
        a_page_lay.addLayout(a_filter_lay)

        # Action Cards Scroll Area
        self._act_scroll = QScrollArea()
        self._act_scroll.setWidgetResizable(True)
        self._act_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._act_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._act_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._act_scroll.setStyleSheet(f"""
            QScrollArea {{
                background: transparent;
                border: 1px solid {C.BORDER};
                border-radius: 4px;
            }}
            QScrollBar:vertical, QScrollBar:horizontal {{
                background: transparent; width: 0px; height: 0px; border: none;
            }}
            QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
                background: transparent; width: 0px; height: 0px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                width: 0; height: 0; border: none;
            }}
        """)
        self._act_cards_widget = QWidget()
        self._act_cards_widget.setStyleSheet("background: transparent;")
        self._act_cards_lay = QVBoxLayout(self._act_cards_widget)
        self._act_cards_lay.setContentsMargins(6, 6, 6, 6)
        self._act_cards_lay.setSpacing(6)
        self._act_cards_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._act_scroll.setWidget(self._act_cards_widget)
        a_page_lay.addWidget(self._act_scroll, stretch=1)

        self._stack.addWidget(self._act_page)

        b_lay.addWidget(self._stack, stretch=1)
        self._main_lay.addWidget(self._body_widget, stretch=1)

        self._switch_tab("memory")

    def _switch_tab(self, tab: str):
        self._active_tab = tab.lower()
        if self._active_tab == "actions":
            self._stack.setCurrentIndex(1)
            self._btn_tab_act.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(255, 23, 68, 0.4); color: #ffffff;
                    border: 1px solid {C.PRI}; border-radius: 3px;
                }}
            """)
            self._btn_tab_mem.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(255, 23, 68, 0.1); color: {C.TEXT_DIM};
                    border: 1px solid rgba(255, 23, 68, 0.25); border-radius: 3px;
                }}
                QPushButton:hover {{ color: #ffffff; background: rgba(255, 23, 68, 0.25); }}
            """)
            self.load_actions()
        else:
            self._stack.setCurrentIndex(0)
            self._btn_tab_mem.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(255, 23, 68, 0.4); color: #ffffff;
                    border: 1px solid {C.PRI}; border-radius: 3px;
                }}
            """)
            self._btn_tab_act.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(255, 23, 68, 0.1); color: {C.TEXT_DIM};
                    border: 1px solid rgba(255, 23, 68, 0.25); border-radius: 3px;
                }}
                QPushButton:hover {{ color: #ffffff; background: rgba(255, 23, 68, 0.25); }}
            """)
            self.load_memory()

    def _set_category(self, cat: str):
        self._active_category = cat.lower()
        self._update_category_buttons()
        self.load_memory()

    def _update_category_buttons(self):
        for c_name, btn in self._cat_btns.items():
            if c_name == self._active_category:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: rgba(255, 23, 68, 0.35); color: #ffffff;
                        border: 1px solid {C.PRI}; border-radius: 2px; padding: 0 4px;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: rgba(255, 23, 68, 0.08); color: {C.TEXT_DIM};
                        border: 1px solid rgba(255, 23, 68, 0.25); border-radius: 2px; padding: 0 4px;
                    }}
                    QPushButton:hover {{ color: #ffffff; background: rgba(255, 23, 68, 0.25); }}
                """)

    def _set_risk(self, risk: str):
        self._active_risk = risk.lower()
        self._update_risk_buttons()
        self.load_actions()

    def _update_risk_buttons(self):
        for r_name, btn in self._risk_btns.items():
            if r_name == self._active_risk:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: rgba(255, 23, 68, 0.35); color: #ffffff;
                        border: 1px solid {C.PRI}; border-radius: 2px; padding: 0 4px;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: rgba(255, 23, 68, 0.08); color: {C.TEXT_DIM};
                        border: 1px solid rgba(255, 23, 68, 0.25); border-radius: 2px; padding: 0 4px;
                    }}
                    QPushButton:hover {{ color: #ffffff; background: rgba(255, 23, 68, 0.25); }}
                """)

    def load_data(self):
        if self._active_tab == "actions":
            self.load_actions()
        else:
            self.load_memory()

    def load_memory(self):
        from memory.memory_manager import all_entries_for_ui

        # Clear existing cards
        while self._mem_cards_lay.count():
            item = self._mem_cards_lay.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

        self._update_category_buttons()
        entries = all_entries_for_ui()
        search_q = self._mem_search.text().strip().lower()
        cat_filter = self._active_category.lower()

        displayed = 0
        for e in entries:
            cat = str(e.get("category", "notes")).lower()
            key = str(e.get("key", ""))
            val = str(e.get("value", ""))
            upd = str(e.get("updated", ""))

            if cat_filter != "all" and cat != cat_filter:
                continue

            if search_q:
                hay = f"{cat} {key} {val}".lower()
                if search_q not in hay:
                    continue

            card = self._create_memory_card(cat, key, val, upd)
            self._mem_cards_lay.addWidget(card)
            displayed += 1

        self._count_lbl.setText(f"[ {displayed} MEMORY ENTRIES ]")
        if displayed == 0:
            empty = QLabel("No memory items found matching the filter.")
            empty.setFont(QFont("Montserrat", 9))
            empty.setStyleSheet(f"color: {C.TEXT_DIM}; padding: 16px;")
            self._mem_cards_lay.addWidget(empty)

    def _create_memory_card(self, cat: str, key: str, val: str, updated: str) -> QFrame:
        card = QFrame()
        card.setStyleSheet(f"""
            QFrame {{
                background: rgba(20, 5, 10, 210);
                border: 1px solid rgba(255, 23, 68, 0.25);
                border-radius: 4px;
                padding: 6px;
            }}
            QFrame:hover {{
                border-color: rgba(255, 23, 68, 0.6);
            }}
        """)
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(8, 6, 8, 6)
        c_lay.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        cat_badge = QLabel(f"[{cat.upper()}]")
        cat_badge.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        cat_badge.setStyleSheet("color: #ff5252; background: transparent; border: none;")
        top_row.addWidget(cat_badge)

        k_lbl = QLabel(key)
        k_lbl.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        k_lbl.setStyleSheet("color: #ffffff; background: transparent; border: none;")
        top_row.addWidget(k_lbl)

        if updated:
            u_lbl = QLabel(f"({updated})")
            u_lbl.setFont(QFont("Montserrat", 7))
            u_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
            top_row.addWidget(u_lbl)

        top_row.addStretch()

        edit_btn = QPushButton("EDIT")
        edit_btn.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        edit_btn.setFixedHeight(18)
        edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        edit_btn.setStyleSheet("""
            QPushButton {
                background: rgba(0, 230, 118, 0.15); color: #00e676;
                border: 1px solid rgba(0, 230, 118, 0.4); border-radius: 2px; padding: 0 5px;
            }
            QPushButton:hover { background: rgba(0, 230, 118, 0.45); color: #ffffff; }
        """)
        edit_btn.clicked.connect(lambda _, c=cat, k=key, v=val: self._on_edit_memory(c, k, v))
        top_row.addWidget(edit_btn)

        del_btn = QPushButton("")
        del_btn.setIcon(get_uicon("cross", color=C.TEXT_DIM, size=11))
        del_btn.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        del_btn.setFixedSize(18, 18)
        del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        del_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(255, 23, 68, 0.12); color: {C.TEXT_DIM};
                border: 1px solid rgba(255, 23, 68, 0.35); border-radius: 2px;
            }}
            QPushButton:hover {{ color: #ffffff; background: rgba(255, 23, 68, 0.45); border-color: {C.PRI}; }}
        """)
        del_btn.clicked.connect(lambda _, c=cat, k=key: self._on_forget_memory(c, k))
        top_row.addWidget(del_btn)

        c_lay.addLayout(top_row)

        v_lbl = QLabel(val)
        v_lbl.setFont(QFont("Montserrat", 8))
        v_lbl.setStyleSheet("color: #e0e0e0; background: transparent; border: none;")
        v_lbl.setWordWrap(True)
        c_lay.addWidget(v_lbl)

        return card

    def _on_edit_memory(self, cat: str, key: str, cur_val: str):
        from memory.memory_manager import remember

        new_val, ok = QInputDialog.getText(
            self, "Edit Memory Entry", f"Update memory for [{cat.upper()}] {key}:", text=cur_val
        )
        if ok and new_val.strip():
            remember(key, new_val.strip(), cat)
            if self._main_win and hasattr(self._main_win, "write_log"):
                self._main_win.write_log(f"SYS: Updated memory '{key}'.")
            self.load_memory()

    def _on_forget_memory(self, cat: str, key: str):
        from memory.memory_manager import forget

        forget(key, cat)
        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log(f"SYS: Forgotten memory '{key}'.")
        self.load_memory()

    def _on_add_memory(self):
        cat = self._add_cat_combo.currentText().strip().lower()
        key = self._add_key_in.text().strip().replace(" ", "_").lower()
        val = self._add_val_in.text().strip()

        if not key:
            self._add_key_in.setPlaceholderText("Specify key name!")
            return
        if not val:
            self._add_val_in.setPlaceholderText("Specify value!")
            return

        from memory.memory_manager import remember

        remember(key, val, cat)
        self._add_key_in.clear()
        self._add_val_in.clear()
        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log(f"SYS: Remembered {cat}/{key}.")
        self.load_memory()

    def load_actions(self):
        from pathlib import Path
        from core.action_loader import discover_actions
        from core.permissions import ActionPermissionManager, ActionRiskLevel

        while self._act_cards_lay.count():
            item = self._act_cards_lay.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

        self._update_risk_buttons()

        try:
            registry = discover_actions(Path("actions"))
            actions_dict = registry._actions if hasattr(registry, "_actions") else {}
        except Exception:
            actions_dict = {}

        try:
            from core.plugin_loader import discover_plugins

            p_reg = discover_plugins()
            plugins_dict = p_reg._plugins if hasattr(p_reg, "_plugins") else {}
        except Exception:
            plugins_dict = {}

        search_q = self._act_search.text().strip().lower()
        risk_filter = self._active_risk.lower()

        all_actions = []
        for name, rec in actions_dict.items():
            all_actions.append((name, rec.description, rec.parameters, rec.file, "Builtin Action"))
        for name, prec in plugins_dict.items():
            all_actions.append((name, prec.description, prec.parameters, prec.file, "Plugin"))

        all_actions.sort(key=lambda x: x[0])

        displayed = 0
        for name, desc, params, src_file, kind in all_actions:
            risk = ActionPermissionManager.get_risk_level(name)
            risk_val = risk.value.lower()

            if risk_filter != "all" and risk_filter not in risk_val:
                continue

            if search_q:
                hay = f"{name} {desc} {src_file} {kind} {risk_val}".lower()
                if search_q not in hay:
                    continue

            card = self._create_action_card(name, desc, params, src_file, kind, risk)
            self._act_cards_lay.addWidget(card)
            displayed += 1

        self._count_lbl.setText(f"[ {displayed} ACTIONS & PLUGINS ]")
        if displayed == 0:
            empty = QLabel("No actions matching the active filter.")
            empty.setFont(QFont("Montserrat", 9))
            empty.setStyleSheet(f"color: {C.TEXT_DIM}; padding: 16px;")
            self._act_cards_lay.addWidget(empty)

    def _create_action_card(self, name: str, desc: str, params: dict, src_file: str, kind: str, risk) -> QFrame:
        from core.permissions import ActionRiskLevel

        card = QFrame()
        card.setStyleSheet(f"""
            QFrame {{
                background: rgba(20, 5, 10, 210);
                border: 1px solid rgba(255, 23, 68, 0.25);
                border-radius: 4px;
                padding: 6px;
            }}
            QFrame:hover {{
                border-color: rgba(255, 23, 68, 0.6);
            }}
        """)
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(8, 6, 8, 6)
        c_lay.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        name_lbl = QLabel(name)
        name_lbl.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        name_lbl.setStyleSheet("color: #ff5252; background: transparent; border: none;")
        top_row.addWidget(name_lbl)

        # Risk badge
        if risk == ActionRiskLevel.IMMEDIATE:
            r_text, r_color, r_bg = "⚡ LEVEL 1: IMMEDIATE", "#00e676", "rgba(0, 230, 118, 0.15)"
        elif risk == ActionRiskLevel.CONFIRMATION_REQUIRED:
            r_text, r_color, r_bg = "🛡️ LEVEL 2: CONFIRMATION", "#ffd600", "rgba(255, 214, 0, 0.15)"
        elif risk == ActionRiskLevel.HIGH_IMPACT:
            r_text, r_color, r_bg = "⚠️ LEVEL 3: HIGH IMPACT", "#ff6d00", "rgba(255, 109, 0, 0.18)"
        else:
            r_text, r_color, r_bg = "⛔ FORBIDDEN", "#d50000", "rgba(213, 0, 0, 0.22)"

        risk_badge = QLabel(r_text)
        risk_badge.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        risk_badge.setStyleSheet(f"color: {r_color}; background: {r_bg}; border-radius: 2px; padding: 2px 5px;")
        top_row.addWidget(risk_badge)

        top_row.addStretch()

        src_lbl = QLabel(f"{kind} ({src_file or 'core'})")
        src_lbl.setFont(QFont("Montserrat", 7))
        src_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        top_row.addWidget(src_lbl)

        c_lay.addLayout(top_row)

        d_lbl = QLabel(desc or "No description provided.")
        d_lbl.setFont(QFont("Montserrat", 8))
        d_lbl.setStyleSheet("color: #d0d0d0; background: transparent; border: none;")
        d_lbl.setWordWrap(True)
        c_lay.addWidget(d_lbl)

        # Parameters summary
        props = (params or {}).get("properties", {})
        req = (params or {}).get("required", [])
        if props:
            param_list = [f"{p}{'*' if p in req else ''}" for p in props.keys()]
            p_summary = f"params: {', '.join(param_list)}"
        else:
            p_summary = "params: none"

        p_lbl = QLabel(p_summary)
        p_lbl.setFont(QFont("Montserrat", 7))
        p_lbl.setStyleSheet("color: #80cbc4; background: transparent; border: none;")
        c_lay.addWidget(p_lbl)

        return card

    def popup(self, tab: str = "memory"):
        self._collapsed = False
        self._body_widget.show()
        screen = QApplication.primaryScreen().availableGeometry()
        h = getattr(self, "_normal_h", min(740, screen.height() - 100))
        self.setFixedHeight(h)
        self._min_btn.setText("MIN")
        self._min_btn.setIcon(get_uicon("minus", color=C.PRI, size=11))
        self._switch_tab(tab or "memory")
        if self._main_win and hasattr(self._main_win, "_memory_actions_dock_minimized_to_bar"):
            self._main_win._memory_actions_dock_minimized_to_bar = False
            if hasattr(self._main_win, "_update_dots_overlay"):
                self._main_win._update_dots_overlay()
        self.show()
        self.raise_()

    def minimize_to_dock(self):
        self._collapsed = True
        self._body_widget.hide()
        self.setFixedHeight(46)
        self._min_btn.setText(" RESTORE")
        self._min_btn.setIcon(get_uicon("restore", color=C.PRI, size=11))
        self._min_btn.setToolTip("Restore platform display")
        self.hide()
        if self._main_win:
            self._main_win._memory_actions_dock_minimized_to_bar = True
            if hasattr(self._main_win, "_update_dots_overlay"):
                self._main_win._update_dots_overlay()
            if hasattr(self._main_win, "write_log"):
                self._main_win.write_log("SYS: Memory & Actions platform minimized to left dock.")

    def restore_from_dock(self):
        self._collapsed = False
        self._body_widget.show()
        screen = QApplication.primaryScreen().availableGeometry()
        h = getattr(self, "_normal_h", min(740, screen.height() - 100))
        self.setFixedHeight(h)
        self._min_btn.setText(" MIN")
        self._min_btn.setIcon(get_uicon("minus", color=C.PRI, size=11))
        self._min_btn.setToolTip("Minimize platform display")
        if self._main_win:
            self._main_win._memory_actions_dock_minimized_to_bar = False
            if hasattr(self._main_win, "_update_dots_overlay"):
                self._main_win._update_dots_overlay()
        self.show()
        self.raise_()
        self.activateWindow()
        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log("SYS: Memory & Actions platform restored.")

    def toggle_collapse(self):
        if self.isVisible():
            self.minimize_to_dock()
        else:
            self.restore_from_dock()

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

    def eventFilter(self, watched, event):
        if watched == getattr(self, "_outer", None):
            if self._filter_child_mouse_event(watched, event):
                return True
        return super().eventFilter(watched, event)


class TasksDisplayWindow(_FramelessWindowResizeMixin, QWidget):
    """
    Minimalist floating To-Do panel for JARVIS.

    Preserves all existing features, data handling, function names, and signals
    (add, complete, reopen, delete with undo toast, filter, search, refresh,
    minimize, dismiss, and voice-command integration).
    """

    def __init__(self, main_win: "MainWindow" = None, parent=None):
        super().__init__(parent)
        self._main_win = main_win
        self.setWindowTitle("JARVIS Google Tasks To-Do Matrix")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(460, 480)
        self._init_frameless_resize()

        self._active_scope = "all"
        self._search_query = ""
        self._completed_expanded = False
        self._collapsed = False
        self._cached_pending_count = 0
        self._cached_completed_count = 0
        self._selected_priority = "normal"
        self._pending_delete_id: str | None = None
        self._pending_delete_title: str = ""
        self._delete_timer = QTimer(self)
        self._delete_timer.setSingleShot(True)
        self._delete_timer.timeout.connect(self._commit_pending_delete)

        screen = QApplication.primaryScreen().availableGeometry()
        w = min(600, max(500, screen.width() // 3))
        h = min(740, screen.height() - 80)
        self._normal_h = h
        x = max(screen.left() + 30, screen.center().x() - w // 2)
        y = screen.top() + (screen.height() - h) // 2
        self.setGeometry(x, y, w, h)

        self._build_ui()
        self.load_tasks()

    def _build_ui(self):
        from gui._todo_widgets import TODO_THEME

        self._outer = QFrame(self)
        self._outer.setObjectName("TasksOuter")
        self._outer.setStyleSheet(f"""
            QFrame#TasksOuter {{
                background: {TODO_THEME['bg']};
                border: 1px solid {TODO_THEME['border']};
                border-radius: 12px;
            }}
        """)
        self._outer.setMouseTracking(True)
        self._outer.installEventFilter(self)
        v_outer = QVBoxLayout(self)
        v_outer.setContentsMargins(0, 0, 0, 0)
        v_outer.addWidget(self._outer)

        self._main_lay = QVBoxLayout(self._outer)
        self._main_lay.setContentsMargins(16, 16, 16, 16)
        self._main_lay.setSpacing(12)

        # ── 1. Header (single row) ──────────────────────────────────────────
        hdr = QHBoxLayout()
        hdr.setSpacing(10)

        title_lbl = QLabel("To-Do")
        t_font = QFont(TODO_THEME["font_family"], 14, QFont.Weight.DemiBold)
        t_font.setPixelSize(19)
        title_lbl.setFont(t_font)
        title_lbl.setStyleSheet(f"color: {TODO_THEME['text_primary']}; background: transparent;")
        hdr.addWidget(title_lbl)

        self._count_lbl = QLabel("0 pending · 0 done")
        c_font = QFont(TODO_THEME["mono_family"], 9)
        c_font.setPixelSize(13)
        self._count_lbl.setFont(c_font)
        self._count_lbl.setStyleSheet(f"color: {TODO_THEME['text_muted']}; background: transparent;")
        hdr.addWidget(self._count_lbl)

        hdr.addStretch()

        ghost_btn_qss = f"""
            QPushButton {{
                background: transparent;
                border: none;
                border-radius: 8px;
            }}
            QPushButton:hover {{
                background: {TODO_THEME['surface_raised']};
            }}
        """

        self._ref_btn = QPushButton("")
        self._ref_btn.setIcon(get_uicon("refresh", color=TODO_THEME["text_secondary"], size=15))
        self._ref_btn.setFixedSize(32, 32)
        self._ref_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ref_btn.setToolTip("Refresh tasks")
        self._ref_btn.setStyleSheet(ghost_btn_qss)
        self._ref_btn.clicked.connect(self.load_tasks)
        hdr.addWidget(self._ref_btn)

        self._min_btn = QPushButton("")
        self._min_btn.setIcon(get_uicon("minus", color=TODO_THEME["text_secondary"], size=15))
        self._min_btn.setFixedSize(32, 32)
        self._min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._min_btn.setToolTip("Minimize to-do list")
        self._min_btn.setStyleSheet(ghost_btn_qss)
        self._min_btn.clicked.connect(self.toggle_collapse)
        hdr.addWidget(self._min_btn)

        close_btn = QPushButton("")
        close_btn.setIcon(get_uicon("cross", color=TODO_THEME["text_secondary"], size=14))
        close_btn.setFixedSize(32, 32)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("Dismiss")
        close_btn.setStyleSheet(ghost_btn_qss)
        close_btn.clicked.connect(self.dismiss)
        hdr.addWidget(close_btn)

        self._main_lay.addLayout(hdr)

        # ── Body container ──────────────────────────────────────────────────
        self._body_widget = QWidget()
        self._body_widget.setStyleSheet("background: transparent;")
        b_lay = QVBoxLayout(self._body_widget)
        b_lay.setContentsMargins(0, 0, 0, 0)
        b_lay.setSpacing(12)

        # ── 2. Add Task ─────────────────────────────────────────────────────
        add_col = QVBoxLayout()
        add_col.setContentsMargins(0, 0, 0, 0)
        add_col.setSpacing(8)

        input_row = QHBoxLayout()
        input_row.setSpacing(8)

        self._in_title = QLineEdit()
        self._in_title.setPlaceholderText("Add a task...")
        in_font = QFont(TODO_THEME["font_family"], 11)
        in_font.setPixelSize(15)
        self._in_title.setFont(in_font)
        self._in_title.setFixedHeight(40)
        self._in_title.setStyleSheet(f"""
            QLineEdit {{
                background: {TODO_THEME['surface']};
                color: {TODO_THEME['text_primary']};
                border: 1px solid {TODO_THEME['border']};
                border-radius: 10px;
                padding: 0 14px;
            }}
            QLineEdit:focus {{
                border: 1px solid {TODO_THEME['focus_border']};
            }}
        """)
        self._in_title.returnPressed.connect(self._on_quick_add)
        self._in_title.textChanged.connect(self._sync_add_options_visibility)
        self._in_title.installEventFilter(self)
        input_row.addWidget(self._in_title, stretch=1)

        self._quick_plus_btn = QPushButton("+")
        p_font = QFont(TODO_THEME["font_family"], 14, QFont.Weight.DemiBold)
        p_font.setPixelSize(18)
        self._quick_plus_btn.setFont(p_font)
        self._quick_plus_btn.setFixedSize(40, 40)
        self._quick_plus_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._quick_plus_btn.setToolTip("Add task")
        self._quick_plus_btn.setStyleSheet(f"""
            QPushButton {{
                background: {TODO_THEME['surface']};
                color: {TODO_THEME['text_primary']};
                border: 1px solid {TODO_THEME['border']};
                border-radius: 10px;
            }}
            QPushButton:hover {{
                background: {TODO_THEME['surface_raised']};
                border-color: {TODO_THEME['accent']};
            }}
        """)
        self._quick_plus_btn.clicked.connect(self._on_quick_add)
        input_row.addWidget(self._quick_plus_btn)
        add_col.addLayout(input_row)

        # Collapsible options row
        self._add_options_widget = QWidget()
        self._add_options_widget.setStyleSheet("background: transparent;")
        self._add_options_widget.setMaximumHeight(0)
        self._add_options_widget.setVisible(False)
        opt_lay = QHBoxLayout(self._add_options_widget)
        opt_lay.setContentsMargins(0, 0, 0, 0)
        opt_lay.setSpacing(8)

        self._in_due = QLineEdit()
        self._in_due.setPlaceholderText("Due (e.g. today 5pm, Friday)")
        due_font = QFont(TODO_THEME["font_family"], 9)
        due_font.setPixelSize(13)
        self._in_due.setFont(due_font)
        self._in_due.setFixedHeight(32)
        self._in_due.setStyleSheet(f"""
            QLineEdit {{
                background: {TODO_THEME['surface']};
                color: {TODO_THEME['text_primary']};
                border: 1px solid {TODO_THEME['border']};
                border-radius: 8px;
                padding: 0 10px;
            }}
            QLineEdit:focus {{
                border: 1px solid {TODO_THEME['focus_border']};
            }}
        """)
        self._in_due.returnPressed.connect(self._on_quick_add)
        opt_lay.addWidget(self._in_due, stretch=1)

        # Priority dot-chips: Low, Med, High
        self._prio_chips: dict[str, QPushButton] = {}
        for key, label, color in (
            ("low", "Low", TODO_THEME["priority_low"]),
            ("normal", "Med", TODO_THEME["priority_medium"]),
            ("high", "High", TODO_THEME["priority_high"]),
        ):
            chip = QPushButton(f"● {label}")
            cf = QFont(TODO_THEME["font_family"], 9)
            cf.setPixelSize(13)
            chip.setFont(cf)
            chip.setFixedHeight(32)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _, k=key: self._set_priority(k))
            opt_lay.addWidget(chip)
            self._prio_chips[key] = chip
        self._update_priority_chips()

        self._add_btn = QPushButton("Add")
        af = QFont(TODO_THEME["font_family"], 9, QFont.Weight.DemiBold)
        af.setPixelSize(13)
        self._add_btn.setFont(af)
        self._add_btn.setFixedHeight(32)
        self._add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._add_btn.setStyleSheet(f"""
            QPushButton {{
                background: {TODO_THEME['accent']};
                color: {TODO_THEME['text_primary']};
                border: none;
                border-radius: 8px;
                padding: 0 14px;
            }}
            QPushButton:hover {{
                background: {TODO_THEME['accent_hover']};
            }}
        """)
        self._add_btn.clicked.connect(self._on_quick_add)
        opt_lay.addWidget(self._add_btn)

        add_col.addWidget(self._add_options_widget)
        b_lay.addLayout(add_col)

        self._options_anim = QPropertyAnimation(self._add_options_widget, b"maximumHeight", self)
        self._options_anim.setDuration(150)
        self._options_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        # ── 3. Filters & Expandable Search ──────────────────────────────────
        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(6)

        seg_wrap = QFrame()
        seg_wrap.setFixedHeight(32)
        seg_wrap.setStyleSheet(f"""
            QFrame {{
                background: {TODO_THEME['surface']};
                border: 1px solid {TODO_THEME['border']};
                border-radius: 10px;
            }}
        """)
        seg_lay = QHBoxLayout(seg_wrap)
        seg_lay.setContentsMargins(3, 3, 3, 3)
        seg_lay.setSpacing(2)

        self._tab_btns: dict[str, QPushButton] = {}
        for scope_key, label in (("all", "All"), ("today", "Today"), ("upcoming", "Upcoming"), ("high", "High")):
            btn = QPushButton(label)
            bf = QFont(TODO_THEME["font_family"], 9)
            bf.setPixelSize(13)
            btn.setFont(bf)
            btn.setFixedHeight(26)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, s=scope_key: self._set_scope(s))
            seg_lay.addWidget(btn)
            self._tab_btns[scope_key] = btn

        filter_bar.addWidget(seg_wrap)
        filter_bar.addStretch()

        self._search_in = QLineEdit()
        self._search_in.setPlaceholderText("Search...")
        sf = QFont(TODO_THEME["font_family"], 9)
        sf.setPixelSize(13)
        self._search_in.setFont(sf)
        self._search_in.setFixedHeight(32)
        self._search_in.setMaximumWidth(0)
        self._search_in.setVisible(False)
        self._search_in.setStyleSheet(f"""
            QLineEdit {{
                background: {TODO_THEME['surface']};
                color: {TODO_THEME['text_primary']};
                border: 1px solid {TODO_THEME['border']};
                border-radius: 8px;
                padding: 0 10px;
            }}
            QLineEdit:focus {{
                border: 1px solid {TODO_THEME['focus_border']};
            }}
        """)
        self._search_in.textChanged.connect(self._on_search_changed)
        self._search_in.installEventFilter(self)
        filter_bar.addWidget(self._search_in)

        self._search_btn = QPushButton("")
        self._search_btn.setIcon(get_uicon("search", color=TODO_THEME["text_secondary"], size=14))
        self._search_btn.setFixedSize(32, 32)
        self._search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._search_btn.setToolTip("Search tasks")
        self._search_btn.setStyleSheet(ghost_btn_qss)
        self._search_btn.clicked.connect(self._toggle_search)
        filter_bar.addWidget(self._search_btn)

        self._search_anim = QPropertyAnimation(self._search_in, b"maximumWidth", self)
        self._search_anim.setDuration(150)
        self._search_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        b_lay.addLayout(filter_bar)

        # ── 4. Task List Scroll Area (no wrapper box) ───────────────────────
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(f"""
            QScrollArea {{
                background: transparent;
                border: none;
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 5px;
                margin: 2px 0;
            }}
            QScrollBar::handle:vertical {{
                background: {TODO_THEME['text_muted']};
                border-radius: 2px;
                min-height: 24px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
        """)

        self._container = QWidget()
        self._container.setStyleSheet("background: transparent;")
        self._cards_lay = QVBoxLayout(self._container)
        self._cards_lay.setContentsMargins(0, 0, 4, 0)
        self._cards_lay.setSpacing(12)

        # Pending section label
        self._pending_hdr_lbl = QLabel("PENDING 0")
        pf = QFont(TODO_THEME["font_family"], 9, QFont.Weight.DemiBold)
        pf.setPixelSize(12)
        self._pending_hdr_lbl.setFont(pf)
        self._pending_hdr_lbl.setStyleSheet(
            f"color: {TODO_THEME['text_muted']}; letter-spacing: 1.2px; background: transparent;"
        )
        self._cards_lay.addWidget(self._pending_hdr_lbl)

        self._pending_lay = QVBoxLayout()
        self._pending_lay.setSpacing(12)
        self._cards_lay.addLayout(self._pending_lay)

        # ── 5. Completed section (collapsed by default, text header) ────────
        self._completed_toggle_btn = QPushButton("▸ Completed 0")
        cf_hdr = QFont(TODO_THEME["font_family"], 9, QFont.Weight.DemiBold)
        cf_hdr.setPixelSize(13)
        self._completed_toggle_btn.setFont(cf_hdr)
        self._completed_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._completed_toggle_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {TODO_THEME['text_muted']};
                border: none;
                text-align: left;
                padding: 4px 0;
            }}
            QPushButton:hover {{
                color: {TODO_THEME['text_secondary']};
            }}
        """)
        self._completed_toggle_btn.clicked.connect(self._toggle_completed)
        self._cards_lay.addWidget(self._completed_toggle_btn)

        self._completed_widget = QWidget()
        self._completed_widget.setStyleSheet("background: transparent;")
        self._completed_lay = QVBoxLayout(self._completed_widget)
        self._completed_lay.setContentsMargins(0, 0, 0, 0)
        self._completed_lay.setSpacing(12)
        self._completed_widget.setVisible(self._completed_expanded)
        self._cards_lay.addWidget(self._completed_widget)

        self._cards_lay.addStretch()
        self._scroll.setWidget(self._container)
        b_lay.addWidget(self._scroll, stretch=1)

        # ── Undo Toast ──────────────────────────────────────────────────────
        self._toast = QFrame()
        self._toast.setVisible(False)
        self._toast.setStyleSheet(f"""
            QFrame {{
                background: {TODO_THEME['surface_raised']};
                border: 1px solid {TODO_THEME['border']};
                border-radius: 10px;
            }}
        """)
        t_lay = QHBoxLayout(self._toast)
        t_lay.setContentsMargins(12, 8, 12, 8)
        t_lay.setSpacing(10)

        self._toast_lbl = QLabel("Task deleted")
        tf = QFont(TODO_THEME["font_family"], 9)
        tf.setPixelSize(13)
        self._toast_lbl.setFont(tf)
        self._toast_lbl.setStyleSheet(f"color: {TODO_THEME['text_primary']}; background: transparent; border: none;")
        t_lay.addWidget(self._toast_lbl)
        t_lay.addStretch()

        undo_btn = QPushButton("Undo")
        uf = QFont(TODO_THEME["font_family"], 9, QFont.Weight.DemiBold)
        uf.setPixelSize(13)
        undo_btn.setFont(uf)
        undo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        undo_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {TODO_THEME['accent']};
                border: none;
            }}
            QPushButton:hover {{
                color: {TODO_THEME['accent_hover']};
            }}
        """)
        undo_btn.clicked.connect(self._undo_delete)
        t_lay.addWidget(undo_btn)
        b_lay.addWidget(self._toast)

        self._main_lay.addWidget(self._body_widget, stretch=1)
        self._update_tab_styles()

    def _set_priority(self, key: str):
        self._selected_priority = key
        self._update_priority_chips()

    def _update_priority_chips(self):
        from gui._todo_widgets import TODO_THEME

        colors = {
            "low": TODO_THEME["priority_low"],
            "normal": TODO_THEME["priority_medium"],
            "high": TODO_THEME["priority_high"],
        }
        for key, chip in self._prio_chips.items():
            active = key == self._selected_priority
            col = colors[key]
            if active:
                chip.setStyleSheet(f"""
                    QPushButton {{
                        background: {TODO_THEME['surface_raised']};
                        color: {col};
                        border: 1px solid {col};
                        border-radius: 8px;
                        padding: 0 8px;
                    }}
                """)
            else:
                chip.setStyleSheet(f"""
                    QPushButton {{
                        background: transparent;
                        color: {TODO_THEME['text_muted']};
                        border: 1px solid {TODO_THEME['border']};
                        border-radius: 8px;
                        padding: 0 8px;
                    }}
                    QPushButton:hover {{
                        color: {TODO_THEME['text_secondary']};
                    }}
                """)

    def _sync_add_options_visibility(self):
        should_show = self._in_title.hasFocus() or bool(self._in_title.text().strip()) or self._in_due.hasFocus()
        if should_show and not self._add_options_widget.isVisible():
            self._add_options_widget.setVisible(True)
            self._options_anim.stop()
            self._options_anim.setStartValue(0)
            self._options_anim.setEndValue(36)
            self._options_anim.start()
        elif not should_show and self._add_options_widget.isVisible():
            self._options_anim.stop()
            self._options_anim.setStartValue(self._add_options_widget.height())
            self._options_anim.setEndValue(0)
            self._options_anim.finished.connect(self._hide_options_if_zero)
            self._options_anim.start()

    def _hide_options_if_zero(self):
        if self._add_options_widget.maximumHeight() == 0:
            self._add_options_widget.setVisible(False)
        try:
            self._options_anim.finished.disconnect(self._hide_options_if_zero)
        except Exception:
            pass

    def _toggle_search(self):
        if not self._search_in.isVisible():
            self._search_in.setVisible(True)
            self._search_anim.stop()
            self._search_anim.setStartValue(0)
            self._search_anim.setEndValue(180)
            self._search_anim.start()
            self._search_in.setFocus()
        else:
            self._search_in.clear()
            self._search_anim.stop()
            self._search_anim.setStartValue(self._search_in.width())
            self._search_anim.setEndValue(0)
            self._search_anim.finished.connect(self._hide_search_if_zero)
            self._search_anim.start()

    def _hide_search_if_zero(self):
        if self._search_in.maximumWidth() == 0:
            self._search_in.setVisible(False)
        try:
            self._search_anim.finished.disconnect(self._hide_search_if_zero)
        except Exception:
            pass

    def _set_scope(self, scope: str):
        self._active_scope = scope
        self.load_tasks()

    def _on_search_changed(self, text: str):
        self._search_query = text.strip().lower()
        self.load_tasks()

    def _toggle_completed(self):
        self._completed_expanded = not self._completed_expanded
        self._completed_widget.setVisible(self._completed_expanded)
        arrow = "▾" if self._completed_expanded else "▸"
        self._completed_toggle_btn.setText(f"{arrow} Completed {self._cached_completed_count}")

    def _update_tab_styles(self, counts: dict[str, int] | None = None):
        from gui._todo_widgets import TODO_THEME

        labels = {"all": "All", "today": "Today", "upcoming": "Upcoming", "high": "High"}
        for scope, btn in self._tab_btns.items():
            cnt_str = f" {counts[scope]}" if counts and scope in counts else ""
            btn.setText(f"{labels[scope]}{cnt_str}")
            if scope == self._active_scope:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: {TODO_THEME['accent_tint']};
                        color: {TODO_THEME['accent']};
                        border: none;
                        border-radius: 7px;
                        padding: 0 10px;
                        font-weight: 600;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: transparent;
                        color: {TODO_THEME['text_muted']};
                        border: none;
                        border-radius: 7px;
                        padding: 0 10px;
                    }}
                    QPushButton:hover {{
                        color: {TODO_THEME['text_secondary']};
                    }}
                """)

    def load_tasks(self):
        """Read tasks from memory/productivity.json and render separate Pending & Completed lists."""
        while self._pending_lay.count():
            item = self._pending_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        while self._completed_lay.count():
            item = self._completed_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        from datetime import datetime
        from plugins._productivity import get_store
        from gui._todo_widgets import TODO_THEME

        store = get_store()
        data = store.load()
        raw_tasks = data.get("tasks", {})
        task_list = [
            t for t in raw_tasks.values()
            if not (self._pending_delete_id and t.get("id") == self._pending_delete_id)
        ]

        now = datetime.now()
        today_date = now.date()

        # Compute scope counts across all non-completed tasks
        scope_counts = {"all": 0, "today": 0, "upcoming": 0, "high": 0}
        for t in task_list:
            if t.get("status", "pending") in ("done", "completed"):
                continue
            scope_counts["all"] += 1
            due_iso = t.get("due")
            due_dt = None
            if due_iso:
                try:
                    due_dt = datetime.fromisoformat(due_iso)
                except Exception:
                    pass
            if due_dt and due_dt.date() == today_date:
                scope_counts["today"] += 1
            if not due_dt or due_dt >= now:
                scope_counts["upcoming"] += 1
            if (t.get("priority") or "normal").lower() == "high":
                scope_counts["high"] += 1

        self._update_tab_styles(scope_counts)

        pending_items = []
        completed_items = []

        for t in task_list:
            status = t.get("status", "pending")
            title = t.get("title", "")
            notes = t.get("notes", "")

            if self._search_query:
                q = self._search_query
                if q not in title.lower() and q not in notes.lower():
                    continue

            due_iso = t.get("due")
            due_dt = None
            if due_iso:
                try:
                    due_dt = datetime.fromisoformat(due_iso)
                except Exception:
                    pass

            priority = (t.get("priority") or "normal").lower()

            if self._active_scope == "today":
                if due_dt and due_dt.date() != today_date:
                    continue
                elif not due_dt and status != "done":
                    continue
            elif self._active_scope == "upcoming":
                if due_dt and due_dt < now and status != "done":
                    continue
            elif self._active_scope == "high":
                if priority != "high":
                    continue

            if status in ("done", "completed"):
                completed_items.append(t)
            else:
                pending_items.append(t)

        def _pending_sort_key(t):
            d_iso = t.get("due")
            p_rank = {"high": 0, "normal": 1, "low": 2}.get((t.get("priority") or "normal").lower(), 1)
            if d_iso:
                try:
                    return (0, datetime.fromisoformat(d_iso), p_rank)
                except Exception:
                    pass
            return (1, datetime.max, p_rank)

        def _completed_sort_key(t):
            c_iso = t.get("completed_at") or t.get("updated_at") or ""
            try:
                return datetime.fromisoformat(c_iso)
            except Exception:
                return datetime.min

        pending_items.sort(key=_pending_sort_key)
        completed_items.sort(key=_completed_sort_key, reverse=True)

        self._cached_pending_count = len(pending_items)
        self._cached_completed_count = len(completed_items)
        self._count_lbl.setText(f"{len(pending_items)} pending · {len(completed_items)} done")
        self._pending_hdr_lbl.setText(f"PENDING {len(pending_items)}")
        arrow = "▾" if self._completed_expanded else "▸"
        self._completed_toggle_btn.setText(f"{arrow} Completed {len(completed_items)}")

        if not pending_items:
            empty_wrap = QWidget()
            empty_wrap.setStyleSheet("background: transparent;")
            ew_lay = QVBoxLayout(empty_wrap)
            ew_lay.setContentsMargins(0, 24, 0, 24)
            ew_lay.setSpacing(6)
            ew_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

            icon_lbl = QLabel("✓")
            ic_f = QFont(TODO_THEME["font_family"], 16)
            ic_f.setPixelSize(22)
            icon_lbl.setFont(ic_f)
            icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            icon_lbl.setStyleSheet(f"color: {TODO_THEME['text_muted']}; background: transparent;")
            ew_lay.addWidget(icon_lbl)

            empty_msg = (
                "Nothing pending. Add a task above."
                if self._active_scope == "all" and not self._search_query
                else "No matching tasks."
            )
            empty_lbl = QLabel(empty_msg)
            ef = QFont(TODO_THEME["font_family"], 10)
            ef.setPixelSize(13)
            empty_lbl.setFont(ef)
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setStyleSheet(f"color: {TODO_THEME['text_muted']}; background: transparent;")
            ew_lay.addWidget(empty_lbl)

            self._pending_lay.addWidget(empty_wrap)
        else:
            for t in pending_items:
                self._pending_lay.addWidget(self._create_task_card(t, is_pending=True))

        self._completed_toggle_btn.setVisible(bool(completed_items))
        for t in completed_items:
            self._completed_lay.addWidget(self._create_task_card(t, is_pending=False))

    def _create_task_card(self, task: dict, is_pending: bool) -> QFrame:
        from datetime import datetime
        from gui._todo_widgets import _TodoTaskCard

        task_id = task.get("id", "")
        title = task.get("title", "Untitled Task")
        notes = task.get("notes", "")
        priority = (task.get("priority") or "normal").lower()

        due_text = ""
        due_tone = "muted"
        due_iso = task.get("due")
        if due_iso:
            try:
                due_dt = datetime.fromisoformat(due_iso)
                now = datetime.now()
                if is_pending and due_dt < now:
                    due_tone = "overdue"
                    due_text = f"Overdue · {due_dt.strftime('%b %d, %I:%M %p').lstrip('0')}"
                elif due_dt.date() == now.date():
                    due_tone = "today"
                    due_text = f"Today, {due_dt.strftime('%I:%M %p').lstrip('0')}"
                else:
                    due_tone = "muted"
                    due_text = due_dt.strftime("%b %d, %I:%M %p").lstrip("0")
            except Exception:
                due_text = str(due_iso)

        done_text = ""
        if not is_pending:
            comp_iso = task.get("completed_at")
            if comp_iso:
                try:
                    c_dt = datetime.fromisoformat(comp_iso)
                    done_text = f"Done {c_dt.strftime('%b %d, %I:%M %p').lstrip('0')}"
                except Exception:
                    done_text = "Done"
            else:
                done_text = "Done"

        card = _TodoTaskCard(
            task_id=task_id,
            title=title,
            is_pending=is_pending,
            due_text=due_text,
            due_tone=due_tone,
            priority=priority,
            notes=notes,
            done_text=done_text,
            parent=self._container,
        )
        card.toggled.connect(self._on_card_toggled)
        card.deleted.connect(self._on_delete)
        return card

    def _on_card_toggled(self, task_id: str, task_title: str, was_pending: bool):
        if was_pending:
            self._on_complete(task_id, task_title)
        else:
            self._on_reopen(task_id, task_title)

    def _on_complete(self, task_id: str, task_title: str):
        """Mark task completed via productivity plugin."""
        from plugins._productivity import get_store, complete_task
        store = get_store()
        complete_task(store, {"task_id": task_id, "title": task_title})
        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log(f"SYS: Task completed — '{task_title}'.")
        self.load_tasks()

    def _on_reopen(self, task_id: str, task_title: str):
        """Reopen a completed task to pending status."""
        from plugins._productivity import get_store
        store = get_store()
        data = store.load()
        tasks = data.get("tasks", {})
        if task_id in tasks:
            tasks[task_id]["status"] = "pending"
            tasks[task_id]["completed_at"] = None
            store.save_and_verify(data)
            if self._main_win and hasattr(self._main_win, "write_log"):
                self._main_win.write_log(f"SYS: Task reopened — '{task_title}'.")
        self.load_tasks()

    def _on_delete(self, task_id: str, task_title: str):
        """Stage task deletion with confirm-undo toast."""
        if self._pending_delete_id:
            self._commit_pending_delete()
        self._pending_delete_id = task_id
        self._pending_delete_title = task_title
        self._toast_lbl.setText(f"Task deleted · {task_title[:28]}")
        self._toast.setVisible(True)
        self._delete_timer.start(4000)
        self.load_tasks()

    def _undo_delete(self):
        self._delete_timer.stop()
        self._pending_delete_id = None
        self._pending_delete_title = ""
        self._toast.setVisible(False)
        self.load_tasks()

    def _commit_pending_delete(self):
        if not self._pending_delete_id:
            self._toast.setVisible(False)
            return
        task_id = self._pending_delete_id
        task_title = self._pending_delete_title
        self._pending_delete_id = None
        self._pending_delete_title = ""
        self._toast.setVisible(False)

        from plugins._productivity import get_store, delete_task
        store = get_store()
        delete_task(store, {"task_id": task_id, "title": task_title})
        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log(f"SYS: Task deleted — '{task_title}'.")
        self.load_tasks()

    def _on_quick_add(self):
        """Create new task from quick-add inputs."""
        title = self._in_title.text().strip()
        if not title:
            return

        due = self._in_due.text().strip() or None
        priority = self._selected_priority

        from plugins._productivity import get_store, add_task
        store = get_store()
        add_task(store, {
            "title": title,
            "due": due,
            "priority": priority,
            "scope": "once",
        })

        self._in_title.clear()
        self._in_due.clear()
        self._sync_add_options_visibility()
        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log(f"SYS: Task added — '{title}'.")
        self.load_tasks()

    def popup(self, scope: str = "all"):
        self._active_scope = (scope or "all").lower()
        self._collapsed = False
        if hasattr(self, "_body_widget"):
            self._body_widget.setVisible(True)
        self.resize(self.width(), self._normal_h)
        if self._main_win and hasattr(self._main_win, "restore_dock_card"):
            self._main_win.restore_dock_card("tasks")
        self.load_tasks()
        self.show()
        self.raise_()
        self.activateWindow()

    def minimize_to_dock(self):
        self.hide()
        if self._main_win and hasattr(self._main_win, "minimize_to_dock"):
            self._main_win.minimize_to_dock(
                "tasks",
                "Tasks",
                f"{self._cached_pending_count} pending",
                self.restore_from_dock,
            )

    def restore_from_dock(self):
        if self._main_win and hasattr(self._main_win, "restore_dock_card"):
            self._main_win.restore_dock_card("tasks")
        self._collapsed = False
        if hasattr(self, "_body_widget"):
            self._body_widget.setVisible(True)
        self.resize(self.width(), self._normal_h)
        self.load_tasks()
        self.show()
        self.raise_()
        self.activateWindow()

    def dismiss(self):
        self._commit_pending_delete()
        self.hide()
        if self._main_win and hasattr(self._main_win, "restore_dock_card"):
            self._main_win.restore_dock_card("tasks")
        if self._main_win and hasattr(self._main_win, "write_log"):
            self._main_win.write_log("SYS: To-Do Matrix dismissed.")

    def toggle_collapse(self):
        self.minimize_to_dock()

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

    def eventFilter(self, watched, event):
        from PyQt6.QtCore import QEvent
        if watched in (getattr(self, "_in_title", None), getattr(self, "_in_due", None)):
            if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
                QTimer.singleShot(0, self._sync_add_options_visibility)
        if watched == getattr(self, "_search_in", None) and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._toggle_search()
                return True
        if watched == getattr(self, "_outer", None):
            if self._filter_child_mouse_event(watched, event):
                return True
        return super().eventFilter(watched, event)


TodoListDisplayWindow = TasksDisplayWindow


class JarvisDisplayWindow(_FramelessWindowResizeMixin, QWidget):
    closed = pyqtSignal(int)
    minimized_requested = pyqtSignal(int)
    _img_data_sig = pyqtSignal(bytes)

    def __init__(self, display_id: int, name: str, content_type: str, source, title: str = "", parent=None):
        super().__init__(parent)
        self.display_id = display_id
        self.display_name = (name or f"DISPLAY {display_id}").replace("//", "-").strip()
        self.content_type = (content_type or "image").lower()
        parsed_task = source if isinstance(source, dict) else None
        if parsed_task is None and self.content_type in ("task", "progress", "plan"):
            raw_s = str(source or "").strip()
            if raw_s.startswith("{") and raw_s.endswith("}"):
                try:
                    obj = json.loads(raw_s)
                    if isinstance(obj, dict):
                        parsed_task = obj
                except Exception:
                    try:
                        import ast

                        obj = ast.literal_eval(raw_s)
                        if isinstance(obj, dict):
                            parsed_task = obj
                    except Exception:
                        pass
            if parsed_task is None and raw_s:
                parsed_task = {
                    "folder": title or "TASK_PLAN",
                    "request": raw_s,
                    "status": "planning",
                    "phases": ["planning", "executing", "done"],
                    "steps": [(0.0, raw_s)],
                    "files": {},
                }

        if parsed_task is not None:
            self._task_data = parsed_task
            self.source = str(parsed_task.get("path") or parsed_task.get("folder") or "")
            self.title_text = (title or f"TASK: {parsed_task.get('folder') or 'PROGRESS'}").replace("//", "-").strip()
        else:
            self.source = str(source or "")
            self.title_text = (
                (
                    title
                    or (
                        Path(self.source).name
                        if (self.source and os.path.exists(self.source))
                        else (self.source[:36] if self.source else "MEDIA")
                    )
                )
                .replace("//", "-")
                .strip()
            )

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Window
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        scr = QApplication.primaryScreen()
        avail = scr.availableGeometry() if scr else QRect(0, 0, 1280, 720)
        if self.content_type == "text":
            init_w = min(avail.width() - 36, max(540, min(920, int(round(avail.width() * 0.56)))))
            init_h = min(avail.height() - 48, max(420, min(740, int(round(avail.height() * 0.64)))))
        else:
            init_w = min(avail.width() - 36, 680)
            init_h = min(avail.height() - 48, 500)
        self.resize(init_w, init_h)
        self.setMinimumSize(320, 240)
        self._init_frameless_resize()
        self._normal_geom = None
        self._is_maximized_disp = False
        self._maximizable = self.content_type == "text"

        self._outer = QWidget(self)
        self._outer.setObjectName("DisplayOuter")
        self._outer.setStyleSheet(f"""
            QWidget#DisplayOuter {{
                background: rgba(10, 3, 10, 245);
                border: 1px solid {C.PRI};
                border-radius: 6px;
            }}
        """)
        self._outer.setMouseTracking(True)
        self._outer.installEventFilter(self)

        main_v = QVBoxLayout(self)
        main_v.setContentsMargins(0, 0, 0, 0)
        main_v.addWidget(self._outer)

        v = QVBoxLayout(self._outer)
        v.setContentsMargins(10, 8, 10, 10)
        v.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 2, 0)
        hdr.setSpacing(8)

        display_tag = f"{self.display_name} - {self.title_text.upper()}".replace("//", "-")
        tag_lbl = QLabel(display_tag)
        tag_lbl.setFont(keena_font(8, bold=True, spacing=1.2))
        tag_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(tag_lbl)
        hdr.addStretch()

        self._min_btn = QPushButton("MIN")
        self._min_btn.setFont(keena_font(7, bold=True))
        self._min_btn.setFixedSize(32, 20)
        self._min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._min_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(24, 4, 8, 220);
                color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER};
                border-radius: 3px;
            }}
            QPushButton:hover {{
                border-color: {C.PRI};
                color: #ffffff;
            }}
        """)
        self._min_btn.clicked.connect(self._on_min_btn_clicked)
        hdr.addWidget(self._min_btn)

        self._max_btn = QPushButton("MAX")
        self._max_btn.setFont(keena_font(7, bold=True))
        self._max_btn.setFixedSize(32, 20)
        self._max_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._max_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(24, 4, 8, 220);
                color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER};
                border-radius: 3px;
            }}
            QPushButton:hover {{
                border-color: {C.PRI};
                color: #ffffff;
            }}
        """)
        self._max_btn.clicked.connect(self.maximize_window)
        self._max_btn.setVisible(self._maximizable)
        hdr.addWidget(self._max_btn)

        close_btn = QPushButton("")
        close_btn.setIcon(get_uicon("cross", color="#ff5252", size=11))
        close_btn.setFont(keena_font(8, bold=True))
        close_btn.setFixedSize(22, 20)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: rgba(35, 6, 10, 210);
                color: #ff5252;
                border: 1px solid rgba(255, 23, 68, 0.4);
                border-radius: 3px;
            }}
            QPushButton:hover {{
                background: rgba(255, 23, 68, 0.45);
                border-color: #ff1744;
                color: #ffffff;
            }}
        """)
        close_btn.clicked.connect(self.close)
        hdr.addWidget(close_btn)
        v.addLayout(hdr)

        self._content_cont = QWidget()
        self._content_cont.setStyleSheet("background: #020003; border-radius: 4px;")
        cont_lay = QVBoxLayout(self._content_cont)
        cont_lay.setContentsMargins(4, 4, 4, 4)

        if self.content_type == "video" and HAVE_VIDEO:
            self._setup_video(cont_lay)
        elif self.content_type == "text":
            self._setup_text(cont_lay)
        elif self.content_type in ("task", "progress", "plan"):
            self._setup_task(cont_lay)
        else:
            self._setup_image(cont_lay)

        v.addWidget(self._content_cont, stretch=1)

    def _setup_task(self, lay: QVBoxLayout):
        self.resize(720, 560)
        self.setMinimumSize(480, 360)

        self._goal_box = QWidget()
        self._goal_box.setStyleSheet(f"""
            QWidget {{
                background: rgba(18, 4, 6, 235);
                border: 1px solid rgba(255, 23, 68, 0.4);
                border-radius: 6px;
            }}
        """)
        g_lay = QVBoxLayout(self._goal_box)
        g_lay.setContentsMargins(10, 8, 10, 8)
        g_lay.setSpacing(4)

        self._lbl_goal_title = QLabel("◈ TASK OBJECTIVE & ROADMAP")
        self._lbl_goal_title.setFont(keena_font(9, bold=True))
        self._lbl_goal_title.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none;")
        g_lay.addWidget(self._lbl_goal_title)

        self._lbl_goal_req = QLabel()
        self._lbl_goal_req.setFont(QFont("Montserrat", 9))
        self._lbl_goal_req.setWordWrap(True)
        self._lbl_goal_req.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        g_lay.addWidget(self._lbl_goal_req)

        self._lbl_goal_meta = QLabel()
        self._lbl_goal_meta.setFont(keena_font(8, bold=True))
        self._lbl_goal_meta.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        g_lay.addWidget(self._lbl_goal_meta)

        lay.addWidget(self._goal_box)

        self._phase_box = QWidget()
        self._phase_box.setStyleSheet("background: transparent; border: none;")
        p_lay = QVBoxLayout(self._phase_box)
        p_lay.setContentsMargins(4, 2, 4, 2)
        p_lay.setSpacing(4)

        self._lbl_phases = QLabel()
        self._lbl_phases.setFont(keena_font(8, bold=True))
        self._lbl_phases.setStyleSheet("background: transparent; border: none;")
        p_lay.addWidget(self._lbl_phases)

        self._task_pbar = QProgressBar()
        self._task_pbar.setFixedHeight(12)
        self._task_pbar.setRange(0, 100)
        self._task_pbar.setValue(0)
        self._task_pbar.setStyleSheet(f"""
            QProgressBar {{
                background: rgba(20, 5, 20, 220);
                border: 1px solid rgba(255, 23, 68, 0.4);
                border-radius: 6px;
                text-align: center;
                color: #ffffff;
                font-family: 'Montserrat';
                font-size: 9px;
                font-weight: bold;
            }}
            QProgressBar::chunk {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {C.PRI}, stop:1.0 #ff5252);
                border-radius: 5px;
            }}
        """)
        p_lay.addWidget(self._task_pbar)
        lay.addWidget(self._phase_box)

        self._files_lbl = QLabel("◈ FILES GENERATED & MODIFIED")
        self._files_lbl.setFont(keena_font(8, bold=True))
        self._files_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none; margin-top: 2px;")
        lay.addWidget(self._files_lbl)

        self._task_files_edit = QTextEdit()
        self._task_files_edit.setReadOnly(True)
        self._task_files_edit.setFixedHeight(95)
        self._task_files_edit.setFrameShape(QFrame.Shape.NoFrame)
        self._task_files_edit.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._task_files_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._task_files_edit.setStyleSheet(f"""
            QTextEdit {{
                background: rgba(10, 2, 4, 220);
                color: {C.TEXT};
                border: 1px solid rgba(255, 23, 68, 0.3);
                border-radius: 4px;
                padding: 6px;
                font-family: 'Montserrat';
                font-size: 9px;
            }}
        """)
        lay.addWidget(self._task_files_edit)

        self._logs_lbl = QLabel("◈ LIVE EXECUTION CONSOLE & STEPS")
        self._logs_lbl.setFont(keena_font(8, bold=True))
        self._logs_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none; margin-top: 2px;")
        lay.addWidget(self._logs_lbl)

        self._steps_scroll = QScrollArea()
        self._steps_scroll.setWidgetResizable(True)
        self._steps_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._steps_scroll.setStyleSheet("""
            QScrollArea {
                background: rgba(6, 1, 2, 240);
                border: 1px solid rgba(255, 23, 68, 0.3);
                border-radius: 6px;
            }
        """)
        self._steps_container = QWidget()
        self._steps_container.setStyleSheet("background: transparent; border: none;")
        self._steps_lay = QVBoxLayout(self._steps_container)
        self._steps_lay.setContentsMargins(10, 8, 10, 8)
        self._steps_lay.setSpacing(6)
        self._steps_lay.addStretch()
        self._steps_scroll.setWidget(self._steps_container)
        lay.addWidget(self._steps_scroll, stretch=1)

        act_bar = QHBoxLayout()
        act_bar.setContentsMargins(0, 4, 0, 0)
        act_bar.setSpacing(8)

        def _act_btn(txt, tip):
            b = QPushButton(txt)
            b.setFont(keena_font(8, bold=True))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            b.setStyleSheet(f"""
                QPushButton {{
                    background: rgba(28, 4, 8, 220);
                    color: {C.TEXT};
                    border: 1px solid {C.PRI};
                    border-radius: 4px;
                    padding: 5px 10px;
                }}
                QPushButton:hover {{
                    background: rgba(255, 23, 68, 0.3);
                    border-color: #ff1744;
                    color: #ffffff;
                }}
            """)
            return b

        self._btn_open_folder = _act_btn("📂 OPEN FOLDER", "Open project directory in Windows Explorer")
        self._btn_open_folder.clicked.connect(self._on_action_open_folder)
        act_bar.addWidget(self._btn_open_folder)

        self._btn_run_project = _act_btn("▶ RUN PROJECT", "Run the project entry script and view execution output")
        self._btn_run_project.clicked.connect(self._on_action_run_project)
        act_bar.addWidget(self._btn_run_project)

        self._btn_copy_plan = _act_btn("📋 COPY PLAN", "Copy plan and task summary to clipboard")
        self._btn_copy_plan.clicked.connect(self._on_action_copy_plan)
        act_bar.addWidget(self._btn_copy_plan)

        act_bar.addStretch()

        self._btn_stop_task = _act_btn("⏹ STOP TASK", "Halt running task")
        self._btn_stop_task.clicked.connect(self._on_action_stop_task)
        act_bar.addWidget(self._btn_stop_task)

        lay.addLayout(act_bar)

        if hasattr(self, "_task_data") and self._task_data:
            self.update_task_data(self._task_data)

    def _on_action_open_folder(self):
        import subprocess

        path = getattr(self, "_task_path", "")
        if not path and hasattr(self, "_task_data") and isinstance(self._task_data, dict):
            path = self._task_data.get("path") or self._task_data.get("folder") or ""
        if path and os.path.exists(path):
            try:
                subprocess.Popen(f'explorer "{os.path.abspath(path)}"')
            except Exception:
                pass

    def _on_action_run_project(self):
        path = getattr(self, "_task_path", "")
        if not path and hasattr(self, "_task_data") and isinstance(self._task_data, dict):
            path = self._task_data.get("path") or ""
        if not path or not os.path.exists(path):
            return

        def _worker():
            import subprocess, sys

            entry = os.path.join(path, "main.py")
            cmd = [sys.executable, entry] if os.path.exists(entry) else [sys.executable, "-m", "unittest"]
            try:
                p = subprocess.Popen(cmd, cwd=path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                p.wait()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_action_copy_plan(self):
        txt_parts = []
        if hasattr(self, "_lbl_goal_req"):
            txt_parts.append(f"TASK OBJECTIVE:\n{self._lbl_goal_req.text()}\n")
        if hasattr(self, "_task_files_edit"):
            txt_parts.append(f"FILES:\n{self._task_files_edit.toPlainText()}\n")
        QApplication.clipboard().setText("\n".join(txt_parts))
        self._btn_copy_plan.setText("✓ COPIED!")
        QTimer.singleShot(1500, lambda: self._btn_copy_plan.setText("📋 COPY PLAN"))

    def _on_action_stop_task(self):
        self._task_stopped = True
        self._btn_stop_task.setEnabled(False)
        self._btn_stop_task.setText("STOPPED")
        task_id = ""
        if hasattr(self, "_task_data") and isinstance(self._task_data, dict):
            task_id = str(self._task_data.get("task_id") or "").strip()
        if task_id:
            try:
                from core.dispatcher import BackgroundWorkflowDispatcher
                BackgroundWorkflowDispatcher.get_instance().cancel_background_task(task_id)
            except Exception:
                pass

    def update_task_data(self, data: dict):
        self._task_data = data
        if not hasattr(self, "_task_pbar"):
            return

        status = str(data.get("status") or "planning").lower()
        request = str(data.get("request") or data.get("goal") or data.get("description") or "Task in progress...")
        folder = str(data.get("folder") or "Project")
        self._task_path = str(data.get("path") or "")
        model = str(data.get("model") or "Gemini")
        kind = str(data.get("kind") or "Task").capitalize()

        self._lbl_goal_title.setText(f"◈ TASK OBJECTIVE — {folder.upper()}")
        self._lbl_goal_req.setText(request)

        finished = data.get("finished")
        started = data.get("started", time.time())
        took = (finished or time.time()) - started
        st_color = "#00ffaa" if status == "done" else ("#ff1744" if status != "failed" else "#ff3366")
        self._lbl_goal_meta.setText(
            f"Kind: {kind}  │  Model: {model}  │  Status: <font color='{st_color}'>{status.upper()}</font>  │  Elapsed: {took:.1f}s"
        )

        phases = list(data.get("phases") or ["planning", "writing", "installing", "testing"])
        here = phases.index(status) if status in phases else (len(phases) if (status == "done" or finished) else -1)
        phase_html = []
        for i, ph in enumerate(phases):
            if i < here or status == "done":
                phase_html.append(f"<span style='color:#00ffaa;'>● {ph.upper()} ✓</span>")
            elif i == here:
                phase_html.append(f"<span style='color:#ff5252; font-weight:bold;'>▶ {ph.upper()}</span>")
            else:
                phase_html.append(f"<span style='color:{C.TEXT_DIM};'>○ {ph.upper()}</span>")
        if status == "done":
            phase_html.append("<span style='color:#00ffaa; font-weight:bold;'>✓ COMPLETE</span>")
        elif status == "failed":
            phase_html.append("<span style='color:#ff1744; font-weight:bold;'>✕ FAILED</span>")

        self._lbl_phases.setText(" &nbsp;➔&nbsp; ".join(phase_html))
        if status == "done":
            pct = 100
        elif here >= 0:
            pct = int(((here + 0.5) / max(1, len(phases))) * 100)
        else:
            pct = int(data.get("progress", 10))
        self._task_pbar.setValue(min(100, max(0, pct)))

        files = data.get("files") or {}
        if isinstance(files, dict):
            f_lines = []
            for fname, finfo in files.items():
                if isinstance(finfo, dict):
                    act = "NEW" if finfo.get("action") == "create" else "EDIT"
                    col = "#00ffaa" if act == "NEW" else "#ff1744"
                    desc = finfo.get("what", "")
                    f_lines.append(f"<b><font color='{col}'>[{act}]</font> {fname}</b> — {desc}")
                else:
                    f_lines.append(f"<b>{fname}</b>")
            self._task_files_edit.setHtml("<br>".join(f_lines) if f_lines else "<i>No files registered yet...</i>")
        elif isinstance(files, list):
            f_lines = [f"• {f}" for f in files]
            self._task_files_edit.setHtml("<br>".join(f_lines))

        steps = data.get("steps") or []
        while self._steps_lay.count() > 1:
            child = self._steps_lay.takeAt(0)
            if child.widget() is not None:
                child.widget().deleteLater()

        _ICON_MAP = {
            "DONE": ("✓", C.GREEN, C.TEXT_DIM, False),
            "RUNNING": ("⠿", C.PRI, C.WHITE, True),
            "WAITING_APPROVAL": ("◷", C.PRI, C.PRI, True),
            "FAILED": ("✕", C.RED, C.RED, True),
            "SKIPPED": ("—", C.TEXT_DIM, C.TEXT_DIM, False),
            "CANCELLED": ("—", C.TEXT_DIM, C.TEXT_DIM, False),
            "QUEUED": ("○", C.TEXT_DIM, C.TEXT, False),
            "PENDING": ("○", C.TEXT_DIM, C.TEXT, False),
        }

        for item in steps:
            t_val = None
            raw_msg = str(item)
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                t_val, raw_msg = item[0], str(item[1])

            st_tag = "QUEUED"
            label_text = raw_msg.strip()
            if label_text.startswith("[") and "]" in label_text:
                tag, rest = label_text[1:].split("]", 1)
                tag_upper = tag.strip().upper()
                if tag_upper in _ICON_MAP:
                    st_tag = tag_upper
                    label_text = rest.strip()

            icon_char, icon_col, text_col, is_bold = _ICON_MAP.get(st_tag, ("○", C.TEXT_DIM, C.TEXT, False))

            row = QWidget()
            row.setStyleSheet("background: transparent; border: none;")
            rlay = QHBoxLayout(row)
            rlay.setContentsMargins(2, 2, 2, 2)
            rlay.setSpacing(10)

            ico = QLabel(icon_char)
            ico.setFixedWidth(16)
            ico.setAlignment(Qt.AlignmentFlag.AlignCenter)
            ico.setStyleSheet(f"color: {icon_col}; font-size: 12px; font-weight: bold; background: transparent;")
            rlay.addWidget(ico)

            txt = QLabel(label_text)
            txt.setWordWrap(True)
            txt.setFont(keena_font(9, bold=is_bold))
            txt.setStyleSheet(f"color: {text_col}; background: transparent;")
            rlay.addWidget(txt, 1)

            if t_val is not None:
                ts = QLabel(f"{float(t_val):.1f}s")
                ts.setStyleSheet(f"color: {C.TEXT_DIM}; font-size: 8px; background: transparent;")
                rlay.addWidget(ts)

            self._steps_lay.insertWidget(self._steps_lay.count() - 1, row)

    def _setup_text(self, lay: QVBoxLayout):
        raw_text = self.source
        if isinstance(self.source, str) and os.path.exists(self.source) and os.path.isfile(self.source):
            try:
                with open(self.source, "r", encoding="utf-8", errors="replace") as f:
                    raw_text = f.read()
            except Exception:
                pass

        try:
            from gui.display_renderers import build_content_widget
            from ui.display_parse import sniff

            payload = sniff(
                str(raw_text or ""),
                title=getattr(self, "title_text", "") or getattr(self, "display_title", ""),
            )
            widget = build_content_widget(payload, self)
            lay.addWidget(widget, 1)
            return
        except Exception:
            pass

        self._text_edit = QTextEdit()
        self._text_edit.setReadOnly(True)
        self._text_edit.setFrameShape(QFrame.Shape.NoFrame)
        self._text_edit.setFont(QFont("Montserrat", 10))
        self._text_edit.setPlainText(str(raw_text or ""))
        lay.addWidget(self._text_edit)

    def _setup_image(self, lay: QVBoxLayout):
        self._img_data_sig.connect(self._on_image_bytes_loaded)
        self._img_lbl = QLabel()
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_lbl.setStyleSheet("background: transparent;")
        self._img_lbl.setText("FETCHING VISUAL FEED  -  INTEL ACTIVE...")
        self._img_lbl.setFont(keena_font(8, bold=True))
        lay.addWidget(self._img_lbl)
        self._load_image()

    def _load_image(self):
        if not self.source:
            self._img_lbl.setText("NO IMAGE SOURCE SPECIFIED")
            return
        if os.path.exists(self.source):
            px = QPixmap(self.source)
            if not px.isNull():
                self._original_pixmap = px
                self._update_scaled_image()
                return

        t = threading.Thread(target=self._fetch_image_thread, daemon=True)
        t.start()

    def _download_image_bytes(self, url: str, headers: dict, timeout: int = 5) -> bytes | None:
        try:
            import urllib.request

            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return resp.read()
        except Exception:
            pass
        return None

    def _search_image_fallback(self, query: str, headers: dict) -> bytes | None:
        try:
            from actions.web_search import _get_ddgs

            DDGS = _get_ddgs()
            with DDGS() as ddgs:
                for r in ddgs.images(query, max_results=3):
                    img_url = r.get("image")
                    if not img_url:
                        continue
                    data = self._download_image_bytes(img_url, headers, timeout=4)
                    if data:
                        return data
        except Exception:
            pass
        return None

    def _fetch_image_thread(self):
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
        }
        url = self.source
        if "upload.wikimedia.org" in url and "/thumb/" in url:
            m = re.match(r"(https?://upload\.wikimedia\.org/wikipedia/[^/]+)/thumb/([^/]+/[^/]+/[^/]+)/.*", url)
            if m:
                url = f"{m.group(1)}/{m.group(2)}"

        data = None
        if url.startswith(("http://", "https://")):
            data = self._download_image_bytes(url, headers, timeout=6)

        if not data:
            query = self.title_text or Path(self.source.split("?")[0]).stem.replace("_", " ")
            if query and not query.lower().startswith("display"):
                data = self._search_image_fallback(query, headers)

        self._img_data_sig.emit(data or b"")

    def _on_image_bytes_loaded(self, data: bytes):
        if data:
            px = QPixmap()
            px.loadFromData(data)
            if not px.isNull():
                self._original_pixmap = px
                self._update_scaled_image()
                return
        self._img_lbl.setText("IMAGE RETRIEVAL FAILED - RE-TRY WITH SEARCH")
        self._img_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; font-family: 'Montserrat';")

    def _update_scaled_image(self):
        if hasattr(self, "_original_pixmap") and not self._original_pixmap.isNull():
            w = max(100, self._content_cont.width() - 10)
            h = max(100, self._content_cont.height() - 10)
            scaled = self._original_pixmap.scaled(
                w, h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            self._img_lbl.setPixmap(scaled)

    def _setup_video(self, lay: QVBoxLayout):
        try:
            self._vid_player = QMediaPlayer(self)
            self._vid_audio = QAudioOutput(self)
            self._vid_player.setAudioOutput(self._vid_audio)
            self._vid_audio.setMuted(True)

            self._scene = QGraphicsScene(self)
            self._view = QGraphicsView(self._scene, self)
            self._view.setStyleSheet("background: #000000; border: none;")
            self._view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._vid_item = QGraphicsVideoItem()
            self._scene.addItem(self._vid_item)
            self._vid_player.setVideoOutput(self._vid_item)

            lay.addWidget(self._view, stretch=1)

            c_bar = QHBoxLayout()
            c_bar.setContentsMargins(4, 2, 4, 2)
            c_bar.setSpacing(6)

            self._play_btn = QPushButton("PAUSE")
            self._play_btn.setFont(keena_font(7, bold=True))
            self._play_btn.setFixedSize(48, 20)
            self._play_btn.setStyleSheet(
                f"background: rgba(24, 4, 8, 220); color: #fff; border: 1px solid {C.PRI}; border-radius: 3px;"
            )
            self._play_btn.clicked.connect(self._toggle_playback)
            c_bar.addWidget(self._play_btn)

            self._mute_btn = QPushButton("SOUND OFF")
            self._mute_btn.setFont(keena_font(7, bold=True))
            self._mute_btn.setFixedSize(68, 20)
            self._mute_btn.setStyleSheet(
                f"background: rgba(24, 4, 8, 220); color: #fff; border: 1px solid {C.PRI}; border-radius: 3px;"
            )
            self._mute_btn.clicked.connect(self._toggle_sound)
            c_bar.addWidget(self._mute_btn)
            c_bar.addStretch()

            lay.addLayout(c_bar)

            if os.path.exists(self.source):
                self._vid_player.setSource(QUrl.fromLocalFile(self.source))
            else:
                self._vid_player.setSource(QUrl(self.source))
            self._vid_player.play()
        except Exception:
            self._setup_image(lay)

    def _toggle_playback(self):
        if hasattr(self, "_vid_player"):
            if self._vid_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self._vid_player.pause()
                self._play_btn.setText("PLAY")
            else:
                self._vid_player.play()
                self._play_btn.setText("PAUSE")

    def _toggle_sound(self):
        if hasattr(self, "_vid_audio"):
            is_muted = not self._vid_audio.isMuted()
            self._vid_audio.setMuted(is_muted)
            self._mute_btn.setText("SOUND OFF" if is_muted else "SOUND ON")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "_original_pixmap"):
            QTimer.singleShot(0, self._update_scaled_image)
        if hasattr(self, "_view") and hasattr(self, "_vid_item"):
            w = self._view.width()
            h = self._view.height()
            self._scene.setSceneRect(0, 0, w, h)
            self._vid_item.setSize(QSizeF(w, h))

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
        if e.button() == Qt.MouseButton.LeftButton and e.position().toPoint().y() <= 38:
            self.maximize_window()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def eventFilter(self, watched, event):
        if watched == getattr(self, "_outer", None):
            if self._filter_child_mouse_event(watched, event):
                return True
        return super().eventFilter(watched, event)

    def set_maximizable(self, enabled: bool) -> None:
        self._maximizable = bool(enabled)
        if hasattr(self, "_max_btn"):
            self._max_btn.setVisible(self._maximizable)

    def maximize_window(self):
        if not getattr(self, "_maximizable", False):
            return
        scr = self.screen() or QApplication.primaryScreen()
        screen = scr.availableGeometry()
        if not getattr(self, "_is_maximized_disp", False):
            self._normal_geom = self.geometry()
            self._is_maximized_disp = True
            if hasattr(self, "_max_btn"):
                self._max_btn.setText("NORM")
                self._max_btn.setToolTip("Restore display to normal size")
            self.setGeometry(screen)
        else:
            self._is_maximized_disp = False
            if hasattr(self, "_max_btn"):
                self._max_btn.setText("MAX")
                self._max_btn.setToolTip("Maximize display")
            if getattr(self, "_normal_geom", None):
                self.setGeometry(self._normal_geom)
            else:
                self.resize(680, 500)
        self.show()
        self.raise_()
        self.activateWindow()
        if hasattr(self, "_original_pixmap"):
            QTimer.singleShot(0, self._update_scaled_image)

    def minimize_to_dock(self):
        self._on_min_btn_clicked()

    def restore_from_dock(self):
        self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def _on_min_btn_clicked(self):
        self.showMinimized()
        self.minimized_requested.emit(self.display_id)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            self.minimized_requested.emit(self.display_id)

    def closeEvent(self, e):
        if hasattr(self, "_vid_player"):
            try:
                self._vid_player.stop()
            except Exception:
                pass
        self.closed.emit(self.display_id)
        super().closeEvent(e)

