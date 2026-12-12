"""gui/genui.py — Native PyQt6 GenUIWindow renderer for validated GenUI v1 specs."""

from __future__ import annotations

from typing import Any, Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.genui.events import allow_event, sanitize_event
from core.genui.schema import render_template
from gui.genui_charts import BarChartWidget, LineChartWidget
from gui.theme import C


def _eval_cond(cond: dict[str, Any], state: dict[str, Any]) -> bool:
    key = cond.get("key", "")
    op = cond.get("op", "eq")
    expected = cond.get("value")
    actual = state.get(key)
    if op == "truthy":
        return bool(actual)
    if op == "falsy":
        return not bool(actual)
    if op == "eq":
        return actual == expected
    if op == "ne":
        return actual != expected
    try:
        a_num = float(actual)
        e_num = float(expected)
        if op == "gt":
            return a_num > e_num
        if op == "lt":
            return a_num < e_num
        if op == "gte":
            return a_num >= e_num
        if op == "lte":
            return a_num <= e_num
    except (TypeError, ValueError):
        return False
    return False


class GenUIWindow(QWidget):
    """Schema-driven interactive PyQt6 panel."""

    event_emitted = pyqtSignal(str, str, dict)  # window_id, event, payload
    speak_requested = pyqtSignal(str)
    close_requested = pyqtSignal()

    def __init__(self, spec: dict[str, Any], window_id: str, parent=None) -> None:
        super().__init__(parent)
        self.window_id = str(window_id)
        self._spec = spec
        self._state: dict[str, Any] = dict(spec.get("state", {}))
        self._refresh_callbacks: list[Callable[[], None]] = []

        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(12, 12, 12, 12)
        root_lay.setSpacing(8)

        root_widget = self._build_node(spec.get("root", {"type": "column", "children": []}))
        root_lay.addWidget(root_widget)
        self._refresh()

    @property
    def state(self) -> dict[str, Any]:
        return dict(self._state)

    def apply_patch(self, patch: dict[str, Any]) -> None:
        """Apply a validated state patch and refresh bound widgets."""
        for k, v in (patch or {}).items():
            if k in self._state:
                self._state[k] = v
        self._refresh()

    def _refresh(self) -> None:
        for cb in self._refresh_callbacks:
            try:
                cb()
            except Exception:
                pass

    def _run_actions(self, actions: list[dict[str, Any]], depth: int = 0) -> None:
        if depth > 4:
            return
        for act in actions[:12]:
            do = act.get("do")
            if do == "set_state":
                k = act.get("key")
                if k in self._state:
                    self._state[k] = act.get("value")
            elif do == "inc":
                k = act.get("key")
                if k in self._state:
                    cur = self._state.get(k) or 0
                    try:
                        self._state[k] = cur + act.get("by", 1)
                    except TypeError:
                        pass
            elif do == "toggle":
                k = act.get("key")
                if k in self._state:
                    self._state[k] = not bool(self._state.get(k))
            elif do == "if":
                branch = act.get("then", []) if _eval_cond(act.get("cond", {}), self._state) else act.get("else", [])
                self._run_actions(branch, depth + 1)
            elif do == "emit":
                ev = str(act.get("event", ""))
                keys = act.get("payload", [])
                raw_pl = {k: self._state.get(k) for k in keys if k in self._state}
                if allow_event(self.window_id):
                    sanitized = sanitize_event(self.window_id, ev, raw_pl, declared_keys=set(self._state.keys()))
                    self.event_emitted.emit(self.window_id, sanitized["event"], sanitized["payload"])
            elif do == "speak":
                self.speak_requested.emit(str(act.get("text", ""))[:300])
            elif do == "close":
                self.close_requested.emit()
        self._refresh()

    def _build_node(self, node: dict[str, Any]) -> QWidget:
        ntype = node.get("type", "")
        builders = {
            "column": self._build_column,
            "row": self._build_row,
            "card": self._build_card,
            "tabs": self._build_tabs,
            "spacer": self._build_spacer,
            "text": self._build_text,
            "heading": self._build_heading,
            "progress": self._build_progress,
            "badge": self._build_badge,
            "table": self._build_table,
            "chart": self._build_chart,
            "input": self._build_input,
            "radio": self._build_radio,
            "checkbox": self._build_checkbox,
            "select": self._build_select,
            "slider": self._build_slider,
            "number": self._build_number,
            "button": self._build_button,
        }
        builder = builders.get(ntype)
        w = builder(node) if builder else self._build_unknown(ntype)
        if "visible_if" in node:
            cond = node["visible_if"]
            self._refresh_callbacks.append(lambda widget=w, c=cond: widget.setVisible(_eval_cond(c, self._state)))
        return w

    def _build_unknown(self, ntype: str) -> QWidget:
        lbl = QLabel(f"[Unsupported component: {ntype}]")
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setStyleSheet(f"color: {C.TEXT_DIM};")
        return lbl

    def _build_column(self, node: dict[str, Any]) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        for ch in node.get("children", []):
            lay.addWidget(self._build_node(ch))
        return w

    def _build_row(self, node: dict[str, Any]) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        for ch in node.get("children", []):
            lay.addWidget(self._build_node(ch))
        return w

    def _build_card(self, node: dict[str, Any]) -> QWidget:
        frame = QFrame()
        frame.setStyleSheet(f"QFrame {{ border: 1px solid {C.BORDER}; border-radius: 4px; padding: 6px; }}")
        lay = QVBoxLayout(frame)
        if node.get("title"):
            t = QLabel(str(node["title"]))
            t.setTextFormat(Qt.TextFormat.PlainText)
            t.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
            t.setStyleSheet(f"color: {C.PRI}; border: none;")
            lay.addWidget(t)
        for ch in node.get("children", []):
            lay.addWidget(self._build_node(ch))
        return frame

    def _build_tabs(self, node: dict[str, Any]) -> QWidget:
        tw = QTabWidget()
        for tab in node.get("tabs", []):
            page = QWidget()
            lay = QVBoxLayout(page)
            for ch in tab.get("children", []):
                lay.addWidget(self._build_node(ch))
            tw.addTab(page, str(tab.get("label", "Tab")))
        return tw

    def _build_spacer(self, _node: dict[str, Any]) -> QWidget:
        w = QWidget()
        w.setMinimumHeight(6)
        return w

    def _build_text(self, node: dict[str, Any]) -> QWidget:
        tmpl = str(node.get("value", ""))
        lbl = QLabel()
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"color: {C.TEXT};")
        self._refresh_callbacks.append(lambda l=lbl, t=tmpl: l.setText(render_template(t, self._state)))
        return lbl

    def _build_heading(self, node: dict[str, Any]) -> QWidget:
        tmpl = str(node.get("value", ""))
        lvl = int(node.get("level", 2))
        sz = {1: 13, 2: 11, 3: 10}.get(lvl, 11)
        lbl = QLabel()
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setFont(QFont("Montserrat", sz, QFont.Weight.Bold))
        lbl.setStyleSheet(f"color: {C.PRI};")
        self._refresh_callbacks.append(lambda l=lbl, t=tmpl: l.setText(render_template(t, self._state)))
        return lbl

    def _build_badge(self, node: dict[str, Any]) -> QWidget:
        tmpl = str(node.get("value", ""))
        lbl = QLabel()
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setStyleSheet(f"color: {C.PRI}; border: 1px solid {C.BORDER_B}; border-radius: 3px; padding: 2px 6px;")
        self._refresh_callbacks.append(lambda l=lbl, t=tmpl: l.setText(render_template(t, self._state)))
        return lbl

    def _build_progress(self, node: dict[str, Any]) -> QWidget:
        bar = QProgressBar()
        mx = int(node.get("max", 100))
        bar.setRange(0, max(1, mx))
        bind = node.get("bind")
        fixed = node.get("value", 0)
        if bind:
            self._refresh_callbacks.append(lambda b=bar, k=bind: b.setValue(int(float(self._state.get(k) or 0))))
        else:
            bar.setValue(int(float(fixed)))
        return bar

    def _build_table(self, node: dict[str, Any]) -> QWidget:
        cols = node.get("columns", [])
        rows = node.get("rows", [])
        tbl = QTableWidget(len(rows), len(cols))
        tbl.setHorizontalHeaderLabels([str(c) for c in cols])
        for r_idx, row in enumerate(rows):
            for c_idx, cell in enumerate(row[: len(cols)]):
                tbl.setItem(r_idx, c_idx, QTableWidgetItem(str(cell)))
        return tbl

    def _build_chart(self, node: dict[str, Any]) -> QWidget:
        kind = node.get("kind", "bar")
        cls = LineChartWidget if kind == "line" else BarChartWidget
        return cls(node.get("labels", []), node.get("series", []), title=node.get("title", ""))

    def _build_input(self, node: dict[str, Any]) -> QWidget:
        bind = node["bind"]
        ph = str(node.get("placeholder", ""))
        if node.get("multiline"):
            ed = QTextEdit()
            ed.setPlaceholderText(ph)
            ed.setAccessibleName(ph or bind)

            def _on_text():
                self._state[bind] = ed.toPlainText()[: node.get("max_len", 200)]
                self._refresh()

            ed.textChanged.connect(_on_text)
            return ed
        le = QLineEdit()
        le.setPlaceholderText(ph)
        le.setMaxLength(int(node.get("max_len", 200)))
        le.setAccessibleName(ph or bind)

        def _on_edit(txt: str):
            self._state[bind] = txt
            self._refresh()

        le.textChanged.connect(_on_edit)
        return le

    def _build_radio(self, node: dict[str, Any]) -> QWidget:
        bind = node["bind"]
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        grp = QButtonGroup(w)
        for opt in node.get("options", []):
            rb = QRadioButton(str(opt))
            rb.setAccessibleName(str(opt))
            grp.addButton(rb)
            lay.addWidget(rb)
            rb.toggled.connect(lambda checked, val=str(opt): self._set_from_input(bind, val) if checked else None)
        return w

    def _build_checkbox(self, node: dict[str, Any]) -> QWidget:
        bind = node["bind"]
        cb = QCheckBox(str(node.get("label", "")))
        cb.setAccessibleName(str(node.get("label", bind)))
        cb.setChecked(bool(self._state.get(bind, False)))
        cb.toggled.connect(lambda checked: self._set_from_input(bind, bool(checked)))
        return cb

    def _build_select(self, node: dict[str, Any]) -> QWidget:
        bind = node["bind"]
        box = QComboBox()
        box.setAccessibleName(bind)
        for opt in node.get("options", []):
            box.addItem(str(opt), str(opt))
        box.currentTextChanged.connect(lambda txt: self._set_from_input(bind, txt))
        return box

    def _build_slider(self, node: dict[str, Any]) -> QWidget:
        bind = node["bind"]
        sl = QSlider(Qt.Orientation.Horizontal)
        sl.setRange(int(node.get("min", 0)), int(node.get("max", 100)))
        sl.setAccessibleName(bind)
        sl.valueChanged.connect(lambda v: self._set_from_input(bind, v))
        return sl

    def _build_number(self, node: dict[str, Any]) -> QWidget:
        bind = node["bind"]
        sb = QSpinBox()
        sb.setRange(int(node.get("min", 0)), int(node.get("max", 100)))
        sb.setAccessibleName(bind)
        sb.valueChanged.connect(lambda v: self._set_from_input(bind, v))
        return sb

    def _build_button(self, node: dict[str, Any]) -> QWidget:
        btn = QPushButton(str(node.get("label", "Button")))
        actions = node.get("on_click", [])
        btn.clicked.connect(lambda _=False, a=actions: self._run_actions(a))
        return btn

    def _set_from_input(self, bind: str, val: Any) -> None:
        self._state[bind] = val
        self._refresh()
