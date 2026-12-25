"""
core/scheduler.py — Persistent local scheduler, polling triggers, workflows, and background task runner.

Safety:
- Unattended jobs may execute only READ_ONLY and NORMAL actions by default.
- SENSITIVE/DESTRUCTIVE steps require explicit pre_approved=True at creation.
- Global kill switch stops all scheduled & background runs immediately.
- Max concurrency capped at 2.
"""

from __future__ import annotations

import copy
import json
import logging
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo

from croniter import croniter

from memory.config_manager import get_user_data_dir

logger = logging.getLogger(__name__)

MAX_WORKFLOW_STEPS = 10
MAX_CONCURRENCY = 2


def validate_workflow(steps: list[dict[str, Any]]) -> tuple[bool, str]:
    """Validate an ordered workflow (max 10 steps, no loops, valid tool/skill)."""
    if not isinstance(steps, list) or not steps:
        return False, "Workflow must contain at least 1 step"
    if len(steps) > MAX_WORKFLOW_STEPS:
        return False, f"Workflow exceeds max {MAX_WORKFLOW_STEPS} steps"
    for idx, st in enumerate(steps):
        if not isinstance(st, dict):
            return False, f"Step {idx} must be a dict"
        if not st.get("tool") and not st.get("skill"):
            return False, f"Step {idx} must specify 'tool' or 'skill'"
        if "loop" in st or "while" in st or "for" in st:
            return False, f"Step {idx} contains disallowed loop construct"
    return True, "ok"


def _resolve_prev_placeholders(obj: Any, prev_data: dict[str, Any]) -> Any:
    if isinstance(obj, str):
        out = obj
        for k, v in (prev_data or {}).items():
            out = out.replace("{prev.data." + str(k) + "}", str(v))
        return out
    if isinstance(obj, dict):
        return {k: _resolve_prev_placeholders(v, prev_data) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_resolve_prev_placeholders(v, prev_data) for v in obj]
    return obj


