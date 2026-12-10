"""
actions/google_tasks.py — Read-only Google Tasks integration for JARVIS.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import re
from typing import Any, Dict, List, Optional

from actions._google_auth import TASKS_WRITE_SCOPE, build_google_service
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


def _normalize_due_date(raw_due: str) -> Optional[str]:
    """Normalize YYYY-MM-DD or ISO-8601 date string to RFC 3339 UTC timestamp for Google Tasks API."""
    s = str(raw_due or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        try:
            dt = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return dt.strftime("%Y-%m-%dT00:00:00.000Z")
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    except ValueError:
        return None


def _resolve_tasklist_id(service: Any, tasklist_id: str, tasklist_name: str) -> str:
    """Resolve a tasklist_name (e.g. 'Reminders') to its Google Tasks list ID, else return tasklist_id."""
    if not tasklist_name or (tasklist_id and tasklist_id != "@default"):
        return tasklist_id or "@default"
    try:
        res = service.tasklists().list(maxResults=50).execute()
        target = tasklist_name.strip().lower()
        for tl in res.get("items") or []:
            if str(tl.get("title") or "").strip().lower() == target:
                return str(tl.get("id") or "@default")
    except Exception:
        pass
    return tasklist_id or "@default"


def google_tasks(parameters: dict | None = None, **kwargs) -> ActionResult:
    """List Google Tasks / task lists, or create a new task."""
    p = parameters or {}
    action = str(p.get("action") or "list_tasks").strip().lower()
    if action not in ("list_tasks", "list_tasklists", "create_task", "complete_task"):
        return ActionResult.blocked(
            "google_tasks",
            f"Unsupported action '{action}'. Supported: list_tasks, list_tasklists, create_task, complete_task.",
        )

    if action == "complete_task":
        task_id = str(p.get("task_id") or "").strip()
        title = str(p.get("title") or "").strip()
        tasklist_id = str(p.get("tasklist_id") or "@default").strip() or "@default"
        tasklist_name = str(p.get("tasklist_name") or "").strip()
        if not task_id and not title:
            return ActionResult.failed("google_tasks", "A 'task_id' or 'title' is required to complete a task.")

        service, err = build_google_service("tasks", "v1", scopes=[TASKS_WRITE_SCOPE])
        if err or service is None:
            return ActionResult.blocked("google_tasks", err or "Google Tasks is not authorized.")
        tasklist_id = _resolve_tasklist_id(service, tasklist_id, tasklist_name)

        try:
            if not task_id:
                res = service.tasks().list(tasklist=tasklist_id, maxResults=100, showCompleted=False).execute()
                for item in res.get("items") or []:
                    if str(item.get("title") or "").strip().lower() == title.lower():
                        task_id = str(item.get("id") or "")
                        break
            if not task_id:
                return ActionResult.failed("google_tasks", f"Task '{title}' not found in Google Tasks.")
            updated = service.tasks().patch(
                tasklist=tasklist_id,
                task=task_id,
                body={"status": "completed"},
            ).execute()
            return ActionResult.done(
                "google_tasks",
                f"Completed Google Task: '{updated.get('title') or title}'.",
                data={"task": _format_task(updated)},
            )
        except Exception as exc:
            safe_err = redact_secret(str(exc))
            return ActionResult.failed("google_tasks", f"Failed to complete Google Task: {safe_err}")

    if action == "create_task":
        title = str(p.get("title") or "").strip()
        if not title:
            return ActionResult.failed("google_tasks", "A non-empty 'title' is required to create a task.")

        raw_due = str(p.get("due_date") or p.get("due") or "").strip()
        due_rfc3339: Optional[str] = None
        if raw_due:
            due_rfc3339 = _normalize_due_date(raw_due)
            if due_rfc3339 is None:
                return ActionResult.failed(
                    "google_tasks",
                    f"Invalid due_date '{raw_due}'. Use YYYY-MM-DD or ISO-8601 format.",
                )

        tasklist_id = str(p.get("tasklist_id") or "@default").strip() or "@default"
        tasklist_name = str(p.get("tasklist_name") or "").strip()
        notes = str(p.get("notes") or "").strip()

        service, err = build_google_service("tasks", "v1", scopes=[TASKS_WRITE_SCOPE])
        if err or service is None:
            return ActionResult.blocked("google_tasks", err or "Google Tasks is not authorized.")
        tasklist_id = _resolve_tasklist_id(service, tasklist_id, tasklist_name)

        body: Dict[str, Any] = {"title": title}
        if due_rfc3339:
            body["due"] = due_rfc3339
        if notes:
            body["notes"] = notes

        try:
            created = service.tasks().insert(tasklist=tasklist_id, body=body).execute()
            if not isinstance(created, dict) or not created.get("id"):
                return ActionResult.unverified(
                    "google_tasks",
                    "Google Tasks API returned an empty or incomplete response; task creation could not be verified.",
                    data={"tasklist_id": tasklist_id, "requested_title": title},
                )
            formatted = _format_task(created)
            if formatted["title"] != title:
                return ActionResult.unverified(
                    "google_tasks",
                    f"Created task title '{formatted['title']}' did not match requested '{title}'.",
                    data=formatted,
                )
            due_msg = f" (due {formatted['due']})" if formatted["due"] else ""
            return ActionResult.done(
                "google_tasks",
                f"Created Google Task '{formatted['title']}'{due_msg}.",
                data=formatted,
            )
        except Exception as exc:
            safe_err = redact_secret(str(exc))
            logger.error("Google Tasks create_task failed: %s", safe_err)
            if "insufficient" in safe_err.lower() and ("scope" in safe_err.lower() or "permission" in safe_err.lower()):
                return ActionResult.blocked(
                    "google_tasks",
                    "Google Tasks write permission is missing from token.json. "
                    "Run 'python tools/google_auth.py' to re-authorize with Google Tasks write access.",
                )
            return ActionResult.failed(
                "google_tasks",
                f"Failed to create Google Task: {safe_err}",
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
        tasklist_name = str(p.get("tasklist_name") or "").strip()
        tasklist_id = _resolve_tasklist_id(service, tasklist_id, tasklist_name)
        show_completed = bool(p.get("show_completed", False))
        resp = (
            service.tasks()
            .list(
                tasklist=tasklist_id,
                maxResults=max_results,
                showCompleted=show_completed,
                showHidden=show_completed,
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
        )


TOOL = {
    "name": "google_tasks",
    "permission": "read_only",
    "tier": "extra",
    "brief": "List task lists, list tasks, or create a new task in Google Tasks.",
    "description": "Google Tasks integration to list task lists, list tasks, and create new tasks with title and due date.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["list_tasks", "list_tasklists", "create_task"],
                "description": "Action to perform (default: list_tasks).",
            },
            "title": {
                "type": "STRING",
                "description": "Task title (required for create_task).",
            },
            "due_date": {
                "type": "STRING",
                "description": "Optional due date in YYYY-MM-DD or ISO-8601 format (for create_task).",
            },
            "notes": {
                "type": "STRING",
                "description": "Optional task notes (for create_task).",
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
