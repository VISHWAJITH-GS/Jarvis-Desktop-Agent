"""Minimalist theme tokens and card/checkbox widgets for TasksDisplayWindow."""

from __future__ import annotations

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, Qt, pyqtProperty, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from gui.icons_manager import get_uicon

TODO_THEME = {
    "bg": "#0b0709",
    "surface": "#130d10",
    "surface_raised": "#1b1317",
    "border": "rgba(255, 255, 255, 0.07)",
    "focus_border": "#ff2d55",
    "accent": "#ff2d55",
    "accent_hover": "#ff4d6a",
    "accent_tint": "rgba(255, 45, 85, 0.15)",
    "text_primary": "#f4f1f2",
    "text_secondary": "#a89ca1",
    "text_muted": "#6b5f64",
    "priority_high": "#ff4d6a",
    "priority_medium": "#fbbf24",
    "priority_low": "#64748b",
    "due_today": "#fbbf24",
    "due_overdue": "#ff4d6a",
    "done": "#34d399",
    "font_family": "Montserrat",
    "mono_family": "Consolas",
}


class _CircularCheckButton(QPushButton):
    """22px circular checkbox with animated fill and tick."""

    def __init__(self, checked: bool = False, parent=None):
        super().__init__(parent)
        self._checked = checked
        self._hovered = False
        self._fill_progress = 1.0 if checked else 0.0
        self.setFixedSize(22, 22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._anim = QPropertyAnimation(self, b"fillProgress", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _get_fill(self) -> float:
        return self._fill_progress

    def _set_fill(self, val: float):
        self._fill_progress = val
        self.update()

    fillProgress = pyqtProperty(float, _get_fill, _set_fill)

    def animate_to(self, checked: bool):
        self._checked = checked
        self._anim.stop()
        self._anim.setStartValue(self._fill_progress)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(2, 2, -2, -2)

        if self._checked or self._fill_progress > 0.05:
            fill_color = QColor(TODO_THEME["done"])
            fill_color.setAlphaF(self._fill_progress)
            p.setBrush(fill_color)
            p.setPen(QPen(QColor(TODO_THEME["done"]), 1.5))
            p.drawEllipse(rect)

            if self._fill_progress > 0.4:
                pen = QPen(QColor(TODO_THEME["bg"]), 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                cx, cy = rect.center().x(), rect.center().y()
                p.drawLine(cx - 4, cy, cx - 1, cy + 3)
                p.drawLine(cx - 1, cy + 3, cx + 4, cy - 3)
        else:
            border_color = QColor(TODO_THEME["accent"]) if self._hovered else QColor(255, 255, 255, 45)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(border_color, 1.5))
            p.drawEllipse(rect)


class _TodoTaskCard(QFrame):
    """Minimalist flat task card with hover trash action and keyboard focus."""

    toggled = pyqtSignal(str, str, bool)  # task_id, title, is_pending
    deleted = pyqtSignal(str, str)        # task_id, title
    focused = pyqtSignal(object)          # self

    def __init__(
        self,
        task_id: str,
        title: str,
        is_pending: bool,
        due_text: str = "",
        due_tone: str = "muted",
        priority: str = "normal",
        notes: str = "",
        done_text: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.task_id = task_id
        self.task_title = title
        self.is_pending = is_pending
        self._selected = False

        self.setObjectName("TodoCard")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._apply_style(selected=False)

        if not is_pending:
            eff = QGraphicsOpacityEffect(self)
            eff.setOpacity(0.60)
            self.setGraphicsEffect(eff)

        row = QHBoxLayout(self)
        row.setContentsMargins(14, 12, 12, 12)
        row.setSpacing(12)

        self._chk = _CircularCheckButton(checked=not is_pending, parent=self)
        self._chk.setToolTip("Mark completed" if is_pending else "Reopen task")
        self._chk.clicked.connect(self._on_check_clicked)
        row.addWidget(self._chk, alignment=Qt.AlignmentFlag.AlignTop)

        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(4)

        self._title_lbl = QLabel(title)
        t_font = QFont(TODO_THEME["font_family"], 11)
        t_font.setPixelSize(15)
        t_font.setStrikeOut(not is_pending)
        self._title_lbl.setFont(t_font)
        self._title_lbl.setWordWrap(True)
        self._title_lbl.setStyleSheet(
            f"color: {TODO_THEME['text_primary'] if is_pending else TODO_THEME['text_secondary']}; "
            "background: transparent; border: none;"
        )
        content.addWidget(self._title_lbl)

        # Single meta row (only shown if there is meta content)
        meta_items: list[QWidget] = []

        if not is_pending and done_text:
            done_lbl = QLabel(done_text)
            df = QFont(TODO_THEME["font_family"], 9)
            df.setPixelSize(13)
            done_lbl.setFont(df)
            done_lbl.setStyleSheet(f"color: {TODO_THEME['text_muted']}; background: transparent; border: none;")
            meta_items.append(done_lbl)
        elif is_pending:
            if due_text:
                tone_color = {
                    "overdue": TODO_THEME["due_overdue"],
                    "today": TODO_THEME["due_today"],
                }.get(due_tone, TODO_THEME["text_muted"])
                due_lbl = QLabel(due_text)
                df = QFont(TODO_THEME["mono_family"], 9)
                df.setPixelSize(13)
                due_lbl.setFont(df)
                due_lbl.setStyleSheet(f"color: {tone_color}; background: transparent; border: none;")
                meta_items.append(due_lbl)

            if priority in ("high", "medium", "low"):
                dot = QLabel("●")
                dot_color = {
                    "high": TODO_THEME["priority_high"],
                    "medium": TODO_THEME["priority_medium"],
                    "low": TODO_THEME["priority_low"],
                }[priority]
                df = QFont(TODO_THEME["font_family"], 8)
                df.setPixelSize(10)
                dot.setFont(df)
                dot.setToolTip(f"{priority.capitalize()} priority")
                dot.setStyleSheet(f"color: {dot_color}; background: transparent; border: none;")
                meta_items.append(dot)

            if notes:
                clean_notes = " ".join(notes.split())
                notes_lbl = QLabel(clean_notes)
                nf = QFont(TODO_THEME["font_family"], 9)
                nf.setPixelSize(13)
                notes_lbl.setFont(nf)
                notes_lbl.setWordWrap(True)
                notes_lbl.setMaximumHeight(QFontMetrics(nf).lineSpacing() * 2 + 2)
                notes_lbl.setStyleSheet(f"color: {TODO_THEME['text_secondary']}; background: transparent; border: none;")
                meta_items.append(notes_lbl)

        if meta_items:
            meta_row = QHBoxLayout()
            meta_row.setContentsMargins(0, 0, 0, 0)
            meta_row.setSpacing(8)
            for w in meta_items:
                meta_row.addWidget(w)
            meta_row.addStretch()
            content.addLayout(meta_row)

        row.addLayout(content, stretch=1)

        self._del_btn = QPushButton("")
        self._del_btn.setIcon(get_uicon("trash", color=TODO_THEME["text_muted"], size=14))
        self._del_btn.setFixedSize(28, 28)
        self._del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._del_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._del_btn.setToolTip("Delete task")
        self._del_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; border: none; border-radius: 6px;
            }}
            QPushButton:hover {{
                background: {TODO_THEME['surface_raised']};
            }}
        """)
        self._del_btn.setVisible(False)
        self._del_btn.clicked.connect(lambda: self.deleted.emit(self.task_id, self.task_title))
        row.addWidget(self._del_btn, alignment=Qt.AlignmentFlag.AlignTop)

    def _apply_style(self, selected: bool):
        border_col = TODO_THEME["focus_border"] if selected else TODO_THEME["border"]
        self.setStyleSheet(f"""
            QFrame#TodoCard {{
                background: {TODO_THEME['surface']};
                border: 1px solid {border_col};
                border-radius: 10px;
            }}
            QFrame#TodoCard:hover {{
                background: {TODO_THEME['surface_raised']};
            }}
        """)

    def _on_check_clicked(self):
        self._chk.animate_to(self.is_pending)
        self.toggled.emit(self.task_id, self.task_title, self.is_pending)

    def enterEvent(self, event):
        self._del_btn.setVisible(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._del_btn.setVisible(False)
        super().leaveEvent(event)

    def focusInEvent(self, event):
        self._selected = True
        self._apply_style(selected=True)
        self.focused.emit(self)
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._selected = False
        self._apply_style(selected=False)
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self._on_check_clicked()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Delete:
            self.deleted.emit(self.task_id, self.task_title)
            event.accept()
            return
        super().keyPressEvent(event)
