"""
gui/email_list.py — Structured, themed EmailListWidget for the JARVIS HUD.

Renders grouped, collapsible account sections with clean email cards,
unread indicators, relative timestamps, hover/click row actions,
empty/error states, and plain-text copy support.
"""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
from email.utils import parseaddr, parsedate_to_datetime
import webbrowser
from typing import Any

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QFont, QFontMetrics
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from gui.theme import C


# ── Pure Data / Formatting Helpers (unit-testable without Qt) ────────────────

def parse_sender(raw_from: str) -> tuple[str, str]:
    """Split a 'From' header into (display_name, email_address)."""
    raw = str(raw_from or "").strip()
    if not raw:
        return ("Unknown Sender", "")
    name, addr = parseaddr(raw)
    name = name.strip().strip('"').strip("'")
    addr = addr.strip()
    if not name and addr:
        name = addr.split("@", 1)[0]
    elif not name and not addr:
        name = raw
    return (name or "Unknown Sender", addr)


def format_relative_time(raw_ts: str, now: datetime | None = None) -> str:
    """Format an ISO-8601 or RFC-2822 timestamp into a short relative string."""
    s = str(raw_ts or "").strip()
    if not s:
        return ""
    dt: datetime | None = None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        try:
            dt = parsedate_to_datetime(s)
        except Exception:
            return s[:16]
    if dt is None:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    diff = max(0, int((ref - dt).total_seconds()))
    if diff < 60:
        return "just now"
    if diff < 3600:
        return f"{diff // 60}m ago"
    if diff < 86400:
        return f"{diff // 3600}h ago"
    days = diff // 86400
    if days == 1:
        return "Yesterday"
    if days < 7:
        return f"{days}d ago"
    return dt.strftime("%b %d")


def normalize_email_items(items: list[Any]) -> list[dict[str, Any]]:
    """
    Normalize EmailItem/dict objects into clean plain-text dicts.
    Dedupes identical non-empty thread_id across accounts; otherwise keeps each account separate.
    """
    seen_threads: set[str] = set()
    out: list[dict[str, Any]] = []
    for raw in items or []:
        if hasattr(raw, "__dict__"):
            d = dict(vars(raw))
        elif isinstance(raw, dict):
            d = dict(raw)
        else:
            continue

        account = str(d.get("account") or "Default").strip() or "Default"
        thread_id = str(d.get("thread_id") or "").strip()
        if thread_id:
            if thread_id in seen_threads:
                continue
            seen_threads.add(thread_id)

        sender_name = str(d.get("sender_name") or "").strip()
        sender_email = str(d.get("sender_email") or "").strip()
        if not sender_name and not sender_email:
            sender_name, sender_email = parse_sender(str(d.get("from") or ""))
        elif not sender_name:
            sender_name = sender_email.split("@", 1)[0] if "@" in sender_email else sender_email

        subject = str(d.get("subject") or "").strip() or "(No Subject)"
        snippet = str(d.get("snippet") or "").strip()
        received_at = str(d.get("received_at") or d.get("date") or "").strip()
        unread = bool(d.get("unread", False))
        message_id = str(d.get("message_id") or d.get("id") or "").strip()

        out.append({
            "account": account,
            "sender_name": sender_name,
            "sender_email": sender_email,
            "subject": subject,
            "snippet": snippet,
            "received_at": received_at,
            "unread": unread,
            "thread_id": thread_id,
            "message_id": message_id,
        })
    return out


