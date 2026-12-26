"""SQLite persistence and 7-day history retention for core.workflows."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from core.workflows.models import (
    HISTORY_RETENTION_DAYS,
    WorkflowDefinition,
    WorkflowRunRecord,
)
from memory.config_manager import get_user_data_dir

DEFAULT_TEMPLATES: list[dict[str, Any]] = [
    {
        "id": "tpl_morning_setup",
        "name": "Morning Setup",
        "description": "Open Chrome, VS Code, and GitHub every morning at 08:00.",
        "is_template": True,
        "trigger": {"type": "daily", "config": {"time": "08:00"}},
        "nodes": [
            {"id": "open_chrome", "tool": "open_app", "args": {"app_name": "Chrome"}},
            {"id": "open_vscode", "tool": "open_app", "args": {"app_name": "Visual Studio Code"}},
            {
                "id": "open_github",
                "tool": "browser_control",
                "args": {"action": "navigate", "url": "https://github.com"},
                "depends_on": ["open_chrome"],
            },
        ],
    },
    {
        "id": "tpl_low_battery_saver",
        "name": "Low Battery Alert",
        "description": "Notify when battery drops below 20%.",
        "is_template": True,
        "trigger": {"type": "battery", "config": {"below_percent": 20}},
        "nodes": [
            {"id": "check_status", "tool": "system_status", "args": {}},
        ],
    },
    {
        "id": "tpl_downloads_search",
        "name": "Downloads Watcher",
        "description": "Log and index newly downloaded PDF files in Downloads.",
        "is_template": True,
        "trigger": {"type": "file_download", "config": {"path": "~/Downloads", "pattern": "*.pdf"}},
        "nodes": [
            {"id": "find_recent", "tool": "file_search", "args": {"action": "recent"}},
        ],
    },
]


def compute_next_schedule_run(wf: WorkflowDefinition, now: Optional[datetime] = None) -> Optional[str]:
    """Calculate the next ISO-8601 UTC/local run timestamp for time-based triggers."""
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    t_type = (wf.trigger.type or "").lower()
    cfg = wf.trigger.config or {}

    if t_type in ("daily", "schedule"):
        due_at = str(cfg.get("due_at") or cfg.get("run_at") or "").strip()
        if due_at:
            try:
                dt = datetime.fromisoformat(due_at)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.isoformat()
            except ValueError:
                return None
        hhmm = str(cfg.get("time") or "08:00").strip()
        try:
            hour, minute = (int(p) for p in hhmm.split(":")[:2])
        except ValueError:
            return None
        local_ref = ref.astimezone()
        target = local_ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= local_ref:
            target += timedelta(days=1)
        return target.astimezone(timezone.utc).isoformat()

    if t_type == "interval":
        try:
            secs = max(1.0, float(cfg.get("interval_seconds") or cfg.get("seconds") or 60))
        except (TypeError, ValueError):
            secs = 60.0
        return (ref + timedelta(seconds=secs)).isoformat()

    if t_type == "cron":
        expr = str(cfg.get("cron") or cfg.get("expr") or "").strip()
        try:
            from croniter import croniter

            nxt = croniter(expr, ref).get_next(datetime)
            if nxt.tzinfo is None:
                nxt = nxt.replace(tzinfo=timezone.utc)
            return nxt.isoformat()
        except Exception:
            return None

    return None


class WorkflowStorage:
    """SQLite persistence for workflow definitions, delayed runs, and 7-day history."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._db_path = Path(db_path) if db_path else (get_user_data_dir() / "workflows.db")
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    trigger_type TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    pre_approved INTEGER NOT NULL DEFAULT 0,
                    is_template INTEGER NOT NULL DEFAULT 0,
                    next_run_at TEXT,
                    definition_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    trigger_type TEXT NOT NULL,
                    trigger_payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    node_states_json TEXT NOT NULL,
                    context_json TEXT NOT NULL,
                    resume_at TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflows_trigger ON workflows(enabled, trigger_type)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_runs_status_resume ON workflow_runs(status, resume_at)"
            )

    def save_workflow(self, wf: WorkflowDefinition, next_run_at: Optional[str] = None) -> WorkflowDefinition:
        now_iso = datetime.now(timezone.utc).isoformat()
        wf.updated_at = now_iso
        if next_run_at is None and wf.enabled and not wf.is_template:
            next_run_at = compute_next_schedule_run(wf)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO workflows (
                    id, name, trigger_type, enabled, pre_approved, is_template,
                    next_run_at, definition_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    trigger_type = excluded.trigger_type,
                    enabled = excluded.enabled,
                    pre_approved = excluded.pre_approved,
                    is_template = excluded.is_template,
                    next_run_at = excluded.next_run_at,
                    definition_json = excluded.definition_json,
                    updated_at = excluded.updated_at
                """,
                (
                    wf.id,
                    wf.name,
                    wf.trigger.type,
                    1 if wf.enabled else 0,
                    1 if wf.pre_approved else 0,
                    1 if wf.is_template else 0,
                    next_run_at,
                    json.dumps(wf.to_dict(), ensure_ascii=False),
                    wf.created_at,
                    wf.updated_at,
                ),
            )
        return wf

    def get_workflow(self, id_or_name: str) -> Optional[WorkflowDefinition]:
        key = (id_or_name or "").strip()
        if not key:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT definition_json FROM workflows WHERE id = ? OR lower(name) = lower(?) LIMIT 1",
                (key, key),
            ).fetchone()
            if not row:
                cleaned = key
                for suffix in (" workflow", " routine", " task", " automation"):
                    if cleaned.lower().endswith(suffix):
                        cleaned = cleaned[: -len(suffix)].strip()
                        break
                if cleaned and cleaned != key:
                    row = conn.execute(
                        "SELECT definition_json FROM workflows WHERE lower(name) = lower(?) LIMIT 1",
                        (cleaned,),
                    ).fetchone()
                if not row and len(cleaned) >= 3:
                    candidates = conn.execute(
                        "SELECT definition_json FROM workflows WHERE is_template = 0 ORDER BY updated_at DESC"
                    ).fetchall()
                    low_q = cleaned.lower()
                    for cand in candidates:
                        wf = WorkflowDefinition.from_dict(json.loads(cand["definition_json"]))
                        if low_q in wf.name.lower():
                            return wf
        if not row:
            return None
        return WorkflowDefinition.from_dict(json.loads(row["definition_json"]))

    def list_workflows(
        self,
        *,
        enabled_only: bool = False,
        trigger_type: Optional[str] = None,
        include_templates: bool = False,
    ) -> list[WorkflowDefinition]:
        sql = "SELECT definition_json FROM workflows WHERE 1=1"
        args: list[Any] = []
        if not include_templates:
            sql += " AND is_template = 0"
        if enabled_only:
            sql += " AND enabled = 1"
        if trigger_type:
            sql += " AND trigger_type = ?"
            args.append(trigger_type.strip().lower())
        sql += " ORDER BY updated_at DESC"
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [WorkflowDefinition.from_dict(json.loads(r["definition_json"])) for r in rows]

    def count_active_by_trigger(self, trigger_type: str) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM workflows WHERE enabled = 1 AND is_template = 0 AND trigger_type = ?",
                (trigger_type.strip().lower(),),
            ).fetchone()
        return int(row["cnt"] if row else 0)

    def set_enabled(self, id_or_name: str, enabled: bool) -> bool:
        wf = self.get_workflow(id_or_name)
        if not wf:
            return False
        wf.enabled = bool(enabled)
        next_run = compute_next_schedule_run(wf) if wf.enabled else None
        self.save_workflow(wf, next_run_at=next_run)
        return True

    def delete_workflow(self, id_or_name: str) -> bool:
        wf = self.get_workflow(id_or_name)
        if not wf:
            return False
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM workflows WHERE id = ?", (wf.id,))
            return cur.rowcount > 0

    def update_next_run(self, workflow_id: str, next_run_at: Optional[str]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE workflows SET next_run_at = ? WHERE id = ?",
                (next_run_at, workflow_id),
            )

    def list_due_workflows(self, now_iso: Optional[str] = None) -> list[tuple[WorkflowDefinition, Optional[str]]]:
        now_s = now_iso or datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT definition_json, next_run_at FROM workflows
                WHERE enabled = 1 AND is_template = 0 AND next_run_at IS NOT NULL AND next_run_at <= ?
                ORDER BY next_run_at ASC
                """,
                (now_s,),
            ).fetchall()
        return [(WorkflowDefinition.from_dict(json.loads(r["definition_json"])), r["next_run_at"]) for r in rows]

    def get_next_wakeup_iso(self) -> Optional[str]:
        with self._lock, self._connect() as conn:
            r1 = conn.execute(
                "SELECT MIN(next_run_at) AS t FROM workflows WHERE enabled = 1 AND is_template = 0 AND next_run_at IS NOT NULL"
            ).fetchone()
            r2 = conn.execute(
                "SELECT MIN(resume_at) AS t FROM workflow_runs WHERE status = 'waiting' AND resume_at IS NOT NULL"
            ).fetchone()
        candidates = [x["t"] for x in (r1, r2) if x and x["t"]]
        return min(candidates) if candidates else None

    def save_run(self, run: WorkflowRunRecord) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO workflow_runs (
                    run_id, workflow_id, workflow_name, trigger_type, trigger_payload_json,
                    status, node_states_json, context_json, resume_at, started_at,
                    finished_at, error, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status = excluded.status,
                    node_states_json = excluded.node_states_json,
                    context_json = excluded.context_json,
                    resume_at = excluded.resume_at,
                    finished_at = excluded.finished_at,
                    error = excluded.error
                """,
                (
                    run.run_id,
                    run.workflow_id,
                    run.workflow_name,
                    run.trigger_type,
                    json.dumps(run.trigger_payload, ensure_ascii=False),
                    run.status,
                    json.dumps(run.node_states, ensure_ascii=False),
                    json.dumps(run.context, ensure_ascii=False),
                    run.resume_at,
                    run.started_at,
                    run.finished_at,
                    run.error or "",
                    run.created_at,
                ),
            )

    def _row_to_run(self, row: sqlite3.Row) -> WorkflowRunRecord:
        return WorkflowRunRecord(
            run_id=row["run_id"],
            workflow_id=row["workflow_id"],
            workflow_name=row["workflow_name"],
            trigger_type=row["trigger_type"],
            trigger_payload=json.loads(row["trigger_payload_json"] or "{}"),
            status=row["status"],
            node_states=json.loads(row["node_states_json"] or "{}"),
            context=json.loads(row["context_json"] or "{}"),
            resume_at=row["resume_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            error=row["error"] or "",
            created_at=row["created_at"],
        )

    def get_run(self, run_id: str) -> Optional[WorkflowRunRecord]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM workflow_runs WHERE run_id = ?", (run_id,)).fetchone()
        return self._row_to_run(row) if row else None

    def list_runs(
        self,
        *,
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
    ) -> list[WorkflowRunRecord]:
        sql = "SELECT * FROM workflow_runs WHERE 1=1"
        args: list[Any] = []
        if workflow_id:
            sql += " AND workflow_id = ?"
            args.append(workflow_id)
        if status:
            sql += " AND status = ?"
            args.append(status)
        sql += " ORDER BY started_at DESC LIMIT ?"
        args.append(max(1, min(int(limit or 50), 200)))
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [self._row_to_run(r) for r in rows]

    def list_due_waiting_runs(self, now_iso: Optional[str] = None) -> list[WorkflowRunRecord]:
        now_s = now_iso or datetime.now(timezone.utc).isoformat()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM workflow_runs
                WHERE status = 'waiting' AND resume_at IS NOT NULL AND resume_at <= ?
                ORDER BY resume_at ASC
                """,
                (now_s,),
            ).fetchall()
        return [self._row_to_run(r) for r in rows]

    def prune_old_runs(
        self,
        retention_days: int = HISTORY_RETENTION_DAYS,
        now: Optional[datetime] = None,
    ) -> int:
        ref = now or datetime.now(timezone.utc)
        cutoff = (ref - timedelta(days=max(1, int(retention_days)))).isoformat()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                DELETE FROM workflow_runs
                WHERE status IN ('done', 'failed', 'cancelled', 'needs_confirmation')
                AND created_at < ?
                """,
                (cutoff,),
            )
            return cur.rowcount

    def list_templates(self) -> list[WorkflowDefinition]:
        return [WorkflowDefinition.from_dict(dict(t)) for t in DEFAULT_TEMPLATES]
