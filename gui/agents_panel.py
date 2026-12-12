"""PyQt6 Agents Tab widget (List, Detail, Template Picker, Custom Creator) for the expanded HUD."""

from __future__ import annotations

import threading
from typing import Any, Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from actions.small_agents import (
    create_agent_from_description,
    run_agent_now,
    set_agent_enabled,
)
from core.agents.manager import AgentManager, discover_registered_tools
from core.agents.runner import cancel_active_execution, get_active_execution
from core.agents.spec import AgentSpec, discover_agent_specs
from core.agents.state_store import AgentStateStore
from core.risk_tiers import RiskTier, get_action_tier
from gui.theme import C

_STATUS_ICON = {
    "done": "✓",
    "in_progress": "⠿",
    "pending": "○",
    "failed": "✗",
}

_TOOL_CATEGORIES: list[tuple[str, tuple[str, ...]]] = [
    ("FILESYSTEM & GIT", ("file_controller", "file_processor", "page_to_file", "version_control", "antigravity_files")),
    ("SHELL & CODE", ("sandboxed_shell", "code_helper", "leetcode_assistant", "dev_agent", "antigravity_terminal")),
    ("SEARCH & WEB", ("web_search", "deep_research", "browser_control", "observe_page", "weather_report", "flight_finder")),
    ("NOTES & MEMORY", ("notes_manager", "recall_memory", "save_memory", "list_tasks", "tasks", "reminder", "productivity")),
    ("COMMS & APPS", ("gmail_status", "gmail_tools", "whatsapp_tools", "whatsapp_reader", "telegram_manager", "spotify_control")),
    ("SYSTEM", ("computer_settings", "system_monitor", "system_status", "get_time", "get_date")),
]

_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "email_triage",
        "title": "Email Triage",
        "desc": "Monitors unread emails and summarizes urgent items without sending or deleting.",
        "tools": ["gmail_status"],
        "schedule": "every 30 minutes",
        "tier": "fast",
    },
    {
        "id": "daily_review",
        "title": "Daily Review",
        "desc": "Reviews tasks, reminders, and notes to prepare a concise daily summary.",
        "tools": ["list_tasks", "reminder", "notes_manager"],
        "schedule": "daily",
        "tier": "fast",
    },
    {
        "id": "system_watch",
        "title": "System Watch",
        "desc": "Checks system health and battery/resource status periodically.",
        "tools": ["computer_settings"],
        "schedule": "every 30 minutes",
        "tier": "fast",
    },
    {
        "id": "study_helper",
        "title": "Study Helper",
        "desc": "Summarizes notes, looks up facts, and quizzes key concepts.",
        "tools": ["notes_manager", "web_search"],
        "schedule": "manual",
        "tier": "default",
    },
]


def _card_style() -> str:
    return (
        f"QFrame {{ background: {C.PANEL}; border: 1px solid {C.BORDER}; "
        f"border-radius: 6px; }}"
    )


def _btn_style(primary: bool = False, danger: bool = False) -> str:
    if primary:
        return (
            f"QPushButton {{ background: {C.PRI}; color: {C.DARK}; font-weight: bold; "
            f"border-radius: 4px; padding: 5px 12px; }}"
            f"QPushButton:hover {{ background: {C.ACC}; }}"
        )
    if danger:
        return (
            f"QPushButton {{ background: {C.PRI_GHO}; color: {C.TEXT}; border: 1px solid {C.RED}; "
            f"border-radius: 4px; padding: 4px 10px; }}"
            f"QPushButton:hover {{ background: {C.PRI_DIM}; }}"
        )
    return (
        f"QPushButton {{ background: {C.PANEL2}; color: {C.TEXT}; "
        f"border: 1px solid {C.BORDER_A}; border-radius: 4px; padding: 4px 10px; }}"
        f"QPushButton:hover {{ border-color: {C.PRI}; }}"
    )