def format_emails_plain_text(items: list[dict[str, Any]]) -> str:
    """Build a clean plain-text representation for clipboard copy."""
    if not items:
        return "No new emails."
    grouped: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
    for it in items:
        grouped.setdefault(it.get("account", "Default"), []).append(it)

    blocks: list[str] = []
    for acct, acct_items in grouped.items():
        lines = [f"{acct} ({len(acct_items)} emails)"]
        for idx, it in enumerate(acct_items, 1):
            sender = it["sender_name"]
            if it["sender_email"]:
                sender = f"{sender} <{it['sender_email']}>"
            ts = format_relative_time(it.get("received_at", ""))
            ts_part = f" [{ts}]" if ts else ""
            lines.append(f"  {idx}. {sender}{ts_part}")
            lines.append(f"     {it['subject']}")
            if it.get("snippet"):
                lines.append(f"     {it['snippet']}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


# ── Qt Widgets ───────────────────────────────────────────────────────────────

class _EmailRowWidget(QFrame):
    """Single email card/row with hover highlight, selection, and quick actions."""

    def __init__(self, item: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.item = item
        self._selected = False
        self.setObjectName("EmailRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(3)

        # Line 1: Unread dot + Sender Name + Sender Email + Relative Time
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)

        if item.get("unread"):
            dot = QLabel("●", self)
            dot.setFixedWidth(10)
            dot.setStyleSheet(f"color: {C.PRI}; font-size: 9px; background: transparent; border: none;")
            top.addWidget(dot)

        name_lbl = QLabel(self)
        name_font = QFont("Montserrat", 10)
        name_font.setBold(True)
        name_lbl.setFont(name_font)
        name_lbl.setText(item["sender_name"])
        name_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        top.addWidget(name_lbl)

        if item.get("sender_email"):
            addr_lbl = QLabel(f"<{item['sender_email']}>", self)
            addr_lbl.setFont(QFont("Montserrat", 9))
            addr_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
            top.addWidget(addr_lbl)

        top.addStretch(1)

        rel = format_relative_time(item.get("received_at", ""))
        if rel:
            ts_lbl = QLabel(rel, self)
            ts_lbl.setFont(QFont("Montserrat", 8))
            ts_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
            top.addWidget(ts_lbl)

        root.addLayout(top)

        # Line 2: Subject (elided to 1 line, full text in tooltip)
        subj_lbl = QLabel(self)
        subj_lbl.setFont(QFont("Montserrat", 10))
        subj_lbl.setToolTip(item["subject"])
        fm = QFontMetrics(subj_lbl.font())
        elided_subj = fm.elidedText(item["subject"], Qt.TextElideMode.ElideRight, 420)
        subj_lbl.setText(elided_subj)
        subj_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        root.addWidget(subj_lbl)

        # Optional snippet
        if item.get("snippet"):
            snip_lbl = QLabel(self)
            snip_lbl.setFont(QFont("Montserrat", 8))
            elided_snip = QFontMetrics(snip_lbl.font()).elidedText(
                item["snippet"], Qt.TextElideMode.ElideRight, 420
            )
            snip_lbl.setText(elided_snip)
            snip_lbl.setToolTip(item["snippet"])
            snip_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
            root.addWidget(snip_lbl)

        # Quick action bar (shown on hover/select)
        self._actions_bar = QWidget(self)
        act_lay = QHBoxLayout(self._actions_bar)
        act_lay.setContentsMargins(0, 4, 0, 0)
        act_lay.setSpacing(6)

        btn_open = QPushButton("Open in Gmail", self._actions_bar)
        btn_copy = QPushButton("Copy", self._actions_bar)
        for btn in (btn_open, btn_copy):
            btn.setFont(QFont("Montserrat", 8))
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setStyleSheet(
                f"QPushButton {{ color: {C.TEXT}; background: {C.PANEL}; "
                f"border: none; border-radius: 4px; padding: 2px 8px; }}"
                f"QPushButton:hover {{ background: {C.PANEL2}; color: {C.PRI}; }}"
            )
        btn_open.clicked.connect(self._open_in_gmail)
        btn_copy.clicked.connect(self._copy_row)
        act_lay.addWidget(btn_open)
        act_lay.addWidget(btn_copy)
        act_lay.addStretch(1)
        self._actions_bar.setVisible(False)
        root.addWidget(self._actions_bar)

        self._apply_style(hovered=False)

    def _apply_style(self, hovered: bool = False) -> None:
        bg = C.PRI_DIM if (self._selected or hovered) else "transparent"
        self.setStyleSheet(
            f"#EmailRow {{ background: {bg}; border: none; border-radius: 4px; }}"
        )

    def enterEvent(self, event) -> None:
        self._actions_bar.setVisible(True)
        self._apply_style(hovered=True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if not self._selected:
            self._actions_bar.setVisible(False)
        self._apply_style(hovered=False)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        self._selected = not self._selected
        self._actions_bar.setVisible(self._selected)
        self._apply_style(hovered=True)
        super().mousePressEvent(event)

    def _open_in_gmail(self) -> None:
        tid = self.item.get("thread_id") or ""
        url = f"https://mail.google.com/mail/u/0/#inbox/{tid}" if tid else "https://mail.google.com/mail/u/0/#inbox"
        try:
            QDesktopServices.openUrl(QUrl(url))
        except Exception:
            webbrowser.open(url)

    def _copy_row(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            txt = f"{self.item['sender_name']} <{self.item['sender_email']}>\n{self.item['subject']}"
            if self.item.get("snippet"):
                txt += f"\n{self.item['snippet']}"
            cb.setText(txt)


class _AccountSectionWidget(QWidget):
    """Collapsible account group with pill header and count badge."""

    def __init__(self, account: str, items: list[dict[str, Any]], parent: QWidget | None = None):
        super().__init__(parent)
        self._collapsed = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 6)
        root.setSpacing(2)

        hdr = QPushButton(self)
        hdr.setCursor(Qt.CursorShape.PointingHandCursor)
        hdr.setFlat(True)
        hdr.setStyleSheet(
            f"QPushButton {{ text-align: left; background: {C.PANEL}; "
            f"border: none; border-radius: 6px; padding: 5px 10px; }}"
            f"QPushButton:hover {{ background: {C.PANEL2}; }}"
        )

        hdr_lay = QHBoxLayout(hdr)
        hdr_lay.setContentsMargins(8, 2, 8, 2)
        hdr_lay.setSpacing(8)

        self._chev = QLabel("▾", hdr)
        self._chev.setStyleSheet(f"color: {C.PRI}; font-size: 11px; background: transparent; border: none;")
        hdr_lay.addWidget(self._chev)

        acct_lbl = QLabel(account, hdr)
        acct_font = QFont("Montserrat", 9)
        acct_font.setBold(True)
        acct_lbl.setFont(acct_font)
        acct_lbl.setStyleSheet(f"color: {C.TEXT}; background: transparent; border: none;")
        hdr_lay.addWidget(acct_lbl)

        hdr_lay.addStretch(1)

        count_lbl = QLabel(f"{len(items)} email{'s' if len(items) != 1 else ''}", hdr)
        count_lbl.setFont(QFont("Montserrat", 8))
        count_lbl.setStyleSheet(
            f"color: {C.PRI}; background: {C.PRI_DIM}; border: none; "
            f"border-radius: 8px; padding: 1px 7px;"
        )
        hdr_lay.addWidget(count_lbl)

        hdr.clicked.connect(self._toggle)
        root.addWidget(hdr)

        self._body = QWidget(self)
        body_lay = QVBoxLayout(self._body)
        body_lay.setContentsMargins(4, 2, 4, 2)
        body_lay.setSpacing(0)
        for it in items:
            body_lay.addWidget(_EmailRowWidget(it, self._body))
        root.addWidget(self._body)

    def _toggle(self) -> None:
        self._collapsed = not self._collapsed
        self._body.setVisible(not self._collapsed)
        self._chev.setText("▸" if self._collapsed else "▾")


class EmailListWidget(QWidget):
    """Dedicated structured email list widget for the JARVIS HUD display panel."""

    def __init__(
        self,
        items: list[Any],
        error_text: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._items = normalize_email_items(items)
        self._error_text = str(error_text or "").strip()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        if self._error_text and not self._items:
            err_lbl = QLabel(f"Couldn't reach Gmail — {self._error_text}", self)
            err_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            err_lbl.setWordWrap(True)
            err_lbl.setFont(QFont("Montserrat", 10))
            err_lbl.setStyleSheet(f"color: {C.RED}; padding: 20px; background: transparent;")
            root.addWidget(err_lbl)
            return

        if not self._items:
            empty_lbl = QLabel("No new emails", self)
            empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_lbl.setFont(QFont("Montserrat", 10))
            empty_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; padding: 20px; background: transparent;")
            root.addWidget(empty_lbl)
            return

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        container = QWidget(scroll)
        container.setStyleSheet("background: transparent; border: none;")
        c_lay = QVBoxLayout(container)
        c_lay.setContentsMargins(4, 4, 4, 4)
        c_lay.setSpacing(6)

        grouped: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        for it in self._items:
            grouped.setdefault(it["account"], []).append(it)

        for acct, acct_items in grouped.items():
            c_lay.addWidget(_AccountSectionWidget(acct, acct_items, container))
        c_lay.addStretch(1)

        scroll.setWidget(container)
        root.addWidget(scroll, 1)

        # Footer: summary count + Copy text button
        footer = QHBoxLayout()
        footer.setContentsMargins(6, 2, 6, 2)
        summary_lbl = QLabel(
            f"{len(self._items)} email{'s' if len(self._items) != 1 else ''} · "
            f"{len(grouped)} account{'s' if len(grouped) != 1 else ''}",
            self,
        )
        summary_lbl.setFont(QFont("Montserrat", 8))
        summary_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        footer.addWidget(summary_lbl)
        footer.addStretch(1)

        copy_btn = QPushButton("Copy text", self)
        copy_btn.setFont(QFont("Montserrat", 8))
        copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_btn.setStyleSheet(
            f"QPushButton {{ color: {C.TEXT}; background: {C.PANEL}; "
            f"border: none; border-radius: 4px; padding: 3px 10px; }}"
            f"QPushButton:hover {{ background: {C.PANEL2}; color: {C.PRI}; }}"
        )
        copy_btn.clicked.connect(self._copy_all)
        footer.addWidget(copy_btn)
        root.addLayout(footer)

    def _copy_all(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(format_emails_plain_text(self._items))
