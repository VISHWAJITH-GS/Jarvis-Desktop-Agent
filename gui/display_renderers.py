"""Structured content renderers for JARVIS's display panel (lazy-imported on Qt thread)."""

from __future__ import annotations

import csv
import html
import io
import logging
import os
import re
from typing import Callable
from urllib.parse import urlparse

from PyQt6.QtCore import QRect, QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPixmap,
    QTextFormat,
    QTextLength,
    QTextTable,
)
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.domain.display import DisplayPayload, Link
from gui.theme import C

logger = logging.getLogger("gui.display_renderers")

_URL_RE = re.compile(r"(https?://[^\s<>\"']+)")


def _copy_to_clipboard(text: str) -> None:
    cb = QGuiApplication.clipboard()
    if cb is not None:
        cb.setText(text or "")


def _domain_of(url: str) -> str:
    try:
        host = urlparse(url).netloc or ""
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def _flat_btn(label: str, tooltip: str = "") -> QPushButton:
    btn = QPushButton(label)
    btn.setFont(QFont("Montserrat", 7))
    btn.setFixedHeight(20)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        btn.setToolTip(tooltip)
    btn.setStyleSheet(f"""
        QPushButton {{
            background: {C.PRI_GHO};
            color: {C.TEXT_MED};
            border: 1px solid {C.BORDER};
            border-radius: 3px;
            padding: 0 7px;
        }}
        QPushButton:hover {{
            color: {C.WHITE};
            border-color: {C.PRI};
            background: {C.PANEL2};
        }}
    """)
    return btn


