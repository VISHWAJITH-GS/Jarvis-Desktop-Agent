"""Phase 6 declarative permission policy evaluator (default-deny, action-aware)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    requires_confirm: bool
    reason: str


DEFAULT_POLICIES: dict[str, str] = {
    "get_time": "allow",
    "get_date": "allow",
    "open_app": "allow",
    "set_volume": "allow",
    "spotify_control": "allow",
    "spotify_search_play": "allow",
    "spotify_now_playing": "allow",
    "spotify_volume": "allow",
    "spotify_like": "allow",
    "spotify_playlist": "confirm",
    "gmail_status": "allow",
    "weather_report": "allow",
    "web_search": "allow",
    "deep_research": "allow",
    "file_search": "allow",
    "list_tasks": "allow",
    "sandboxed_shell": "confirm",
    "send_message": "confirm",
    "delete_file": "confirm",
    "cmd_control": "deny",
}

_ACTION_POLICIES: dict[str, dict[str, str]] = {
    "notes_manager": {
        "list": "allow",
        "search": "allow",
        "today": "allow",
        "note_list": "allow",
        "note_search": "allow",
        "note_today": "allow",
        "scratchpad_list": "allow",
        "scratchpad_search": "allow",
        "add": "confirm",
        "create": "confirm",
        "note_add": "confirm",
        "delete": "confirm",
        "clear": "confirm",
        "daily_append": "confirm",
    },
    "reminder": {
        "list": "allow",
        "check": "allow",
        "add": "confirm",
        "delete": "confirm",
        "cancel": "confirm",
    },
    "computer_settings": {
        "status": "allow",
        "shutdown": "deny",
        "restart": "deny",
        "reboot": "deny",
        "power_off": "deny",
    },
    "spotify_playlist": {
        "create": "confirm",
        "add": "confirm",
    },
    "file_search": {
        "search": "allow",
        "recent": "allow",
        "locate_known_folder": "allow",
        "open": "allow",
        "reveal": "allow",
        "reindex": "allow",
        "set_alias": "allow",
        "alias": "allow",
    },
}


def evaluate_policy(
    tool: str,
    args: dict[str, Any] | None = None,
    policies: dict[str, str] | None = None,
) -> PolicyDecision:
    params = dict(args or {})
    action_name = str(params.get("action") or "").strip().lower()

    if policies is None and tool in _ACTION_POLICIES:
        tool_map = _ACTION_POLICIES[tool]
        if tool == "computer_settings" and action_name.startswith("get_"):
            action = "allow"
        else:
            action = tool_map.get(action_name, "confirm" if action_name else "deny")
    else:
        table = policies if policies is not None else DEFAULT_POLICIES
        action = table.get(tool, "deny")  # default-deny

    if action == "allow":
        return PolicyDecision(allowed=True, requires_confirm=False, reason="policy_allow")
    if action == "confirm":
        return PolicyDecision(allowed=False, requires_confirm=True, reason="policy_confirm")
    return PolicyDecision(allowed=False, requires_confirm=False, reason="default_deny")
