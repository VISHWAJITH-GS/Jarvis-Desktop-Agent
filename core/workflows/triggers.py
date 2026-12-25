"""Lazy, event-driven triggers for core.workflows (schedule, watchdog, psutil, network)."""

from __future__ import annotations

import fnmatch
import logging
import socket
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from core.workflows.models import BATTERY_MONITOR_INTERVAL_S, WorkflowDefinition
from core.workflows.storage import WorkflowStorage, compute_next_schedule_run

logger = logging.getLogger(__name__)


class TriggerManager:
    """Starts only the lightweight listeners needed by active stored workflows."""

    def __init__(
        self,
        storage: WorkflowStorage,
        on_trigger: Callable[[WorkflowDefinition, dict[str, Any]], None],
        on_resume_run: Callable[[str], None],
        *,
        battery_interval_s: float = BATTERY_MONITOR_INTERVAL_S,
        poll_interval_s: float = 5.0,
    ) -> None:
        self.storage = storage
        self.on_trigger = on_trigger
        self.on_resume_run = on_resume_run
        self.battery_interval_s = max(1.0, float(battery_interval_s))
        self.poll_interval_s = max(0.5, float(poll_interval_s))

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._running = False
        self._timer_thread: Optional[threading.Thread] = None
        self._event_thread: Optional[threading.Thread] = None

        # Watchdog observers keyed by resolved watch directory
        self._fs_observers: dict[str, Any] = {}
        self._fs_rules: list[tuple[WorkflowDefinition, Path, str]] = []

        # Hysteresis / state tracking so event triggers fire on transitions only
        self._seen_procs: Optional[set[str]] = None
        self._battery_fired: set[str] = set()
        self._last_online: Optional[bool] = None
        self._last_battery_check: float = 0.0
        self._last_network_check: float = 0.0

    def start(self) -> None:
        with self._lock:
            if self._running:
                self.sync_watchers()
                return
            self._running = True
            self._stop_event.clear()
            self._wake_event.clear()
            self._timer_thread = threading.Thread(
                target=self._timer_loop,
                daemon=True,
                name="workflow-scheduler-timer",
            )
            self._timer_thread.start()
            self.sync_watchers()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_event.set()
            self._wake_event.set()
            self._stop_all_fs_watchers()
            t_timer = self._timer_thread
            t_evt = self._event_thread
            self._timer_thread = None
            self._event_thread = None
        for t in (t_timer, t_evt):
            if t is not None and t.is_alive():
                t.join(timeout=2.0)

    def wakeup(self) -> None:
        self._wake_event.set()
        self.sync_watchers()

    def sync_watchers(self) -> None:
        """Lazily start or stop file/app/battery/network watchers based on active workflows."""
        with self._lock:
            if not self._running:
                return
            file_wfs = self.storage.list_workflows(enabled_only=True, trigger_type="file_download")
            self._reconcile_fs_watchers(file_wfs)

            need_poll = any(
                self.storage.count_active_by_trigger(t) > 0
                for t in ("app_open", "battery", "network")
            )
            if need_poll and (self._event_thread is None or not self._event_thread.is_alive()):
                self._event_thread = threading.Thread(
                    target=self._event_loop,
                    daemon=True,
                    name="workflow-event-monitor",
                )
                self._event_thread.start()
            elif not need_poll:
                self._seen_procs = None
                self._battery_fired.clear()
                self._last_online = None

    def _stop_all_fs_watchers(self) -> None:
        for obs in self._fs_observers.values():
            try:
                obs.stop()
                obs.join(timeout=1.5)
            except Exception:
                pass
        self._fs_observers.clear()
        self._fs_rules.clear()

    def _reconcile_fs_watchers(self, file_wfs: list[WorkflowDefinition]) -> None:
        if not file_wfs:
            if self._fs_observers:
                self._stop_all_fs_watchers()
            return

        rules: list[tuple[WorkflowDefinition, Path, str]] = []
        wanted_dirs: set[Path] = set()
        for wf in file_wfs:
            raw_path = str(wf.trigger.config.get("path") or "~/Downloads").strip()
            watch_dir = Path(raw_path).expanduser().resolve()
            pattern = str(wf.trigger.config.get("pattern") or "*").strip()
            rules.append((wf, watch_dir, pattern))
            if watch_dir.exists() and watch_dir.is_dir():
                wanted_dirs.add(watch_dir)

        self._fs_rules = rules
        wanted_keys = {str(p) for p in wanted_dirs}

        for stale in [k for k in self._fs_observers if k not in wanted_keys]:
            obs = self._fs_observers.pop(stale)
            try:
                obs.stop()
                obs.join(timeout=1.5)
            except Exception:
                pass

        missing = [p for p in wanted_dirs if str(p) not in self._fs_observers]
        if not missing:
            return

        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            logger.debug("[Workflows] watchdog unavailable; file_download trigger disabled.")
            return

        mgr = self

        class _Handler(FileSystemEventHandler):
            def on_created(self, event):  # type: ignore[override]
                if not getattr(event, "is_directory", False):
                    mgr.handle_file_event(str(event.src_path), event_kind="created")

            def on_moved(self, event):  # type: ignore[override]
                if not getattr(event, "is_directory", False):
                    dest = getattr(event, "dest_path", "") or getattr(event, "src_path", "")
                    mgr.handle_file_event(str(dest), event_kind="moved")

        for watch_dir in missing:
            try:
                obs = Observer()
                obs.schedule(_Handler(), str(watch_dir), recursive=bool(any(w.trigger.config.get("recursive") for w, p, _ in rules if p == watch_dir)))
                obs.daemon = True
                obs.start()
                self._fs_observers[str(watch_dir)] = obs
            except Exception as exc:
                logger.warning("[Workflows] Failed starting watchdog on %s: %s", watch_dir, exc)

    def handle_file_event(self, file_path: str, *, event_kind: str = "created") -> int:
        """Match a file event against active file_download workflows (also used in tests)."""
        p = Path(file_path).resolve()
        fired = 0
        with self._lock:
            rules = list(self._fs_rules)
        if not rules:
            for wf in self.storage.list_workflows(enabled_only=True, trigger_type="file_download"):
                watch_dir = Path(str(wf.trigger.config.get("path") or "~/Downloads")).expanduser().resolve()
                pattern = str(wf.trigger.config.get("pattern") or "*").strip()
                rules.append((wf, watch_dir, pattern))
        for wf, watch_dir, pattern in rules:
            try:
                if p.parent == watch_dir or watch_dir in p.parents:
                    if fnmatch.fnmatch(p.name.lower(), pattern.lower()):
                        self.on_trigger(
                            wf,
                            {
                                "event": event_kind,
                                "path": str(p),
                                "filename": p.name,
                                "directory": str(watch_dir),
                            },
                        )
                        fired += 1
            except Exception:
                continue
        return fired

    def check_schedules_once(self, now: Optional[datetime] = None) -> int:
        """Check and enqueue due scheduled workflows and waiting runs."""
        ref = now or datetime.now(timezone.utc)
        now_iso = ref.isoformat()
        count = 0

        for wf, _due_at in self.storage.list_due_workflows(now_iso):
            if (wf.trigger.type or "").lower() == "schedule" and not wf.trigger.config.get("time"):
                self.storage.update_next_run(wf.id, None)
            else:
                nxt = compute_next_schedule_run(wf, ref)
                self.storage.update_next_run(wf.id, nxt)
            self.on_trigger(wf, {"scheduled_at": now_iso})
            count += 1

        for run in self.storage.list_due_waiting_runs(now_iso):
            self.on_resume_run(run.run_id)
            count += 1

        return count

    def _timer_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.check_schedules_once()
                nxt_iso = self.storage.get_next_wakeup_iso()
                wait_s = 30.0
                if nxt_iso:
                    try:
                        dt = datetime.fromisoformat(nxt_iso)
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        delta = (dt - datetime.now(timezone.utc)).total_seconds()
                        wait_s = max(0.1, min(60.0, delta))
                    except ValueError:
                        wait_s = 30.0
                self._wake_event.wait(timeout=wait_s)
                self._wake_event.clear()
            except Exception as exc:
                logger.warning("[Workflows] Timer loop error: %s", exc)
                self._stop_event.wait(timeout=2.0)

    def check_app_open_once(self, running_names: Optional[set[str]] = None) -> int:
        wfs = self.storage.list_workflows(enabled_only=True, trigger_type="app_open")
        if not wfs:
            self._seen_procs = None
            return 0
        if running_names is None:
            import psutil

            running_names = {
                str(p.info.get("name") or "").strip().lower()
                for p in psutil.process_iter(["name"])
                if p.info.get("name")
            }
        else:
            running_names = {n.strip().lower() for n in running_names if n}

        if self._seen_procs is None:
            self._seen_procs = set(running_names)
            return 0

        newly_opened = running_names - self._seen_procs
        self._seen_procs = set(running_names)
        if not newly_opened:
            return 0

        fired = 0
        for wf in wfs:
            target = str(wf.trigger.config.get("app") or wf.trigger.config.get("process") or "").strip().lower()
            if not target:
                continue
            matched = [p for p in newly_opened if target in p]
            if matched:
                self.on_trigger(wf, {"app": matched[0], "process": matched[0]})
                fired += 1
        return fired

    def check_battery_once(self, percent: Optional[float] = None, plugged: Optional[bool] = None) -> int:
        wfs = self.storage.list_workflows(enabled_only=True, trigger_type="battery")
        if not wfs:
            self._battery_fired.clear()
            return 0
        if percent is None:
            import psutil

            batt = psutil.sensors_battery()
            if batt is None:
                return 0
            percent = float(batt.percent)
            plugged = bool(batt.power_plugged)

        fired = 0
        for wf in wfs:
            threshold = float(wf.trigger.config.get("below_percent", wf.trigger.config.get("threshold", 20)))
            require_unplugged = bool(wf.trigger.config.get("unplugged_only", True))
            if require_unplugged and plugged:
                self._battery_fired.discard(wf.id)
                continue
            if percent <= threshold:
                if wf.id not in self._battery_fired:
                    self._battery_fired.add(wf.id)
                    self.on_trigger(wf, {"percent": percent, "power_plugged": bool(plugged)})
                    fired += 1
            else:
                self._battery_fired.discard(wf.id)
        return fired

    def check_network_once(self, online: Optional[bool] = None) -> int:
        wfs = self.storage.list_workflows(enabled_only=True, trigger_type="network")
        if not wfs:
            self._last_online = None
            return 0
        if online is None:
            online = _probe_online()
        if self._last_online is None:
            self._last_online = online
            return 0
        if online == self._last_online:
            return 0
        self._last_online = online

        fired = 0
        for wf in wfs:
            want = wf.trigger.config.get("online", True)
            if bool(want) == bool(online):
                self.on_trigger(wf, {"online": bool(online)})
                fired += 1
        return fired

    def _event_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                now = time.monotonic()
                if self.storage.count_active_by_trigger("app_open") > 0:
                    self.check_app_open_once()
                if self.storage.count_active_by_trigger("battery") > 0 and (
                    now - self._last_battery_check >= self.battery_interval_s
                ):
                    self._last_battery_check = now
                    self.check_battery_once()
                if self.storage.count_active_by_trigger("network") > 0 and (
                    now - self._last_network_check >= self.poll_interval_s
                ):
                    self._last_network_check = now
                    self.check_network_once()

                still_needed = any(
                    self.storage.count_active_by_trigger(t) > 0
                    for t in ("app_open", "battery", "network")
                )
                if not still_needed:
                    return
            except Exception as exc:
                logger.debug("[Workflows] Event monitor error: %s", exc)
            self._stop_event.wait(timeout=self.poll_interval_s)


def _probe_online(timeout_s: float = 1.5) -> bool:
    try:
        with socket.create_connection(("1.1.1.1", 53), timeout=timeout_s):
            return True
    except OSError:
        return False
