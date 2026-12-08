"""
JARVIS Issue To-Do List plugin.

Automatically logs broken features, tool failures, or unresponsive apps/services
into a persistent to-do list (memory/issue_todo.json) so they can be tracked
and resolved later.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path

_LOCK = threading.Lock()
_STORE_PATH = Path(__file__).resolve().parent.parent / "memory" / "issue_todo.json"

PLUGIN = {
    "name": "issue_todo",
    "description": (
        "Log, list, resolve, or clear issues in JARVIS's persistent issue to-do list. "
        "Call this automatically with action='add' whenever you detect that something is "
        "broken, failing, unresponsive, or not working properly (e.g. a tool error, app "
        "crash, or missing feature), or when the user asks to view, complete, or clear "
        "the issue to-do list."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "One of: 'add', 'list', 'resolve', 'clear'. Defaults to 'list'.",
            },
            "title": {
                "type": "STRING",
                "description": "Short summary of the broken item or issue (for 'add' or 'resolve').",
            },
            "details": {
                "type": "STRING",
                "description": "Detailed error message, symptom, or reproduction context (for 'add').",
            },
            "component": {
                "type": "STRING",
                "description": "Affected tool, app, or module name, e.g. 'spotify_control' (for 'add').",
            },
            "severity": {
                "type": "STRING",
                "description": "Issue severity: 'low', 'medium', 'high', or 'critical'. Defaults to 'medium'.",
            },
            "issue_id": {
                "type": "INTEGER",
                "description": "Numeric ID of the issue to resolve (for 'resolve').",
            },
            "include_resolved": {
                "type": "BOOLEAN",
                "description": "Whether 'list' should include resolved issues. Defaults to false.",
            },
        },
        "required": ["action"],
    },
}


def _load_issues() -> list[dict]:
    if not _STORE_PATH.exists():
        return []
    try:
        with open(_STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_issues(issues: list[dict]) -> None:
    _STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = _STORE_PATH.with_suffix(".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(issues, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, _STORE_PATH)


def _format_issues(issues: list[dict]) -> str:
    if not issues:
        return "No open issues in the to-do list."
    lines = []
    for item in issues:
        status = "DONE" if item.get("status") == "resolved" else "OPEN"
        sev = str(item.get("severity", "medium")).upper()
        comp = item.get("component") or "general"
        line = f"#{item['id']} [{status}] [{sev}] ({comp}) {item['title']}"
        if item.get("details"):
            line += f"\n   Details: {item['details']}"
        lines.append(line)
    return "\n".join(lines)


def run(parameters: dict, player=None, session_memory=None) -> str:
    """Manage JARVIS's persistent issue to-do list."""
    action = str(parameters.get("action") or "list").strip().lower()

    try:
        with _LOCK:
            issues = _load_issues()

            if action == "add":
                title = str(parameters.get("title") or "").strip()
                if not title:
                    return "Please provide a title for the issue."
                details = str(parameters.get("details") or "").strip()
                component = str(parameters.get("component") or "general").strip()
                severity = str(parameters.get("severity") or "medium").strip().lower()
                if severity not in ("low", "medium", "high", "critical"):
                    severity = "medium"

                now = datetime.now().isoformat(timespec="seconds")

                # Deduplicate open issues with the same title and component
                for existing in issues:
                    if (
                        existing.get("status") != "resolved"
                        and existing.get("title", "").lower() == title.lower()
                        and existing.get("component", "").lower() == component.lower()
                    ):
                        existing["occurrences"] = existing.get("occurrences", 1) + 1
                        existing["updated_at"] = now
                        if details:
                            existing["details"] = details
                        _save_issues(issues)
                        if player:
                            player.write_log(f"JARVIS: Updated issue #{existing['id']}: {title}")
                        return f"Updated existing issue #{existing['id']} in the to-do list: {title}."

                next_id = max((int(i.get("id", 0)) for i in issues), default=0) + 1
                entry = {
                    "id": next_id,
                    "title": title,
                    "details": details,
                    "component": component,
                    "severity": severity,
                    "status": "open",
                    "occurrences": 1,
                    "created_at": now,
                    "updated_at": now,
                }
                issues.append(entry)
                _save_issues(issues)

                def _sync_google_task():
                    try:
                        from actions.google_tasks import google_tasks as _gtasks
                        _gtasks({
                            "action": "create_task",
                            "title": title,
                            "notes": f"JARVIS To-Do (#{next_id}, {component}, {severity}): {details}".strip(),
                        })
                    except Exception:
                        pass
                threading.Thread(target=_sync_google_task, daemon=True).start()
                if player:
                    player.write_log(f"JARVIS: Logged issue #{next_id}: {title}")
                return f"Added issue #{next_id} to the to-do list: {title}."

            if action == "list":
                include_resolved = bool(parameters.get("include_resolved", False))
                visible = issues if include_resolved else [i for i in issues if i.get("status") != "resolved"]
                formatted = _format_issues(visible)
                if player:
                    player.show_content("Issue To-Do List", formatted)
                if not visible:
                    return "There are no open issues in the to-do list."
                return f"You have {len(visible)} issue(s) in the to-do list."

            if action in ("resolve", "complete", "done"):
                issue_id = parameters.get("issue_id")
                title = str(parameters.get("title") or "").strip().lower()
                now = datetime.now().isoformat(timespec="seconds")
                matched = None
                for item in issues:
                    if item.get("status") == "resolved":
                        continue
                    if issue_id is not None and item.get("id") == int(issue_id):
                        matched = item
                        break
                    if title and title in item.get("title", "").lower():
                        matched = item
                        break
                if not matched:
                    return "Could not find a matching open issue to resolve."
                matched["status"] = "resolved"
                matched["updated_at"] = now
                _save_issues(issues)
                if player:
                    player.write_log(f"JARVIS: Resolved issue #{matched['id']}: {matched['title']}")
                return f"Marked issue #{matched['id']} as resolved: {matched['title']}."

            if action == "clear":
                remaining = [i for i in issues if i.get("status") != "resolved"]
                removed_count = len(issues) - len(remaining)
                _save_issues(remaining)
                return f"Cleared {removed_count} resolved issue(s) from the to-do list."

            return f"Unknown issue_todo action '{action}'. Use add, list, resolve, or clear."

    except Exception as e:
        return f"Issue to-do list error: {e}"
