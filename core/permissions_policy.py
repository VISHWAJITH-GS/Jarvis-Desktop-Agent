"""Phase 6 declarative permission policy evaluator (default-deny)."""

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
    "send_message": "confirm",
    "delete_file": "confirm",
    "cmd_control": "deny",
}


def evaluate_policy(
    tool: str,
    args: dict[str, Any] | None = None,
    policies: dict[str, str] | None = None,
) -> PolicyDecision:
    _ = args
    table = policies if policies is not None else DEFAULT_POLICIES
    action = table.get(tool, "deny")  # default-deny
    if action == "allow":
        return PolicyDecision(allowed=True, requires_confirm=False, reason="policy_allow")
    if action == "confirm":
        return PolicyDecision(allowed=False, requires_confirm=True, reason="policy_confirm")
    return PolicyDecision(allowed=False, requires_confirm=False, reason="default_deny")
