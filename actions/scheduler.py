"""
actions/scheduler.py — Persistent automation scheduler tool.
"""

from __future__ import annotations

import json

from core import outcome
from core.scheduler import get_scheduler


def execute(parameters: dict, player=None, session_memory=None):
    action = str((parameters or {}).get("action", "")).strip().lower()
    sched = get_scheduler()

    if action == "kill_all":
        sched.kill_all()
        return outcome.done("scheduler", killed=True)

    if action == "list":
        jobs = sched.list_jobs()
        return outcome.done("scheduler", count=len(jobs), jobs=json.dumps(jobs, ensure_ascii=False))

    if action == "history":
        job_id = parameters.get("job_id")
        hist = sched.get_audit_history(job_id=job_id)
        return outcome.done("scheduler", count=len(hist), history=json.dumps(hist, ensure_ascii=False))

    if action == "create":
        name = str(parameters.get("name", "") or "").strip()
        stype = str(parameters.get("schedule_type", "daily") or "daily").strip()
        sspec = parameters.get("schedule_spec") if isinstance(parameters.get("schedule_spec"), dict) else {}
        atype = str(parameters.get("action_type", "prompt") or "prompt").strip()
        apayload = parameters.get("action_payload") if isinstance(parameters.get("action_payload"), dict) else {}
        if not parameters.get("confirmed"):
            return outcome.ask("scheduler", f"Confirm schedule: '{name}' ({stype} {sspec}) -> {atype}?")
        try:
            job = sched.create_job(
                name=name or "Scheduled Task",
                schedule_type=stype,
                schedule_spec=sspec,
                action_type=atype,
                action_payload=apayload,
                missed_policy=str(parameters.get("missed_policy", "run_once")),
            )
            return outcome.done("scheduler", job_id=job["id"], next_run=job["next_run"])
        except Exception as exc:
            return outcome.failed("scheduler", str(exc))

    job_id = str(parameters.get("job_id", "") or "").strip()
    if not job_id:
        return outcome.failed("scheduler", "job_id is required")

    if action == "pause":
        return outcome.done("scheduler", paused=job_id) if sched.pause_job(job_id) else outcome.failed("scheduler", "Job not found")
    if action == "resume":
        return outcome.done("scheduler", resumed=job_id) if sched.resume_job(job_id) else outcome.failed("scheduler", "Job not found")
    if action == "delete":
        return outcome.done("scheduler", deleted=job_id) if sched.delete_job(job_id) else outcome.failed("scheduler", "Job not found")
    if action == "run_now":
        res = sched.run_job_now(job_id, trigger_type="manual")
        return outcome.done("scheduler", **res) if res.get("ok") else outcome.failed("scheduler", res.get("error", "Run failed"))
    if action == "dry_run":
        job = sched.get_job(job_id)
        return outcome.done("scheduler", dry_run=json.dumps(job, ensure_ascii=False)) if job else outcome.failed("scheduler", "Job not found")

    return outcome.failed("scheduler", f"Unknown action '{action}'")


TOOL = {
    "name": "scheduler",
    "description": "Create, manage, dry-run, and inspect scheduled automations and background tasks.",
    "brief": "Manage scheduled automations (create, list, pause, resume, delete, run_now, history, dry_run).",
    "tier": "core",
    "handler": execute,
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["create", "list", "pause", "resume", "delete", "run_now", "history", "dry_run", "kill_all"],
                "description": "Action to perform.",
            },
            "job_id": {"type": "STRING", "description": "Job ID for pause/resume/delete/run_now/history."},
            "name": {"type": "STRING", "description": "Human-readable job name."},
            "schedule_type": {"type": "STRING", "enum": ["once", "interval", "daily", "weekly"]},
            "schedule_spec": {"type": "OBJECT", "description": "Schedule parameters (e.g. {time: '09:00'})."},
            "action_type": {"type": "STRING", "enum": ["tool", "skill", "prompt", "workflow"]},
            "action_payload": {"type": "OBJECT", "description": "Action payload."},
            "missed_policy": {"type": "STRING", "enum": ["skip", "run_once", "run_all"]},
            "confirmed": {"type": "BOOLEAN", "description": "Must be true after user confirms the echoed schedule."},
        },
        "required": ["action"],
    },
}