class _LinkCard(QFrame):
    """Single search/news result card."""

    def __init__(self, index: int, link: Link, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("LinkCard")
        self.setStyleSheet(f"""
            QFrame#LinkCard {{
                background: {C.PANEL};
                border: 1px solid {C.BORDER};
                border-left: 3px solid {C.PRI};
                border-radius: 4px;
            }}
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(4)

        # Meta line: index + source + published
        meta_parts = [f"#{index}"]
        if link.source:
            meta_parts.append(link.source)
        if link.published:
            meta_parts.append(link.published)
        meta_lbl = QLabel("  ·  ".join(meta_parts))
        meta_lbl.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
        meta_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        lay.addWidget(meta_lbl)

        # Title
        title_lbl = QLabel(link.title or "(Untitled)")
        title_lbl.setWordWrap(True)
        title_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        title_lbl.setFont(QFont("Montserrat", 9, QFont.Weight.DemiBold))
        title_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        lay.addWidget(title_lbl)

        # Snippet with optional expand/collapse
        snippet = (link.snippet or "").strip()
        if snippet:
            self._full_snippet = snippet
            self._expanded = False
            short = snippet[:140].rstrip() + "..." if len(snippet) > 140 else snippet
            self._snip_lbl = QLabel(short)
            self._snip_lbl.setWordWrap(True)
            self._snip_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self._snip_lbl.setFont(QFont("Montserrat", 8))
            self._snip_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
            lay.addWidget(self._snip_lbl)

            if len(snippet) > 140:
                toggle_btn = QPushButton("more")
                toggle_btn.setFont(QFont("Montserrat", 7))
                toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                toggle_btn.setFlat(True)
                toggle_btn.setStyleSheet(f"color: {C.PRI}; background: transparent; border: none; text-align: left; padding: 0;")

                def _toggle():
                    self._expanded = not self._expanded
                    self._snip_lbl.setText(self._full_snippet if self._expanded else short)
                    toggle_btn.setText("less" if self._expanded else "more")

                toggle_btn.clicked.connect(_toggle)
                lay.addWidget(toggle_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        # Action row: Open · domain ↗  + Copy link
        actions = QHBoxLayout()
        actions.setSpacing(6)
        domain = _domain_of(link.url) or "link"
        open_btn = _flat_btn(f"Open · {domain} ↗", tooltip=link.url)
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(link.url)))
        actions.addWidget(open_btn)

        copy_btn = _flat_btn("Copy link", tooltip=link.url)
        copy_btn.clicked.connect(lambda: _copy_to_clipboard(link.url))
        actions.addWidget(copy_btn)
        actions.addStretch()
        lay.addLayout(actions)


def render_links(payload: DisplayPayload, parent: QWidget | None = None) -> QWidget:
    """Render search or news Link items as a scrollable list of cards."""
    scroll = QScrollArea(parent)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setStyleSheet(f"QScrollArea {{ background: {C.DARK}; border: 1px solid {C.BORDER}; border-radius: 3px; }}")

    container = QWidget()
    container.setStyleSheet(f"background: {C.DARK};")
    lay = QVBoxLayout(container)
    lay.setContentsMargins(6, 6, 6, 6)
    lay.setSpacing(6)

    for idx, item in enumerate(payload.items, start=1):
        if isinstance(item, Link):
            lay.addWidget(_LinkCard(idx, item, container))
        elif isinstance(item, dict):
            lay.addWidget(
                _LinkCard(
                    idx,
                    Link(
                        title=str(item.get("title", "")),
                        url=str(item.get("url", "")),
                        source=str(item.get("source", "")),
                        snippet=str(item.get("snippet", "")),
                        published=str(item.get("published", "")),
                    ),
                    container,
                )
            )
    lay.addStretch()
    scroll.setWidget(container)
    return scroll


class _LineNumberArea(QWidget):
    """Line-number gutter for _CodeEditor."""

    def __init__(self, editor: _CodeEditor):
        super().__init__(editor)
        self._editor = editor

    def sizeHint(self) -> QSize:
        return QSize(self._editor.line_number_area_width(), 0)

    def paintEvent(self, event) -> None:
        self._editor.line_number_area_paint_event(event)


class _CodeEditor(QPlainTextEdit):
    """Read-only QPlainTextEdit with line-number gutter and current-line highlight."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._line_area = _LineNumberArea(self)
        self.blockCountChanged.connect(self._update_line_number_area_width)
        self.updateRequest.connect(self._update_line_number_area)
        self.cursorPositionChanged.connect(self._highlight_current_line)
        self._update_line_number_area_width(0)
        self._highlight_current_line()

    def line_number_area_width(self) -> int:
        digits = max(2, len(str(max(1, self.blockCount()))))
        return 10 + self.fontMetrics().horizontalAdvance("9") * digits

    def _update_line_number_area_width(self, _new_block_count: int) -> None:
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def _update_line_number_area(self, rect: QRect, dy: int) -> None:
        if dy:
            self._line_area.scroll(0, dy)
        else:
            self._line_area.update(0, rect.y(), self._line_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self._update_line_number_area_width(0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        cr = self.contentsRect()
        self._line_area.setGeometry(QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))

    def _highlight_current_line(self) -> None:
        selections = []
        sel = QTextEdit.ExtraSelection()
        line_color = QColor(C.PANEL2)
        sel.format.setBackground(line_color)
        sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
        sel.cursor = self.textCursor()
        sel.cursor.clearSelection()
        selections.append(sel)
        self.setExtraSelections(selections)

    def line_number_area_paint_event(self, event) -> None:
        painter = QPainter(self._line_area)
        painter.fillRect(event.rect(), QColor(C.PANEL))
        block = self.firstVisibleBlock()
        block_number = block.blockNumber()
        top = round(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + round(self.blockBoundingRect(block).height())
        painter.setPen(QColor(C.TEXT_DIM))
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                painter.drawText(
                    0,
                    top,
                    self._line_area.width() - 4,
                    self.fontMetrics().height(),
                    Qt.AlignmentFlag.AlignRight,
                    str(block_number + 1),
                )
            block = block.next()
            top = bottom
            bottom = top + round(self.blockBoundingRect(block).height())
            block_number += 1


def render_code(payload: DisplayPayload, parent: QWidget | None = None) -> QWidget:
    """Render syntax-highlighted read-only code with line numbers, badge, Copy, and Wrap toggle."""
    w = QWidget(parent)
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)

    code_text = str(payload.items[0]) if payload.items else payload.raw
    lang = (payload.language or "text").strip()
    line_count = len(code_text.splitlines()) or 1

    bar = QHBoxLayout()
    badge = QLabel(lang.upper())
    badge.setFont(QFont("Montserrat", 7, QFont.Weight.Bold))
    badge.setStyleSheet(
        f"color: {C.PRI}; background: {C.PRI_GHO}; border: 1px solid {C.BORDER}; border-radius: 3px; padding: 1px 6px;"
    )
    bar.addWidget(badge)

    lines_lbl = QLabel(f"{line_count} lines")
    lines_lbl.setFont(QFont("Montserrat", 7))
    lines_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
    bar.addWidget(lines_lbl)
    bar.addStretch()

    wrap_btn = _flat_btn("Wrap")
    wrap_btn.setCheckable(True)
    bar.addWidget(wrap_btn)

    copy_btn = _flat_btn("Copy")

    def _reset_copy():
        try:
            copy_btn.setText("Copy")
        except RuntimeError:
            pass

    def _on_copy():
        _copy_to_clipboard(code_text)
        copy_btn.setText("Copied ✓")
        QTimer.singleShot(1500, _reset_copy)

    copy_btn.clicked.connect(_on_copy)
    bar.addWidget(copy_btn)
    lay.addLayout(bar)

    editor = _CodeEditor()
    editor.setReadOnly(True)
    editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    font = QFont("Cascadia Code")
    font.setFamilies(["Cascadia Code", "Consolas", "Menlo", "monospace"])
    font.setPixelSize(13)
    editor.setFont(font)
    editor.setTabStopDistance(QFontMetrics(font).horizontalAdvance(" ") * 4)
    editor.setPlainText(code_text)
    editor.setStyleSheet(f"""
        QPlainTextEdit {{
            background: {C.DARK};
            color: {C.TEXT};
            border: 1px solid {C.BORDER};
            border-radius: 3px;
            padding: 6px;
            selection-background-color: {C.PRI_GHO};
        }}
    """)

    wrap_btn.toggled.connect(
        lambda checked: editor.setLineWrapMode(
            QPlainTextEdit.LineWrapMode.WidgetWidth if checked else QPlainTextEdit.LineWrapMode.NoWrap
        )
    )

    try:
        from gui.code_highlight import PygmentsHighlighter

        editor._highlighter = PygmentsHighlighter(editor.document(), lang)
    except Exception:
        pass

    lay.addWidget(editor)
    return w


class _NumericTableItem(QTableWidgetItem):
    """QTableWidgetItem that sorts numeric values numerically."""

    def __lt__(self, other: QTableWidgetItem) -> bool:
        try:
            a = float(self.text().replace(",", "").strip())
            b = float(other.text().replace(",", "").strip())
            return a < b
        except ValueError:
            return super().__lt__(other)


def render_table(payload: DisplayPayload, parent: QWidget | None = None) -> QWidget:
    """Render a sortable QTableWidget with Copy-as-CSV/TSV actions."""
    w = QWidget(parent)
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)

    cols = list(payload.columns or [])
    rows = [list(r) for r in (payload.items or [])]

    bar = QHBoxLayout()
    bar.addStretch()

    def _serialize(delimiter: str) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=delimiter)
        if cols:
            writer.writerow(cols)
        writer.writerows(rows)
        return buf.getvalue()

    tsv_btn = _flat_btn("Copy TSV")
    tsv_btn.clicked.connect(lambda: _copy_to_clipboard(_serialize("\t")))
    csv_btn = _flat_btn("Copy CSV")
    csv_btn.clicked.connect(lambda: _copy_to_clipboard(_serialize(",")))
    bar.addWidget(tsv_btn)
    bar.addWidget(csv_btn)
    lay.addLayout(bar)

    table = QTableWidget(len(rows), len(cols))
    if cols:
        table.setHorizontalHeaderLabels([str(c) for c in cols])
    table.verticalHeader().setVisible(False)
    table.setAlternatingRowColors(True)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSortingEnabled(False)
    table.setStyleSheet(f"""
        QTableWidget {{
            background: {C.DARK};
            alternate-background-color: {C.PANEL};
            color: {C.TEXT};
            gridline-color: {C.BORDER};
            border: 1px solid {C.BORDER};
            border-radius: 3px;
        }}
        QHeaderView::section {{
            background: {C.PANEL2};
            color: {C.PRI};
            border: 1px solid {C.BORDER};
            padding: 3px 6px;
            font-weight: bold;
        }}
    """)

    for r_idx, row in enumerate(rows):
        for c_idx in range(len(cols)):
            val = str(row[c_idx]) if c_idx < len(row) else ""
            table.setItem(r_idx, c_idx, _NumericTableItem(val))

    table.resizeColumnsToContents()
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    table.setSortingEnabled(True)
    lay.addWidget(table)
    return w


def render_images(payload: DisplayPayload, parent: QWidget | None = None) -> QWidget:
    """Render a 2-column clickable thumbnail grid, skipping missing files."""
    scroll = QScrollArea(parent)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setStyleSheet(f"QScrollArea {{ background: {C.DARK}; border: 1px solid {C.BORDER}; border-radius: 3px; }}")

    container = QWidget()
    container.setStyleSheet(f"background: {C.DARK};")
    grid = QGridLayout(container)
    grid.setContentsMargins(6, 6, 6, 6)
    grid.setSpacing(8)

    col = 0
    row = 0
    for path in payload.items or []:
        p = str(path)
        if not os.path.isfile(p):
            continue
        pix = QPixmap(p)
        if pix.isNull():
            continue
        scaled = pix.scaled(220, 160, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        btn = QPushButton()
        btn.setIconSize(scaled.size())
        from PyQt6.QtGui import QIcon

        btn.setIcon(QIcon(scaled))
        btn.setToolTip(p)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(f"QPushButton {{ background: {C.PANEL}; border: 1px solid {C.BORDER}; border-radius: 4px; padding: 4px; }}")
        btn.clicked.connect(lambda _=False, fp=p: QDesktopServices.openUrl(QUrl.fromLocalFile(fp)))
        grid.addWidget(btn, row, col)
        col += 1
        if col >= 2:
            col = 0
            row += 1

    scroll.setWidget(container)
    return scroll


def _auto_structure_prose(text: str) -> str:
    """Structure prose into bold headings, short paragraphs, and indented bullet lists."""
    try:
        from ui.display_parse import format_readable_markdown

        return format_readable_markdown(text)
    except Exception:
        return text


class _ResponsiveProseBrowser(QTextBrowser):
    """QTextBrowser whose font size, margins, and readable line measure adapt to display width."""

    def __init__(self, *, has_table: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self._has_table = bool(has_table)
        self._raw_markdown = ""
        self._last_font_px = 0
        self._last_layout_key: tuple[int, int, int] | None = None
        self.setReadOnly(True)
        self.setOpenExternalLinks(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setStyleSheet(f"""
            QTextBrowser {{
                background: {C.DARK};
                color: {C.TEXT};
                border: 1px solid {C.BORDER};
                border-radius: 3px;
                padding: 4px 6px;
                selection-background-color: {C.PRI_GHO};
            }}
            QScrollBar:vertical {{ background: transparent; width: 6px; }}
            QScrollBar::handle:vertical {{ background: {C.BORDER_B}; border-radius: 3px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """)

    def _stretch_tables(self, frame=None) -> None:
        root = frame if frame is not None else self.document().rootFrame()
        for child in root.childFrames():
            if isinstance(child, QTextTable):
                fmt = child.format()
                fmt.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
                child.setFormat(fmt)
            self._stretch_tables(child)

    def _apply_responsive_layout(self) -> None:
        vw = max(280, int(self.width() or 560))
        scr = self.screen() or QGuiApplication.primaryScreen()
        scr_w = scr.availableGeometry().width() if scr is not None else 1280

        if vw < 620 or scr_w <= 1024:
            font_px = 13
            pad_y = 10
            base_pad_x = 12
        elif vw < 1040:
            font_px = 14
            pad_y = 14
            base_pad_x = 20
        elif vw < 1440:
            font_px = 15
            pad_y = 18
            base_pad_x = 28
        else:
            font_px = 16
            pad_y = 22
            base_pad_x = 32

        max_measure = 1140 if self._has_table else 900
        if vw > max_measure + (base_pad_x * 2):
            pad_x = max(base_pad_x, (vw - max_measure) // 2)
        else:
            pad_x = base_pad_x

        layout_key = (font_px, pad_x, pad_y)
        if layout_key == self._last_layout_key:
            return
        self._last_layout_key = layout_key

        font = QFont("Montserrat")
        font.setPixelSize(font_px)
        font.setWeight(QFont.Weight.Normal)
        self.setFont(font)
        self.setViewportMargins(pad_x, pad_y, pad_x, pad_y)
        self.document().setDocumentMargin(4)
        self.document().setDefaultStyleSheet(
            f"""
            body {{ color: {C.TEXT}; line-height: 162%; }}
            h1 {{ color: {C.PRI}; font-weight: 700; font-size: {font_px + 5}px; margin-top: 16px; margin-bottom: 8px; }}
            h2 {{ color: {C.PRI}; font-weight: 700; font-size: {font_px + 3}px; margin-top: 16px; margin-bottom: 7px; }}
            h3, h4 {{ color: {C.PRI}; font-weight: 700; font-size: {font_px + 1}px; margin-top: 14px; margin-bottom: 6px; }}
            p {{ margin-top: 0px; margin-bottom: 11px; }}
            strong, b {{ color: {C.WHITE}; font-weight: 700; }}
            ul, ol {{ margin-top: 2px; margin-bottom: 12px; margin-left: 18px; }}
            li {{ margin-bottom: 5px; line-height: 158%; }}
            table {{ width: 100%; border-collapse: collapse; margin-top: 8px; margin-bottom: 12px; }}
            th, td {{ padding: 6px 10px; }}
            blockquote {{ color: {C.TEXT_DIM}; border-left: 2px solid {C.PRI}; padding-left: 12px; margin: 8px 0px; }}
            code {{ font-family: 'Cascadia Code', Consolas, monospace; background: {C.PANEL2}; padding: 1px 5px; }}
            a {{ color: {C.PRI}; }}
            """
        )
        if self._raw_markdown and font_px != self._last_font_px:
            self.setMarkdown(self._raw_markdown)
        self._last_font_px = font_px
        self._stretch_tables()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_responsive_layout()


def _build_prose_widget(text: str, raw_for_copy: str, parent: QWidget | None = None) -> QWidget:
    """Render a full-width markdown prose/table block with responsive spacing, word count, and Copy."""
    outer = QWidget(parent)
    outer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    outer_lay = QVBoxLayout(outer)
    outer_lay.setContentsMargins(0, 0, 0, 0)
    outer_lay.setSpacing(6)

    display_md = _auto_structure_prose(text)
    has_table = bool(re.search(r"^\s*\|.+\|\s*$", display_md, re.MULTILINE))
    browser = _ResponsiveProseBrowser(has_table=has_table, parent=outer)
    browser._raw_markdown = display_md
    browser._apply_responsive_layout()
    browser.setMarkdown(display_md)
    browser._stretch_tables()

    outer_lay.addWidget(browser, 1)

    word_count = len((raw_for_copy or text).split())
    read_mins = max(1, round(word_count / 200))
    footer = QHBoxLayout()
    meta_lbl = QLabel(f"{word_count} words · {read_mins} min")
    meta_lbl.setFont(QFont("Montserrat", 7))
    meta_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
    footer.addWidget(meta_lbl)
    footer.addStretch()
    copy_btn = _flat_btn("Copy text")
    copy_btn.clicked.connect(lambda: _copy_to_clipboard(raw_for_copy or text))
    footer.addWidget(copy_btn)
    outer_lay.addLayout(footer)
    return outer


def render_text(payload: DisplayPayload, parent: QWidget | None = None) -> QWidget:
    """Render prose or mixed prose + code blocks cleanly."""
    items = payload.items or []
    if items and all(isinstance(b, tuple) and len(b) >= 2 for b in items):
        if len(items) == 1 and items[0][0] == "prose":
            return _build_prose_widget(str(items[0][1]), payload.raw or str(items[0][1]), parent)

        scroll = QScrollArea(parent)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"QScrollArea {{ background: {C.DARK}; border: none; }}")
        container = QWidget()
        lay = QVBoxLayout(container)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(10)
        for block in items:
            if block[0] == "code":
                _, lang, body = block
                lay.addWidget(render_code(DisplayPayload(kind="code", title=payload.title, items=[body], language=lang, raw=body), container))
            else:
                lay.addWidget(_build_prose_widget(str(block[1]), str(block[1]), container))
        lay.addStretch()
        scroll.setWidget(container)
        return scroll

    text = payload.raw or (str(items[0]) if items else "")
    if not text.strip():
        lbl = QLabel("No content received.", parent)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: {C.DARK}; padding: 16px; font-size: 12px;")
        return lbl
    return _build_prose_widget(text, text, parent)


def render_emails(payload: DisplayPayload, parent: QWidget | None = None) -> QWidget:
    """Render structured email list grouped by account."""
    from gui.email_list import EmailListWidget

    err = "" if payload.items else (payload.raw if "couldn't" in (payload.raw or "").lower() or "error" in (payload.raw or "").lower() else "")
    return EmailListWidget(payload.items, error_text=err, parent=parent)


RENDERERS: dict[str, Callable[[DisplayPayload, QWidget | None], QWidget]] = {
    "news": render_links,
    "search": render_links,
    "code": render_code,
    "table": render_table,
    "images": render_images,
    "emails": render_emails,
    "text": render_text,
}


def build_content_widget(payload: DisplayPayload, parent: QWidget | None = None) -> QWidget:
    """Build a renderer widget for payload, falling back to render_text or an error label."""
    fn = RENDERERS.get(payload.kind, render_text)
    try:
        return fn(payload, parent)
    except Exception as exc:
        logger.exception("Renderer %s failed, falling back to render_text: %s", payload.kind, exc)
        if (payload.raw or "").strip():
            return render_text(DisplayPayload(kind="text", title=payload.title, raw=payload.raw), parent)
        lbl = QLabel(f"Display error: {exc}", parent)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"color: {C.ERR}; background: {C.DARK}; padding: 16px; font-size: 12px;")
        return lbl
