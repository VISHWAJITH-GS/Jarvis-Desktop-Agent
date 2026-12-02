"""
actions/google_tasks.py — Read-only Google Tasks integration for JARVIS.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

from actions._google_auth import build_google_service
from core.outcome import ActionResult
from memory.config_manager import redact_secret

logger = logging.getLogger("google_tasks")


def _format_task(task: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": task.get("id", ""),
        "title": task.get("title") or "(Untitled task)",
        "status": task.get("status") or "",
        "due": task.get("due") or "",
        "notes": task.get("notes") or "",
    }


def google_tasks(parameters: dict | None = None, **kwargs) -> ActionResult:
    """List Google Tasks or task lists (read-only)."""
    p = parameters or {}
    action = str(p.get("action") or "list_tasks").strip().lower()
    if action not in ("list_tasks", "list_tasklists"):
        return ActionResult.blocked(
            "google_tasks",
            f"Only read-only 'list_tasks' and 'list_tasklists' are supported (got '{action}').",
        )

    try:
        max_results = max(1, min(int(p.get("max_results", 20)), 100))
    except (TypeError, ValueError):
        max_results = 20

    service, err = build_google_service("tasks", "v1")
    if err or service is None:
        return ActionResult.blocked("google_tasks", err or "Google Tasks is not authorized.")

    try:
        if action == "list_tasklists":
            resp = service.tasklists().list(maxResults=max_results).execute()
            items: List[Dict[str, Any]] = resp.get("items") or []
            tasklists = [{"id": tl.get("id", ""), "title": tl.get("title", "")} for tl in items]
            if not tasklists:
                return ActionResult.done(
                    "google_tasks",
                    "No Google Task lists found.",
                    data={"count": 0, "tasklists": []},
                )
            lines = [f"Found {len(tasklists)} task list(s):"]
            for idx, tl in enumerate(tasklists, 1):
                lines.append(f"[{idx}] {tl['title']} (ID: {tl['id']})")
            return ActionResult.done(
                "google_tasks",
                "\n".join(lines),
                data={"count": len(tasklists), "tasklists": tasklists},
            )

        tasklist_id = str(p.get("tasklist_id") or "@default").strip() or "@default"
        show_completed = bool(p.get("show_completed", False))
        resp = (
            service.tasks()
            .list(
                tasklist=tasklist_id,
                maxResults=max_results,
                showCompleted=show_completed,
            )
            .execute()
        )
        raw_items: List[Dict[str, Any]] = resp.get("items") or []
        tasks = [_format_task(t) for t in raw_items]

        if not tasks:
            return ActionResult.done(
                "google_tasks",
                "No Google Tasks found.",
                data={"tasklist_id": tasklist_id, "count": 0, "tasks": []},
            )

        lines = [f"Found {len(tasks)} task(s):"]
        for idx, t in enumerate(tasks, 1):
            due_str = f" (due {t['due']})" if t["due"] else ""
            lines.append(f"[{idx}] [{t['status']}] {t['title']}{due_str}")

        return ActionResult.done(
            "google_tasks",
            "\n".join(lines),
            data={"tasklist_id": tasklist_id, "count": len(tasks), "tasks": tasks},
        )
    except Exception as exc:
        safe_err = redact_secret(str(exc))
        logger.error("Google Tasks %s failed: %s", action, safe_err)
        return ActionResult.failed(
            "google_tasks",
            f"Failed to read Google Tasks: {safe_err}",
            error=safe_err,
        )


TOOL = {
    "name": "google_tasks",
    "permission": "read_only",
    "tier": "extra",
    "brief": "Read task lists and tasks from Google Tasks.",
    "description": "Read-only Google Tasks tool to list task lists and tasks.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["list_tasks", "list_tasklists"],
                "description": "Read-only action to perform (default: list_tasks).",
            },
            "tasklist_id": {
                "type": "STRING",
                "description": "Task list ID (default: '@default').",
            },
            "max_results": {
                "type": "INTEGER",
                "description": "Maximum number of items to return (1-100, default: 20).",
            },
            "show_completed": {
                "type": "BOOLEAN",
                "description": "Whether to include completed tasks (default: false).",
            },
        },
    },
    "handler": google_tasks,
}
