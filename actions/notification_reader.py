"""
actions/notification_reader.py — Linux Desktop Notification Center Reader & Summarizer.

Captures incoming freedesktop D-Bus notifications (`org.freedesktop.Notifications`)
in-memory (when dbus-monitor is available and started on demand) and supports
reading, filtering by app, and summarizing notifications via Gemini.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

from core import gemini, outcome

logger = logging.getLogger(__name__)


@dataclass
class DesktopNotification:
    id: str
    app_name: str
    title: str
    body: str
    timestamp: str = field(default_factory=lambda: datetime.now().strftime("%I:%M %p"))
    read: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "app_name": self.app_name,
            "title": self.title,
            "body": self.body,
            "timestamp": self.timestamp,
        }

    def format_speech(self) -> str:
        if self.title and self.body:
            return f"From {self.app_name}: {self.title} — {self.body}"
        if self.title:
            return f"From {self.app_name}: {self.title}"
        if self.body:
            return f"From {self.app_name}: {self.body}"
        return f"Notification from {self.app_name}."


class NotificationReader:
    """Linux freedesktop notification reader with lightweight in-memory D-Bus buffer."""

    def __init__(self, max_items: int = 50):
        self._read_hashes: set[str] = set()
        self._history: deque[DesktopNotification] = deque(maxlen=max_items)
        self._lock = threading.Lock()
        self._monitor_started = False

    def record_notification(self, app_name: str, title: str, body: str) -> None:
        nid = hashlib.sha1(f"{app_name}:{title}:{body}:{time.time()}".encode("utf-8", errors="ignore")).hexdigest()[:12]
        with self._lock:
            self._history.appendleft(
                DesktopNotification(id=nid, app_name=app_name or "System", title=title or "", body=body or "")
            )

    def get_notifications(
        self,
        app_filter: Optional[str] = None,
        unread_only: bool = False,
        limit: int = 8,
    ) -> outcome.ActionResult:
        with self._lock:
            items = list(self._history)

        if app_filter:
            f = app_filter.strip().lower()
            items = [n for n in items if f in n.app_name.lower() or f in n.title.lower()]
        if unread_only:
            items = [n for n in items if not n.read]

        items = items[: max(1, limit)]
        for n in items:
            n.read = True

        if not items:
            msg = (
                f"No recent desktop notifications found"
                + (f" for {app_filter}" if app_filter else "")
                + "."
            )
            return outcome.ActionResult(
                status=outcome.STATUS_DONE,
                action="read_notifications",
                success=True,
                verified=True,
                message=msg,
                data={"count": 0, "notifications": []},
                evidence="Checked Linux notification buffer.",
            )

        speech_lines = [n.format_speech() for n in items]
        return outcome.ActionResult(
            status=outcome.STATUS_DONE,
            action="read_notifications",
            success=True,
            verified=True,
            message=" ".join(speech_lines),
            data={"count": len(items), "notifications": [n.to_dict() for n in items]},
            evidence="Read Linux desktop notifications.",
        )

    def summarize_notifications(self, app_filter: Optional[str] = None) -> outcome.ActionResult:
        res = self.get_notifications(app_filter=app_filter, limit=10)
        notifs_data = res.data.get("notifications", [])
        if not notifs_data:
            return res

        raw_text = "\n".join(f"{n['app_name']}: {n['title']} - {n['body']}" for n in notifs_data)
        prompt = (
            "Summarize the following Linux desktop notifications in 2 polite, concise sentences. "
            "Highlight the most important messages and who they are from:\n\n"
            f"{raw_text}"
        )
        try:
            summary = gemini.text(prompt, tier=gemini.FAST, timeout_ms=5000)
            if summary and summary.strip():
                return outcome.ActionResult(
                    status=outcome.STATUS_DONE,
                    action="summarize_notifications",
                    success=True,
                    verified=True,
                    message=summary.strip(),
                    data={"count": len(notifs_data), "summary": summary.strip()},
                    evidence="Summarized notifications using Gemini.",
                )
        except Exception:
            pass
        return res


def send_desktop_notification(title: str, body: str = "") -> bool:
    """Send a Linux desktop notification via notify-send."""
    if not shutil.which("notify-send"):
        return False
    try:
        subprocess.Popen(["notify-send", title, body], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


_DEFAULT_READER: Optional[NotificationReader] = None


def get_notification_reader() -> NotificationReader:
    global _DEFAULT_READER
    if _DEFAULT_READER is None:
        _DEFAULT_READER = NotificationReader()
    return _DEFAULT_READER


def notification_center(parameters: dict = None, player=None, **kwargs) -> str:
    """Auto-discovered tool handler for Linux Desktop Notification Center."""
    params = dict(parameters or {})
    params.update(kwargs)

    action = (params.get("action") or "read").lower().strip()
    app_filter = params.get("app") or params.get("application") or params.get("sender")
    unread_only = bool(params.get("unread_only", False))
    limit = int(params.get("limit") or 8)

    reader = get_notification_reader()

    if action in ("summarize", "summary", "summarize_notifications"):
        res = reader.summarize_notifications(app_filter=app_filter)
    else:
        res = reader.get_notifications(app_filter=app_filter, unread_only=unread_only, limit=limit)

    if player:
        if hasattr(player, "write_log"):
            player.write_log(f"[Notifications] 🔔 Checked notification center ({res.data.get('count', 0)} items)")
        if hasattr(player, "show_content") and res.message:
            player.show_content("Notification Center", res.message)

    from core.permissions import set_untrusted_context

    set_untrusted_context(True)
    return outcome.untrusted("notifications", res.to_speech_text())


TOOL = {
    "name": "notification_center",
    "description": (
        "Accesses the Linux desktop notification center to retrieve, read, and summarize recent notifications. "
        "Actions: read (default) | summarize."
    ),
    "brief": "Reads, filters, and summarizes recent Linux desktop notifications.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "read | summarize | messages"},
            "app": {"type": "STRING", "description": "Optional application name to filter notifications by."},
            "unread_only": {"type": "BOOLEAN", "description": "Whether to only return unread notifications."},
        },
        "required": [],
    },
    "handler": notification_center,
}
