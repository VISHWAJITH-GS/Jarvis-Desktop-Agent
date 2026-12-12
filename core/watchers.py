"""
core/watchers.py — Event-Driven Background Watchers for Contact Messages & Antigravity Agent (Linux).

Provides:
1. Contact Notification Watcher (ContactWatcher / ContactNotificationWatcher):
   - Monitors Linux D-Bus desktop notifications (`dbus-monitor`) when watched contacts are configured
   - Fuzzy matching (rapidfuzz / difflib) against watched contacts and app filters
   - High-priority proactive voice interrupt injection into active Gemini Live session
2. Google Antigravity Task Watcher (AntigravityWatcher / AntigravityTaskWatcher):
   - Filesystem / session logs via watchdog.observers.Observer (or lightweight polling fallback)
   - X11 window title monitoring via wmctrl/xdotool for approval prompts
3. Watcher Unified Manager (WatcherManager / WatcherService):
   - Central coordinator orchestrating watchers, deduplication, and thread-safe HUD updates
"""

from __future__ import annotations

import asyncio
import collections
import hashlib
import json
import logging
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("watchers")

try:
    from rapidfuzz import fuzz

    def _fuzzy_match_score(query: str, text: str) -> float:
        if not query or not text:
            return 0.0
        q = query.lower().strip()
        t = text.lower().strip()
        if q in t:
            return 1.0
        return max(fuzz.ratio(q, t), fuzz.partial_ratio(q, t)) / 100.0

except ImportError:
    import difflib

    def _fuzzy_match_score(query: str, text: str) -> float:
        if not query or not text:
            return 0.0
        q = query.lower().strip()
        t = text.lower().strip()
        if q in t:
            return 1.0
        return difflib.SequenceMatcher(None, q, t).ratio()


@dataclass
class ContactMessageAlert:
    contact: str
    app: str
    sender: str
    preview: str
    body: str = ""
    timestamp: float = field(default_factory=time.time)

    def __post_init__(self):
        if not self.body:
            self.body = self.preview


@dataclass
class WatchedContactRule:
    contact_name: str
    app_filter: List[str] = field(default_factory=lambda: ["whatsapp", "telegram", "slack"])
    one_shot: bool = True
    created_at: float = field(default_factory=time.time)

    def matches_app(self, app_name: str) -> bool:
        if not self.app_filter:
            return True
        app_lower = app_name.lower().strip()
        return any(f.lower().strip() in app_lower for f in self.app_filter)


@dataclass
class AntigravityStatusAlert:
    status: str
    task_id: str = ""
    message: str = ""
    workspace: str = ""
    timestamp: float = field(default_factory=time.time)


