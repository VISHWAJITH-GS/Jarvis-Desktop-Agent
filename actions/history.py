"""
actions/history.py — Searchable episodic conversation history tool.
"""

from __future__ import annotations

import json
from typing import Any

from core import outcome
from memory.session_store import get_session_store


def _wrap_untrusted(data: Any) -> str:
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"[UNTRUSTED_HISTORY_DATA]\n{payload}\n[/UNTRUSTED_HISTORY_DATA]"


def execute(parameters: dict, player=None, session_memory=None):
    action = str((parameters or {}).get("action", "")).strip().lower()
    store = get_session_store()

    if action == "search":
        query = str(parameters.get("query", "") or "")
        days = parameters.get("days")
        limit = int(parameters.get("limit") or 10)
        rows = store.search(query=query, days=days, limit=limit)
        return outcome.done("history", count=len(rows), results=_wrap_untrusted(rows))

    if action == "recent":
        limit = int(parameters.get("limit") or 10)
        rows = store.recent(n=limit)
        return outcome.done("history", count=len(rows), results=_wrap_untrusted(rows))

    if action == "session_summary":
        sid = str(parameters.get("session_id", "") or "").strip()
        if not sid:
            return outcome.failed("history", "session_id is required")
        summary = store.get_session_summary(sid)
        if not summary:
            return outcome.failed("history", f"No summary found for session '{sid}'")
        return outcome.done("history", session_id=sid, summary=_wrap_untrusted(summary))

    return outcome.failed("history", f"Unknown action '{action}'")


TOOL = {
    "name": "history",
    "description": "Search or inspect past conversation history and session summaries.",
    "brief": "Search past conversations (search, recent, session_summary).",
    "tier": "core",
    "handler": execute,
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["search", "recent", "session_summary"],
                "description": "Action to perform.",
            },
            "query": {
                "type": "STRING",
                "description": "Search query for action='search'.",
            },
            "days": {
                "type": "INTEGER",
                "description": "Optional lookback window in days for action='search'.",
            },
            "limit": {
                "type": "INTEGER",
                "description": "Max results (default 10).",
            },
            "session_id": {
                "type": "STRING",
                "description": "Session ID for action='session_summary'.",
            },
        },
        "required": ["action"],
    },
}
