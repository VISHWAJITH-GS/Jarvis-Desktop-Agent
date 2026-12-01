"""PyQt6 Agents Tab widget and multistep checklist display for the expanded HUD."""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from actions.small_agents import (
    create_agent_from_description,
    run_agent_now,
    set_agent_enabled,
)
from core.agents.spec import discover_agent_specs
from core.agents.state_store import AgentStateStore
from gui.theme import C

_STATUS_ICON = {
    "done": "✓",
    "in_progress": "⠿",
    "pending": "○",
    "failed": "✗",
}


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
            color = C.TEXT if status == "in_progress" else ("#6ee7b7" if status == "done" else C.DIM)
            lbl.setStyleSheet(f"color: {color}; background: transparent;")
            self._layout.addWidget(lbl)


class AgentsTabWidget(QWidget):
    """Expanded HUD tab listing all small agents, their state, and an inline creator."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        header = QLabel("OPERATIVE AGENTS")
        header.setFont(QFont("Montserrat", 10, QFont.Weight.Bold))
        header.setStyleSheet(f"color: {C.PRI};")
        root.addWidget(header)

        # Multistep task checklist
        self.steps_widget = StepChecklistWidget(self)
        root.addWidget(self.steps_widget)

        # Scrollable agent list
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        self._list_container = QWidget()
        self._list_layout = QVBoxLayout(self._list_container)
        self._list_layout.setSpacing(6)
        self._list_layout.addStretch(1)
        scroll.setWidget(self._list_container)
        root.addWidget(scroll, stretch=1)

        # Create agent form
        form_lbl = QLabel("CREATE NEW AGENT")
        form_lbl.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        form_lbl.setStyleSheet(f"color: {C.PRI};")
        root.addWidget(form_lbl)

        self.name_input = QLineEdit(self)
        self.name_input.setPlaceholderText("Agent name (e.g. news_digest)")
        self.desc_input = QLineEdit(self)
        self.desc_input.setPlaceholderText("Description")
        self.goal_input = QLineEdit(self)
        self.goal_input.setPlaceholderText("Goal prompt")
        self.sched_input = QLineEdit(self)
        self.sched_input.setPlaceholderText("Schedule (e.g. daily 09:00)")
        self.create_btn = QPushButton("Create Agent", self)
        self.create_btn.clicked.connect(self._on_create_clicked)

        for w in (self.name_input, self.desc_input, self.goal_input, self.sched_input, self.create_btn):
            root.addWidget(w)

        # Chat with Agent section
        chat_lbl = QLabel("CHAT WITH AGENT")
        chat_lbl.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
        chat_lbl.setStyleSheet(f"color: {C.PRI};")
        root.addWidget(chat_lbl)

        self.agent_combo = QComboBox(self)
        root.addWidget(self.agent_combo)

        self.chat_log = QTextEdit(self)
        self.chat_log.setReadOnly(True)
        self.chat_log.setMaximumHeight(110)
        root.addWidget(self.chat_log)

        chat_row = QHBoxLayout()
        self.chat_input = QLineEdit(self)
        self.chat_input.setPlaceholderText("Message selected agent...")
        self.chat_input.returnPressed.connect(self._on_chat_send)
        self.chat_send_btn = QPushButton("Send", self)
        self.chat_send_btn.clicked.connect(self._on_chat_send)
        chat_row.addWidget(self.chat_input, stretch=1)
        chat_row.addWidget(self.chat_send_btn)
        root.addLayout(chat_row)

        self.refresh()

    def refresh(self) -> None:
        while self._list_layout.count() > 1:
            item = self._list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        specs = discover_agent_specs()
        if hasattr(self, "agent_combo"):
            cur = self.agent_combo.currentText()
            self.agent_combo.clear()
            self.agent_combo.addItems(list(specs.keys()))
            if cur in specs:
                self.agent_combo.setCurrentText(cur)
        store = AgentStateStore()
        for spec in specs.values():
            state = store.load(spec.name)
            card = QWidget(self._list_container)
            row = QHBoxLayout(card)
            row.setContentsMargins(6, 4, 6, 4)

            status_txt = "ENABLED" if spec.enabled else "PAUSED"
            info = QLabel(f"<b>{spec.name}</b> [{status_txt}]<br/>{spec.description}<br/><i>Last: {state.last_result_summary or 'never'}</i>")
            info.setWordWrap(True)
            info.setFont(QFont("Montserrat", 8))
            row.addWidget(info, stretch=1)

            run_btn = QPushButton("Run", card)
            run_btn.clicked.connect(lambda _checked=False, n=spec.name: self._on_run(n))
            row.addWidget(run_btn)

            toggle_btn = QPushButton("Pause" if spec.enabled else "Resume", card)
            toggle_btn.clicked.connect(lambda _checked=False, n=spec.name, en=not spec.enabled: self._on_toggle(n, en))
            row.addWidget(toggle_btn)

            self._list_layout.insertWidget(self._list_layout.count() - 1, card)

    def _on_run(self, name: str) -> None:
        run_agent_now({"name": name})
        self.refresh()

    def _on_toggle(self, name: str, enabled: bool) -> None:
        set_agent_enabled(name, enabled)
        self.refresh()

    def _on_create_clicked(self) -> None:
        name = self.name_input.text().strip()
        desc = self.desc_input.text().strip()
        goal = self.goal_input.text().strip()
        sched = self.sched_input.text().strip() or "daily"
        if not name or not goal:
            return
        create_agent_from_description(name=name, description=desc or name, goal=goal, schedule=sched, confirmed=True)
        self.name_input.clear()
        self.desc_input.clear()
        self.goal_input.clear()
        self.sched_input.clear()
        self.refresh()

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

        reply = SmallAgentRunner().chat(spec, msg)
        self.chat_log.append(f"{agent_name}: {reply}")
        self.refresh()