class Scheduler:
    """Persistent timezone-aware scheduler with safety gates, triggers, and background tasks."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        now_fn: Optional[Callable[[], datetime]] = None,
        dispatcher: Optional[Callable[[str, dict[str, Any]], Any]] = None,
        permission_lookup: Optional[Callable[[str], str]] = None,
        on_deliver: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self._db_path = Path(db_path) if db_path else (get_user_data_dir() / "scheduler.db")
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._dispatcher = dispatcher
        self._permission_lookup = permission_lookup
        self._on_deliver = on_deliver
        self._lock = threading.Lock()
        self._sem = threading.Semaphore(MAX_CONCURRENCY)
        self._killed = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._bg_tasks: dict[str, dict[str, Any]] = {}
        self._active_cancels: dict[str, threading.Event] = {}
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    schedule_type TEXT NOT NULL,
                    schedule_spec TEXT NOT NULL,
                    action_type TEXT NOT NULL,
                    action_payload TEXT NOT NULL,
                    missed_policy TEXT DEFAULT 'run_once',
                    enabled INTEGER DEFAULT 1,
                    pre_approved INTEGER DEFAULT 0,
                    next_run TEXT,
                    last_run TEXT,
                    last_status TEXT DEFAULT '',
                    consecutive_failures INTEGER DEFAULT 0,
                    cooldown_s INTEGER DEFAULT 0,
                    max_runs_per_hour INTEGER DEFAULT 12,
                    max_retries INTEGER DEFAULT 0,
                    retry_backoff_s REAL DEFAULT 1.0,
                    timeout_s REAL DEFAULT 0.0,
                    created_at TEXT NOT NULL
                )
                """
            )
            for col_sql in (
                "ALTER TABLE jobs ADD COLUMN max_retries INTEGER DEFAULT 0",
                "ALTER TABLE jobs ADD COLUMN retry_backoff_s REAL DEFAULT 1.0",
                "ALTER TABLE jobs ADD COLUMN timeout_s REAL DEFAULT 0.0",
            ):
                try:
                    conn.execute(col_sql)
                except sqlite3.OperationalError:
                    pass
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    trigger_type TEXT NOT NULL,
                    statuses TEXT NOT NULL,
                    duration_s REAL NOT NULL,
                    timestamp TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS task_run_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    success INTEGER NOT NULL DEFAULT 0,
                    attempt INTEGER NOT NULL DEFAULT 1,
                    result TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT ''
                )
                """
            )

    def kill_all(self) -> None:
        """Global kill switch: stop all scheduled and background runs immediately."""
        self._killed = True
        self._stop_event.set()
        with self._lock:
            for ev in self._active_cancels.values():
                ev.set()
            for t in self._bg_tasks.values():
                if t.get("status") == "running":
                    t["status"] = "cancelled"

    def reset_kill_switch(self) -> None:
        self._killed = False
        self._stop_event.clear()

    def is_killed(self) -> bool:
        return self._killed

    def create_job(
        self,
        name: str,
        schedule_type: str,
        schedule_spec: dict[str, Any],
        action_type: str,
        action_payload: dict[str, Any],
        missed_policy: str = "run_once",
        pre_approved: bool = False,
        cooldown_s: int = 0,
        max_runs_per_hour: int = 12,
        max_retries: int = 0,
        retry_backoff_s: float = 1.0,
        timeout_s: float = 0.0,
    ) -> dict[str, Any]:
        if action_type == "workflow":
            ok, msg = validate_workflow(action_payload.get("steps", []))
            if not ok:
                raise ValueError(msg)
        if (schedule_type or "").lower() == "cron":
            expr = str(schedule_spec.get("expr") or schedule_spec.get("cron") or "").strip()
            if not expr or not croniter.is_valid(expr):
                raise ValueError(f"Invalid cron expression: {expr!r}")

        job_id = uuid.uuid4().hex[:12]
        now = self._now_fn()
        next_run = self._compute_next_run(schedule_type, schedule_spec, now)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, name, schedule_type, schedule_spec, action_type, action_payload,
                    missed_policy, enabled, pre_approved, next_run, cooldown_s,
                    max_runs_per_hour, max_retries, retry_backoff_s, timeout_s, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    str(name),
                    str(schedule_type),
                    json.dumps(schedule_spec, ensure_ascii=False),
                    str(action_type),
                    json.dumps(action_payload, ensure_ascii=False),
                    str(missed_policy or "run_once"),
                    1 if pre_approved else 0,
                    next_run.isoformat() if next_run else None,
                    int(cooldown_s or 0),
                    int(max_runs_per_hour or 12),
                    max(0, int(max_retries or 0)),
                    max(0.0, float(retry_backoff_s or 0.0)),
                    max(0.0, float(timeout_s or 0.0)),
                    now.isoformat(),
                ),
            )
        return self.get_job(job_id)  # type: ignore[return-value]

    def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row else None

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY created_at DESC").fetchall()
        return [self._row_to_job(r) for r in rows]

    def pause_job(self, job_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE jobs SET enabled = 0 WHERE id = ?", (job_id,))
            return cur.rowcount > 0

    def resume_job(self, job_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE jobs SET enabled = 1, consecutive_failures = 0 WHERE id = ?", (job_id,))
            return cur.rowcount > 0

    def delete_job(self, job_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            return cur.rowcount > 0

    def get_audit_history(self, job_id: Optional[str] = None, limit: int = 20) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 20), 100))
        with self._lock, self._connect() as conn:
            if job_id:
                rows = conn.execute(
                    "SELECT * FROM audit_log WHERE job_id = ? ORDER BY id DESC LIMIT ?",
                    (job_id, lim),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        return [dict(r) for r in rows]

    def get_task_run_logs(self, task_id: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 50), 200))
        with self._lock, self._connect() as conn:
            if task_id:
                rows = conn.execute(
                    "SELECT * FROM task_run_logs WHERE task_id = ? ORDER BY id DESC LIMIT ?",
                    (task_id, lim),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM task_run_logs ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        return [
            {
                "id": r["id"],
                "task_id": r["task_id"],
                "started_at": r["started_at"],
                "finished_at": r["finished_at"],
                "success": bool(r["success"]),
                "attempt": r["attempt"],
                "result": r["result"],
                "error": r["error"],
            }
            for r in rows
        ]

    def cancel_job_run(self, job_id: str) -> bool:
        """Signal cancellation for a currently running scheduled job."""
        with self._lock:
            ev = self._active_cancels.get(job_id)
            if ev is not None:
                ev.set()
                return True
        return False

    def _is_step_allowed_unattended(self, tool_name: str, pre_approved: bool) -> bool:
        if pre_approved:
            return True
        tier = "normal"
        if self._permission_lookup:
            tier = str(self._permission_lookup(tool_name) or "normal").lower()
        else:
            from core.permissions import ACTION_PERMISSIONS

            tier = str(ACTION_PERMISSIONS.get(tool_name, "normal")).lower()
        return tier in ("read_only", "normal", "immediate")

    def run_job_now(self, job_id: str, trigger_type: str = "manual") -> dict[str, Any]:
        if self._killed:
            return {"ok": False, "status": "killed", "error": "Global kill switch is active"}
        job = self.get_job(job_id)
        if not job:
            return {"ok": False, "status": "failed", "error": f"Job '{job_id}' not found"}

        t0 = time.monotonic()
        pre_approved = bool(job.get("pre_approved", False))
        action_type = job["action_type"]
        payload = job["action_payload"]
        max_retries = max(0, int(job.get("max_retries", 0) or 0))
        backoff_s = max(0.0, float(job.get("retry_backoff_s", 1.0) or 0.0))
        timeout_s = max(0.0, float(job.get("timeout_s", 0.0) or 0.0))
        cancel_ev = threading.Event()
        with self._lock:
            self._active_cancels[job_id] = cancel_ev

        def _invoke_with_timeout(fn: Callable[[], Any]) -> Any:
            if timeout_s <= 0:
                return fn()
            with ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(fn)
                try:
                    return fut.result(timeout=timeout_s)
                except FutureTimeoutError as exc:
                    fut.cancel()
                    raise TimeoutError(f"Job '{job_id}' exceeded timeout ({timeout_s}s)") from exc

        try:
            with self._sem:
                if self._killed or cancel_ev.is_set():
                    return {"ok": False, "status": "cancelled" if cancel_ev.is_set() else "killed", "error": "Run cancelled or killed"}

                last_exc: Optional[Exception] = None
                for attempt in range(1, max_retries + 2):
                    if self._killed or cancel_ev.is_set():
                        return {"ok": False, "status": "cancelled", "error": "Run cancelled"}

                    started_iso = self._now_fn().isoformat()
                    statuses: list[str] = []
                    try:
                        if action_type == "tool":
                            tname = str(payload.get("tool", ""))
                            if not self._is_step_allowed_unattended(tname, pre_approved):
                                statuses.append("pending_confirmation")
                                self._record_audit(job_id, trigger_type, statuses, time.monotonic() - t0)
                                self._record_task_run(job_id, started_iso, False, attempt, "", f"Tool '{tname}' requires pre-approval")
                                return {"ok": False, "status": "pending_confirmation", "error": f"Tool '{tname}' requires pre-approval"}
                            if self._dispatcher:
                                res = _invoke_with_timeout(lambda: self._dispatcher(tname, payload.get("args", {})))
                                st = str(getattr(res, "status", None) or (res.get("status") if isinstance(res, dict) else "done"))
                                statuses.append(st)
                            else:
                                statuses.append("done")

                        elif action_type == "workflow":
                            prev_data: dict[str, Any] = {}
                            prev_status = "done"
                            for st_def in payload.get("steps", []):
                                if self._killed or cancel_ev.is_set():
                                    raise InterruptedError("Workflow cancelled")
                                cond = st_def.get("if")
                                if cond and str(cond) != prev_status:
                                    statuses.append("skipped")
                                    continue
                                tname = str(st_def.get("tool", ""))
                                if tname and not self._is_step_allowed_unattended(tname, pre_approved):
                                    statuses.append("pending_confirmation")
                                    self._record_audit(job_id, trigger_type, statuses, time.monotonic() - t0)
                                    self._record_task_run(job_id, started_iso, False, attempt, "", f"Step '{tname}' requires pre-approval")
                                    return {"ok": False, "status": "pending_confirmation", "error": f"Step '{tname}' requires pre-approval"}
                                resolved_args = _resolve_prev_placeholders(copy.deepcopy(st_def.get("args", {})), prev_data)
                                if self._dispatcher and tname:
                                    res = _invoke_with_timeout(lambda tn=tname, ra=resolved_args: self._dispatcher(tn, ra))
                                    prev_status = str(getattr(res, "status", None) or (res.get("status") if isinstance(res, dict) else "done"))
                                    data = getattr(res, "data", None) or (res.get("data") if isinstance(res, dict) else {})
                                    if isinstance(data, dict):
                                        prev_data.update(data)
                                else:
                                    prev_status = "done"
                                statuses.append(prev_status)

                        elif action_type == "prompt":
                            statuses.append("done")

                        now = self._now_fn()
                        next_run = self._compute_next_run(job["schedule_type"], job["schedule_spec"], now)
                        with self._lock, self._connect() as conn:
                            conn.execute(
                                """
                                UPDATE jobs SET last_run = ?, last_status = ?, consecutive_failures = 0, next_run = ?
                                WHERE id = ?
                                """,
                                (now.isoformat(), "done", next_run.isoformat() if next_run else None, job_id),
                            )
                        self._record_audit(job_id, trigger_type, statuses, time.monotonic() - t0)
                        self._record_task_run(job_id, started_iso, True, attempt, json.dumps(statuses), "")
                        if self._on_deliver:
                            self._on_deliver({"job_id": job_id, "name": job["name"], "status": "done", "statuses": statuses})
                        return {"ok": True, "status": "done", "statuses": statuses, "attempt": attempt}

                    except Exception as exc:
                        last_exc = exc
                        self._record_task_run(job_id, started_iso, False, attempt, "", str(exc))
                        if attempt <= max_retries and not self._killed and not cancel_ev.is_set():
                            if backoff_s > 0:
                                time.sleep(backoff_s * attempt)
                            continue
                        fails = int(job.get("consecutive_failures", 0)) + 1
                        enabled = 0 if fails >= 3 else int(job.get("enabled", 1))
                        with self._lock, self._connect() as conn:
                            conn.execute(
                                "UPDATE jobs SET last_status = ?, consecutive_failures = ?, enabled = ? WHERE id = ?",
                                (f"failed: {exc}", fails, enabled, job_id),
                            )
                        statuses.append("failed")
                        self._record_audit(job_id, trigger_type, statuses, time.monotonic() - t0)
                        return {"ok": False, "status": "failed", "error": str(exc), "auto_paused": enabled == 0, "attempts": attempt}

                return {"ok": False, "status": "failed", "error": str(last_exc or "unknown error")}
        finally:
            with self._lock:
                self._active_cancels.pop(job_id, None)

    def tick(self) -> list[dict[str, Any]]:
        """Evaluate due jobs once (useful for deterministic unit tests and background loop)."""
        if self._killed:
            return []
        now = self._now_fn()
        ran: list[dict[str, Any]] = []
        for job in self.list_jobs():
            if not job.get("enabled"):
                continue
            nr_raw = job.get("next_run")
            if not nr_raw:
                continue
            nr = datetime.fromisoformat(nr_raw)
            if nr.tzinfo is None:
                nr = nr.replace(tzinfo=timezone.utc)
            if nr <= now:
                policy = job.get("missed_policy", "run_once")
                if policy == "skip" and (now - nr) > timedelta(minutes=5):
                    next_dt = self._compute_next_run(job["schedule_type"], job["schedule_spec"], now)
                    with self._lock, self._connect() as conn:
                        conn.execute(
                            "UPDATE jobs SET next_run = ? WHERE id = ?",
                            (next_dt.isoformat() if next_dt else None, job["id"]),
                        )
                    continue
                res = self.run_job_now(job["id"], trigger_type="schedule")
                ran.append({"job_id": job["id"], **res})
        return ran

    def submit_background_task(self, name: str, fn: Callable[[], Any]) -> str:
        """Run a one-off isolated background task (capped at MAX_CONCURRENCY=2)."""
        task_id = uuid.uuid4().hex[:10]
        with self._lock:
            self._bg_tasks[task_id] = {"id": task_id, "name": name, "status": "running", "result": None}

        def _worker():
            with self._sem:
                if self._killed or self._bg_tasks.get(task_id, {}).get("status") == "cancelled":
                    return
                try:
                    res = fn()
                    with self._lock:
                        if self._bg_tasks[task_id]["status"] != "cancelled":
                            self._bg_tasks[task_id]["status"] = "done"
                            self._bg_tasks[task_id]["result"] = res
                    if self._on_deliver:
                        self._on_deliver({"task_id": task_id, "name": name, "status": "done", "result": res})
                except Exception as exc:
                    with self._lock:
                        self._bg_tasks[task_id]["status"] = "failed"
                        self._bg_tasks[task_id]["result"] = str(exc)

        t = threading.Thread(target=_worker, daemon=True, name=f"jarvis-bg-{task_id}")
        t.start()
        return task_id

    def cancel_background_task(self, task_id: str) -> bool:
        with self._lock:
            if task_id in self._bg_tasks:
                self._bg_tasks[task_id]["status"] = "cancelled"
                return True
        return False

    def _record_audit(self, job_id: str, trigger_type: str, statuses: list[str], duration_s: float) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO audit_log (job_id, trigger_type, statuses, duration_s, timestamp) VALUES (?, ?, ?, ?, ?)",
                (job_id, trigger_type, json.dumps(statuses), round(duration_s, 4), self._now_fn().isoformat()),
            )

    def _record_task_run(
        self,
        task_id: str,
        started_at: str,
        success: bool,
        attempt: int,
        result: str,
        error: str,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO task_run_logs (task_id, started_at, finished_at, success, attempt, result, error)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    started_at,
                    self._now_fn().isoformat(),
                    1 if success else 0,
                    attempt,
                    str(result)[:2000],
                    str(error)[:2000],
                ),
            )

    @staticmethod
    def _compute_next_run(schedule_type: str, spec: dict[str, Any], now: datetime) -> Optional[datetime]:
        st = (schedule_type or "").lower()
        if st == "once":
            at = spec.get("at")
            if at:
                dt = datetime.fromisoformat(str(at))
                return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            return now
        if st == "interval":
            secs = max(1, int(spec.get("seconds", 60)))
            return now + timedelta(seconds=secs)
        if st == "cron":
            expr = str(spec.get("expr") or spec.get("cron") or "").strip()
            if not expr or not croniter.is_valid(expr):
                return None
            tz_name = str(spec.get("tz") or "").strip()
            if tz_name:
                tz = ZoneInfo(tz_name)
                local_now = now.astimezone(tz)
                nxt = croniter(expr, local_now).get_next(datetime)
                return nxt.astimezone(now.tzinfo or timezone.utc)
            return croniter(expr, now).get_next(datetime)
        if st == "daily":
            hh, mm = map(int, str(spec.get("time", "09:00")).split(":"))
            cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand <= now:
                cand += timedelta(days=1)
            return cand
        if st == "weekly":
            hh, mm = map(int, str(spec.get("time", "09:00")).split(":"))
            target_wd = int(spec.get("weekday", 0))
            days_ahead = (target_wd - now.weekday()) % 7
            cand = (now + timedelta(days=days_ahead)).replace(hour=hh, minute=mm, second=0, microsecond=0)
            if cand <= now:
                cand += timedelta(days=7)
            return cand
        return None

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
        keys = row.keys()
        return {
            "id": row["id"],
            "name": row["name"],
            "schedule_type": row["schedule_type"],
            "schedule_spec": json.loads(row["schedule_spec"] or "{}"),
            "action_type": row["action_type"],
            "action_payload": json.loads(row["action_payload"] or "{}"),
            "missed_policy": row["missed_policy"],
            "enabled": bool(row["enabled"]),
            "pre_approved": bool(row["pre_approved"]),
            "next_run": row["next_run"],
            "last_run": row["last_run"],
            "last_status": row["last_status"],
            "consecutive_failures": row["consecutive_failures"],
            "cooldown_s": row["cooldown_s"],
            "max_runs_per_hour": row["max_runs_per_hour"],
            "max_retries": row["max_retries"] if "max_retries" in keys else 0,
            "retry_backoff_s": row["retry_backoff_s"] if "retry_backoff_s" in keys else 1.0,
            "timeout_s": row["timeout_s"] if "timeout_s" in keys else 0.0,
            "created_at": row["created_at"],
        }


_default_scheduler: Optional[Scheduler] = None
_sched_lock = threading.Lock()


def get_scheduler() -> Scheduler:
    global _default_scheduler
    with _sched_lock:
        if _default_scheduler is None:
            _default_scheduler = Scheduler()
        return _default_scheduler