class StepChecklistWidget(QWidget):
    """Displays multistep task progress with done/in_progress/pending icons."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(8, 6, 8, 6)
        self._layout.setSpacing(4)
        self._steps: list[dict[str, str]] = []

    def set_steps(self, steps: list[dict[str, str]]) -> None:
        self._steps = list(steps)
        while self._layout.count():
            item = self._layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for step in self._steps:
            status = step.get("status", "pending")
            title = step.get("title", "")
            icon = _STATUS_ICON.get(status, "○")
            lbl = QLabel(f"{icon}  {title}")
            lbl.setFont(QFont("Montserrat", 9, QFont.Weight.Bold if status == "in_progress" else QFont.Weight.Normal))
            color = C.TEXT if status == "in_progress" else ("#6ee7b7" if status == "done" else C.TEXT_DIM)
            lbl.setStyleSheet(f"color: {color}; background: transparent;")
            self._layout.addWidget(lbl)


class AgentsTabWidget(QWidget):
    """Expanded HUD tab with List, Detail (Overview/Interact/Logs/Tools), Template Picker, and Custom Creator."""

    _chat_reply_sig = pyqtSignal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._chat_reply_sig.connect(self._on_chat_reply_ready)
        self._selected_agent: Optional[str] = None
        self._tool_checks: dict[str, QCheckBox] = {}
        self._available_tools: list[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(6)

        self.steps_widget = StepChecklistWidget(self)
        root.addWidget(self.steps_widget)

        self._stack = QStackedWidget(self)
        root.addWidget(self._stack, stretch=1)

        self._build_list_page()
        self._build_detail_page()
        self._build_template_page()
        self._build_creator_page()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(1000)
        self._poll_timer.timeout.connect(self._poll_execution_monitor)
        self._poll_timer.start()

        self.refresh()

    # ── Page 0: Agents List ──────────────────────────────────────────────────

    def _build_list_page(self) -> None:
        page = QWidget(self._stack)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("AGENTS")
        title.setFont(QFont("Montserrat", 12, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI};")
        sub = QLabel("Autonomous agents that monitor sources, run on a schedule, and assist you.")
        sub.setFont(QFont("Montserrat", 8))
        sub.setStyleSheet(f"color: {C.TEXT_DIM};")
        sub.setWordWrap(True)
        title_box.addWidget(title)
        title_box.addWidget(sub)
        hdr.addLayout(title_box, stretch=1)

        self.new_agent_btn = QPushButton("+ New Agent", page)
        self.new_agent_btn.setStyleSheet(_btn_style(primary=True))
        self.new_agent_btn.clicked.connect(lambda: self._stack.setCurrentIndex(2))
        hdr.addWidget(self.new_agent_btn)
        lay.addLayout(hdr)

        scroll = QScrollArea(page)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._list_container = QWidget()
        self._list_layout = QVBoxLayout(self._list_container)
        self._list_layout.setSpacing(8)
        self._list_layout.addStretch(1)
        scroll.setWidget(self._list_container)
        lay.addWidget(scroll, stretch=1)

        self._stack.addWidget(page)

    # ── Page 1: Agent Detail (Overview / Interact / Logs / Tools) ────────────

    def _build_detail_page(self) -> None:
        page = QWidget(self._stack)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        top = QHBoxLayout()
        back_btn = QPushButton("< Back to Agents", page)
        back_btn.setStyleSheet(_btn_style())
        back_btn.clicked.connect(lambda: self._stack.setCurrentIndex(0))
        top.addWidget(back_btn)
        top.addStretch(1)

        self._detail_run_btn = QPushButton("Run Now", page)
        self._detail_run_btn.setStyleSheet(_btn_style(primary=True))
        self._detail_run_btn.clicked.connect(self._on_detail_run)
        self._detail_cancel_btn = QPushButton("Cancel", page)
        self._detail_cancel_btn.setStyleSheet(_btn_style(danger=True))
        self._detail_cancel_btn.clicked.connect(self._on_detail_cancel)
        self._detail_toggle_btn = QPushButton("Pause", page)
        self._detail_toggle_btn.setStyleSheet(_btn_style())
        self._detail_toggle_btn.clicked.connect(self._on_detail_toggle)
        self._detail_dup_btn = QPushButton("Duplicate", page)
        self._detail_dup_btn.setStyleSheet(_btn_style())
        self._detail_dup_btn.clicked.connect(self._on_detail_duplicate)
        self._detail_del_btn = QPushButton("Delete", page)
        self._detail_del_btn.setStyleSheet(_btn_style(danger=True))
        self._detail_del_btn.clicked.connect(self._on_detail_delete)
        for b in (self._detail_run_btn, self._detail_cancel_btn, self._detail_toggle_btn, self._detail_dup_btn, self._detail_del_btn):
            top.addWidget(b)
        lay.addLayout(top)

        self._detail_title = QLabel("Agent", page)
        self._detail_title.setFont(QFont("Montserrat", 12, QFont.Weight.Bold))
        self._detail_title.setStyleSheet(f"color: {C.TEXT};")
        self._detail_subtitle = QLabel("", page)
        self._detail_subtitle.setFont(QFont("Montserrat", 8))
        self._detail_subtitle.setStyleSheet(f"color: {C.TEXT_DIM};")
        lay.addWidget(self._detail_title)
        lay.addWidget(self._detail_subtitle)

        self._detail_tabs = QTabWidget(page)
        lay.addWidget(self._detail_tabs, stretch=1)

        # Tab 1: Overview
        ov = QWidget()
        ov_lay = QVBoxLayout(ov)
        ov_lay.setSpacing(8)
        instr_lbl = QLabel("INSTRUCTION / GOAL")
        instr_lbl.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        instr_lbl.setStyleSheet(f"color: {C.PRI};")
        self._detail_goal_edit = QTextEdit(ov)
        self._detail_goal_edit.setMaximumHeight(90)
        save_goal_btn = QPushButton("Save Instruction", ov)
        save_goal_btn.setStyleSheet(_btn_style())
        save_goal_btn.clicked.connect(self._on_save_detail_goal)

        self._detail_cfg_lbl = QLabel("", ov)
        self._detail_cfg_lbl.setWordWrap(True)
        self._detail_cfg_lbl.setFont(QFont("Montserrat", 8))
        self._detail_cloud_chk = QCheckBox("Allow Cloud Fallback (Gemini opt-in when local Ollama is offline)", ov)
        self._detail_cloud_chk.stateChanged.connect(self._on_toggle_detail_cloud)
        self._detail_stats_lbl = QLabel("", ov)
        self._detail_stats_lbl.setWordWrap(True)
        self._detail_stats_lbl.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        self._detail_stats_lbl.setStyleSheet("color: #6ee7b7;")

        self._exec_monitor_box = QFrame(ov)
        self._exec_monitor_box.setStyleSheet(_card_style())
        em_lay = QVBoxLayout(self._exec_monitor_box)
        em_lay.setContentsMargins(8, 6, 8, 6)
        em_hdr = QLabel("LIVE EXECUTION MONITOR")
        em_hdr.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        em_hdr.setStyleSheet(f"color: {C.PRI}; border: none;")
        self._exec_monitor_lbl = QLabel("State: IDLE", self._exec_monitor_box)
        self._exec_monitor_lbl.setWordWrap(True)
        self._exec_monitor_lbl.setFont(QFont("Montserrat", 8))
        self._exec_monitor_lbl.setStyleSheet(f"color: {C.TEXT}; border: none;")
        em_lay.addWidget(em_hdr)
        em_lay.addWidget(self._exec_monitor_lbl)

        ov_lay.addWidget(instr_lbl)
        ov_lay.addWidget(self._detail_goal_edit)
        ov_lay.addWidget(save_goal_btn, alignment=Qt.AlignmentFlag.AlignLeft)
        ov_lay.addWidget(self._detail_cfg_lbl)
        ov_lay.addWidget(self._detail_cloud_chk)
        ov_lay.addWidget(self._detail_stats_lbl)
        ov_lay.addWidget(self._exec_monitor_box)
        ov_lay.addStretch(1)
        self._detail_tabs.addTab(ov, "Overview")

        # Tab 2: Interact (Chat)
        chat_w = QWidget()
        chat_lay = QVBoxLayout(chat_w)
        self.agent_combo = QComboBox(chat_w)
        self.agent_combo.currentTextChanged.connect(self._on_combo_changed)
        chat_lay.addWidget(self.agent_combo)

        self.chat_log = QTextEdit(chat_w)
        self.chat_log.setReadOnly(True)
        chat_lay.addWidget(self.chat_log, stretch=1)

        chat_row = QHBoxLayout()
        self.chat_input = QLineEdit(chat_w)
        self.chat_input.setPlaceholderText("Message this agent...")
        self.chat_input.returnPressed.connect(self._on_chat_send)
        self.chat_send_btn = QPushButton("Send", chat_w)
        self.chat_send_btn.setStyleSheet(_btn_style(primary=True))
        self.chat_send_btn.clicked.connect(self._on_chat_send)
        clear_chat_btn = QPushButton("Clear", chat_w)
        clear_chat_btn.setStyleSheet(_btn_style())
        clear_chat_btn.clicked.connect(self._on_chat_clear)
        chat_row.addWidget(self.chat_input, stretch=1)
        chat_row.addWidget(self.chat_send_btn)
        chat_row.addWidget(clear_chat_btn)
        chat_lay.addLayout(chat_row)
        self._detail_tabs.addTab(chat_w, "Interact")

        # Tab 3: Logs
        logs_w = QWidget()
        logs_lay = QVBoxLayout(logs_w)
        self._detail_logs_view = QTextEdit(logs_w)
        self._detail_logs_view.setReadOnly(True)
        logs_lay.addWidget(self._detail_logs_view)
        self._detail_tabs.addTab(logs_w, "Logs")

        # Tab 4: Tools & Connectors
        tools_w = QWidget()
        tools_lay = QVBoxLayout(tools_w)
        self._detail_tools_lbl = QLabel("", tools_w)
        self._detail_tools_lbl.setWordWrap(True)
        self._detail_tools_lbl.setFont(QFont("Montserrat", 9))
        tools_lay.addWidget(self._detail_tools_lbl)
        tools_lay.addStretch(1)
        self._detail_tabs.addTab(tools_w, "Tools & Connectors")

        self._stack.addWidget(page)

    # ── Page 2: Choose Template ──────────────────────────────────────────────

    def _build_template_page(self) -> None:
        page = QWidget(self._stack)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        back = QPushButton("< Back", page)
        back.setStyleSheet(_btn_style())
        back.clicked.connect(lambda: self._stack.setCurrentIndex(0))
        lbl = QLabel("NEW AGENT — CHOOSE TEMPLATE")
        lbl.setFont(QFont("Montserrat", 10, QFont.Weight.Bold))
        lbl.setStyleSheet(f"color: {C.PRI};")
        hdr.addWidget(back)
        hdr.addWidget(lbl)
        hdr.addStretch(1)
        lay.addLayout(hdr)

        grid = QGridLayout()
        grid.setSpacing(8)
        for idx, tmpl in enumerate(_TEMPLATES):
            card = QFrame(page)
            card.setStyleSheet(_card_style())
            cl = QVBoxLayout(card)
            t_lbl = QLabel(tmpl["title"])
            t_lbl.setFont(QFont("Montserrat", 10, QFont.Weight.Bold))
            t_lbl.setStyleSheet(f"color: {C.TEXT}; border: none;")
            d_lbl = QLabel(tmpl["desc"])
            d_lbl.setWordWrap(True)
            d_lbl.setFont(QFont("Montserrat", 8))
            d_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; border: none;")
            tools_lbl = QLabel("Tools: " + ", ".join(tmpl["tools"]))
            tools_lbl.setFont(QFont("Montserrat", 7))
            tools_lbl.setStyleSheet(f"color: {C.PRI}; border: none;")
            use_btn = QPushButton("Use Template", card)
            use_btn.setStyleSheet(_btn_style())
            use_btn.clicked.connect(lambda _c=False, t=tmpl: self._open_creator(t))
            cl.addWidget(t_lbl)
            cl.addWidget(d_lbl)
            cl.addWidget(tools_lbl)
            cl.addWidget(use_btn)
            grid.addWidget(card, idx // 2, idx % 2)
        lay.addLayout(grid)

        custom_card = QFrame(page)
        custom_card.setStyleSheet(_card_style())
        cc = QHBoxLayout(custom_card)
        c_lbl = QLabel("<b>Custom Agent</b> — Start from scratch or draft from a description.")
        c_lbl.setFont(QFont("Montserrat", 9))
        c_lbl.setStyleSheet("border: none;")
        c_btn = QPushButton("Create Custom", custom_card)
        c_btn.setStyleSheet(_btn_style(primary=True))
        c_btn.clicked.connect(lambda: self._open_creator(None))
        cc.addWidget(c_lbl, stretch=1)
        cc.addWidget(c_btn)
        lay.addWidget(custom_card)
        lay.addStretch(1)

        self._stack.addWidget(page)

    # ── Page 3: New Custom Agent Creator ─────────────────────────────────────

    def _build_creator_page(self) -> None:
        page = QWidget(self._stack)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        back = QPushButton("< Back", page)
        back.setStyleSheet(_btn_style())
        back.clicked.connect(lambda: self._stack.setCurrentIndex(2))
        lbl = QLabel("NEW CUSTOM AGENT")
        lbl.setFont(QFont("Montserrat", 10, QFont.Weight.Bold))
        lbl.setStyleSheet(f"color: {C.PRI};")
        hdr.addWidget(back)
        hdr.addWidget(lbl)
        hdr.addStretch(1)
        lay.addLayout(hdr)

        self.name_input = QLineEdit(page)
        self.name_input.setPlaceholderText("Agent Name (e.g. ai_research_tracker)")
        self.desc_input = QLineEdit(page)
        self.desc_input.setPlaceholderText("Short description")
        self.goal_input = QLineEdit(page)
        self.goal_input.setPlaceholderText("What should this agent do? (goal / instructions)")

        goal_row = QHBoxLayout()
        goal_row.addWidget(self.goal_input, stretch=1)
        ai_draft_btn = QPushButton("AI Setup Agent", page)
        ai_draft_btn.setStyleSheet(_btn_style(primary=True))
        ai_draft_btn.clicked.connect(self._on_ai_draft_tools)
        goal_row.addWidget(ai_draft_btn)

        self.steps_input = QLineEdit(page)
        self.steps_input.setPlaceholderText("Planned steps (comma-separated, auto-filled by AI Setup)")

        lay.addWidget(self.name_input)
        lay.addWidget(self.desc_input)
        lay.addLayout(goal_row)
        lay.addWidget(self.steps_input)

        # Tools header + counter + none
        tools_hdr = QHBoxLayout()
        self._tools_count_lbl = QLabel("Tools: 0 selected", page)
        self._tools_count_lbl.setFont(QFont("Montserrat", 8, QFont.Weight.Bold))
        self._tools_count_lbl.setStyleSheet(f"color: {C.PRI};")
        none_btn = QPushButton("none", page)
        none_btn.setStyleSheet(_btn_style())
        none_btn.clicked.connect(self._clear_tool_selection)
        tools_hdr.addWidget(self._tools_count_lbl)
        tools_hdr.addStretch(1)
        tools_hdr.addWidget(none_btn)
        lay.addLayout(tools_hdr)

        # Scrollable grouped tool checkboxes
        tools_scroll = QScrollArea(page)
        tools_scroll.setWidgetResizable(True)
        tools_scroll.setMaximumHeight(165)
        tools_inner = QWidget()
        self._tools_box_layout = QVBoxLayout(tools_inner)
        self._tools_box_layout.setSpacing(4)
        self._populate_tool_chips(tools_inner)
        tools_scroll.setWidget(tools_inner)
        lay.addWidget(tools_scroll)

        # Intelligence + Schedule
        opts_row = QHBoxLayout()
        self.tier_combo = QComboBox(page)
        self.tier_combo.addItems(["fast", "default", "smart"])
        self.sched_input = QLineEdit(page)
        self.sched_input.setPlaceholderText("Schedule (manual | every 30 minutes | daily)")
        opts_row.addWidget(QLabel("Tier:", page))
        opts_row.addWidget(self.tier_combo)
        opts_row.addWidget(QLabel("Schedule:", page))
        opts_row.addWidget(self.sched_input, stretch=1)
        lay.addLayout(opts_row)

        # Advanced settings
        adv_row = QHBoxLayout()
        self._adv_steps = QSpinBox(page)
        self._adv_steps.setRange(1, 20)
        self._adv_steps.setValue(5)
        self._adv_cloud = QCheckBox("Use Gemini Worker Keys (worker_1/worker_2)", page)
        self._adv_cloud.setChecked(True)
        adv_row.addWidget(QLabel("Max Steps:", page))
        adv_row.addWidget(self._adv_steps)
        adv_row.addWidget(self._adv_cloud)
        adv_row.addStretch(1)
        lay.addLayout(adv_row)

        # Launch / Cancel
        btn_row = QHBoxLayout()
        self.create_btn = QPushButton("Launch Agent", page)
        self.create_btn.setStyleSheet(_btn_style(primary=True))
        self.create_btn.clicked.connect(self._on_create_clicked)
        cancel_btn = QPushButton("Cancel", page)
        cancel_btn.setStyleSheet(_btn_style())
        cancel_btn.clicked.connect(lambda: self._stack.setCurrentIndex(0))
        btn_row.addWidget(self.create_btn, stretch=1)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)

        self._stack.addWidget(page)

    def _populate_tool_chips(self, parent: QWidget) -> None:
        discovered = sorted(discover_registered_tools())
        if not discovered:
            discovered = sorted({t for _, group in _TOOL_CATEGORIES for t in group})
        self._available_tools = discovered
        assigned: set[str] = set()

        def _add_group(label: str, tools: list[str]) -> None:
            if not tools:
                return
            gl = QLabel(f"─ {label}")
            gl.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
            gl.setStyleSheet(f"color: {C.TEXT_DIM};")
            self._tools_box_layout.addWidget(gl)
            grid = QGridLayout()
            for i, t_name in enumerate(tools):
                tier = get_action_tier(t_name)
                suffix = " [SENS]" if tier == RiskTier.MEDIUM else (" [HIGH]" if tier == RiskTier.HIGH else "")
                cb = QCheckBox(f"{t_name}{suffix}", parent)
                cb.setFont(QFont("Montserrat", 8))
                cb.stateChanged.connect(self._update_tool_counter)
                self._tool_checks[t_name] = cb
                grid.addWidget(cb, i // 2, i % 2)
            self._tools_box_layout.addLayout(grid)

        for cat_name, cat_tools in _TOOL_CATEGORIES:
            present = [t for t in cat_tools if t in discovered]
            assigned.update(present)
            _add_group(cat_name, present)

        other = [t for t in discovered if t not in assigned]
        _add_group("OTHER", other[:20])
        self._update_tool_counter()

    def _update_tool_counter(self) -> None:
        sel = sum(1 for cb in self._tool_checks.values() if cb.isChecked())
        self._tools_count_lbl.setText(f"Tools: {sel} / {len(self._tool_checks)}")

    def _clear_tool_selection(self) -> None:
        for cb in self._tool_checks.values():
            cb.setChecked(False)
        self._update_tool_counter()

    def _open_creator(self, tmpl: Optional[dict[str, Any]]) -> None:
        self._clear_tool_selection()
        if tmpl:
            self.name_input.setText(tmpl["id"] + "_custom")
            self.desc_input.setText(tmpl["desc"])
            self.goal_input.setText(tmpl["desc"])
            self.sched_input.setText(tmpl["schedule"])
            self.tier_combo.setCurrentText(tmpl["tier"])
            for t in tmpl["tools"]:
                if t in self._tool_checks:
                    self._tool_checks[t].setChecked(True)
        else:
            self.name_input.clear()
            self.desc_input.clear()
            self.goal_input.clear()
            self.sched_input.setText("manual")
            self.tier_combo.setCurrentText("fast")
        self._stack.setCurrentIndex(3)

    # ── Refresh & Actions ────────────────────────────────────────────────────

    def refresh(self) -> None:
        while self._list_layout.count() > 1:
            item = self._list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        specs = discover_agent_specs()
        if hasattr(self, "agent_combo"):
            cur = self.agent_combo.currentText()
            self.agent_combo.blockSignals(True)
            self.agent_combo.clear()
            self.agent_combo.addItems(list(specs.keys()))
            if cur in specs:
                self.agent_combo.setCurrentText(cur)
            self.agent_combo.blockSignals(False)

        store = AgentStateStore()
        for spec in specs.values():
            state = store.load(spec.name)
            runs = store.get_runs(spec.name, limit=10)
            card = QFrame(self._list_container)
            card.setStyleSheet(_card_style())
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 8, 10, 8)
            cl.setSpacing(6)

            top = QHBoxLayout()
            dot = "●" if spec.enabled else "○"
            dot_col = "#6ee7b7" if spec.enabled else C.TEXT_DIM
            name_lbl = QLabel(f"<span style='color:{dot_col}'>{dot}</span> <b>{spec.name}</b>")
            name_lbl.setFont(QFont("Montserrat", 10))
            name_lbl.setStyleSheet(f"color: {C.TEXT}; border: none;")
            meta_lbl = QLabel(f"{spec.schedule}  ·  {state.daily_runs} runs today  ·  {len(runs)} logged")
            meta_lbl.setFont(QFont("Montserrat", 8))
            meta_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; border: none;")
            top.addWidget(name_lbl, stretch=1)
            top.addWidget(meta_lbl)
            cl.addLayout(top)

            desc = QLabel(spec.description or spec.goal)
            desc.setWordWrap(True)
            desc.setFont(QFont("Montserrat", 8))
            desc.setStyleSheet(f"color: {C.TEXT_DIM}; border: none;")
            cl.addWidget(desc)

            btns = QHBoxLayout()
            chat_btn = QPushButton("Chat", card)
            chat_btn.setStyleSheet(_btn_style())
            chat_btn.clicked.connect(lambda _c=False, n=spec.name: self._open_detail(n, tab=1))

            inspect_btn = QPushButton("Inspect", card)
            inspect_btn.setStyleSheet(_btn_style())
            inspect_btn.clicked.connect(lambda _c=False, n=spec.name: self._open_detail(n, tab=0))

            run_btn = QPushButton("Run Now", card)
            run_btn.setStyleSheet(_btn_style(primary=True))
            run_btn.clicked.connect(lambda _c=False, n=spec.name: self._on_run(n))

            toggle_btn = QPushButton("Pause" if spec.enabled else "Resume", card)
            toggle_btn.setStyleSheet(_btn_style())
            toggle_btn.clicked.connect(lambda _c=False, n=spec.name, en=not spec.enabled: self._on_toggle(n, en))

            btns.addWidget(chat_btn)
            btns.addWidget(inspect_btn)
            btns.addWidget(run_btn)
            btns.addWidget(toggle_btn)
            btns.addStretch(1)
            cl.addLayout(btns)

            self._list_layout.insertWidget(self._list_layout.count() - 1, card)

        if self._selected_agent and self._selected_agent in specs:
            self._populate_detail(self._selected_agent)

    def _open_detail(self, name: str, tab: int = 0) -> None:
        self._selected_agent = name
        self._populate_detail(name)
        self._detail_tabs.setCurrentIndex(tab)
        self._stack.setCurrentIndex(1)

    def _populate_detail(self, name: str) -> None:
        mgr = AgentManager()
        spec = mgr.get_spec(name)
        if spec is None:
            return
        store = AgentStateStore()
        state = store.load(name)
        runs = store.get_runs(name, limit=20)

        self._detail_title.setText(spec.name)
        status_txt = "idle / enabled" if spec.enabled else "paused"
        self._detail_subtitle.setText(f"{status_txt}  ·  tier: {spec.model_tier}  ·  schedule: {spec.schedule}")
        self._detail_toggle_btn.setText("Pause" if spec.enabled else "Resume")
        self._detail_goal_edit.setPlainText(spec.goal)
        self._detail_cfg_lbl.setText(
            f"<b>Configuration:</b> Tier={spec.model_tier} | Schedule={spec.schedule} | "
            f"Daily Cap={spec.daily_run_cap} | Cloud Fallback={spec.allow_cloud_fallback} | "
            f"Namespace={spec.memory_namespace}"
        )
        self._detail_cloud_chk.blockSignals(True)
        self._detail_cloud_chk.setChecked(bool(spec.allow_cloud_fallback))
        self._detail_cloud_chk.blockSignals(False)
        self._detail_stats_lbl.setText(
            f"Runs Today: {state.daily_runs}/{spec.daily_run_cap}   |   "
            f"Tokens Today: {state.daily_tokens}/{spec.daily_token_budget}   |   "
            f"Consecutive Failures: {state.consecutive_failures}/{spec.auto_pause_failures}"
        )
        self._detail_tools_lbl.setText(
            f"<b>Allowed Tools:</b> {', '.join(spec.allowed_tools) or 'None (chat-only)'}<br/><br/>"
            f"<b>Connectors:</b> {', '.join(spec.connectors) or 'None'}"
        )

        self.agent_combo.blockSignals(True)
        self.agent_combo.setCurrentText(name)
        self.agent_combo.blockSignals(False)
        self._load_chat_history(name)

        exec_hist = store.get_task_executions(name, limit=10)
        log_lines = [
            f"[{r['outcome']}] steps={r['steps']} ({r['duration_ms']:.0f}ms) — {r['summary']}"
            for r in runs
        ]
        if exec_hist:
            log_lines.append("\n── EXECUTION HISTORY ──")
            for ex in exec_hist:
                log_lines.append(
                    f"Task {ex.get('task_id')} [{ex.get('final_status') or ex.get('state')}] "
                    f"steps={ex.get('current_step')}/{ex.get('total_steps')} "
                    f"retries={ex.get('retry_count', 0)} — {ex.get('verification_result', '')}"
                )
        self._detail_logs_view.setPlainText("\n".join(log_lines) if log_lines else "No runs recorded yet.")
        self._update_execution_monitor(name)

    def _update_execution_monitor(self, name: str) -> None:
        if not hasattr(self, "_exec_monitor_lbl"):
            return
        ex = get_active_execution(name) or AgentStateStore().get_latest_task_execution(name)
        if not ex:
            self._exec_monitor_lbl.setText("State: IDLE (no task executed yet)")
            return
        lines = [
            f"<b>Task:</b> {str(ex.get('objective', ''))[:120]}",
            f"<b>State:</b> {ex.get('state', 'IDLE')}   |   <b>Final Status:</b> {ex.get('final_status') or 'RUNNING'}",
            f"<b>Step:</b> {ex.get('current_step', 0)} / {ex.get('total_steps', 0)}   |   <b>Active Tool:</b> {ex.get('active_tool') or '—'}   |   <b>Retries:</b> {ex.get('retry_count', 0)}",
        ]
        if ex.get("last_tool_result"):
            lines.append(f"<b>Last Tool Result:</b> {str(ex['last_tool_result'])[:160]}")
        if ex.get("last_error"):
            lines.append(f"<b>Error / Recovery:</b> {str(ex['last_error'])[:160]}")
        if ex.get("verification_result"):
            lines.append(f"<b>Verification:</b> {str(ex['verification_result'])[:160]}")
        self._exec_monitor_lbl.setText("<br/>".join(lines))

    def _poll_execution_monitor(self) -> None:
        if self._selected_agent and self._stack.currentIndex() == 1:
            self._update_execution_monitor(self._selected_agent)

    def _on_detail_cancel(self) -> None:
        if self._selected_agent:
            cancel_active_execution(self._selected_agent)
            self._update_execution_monitor(self._selected_agent)

    def _load_chat_history(self, name: str) -> None:
        hist = AgentStateStore().get_chat_history(name, limit=20)
        self.chat_log.clear()
        for h in hist:
            prefix = "You" if h["role"] == "user" else name
            self.chat_log.append(f"{prefix}: {h['content']}")

    def _on_combo_changed(self, name: str) -> None:
        if name:
            self._selected_agent = name
            self._load_chat_history(name)

    def _on_run(self, name: str) -> None:
        win = self.window() if hasattr(self, "window") else None
        threading.Thread(target=lambda: run_agent_now({"name": name}, player=win), daemon=True).start()
        self.refresh()

    def _on_toggle(self, name: str, enabled: bool) -> None:
        set_agent_enabled(name, enabled)
        self.refresh()

    def _on_detail_run(self) -> None:
        if self._selected_agent:
            self._on_run(self._selected_agent)

    def _on_detail_toggle(self) -> None:
        if not self._selected_agent:
            return
        spec = AgentManager().get_spec(self._selected_agent)
        if spec:
            self._on_toggle(spec.name, not spec.enabled)

    def _on_detail_duplicate(self) -> None:
        if not self._selected_agent:
            return
        try:
            dup = AgentManager().duplicate_spec(self._selected_agent, f"{self._selected_agent}_copy")
            self.refresh()
            self._open_detail(dup.name, tab=0)
        except Exception as exc:
            QMessageBox.warning(self, "Duplicate Failed", str(exc))

    def _on_detail_delete(self) -> None:
        if not self._selected_agent:
            return
        ans = QMessageBox.question(
            self,
            "Confirm Delete",
            f"Delete agent '{self._selected_agent}' and all its state/logs?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            AgentManager().delete_spec(self._selected_agent)
            self._selected_agent = None
            self._stack.setCurrentIndex(0)
            self.refresh()

    def _on_save_detail_goal(self) -> None:
        if not self._selected_agent:
            return
        new_goal = self._detail_goal_edit.toPlainText().strip()
        if new_goal:
            AgentManager().update_spec(self._selected_agent, goal=new_goal)
            self.refresh()

    def _on_toggle_detail_cloud(self) -> None:
        if not self._selected_agent:
            return
        AgentManager().update_spec(
            self._selected_agent,
            allow_cloud_fallback=bool(self._detail_cloud_chk.isChecked()),
        )
        self.refresh()

    def _on_ai_draft_tools(self) -> None:
        desc = self.goal_input.text().strip() or self.desc_input.text().strip()
        if not desc:
            return
        draft = AgentManager().draft_spec_from_description(desc, name=self.name_input.text().strip() or None)
        spec: AgentSpec = draft["spec"]
        if not self.name_input.text().strip():
            self.name_input.setText(spec.name)
        if not self.desc_input.text().strip():
            self.desc_input.setText(spec.description)
        self.goal_input.setText(spec.goal)
        self.sched_input.setText(spec.schedule)
        self.tier_combo.setCurrentText(spec.model_tier)
        if hasattr(self, "steps_input"):
            self.steps_input.setText(", ".join(spec.steps))
        self._clear_tool_selection()
        for t in spec.allowed_tools:
            if t in self._tool_checks:
                self._tool_checks[t].setChecked(True)
        self._update_tool_counter()

    def _on_create_clicked(self) -> None:
        name = self.name_input.text().strip()
        desc = self.desc_input.text().strip()
        goal = self.goal_input.text().strip()
        sched = self.sched_input.text().strip() or "manual"
        if not name or not goal:
            return

        selected_tools = [t for t, cb in self._tool_checks.items() if cb.isChecked()]
        flagged = [
            t for t in selected_tools if get_action_tier(t) in (RiskTier.MEDIUM, RiskTier.HIGH)
        ]
        if flagged:
            ans = QMessageBox.question(
                self,
                "Confirm Sensitive Tools",
                f"Agent '{name}' requests SENSITIVE/DESTRUCTIVE tools:\n{', '.join(flagged)}\n\nAllow and create?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        raw_steps = self.steps_input.text().strip() if hasattr(self, "steps_input") else ""
        step_list = [s.strip() for s in raw_steps.split(",") if s.strip()]
        res = create_agent_from_description(
            name=name,
            description=desc or name,
            goal=goal,
            schedule=sched,
            allowed_tools=selected_tools,
            steps=step_list,
            allow_cloud_fallback=bool(self._adv_cloud.isChecked()) if hasattr(self, "_adv_cloud") else False,
            confirmed=True,
        )
        if not res.is_success():
            QMessageBox.warning(self, "Create Failed", res.message)
            return
        self.name_input.clear()
        self.desc_input.clear()
        self.goal_input.clear()
        self.sched_input.clear()
        self._clear_tool_selection()
        self.refresh()
        self._stack.setCurrentIndex(0)

    def _on_chat_send(self) -> None:
        agent_name = self.agent_combo.currentText().strip()
        msg = self.chat_input.text().strip()
        if not agent_name or not msg:
            return
        specs = discover_agent_specs()
        spec = specs.get(agent_name)
        if spec is None:
            return
        self.chat_input.clear()
        self.chat_log.append(f"You -> {agent_name}: {msg}")
        from core.agents.runner import SmallAgentRunner

        win = self.window() if hasattr(self, "window") else None

        def _run_chat() -> None:
            reply = SmallAgentRunner(player=win).chat(spec, msg)
            self._chat_reply_sig.emit(agent_name, reply)

        threading.Thread(target=_run_chat, daemon=True, name=f"AgentChat-{agent_name}").start()

    def _on_chat_reply_ready(self, agent_name: str, reply: str) -> None:
        self.chat_log.append(f"{agent_name}: {reply}")
        self.refresh()

    def _on_chat_clear(self) -> None:
        agent_name = self.agent_combo.currentText().strip()
        if not agent_name:
            return
        AgentStateStore().clear_chat_history(agent_name)
        self.chat_log.clear()