class ContactWatcher:
    """Watches Linux freedesktop notifications via dbus-monitor for watched contacts."""

    def __init__(self, on_alert: Optional[Callable[[ContactMessageAlert], None]] = None):
        self._on_alert = on_alert
        self._lock = threading.RLock()
        self.watched_contacts: Dict[str, WatchedContactRule] = {}
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._seen_hashes: collections.deque[str] = collections.deque(maxlen=200)
        self._proc: Optional[subprocess.Popen] = None

    def add_watch(self, contact_name: str, app_filter: Optional[List[str]] = None, one_shot: bool = True) -> None:
        key = contact_name.strip().lower()
        if not key:
            return
        with self._lock:
            self.watched_contacts[key] = WatchedContactRule(
                contact_name=contact_name.strip(),
                app_filter=app_filter or ["whatsapp", "telegram", "slack", "chrome", "firefox"],
                one_shot=one_shot,
            )
        self.start()

    def remove_watch(self, contact_name: str) -> bool:
        key = contact_name.strip().lower()
        with self._lock:
            removed = self.watched_contacts.pop(key, None) is not None
            empty = not self.watched_contacts
        if empty:
            self.stop()
        return removed

    def clear_watches(self) -> None:
        with self._lock:
            self.watched_contacts.clear()
        self.stop()

    def start(self) -> None:
        with self._lock:
            if self._running or not self.watched_contacts:
                return
            self._running = True
            self._thread = threading.Thread(target=self._monitor_loop, daemon=True, name="contact-watcher")
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass

    def _process_notification(self, app_name: str, title: str, body: str) -> None:
        h = hashlib.sha1(f"{app_name}:{title}:{body}".encode("utf-8", errors="ignore")).hexdigest()[:16]
        with self._lock:
            if h in self._seen_hashes:
                return
            self._seen_hashes.append(h)
            rules = list(self.watched_contacts.items())

        # Also feed notification_reader buffer
        try:
            from actions.notification_reader import get_notification_reader
            get_notification_reader().record_notification(app_name, title, body)
        except Exception:
            pass

        for key, rule in rules:
            if not rule.matches_app(app_name):
                continue
            score = max(_fuzzy_match_score(rule.contact_name, title), _fuzzy_match_score(rule.contact_name, body))
            if score >= 0.72:
                alert = ContactMessageAlert(
                    contact=rule.contact_name,
                    app=app_name,
                    sender=title or rule.contact_name,
                    preview=body[:160],
                    body=body,
                )
                if rule.one_shot:
                    self.remove_watch(key)
                if self._on_alert:
                    try:
                        self._on_alert(alert)
                    except Exception as e:
                        logger.debug(f"[ContactWatcher] Alert callback error: {e}")

    def _monitor_loop(self) -> None:
        if not shutil.which("dbus-monitor"):
            while self._running:
                time.sleep(2.0)
            return

        try:
            self._proc = subprocess.Popen(
                ["dbus-monitor", "--session", "interface='org.freedesktop.Notifications',member='Notify'"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
            )
            strings: list[str] = []
            while self._running and self._proc and self._proc.stdout:
                line = self._proc.stdout.readline()
                if not line:
                    break
                s = line.strip()
                if s.startswith("method call") and "member=Notify" in s:
                    strings = []
                elif s.startswith('string "'):
                    val = s[8:-1] if s.endswith('"') else s[8:]
                    strings.append(val)
                    # Notify args: app_name(0), app_icon(1), summary(2), body(3)
                    if len(strings) >= 4:
                        self._process_notification(strings[0], strings[2], strings[3])
                        strings = []
        except Exception as e:
            logger.debug(f"[ContactWatcher] dbus-monitor stopped: {e}")
        finally:
            self._running = False


class AntigravityWatcher:
    """Watches Antigravity session logs and X11 window titles for completion/approval."""

    def __init__(self, on_alert: Optional[Callable[[AntigravityStatusAlert], None]] = None):
        self._on_alert = on_alert
        self._lock = threading.RLock()
        self.is_active = False
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._last_state: Dict[str, str] = {}
        self._last_prompt_title: str = ""

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self.is_active = True
            self._thread = threading.Thread(target=self._monitor_loop, daemon=True, name="antigravity-watcher")
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self.is_active = False

    def _check_x11_windows(self) -> None:
        if not shutil.which("wmctrl"):
            return
        try:
            proc = subprocess.run(["wmctrl", "-l"], capture_output=True, text=True, timeout=2)
            if proc.returncode != 0:
                return
            for line in proc.stdout.splitlines():
                low = line.lower()
                if "antigravity" in low and any(k in low for k in ("approve", "review", "waiting", "walkthrough")):
                    if line != self._last_prompt_title:
                        self._last_prompt_title = line
                        if self._on_alert:
                            self._on_alert(
                                AntigravityStatusAlert(
                                    status="WAITING_FOR_APPROVAL",
                                    message="Antigravity IDE window is waiting for your review or approval.",
                                )
                            )
        except Exception:
            pass

    def _monitor_loop(self) -> None:
        brain_dir = Path.home() / ".gemini" / "antigravity" / "brain"
        while self._running:
            try:
                self._check_x11_windows()
                if brain_dir.exists():
                    for conv_dir in brain_dir.iterdir():
                        if not conv_dir.is_dir():
                            continue
                        status_file = conv_dir / ".system_generated" / "status.json"
                        if status_file.exists():
                            try:
                                data = json.loads(status_file.read_text(encoding="utf-8"))
                                st = str(data.get("status", "")).upper()
                                prev = self._last_state.get(conv_dir.name)
                                if st and st != prev:
                                    self._last_state[conv_dir.name] = st
                                    if prev is not None and st in ("COMPLETED", "FAILED", "WAITING_FOR_APPROVAL"):
                                        if self._on_alert:
                                            self._on_alert(
                                                AntigravityStatusAlert(
                                                    status=st,
                                                    task_id=conv_dir.name,
                                                    message=str(data.get("message", f"Antigravity task {st.lower()}.")),
                                                )
                                            )
                            except Exception:
                                pass
            except Exception:
                pass
            time.sleep(3.0)


class WatcherManager:
    """Central service managing background watchers and injecting proactive voice alerts."""

    _instance: Optional["WatcherManager"] = None
    _inst_lock = threading.Lock()

    @classmethod
    def get_instance(cls, player: Any = None, live_session: Any = None) -> "WatcherManager":
        with cls._inst_lock:
            if cls._instance is None:
                cls._instance = cls(live_session=live_session, player=player)
            else:
                if player is not None:
                    cls._instance.player = player
                if live_session is not None:
                    cls._instance.live_session = live_session
            return cls._instance

    def __init__(self, live_session: Any = None, player: Any = None):
        self.live_session = live_session
        self.player = player
        self.contact_watcher = ContactWatcher(on_alert=self._handle_contact_alert)
        self.antigravity_watcher = AntigravityWatcher(on_alert=self._handle_antigravity_alert)

    def start(self) -> None:
        # Watchers start lazily when a contact/task watch is actually added.
        pass

    def stop(self) -> None:
        """Cleanly shutdown all watchers."""
        self.contact_watcher.stop()
        self.antigravity_watcher.stop()

    def watch_contact(self, contact_name: str, app_filter: Optional[List[str]] = None, one_shot: bool = True) -> str:
        self.contact_watcher.add_watch(contact_name, app_filter=app_filter, one_shot=one_shot)
        self.update_hud_badge()
        return f"Watching for notifications from {contact_name}."

    def unwatch_contact(self, contact_name: str) -> str:
        ok = self.contact_watcher.remove_watch(contact_name)
        self.update_hud_badge()
        return f"Stopped watching {contact_name}." if ok else f"No active watch for {contact_name}."

    def watch_antigravity(self) -> str:
        self.antigravity_watcher.start()
        self.update_hud_badge()
        return "Antigravity task watcher started."

    def stop_antigravity_watch(self) -> str:
        self.antigravity_watcher.stop()
        self.update_hud_badge()
        return "Antigravity task watcher stopped."

    # ── Dict-returning wrappers expected by tool_dispatcher ──────────────────
    def watch_contact_messages(self, contact_name: str, app_filter: Optional[List[str]] = None, one_shot: bool = True) -> dict:
        msg = self.watch_contact(contact_name, app_filter=app_filter, one_shot=one_shot)
        return {"status": "done", "message": msg, "contact": contact_name}

    def stop_watching_contact(self, contact_name: str) -> dict:
        msg = self.unwatch_contact(contact_name)
        return {"status": "done", "message": msg, "contact": contact_name}

    def watch_antigravity_task(self, workspace_hint: str = "") -> dict:
        msg = self.watch_antigravity()
        return {"status": "done", "message": msg, "workspace_hint": workspace_hint}

    def stop_watching_antigravity(self) -> dict:
        msg = self.stop_antigravity_watch()
        return {"status": "done", "message": msg}

    def _handle_contact_alert(self, alert: ContactMessageAlert) -> None:
        self.update_hud_badge()
        msg = f"[WATCHER_ALERT] New {alert.app} message from {alert.sender}: {alert.preview}"
        self._inject_voice_alert(msg)

    def _handle_antigravity_alert(self, alert: AntigravityStatusAlert) -> None:
        self.update_hud_badge()
        msg = f"[ANTIGRAVITY_ALERT] {alert.status}: {alert.message}"
        self._inject_voice_alert(msg)

    def _inject_voice_alert(self, prompt_text: str) -> bool:
        session = getattr(self.live_session, "session", None) if self.live_session else None
        loop = getattr(self.live_session, "_loop", None) if self.live_session else None

        if session and loop and not loop.is_closed():
            async def _send_frame():
                if hasattr(session, "send_client_content"):
                    try:
                        await session.send_client_content(
                            turns={"role": "user", "parts": [{"text": prompt_text}]},
                            turn_complete=True,
                        )
                        return True
                    except Exception:
                        pass
                return False

            try:
                if loop.is_running():
                    asyncio.run_coroutine_threadsafe(_send_frame(), loop)
                return True
            except Exception:
                pass

        if self.live_session and hasattr(self.live_session, "speak"):
            try:
                self.live_session.speak(prompt_text)
                return True
            except Exception:
                pass

        try:
            from core import platform_hooks
            spk = platform_hooks.get_hook("speak")
            if spk:
                spk(prompt_text)
                return True
        except Exception:
            pass
        return False

    def update_hud_badge(self) -> None:
        if not self.player:
            return
        badges = []
        with self.contact_watcher._lock:
            contacts = list(self.contact_watcher.watched_contacts.keys())
        if contacts:
            badges.append(f"👁 MSG: {contacts[0]}" + (f" +{len(contacts)-1}" if len(contacts) > 1 else ""))
        if self.antigravity_watcher.is_active:
            badges.append("👁 ANTIGRAVITY")
        if hasattr(self.player, "set_watcher_badge"):
            self.player.set_watcher_badge(" | ".join(badges), bool(badges))


WatcherService = WatcherManager
ContactNotificationWatcher = ContactWatcher
AntigravityTaskWatcher = AntigravityWatcher

__all__ = [
    "ContactMessageAlert",
    "WatchedContactRule",
    "AntigravityStatusAlert",
    "ContactWatcher",
    "ContactNotificationWatcher",
    "AntigravityWatcher",
    "AntigravityTaskWatcher",
    "WatcherManager",
    "WatcherService",
]
