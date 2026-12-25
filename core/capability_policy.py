"""RBAC capability policy for tool and agent dispatch (adapted from OpenUltron)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)


def _glob_match(pattern: str, text: str) -> bool:
    """Case-sensitive ``*`` wildcard glob match."""
    if pattern == "*" or pattern == text:
        return True
    parts = pattern.split("*")
    if len(parts) == 1:
        return False
    position = 0
    for index, part in enumerate(parts):
        if not part:
            continue
        found = text.find(part, position)
        if found < 0 or (index == 0 and found != 0):
            return False
        position = found + len(part)
    return not parts[-1] or text.endswith(parts[-1])


class Capability(str, Enum):
    """Fine-grained capability labels."""

    FILE_READ = "file:read"
    FILE_WRITE = "file:write"
    NETWORK_FETCH = "network:fetch"
    CODE_EXECUTE = "code:execute"
    MEMORY_READ = "memory:read"
    MEMORY_WRITE = "memory:write"
    CHANNEL_SEND = "channel:send"
    TOOL_INVOKE = "tool:invoke"
    SCHEDULE_CREATE = "schedule:create"
    SYSTEM_ADMIN = "system:admin"


@dataclass(slots=True)
class CapabilityGrant:
    """A single capability grant for an agent or caller."""

    capability: str
    pattern: str = "*"


@dataclass(slots=True)
class AgentPolicy:
    """Explicit grants and denials for an agent or skill."""

    agent_id: str
    grants: List[CapabilityGrant] = field(default_factory=list)
    deny: List[str] = field(default_factory=list)


class CapabilityPolicy:
    """RBAC capability policy for tool/skill/agent dispatch."""

    _DEFAULT_AGENT = "_default"

    def __init__(
        self,
        *,
        policy_path: Optional[str | Path] = None,
        default_deny: bool = False,
    ) -> None:
        self._policies: Dict[str, AgentPolicy] = {}
        self._default_deny = default_deny
        if policy_path:
            p = Path(policy_path)
            if p.exists():
                self._load_file(p)

    def grant(self, agent_id: str, capability: str, pattern: str = "*") -> None:
        policy = self._policies.setdefault(agent_id, AgentPolicy(agent_id=agent_id))
        policy.grants.append(CapabilityGrant(capability=capability, pattern=pattern))

    def deny(self, agent_id: str, capability: str) -> None:
        policy = self._policies.setdefault(agent_id, AgentPolicy(agent_id=agent_id))
        policy.deny.append(capability)

    def check(self, agent_id: str, capability: str, resource: str = "") -> bool:
        """Return True if *agent_id* holds *capability* for *resource*."""
        if agent_id and agent_id not in self._policies and self._DEFAULT_AGENT in self._policies:
            agent_id = self._DEFAULT_AGENT

        policy = self._policies.get(agent_id)
        if policy is None:
            return not self._default_deny

        for denied in policy.deny:
            if _glob_match(denied, capability):
                return False

        for grant in policy.grants:
            if _glob_match(grant.capability, capability):
                if resource and grant.pattern != "*":
                    if _glob_match(grant.pattern, resource):
                        return True
                else:
                    return True

        return not self._default_deny

    def list_grants(self, agent_id: str) -> List[CapabilityGrant]:
        policy = self._policies.get(agent_id)
        return list(policy.grants) if policy else []

    def list_agents(self) -> List[str]:
        return list(self._policies.keys())

    def _load_file(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
            raise ValueError("Capability policy must contain an agents list")
        for agent_data in data["agents"]:
            if not isinstance(agent_data, dict):
                raise ValueError("Capability policy agent must be an object")
            agent_id = agent_data.get("agent_id")
            if not isinstance(agent_id, str) or not agent_id.strip():
                raise ValueError("Capability policy agent_id must be a nonempty string")
            grants = agent_data.get("grants", [])
            denied = agent_data.get("deny", [])
            if not isinstance(grants, list) or not isinstance(denied, list):
                raise ValueError("Capability policy grants and deny must be lists")
            for grant in grants:
                if (
                    not isinstance(grant, dict)
                    or not isinstance(grant.get("capability"), str)
                    or not grant["capability"].strip()
                    or not isinstance(grant.get("pattern", "*"), str)
                ):
                    raise ValueError("Capability policy grant must specify a capability")
            if any(not isinstance(cap, str) or not cap.strip() for cap in denied):
                raise ValueError("Capability policy deny entries must be strings")

        for agent_data in data["agents"]:
            agent_id = agent_data["agent_id"]
            self._policies.setdefault(agent_id, AgentPolicy(agent_id=agent_id))
            for grant in agent_data.get("grants", []):
                self.grant(agent_id, grant["capability"], grant.get("pattern", "*"))
            for denied in agent_data.get("deny", []):
                self.deny(agent_id, denied)

    def save(self, path: Path) -> None:
        agents = [
            {
                "agent_id": agent_id,
                "grants": [{"capability": g.capability, "pattern": g.pattern} for g in policy.grants],
                "deny": policy.deny,
            }
            for agent_id, policy in self._policies.items()
        ]
        path.write_text(json.dumps({"agents": agents}, indent=2), encoding="utf-8")


# Canonical capability mapping for JARVIS actions & MCP tools
JARVIS_TOOL_CAPABILITIES: Dict[str, List[str]] = {
    "web_search": [Capability.NETWORK_FETCH],
    "deep_research": [Capability.NETWORK_FETCH, Capability.FILE_WRITE],
    "file_processor": [Capability.FILE_READ],
    "file_search": [Capability.FILE_READ],
    "file_controller": [Capability.FILE_READ, Capability.FILE_WRITE],
    "sandboxed_shell": [Capability.CODE_EXECUTE],
    "open_app": [Capability.SYSTEM_ADMIN],
    "windows_control": [Capability.SYSTEM_ADMIN],
    "jarvis_control": [Capability.SYSTEM_ADMIN],
    "computer_control": [Capability.SYSTEM_ADMIN],
    "computer_use": [Capability.SYSTEM_ADMIN],
    "takeover_desktop": [Capability.SYSTEM_ADMIN],
    "pilot_mode": [Capability.SYSTEM_ADMIN],
    "desktop_control": [Capability.SYSTEM_ADMIN],
    "windows_uia": [Capability.SYSTEM_ADMIN],
    "browser_control": [Capability.NETWORK_FETCH],
    "browser_agent": [Capability.NETWORK_FETCH],
    "gmail_tools": [Capability.NETWORK_FETCH],
    "gmail_compose": [Capability.CHANNEL_SEND],
    "send_message": [Capability.CHANNEL_SEND],
    "whatsapp_send": [Capability.CHANNEL_SEND],
    "whatsapp_read": [Capability.MEMORY_READ],
    "scheduler": [Capability.SCHEDULE_CREATE],
    "reminder": [Capability.SCHEDULE_CREATE],
    "save_memory": [Capability.MEMORY_WRITE],
    "recall_memory": [Capability.MEMORY_READ],
    "system_status": [],
    "undo": [],
}


def required_capabilities_for_tool(tool_name: str) -> List[str]:
    """Return required capabilities for *tool_name*."""
    if tool_name.startswith("mcp:"):
        return [Capability.TOOL_INVOKE]
    return list(JARVIS_TOOL_CAPABILITIES.get(tool_name, [Capability.TOOL_INVOKE]))


_DEFAULT_POLICY: Optional[CapabilityPolicy] = None


def get_default_capability_policy() -> CapabilityPolicy:
    """Return process-wide CapabilityPolicy loaded from config/capability_policy.json if present."""
    global _DEFAULT_POLICY
    if _DEFAULT_POLICY is None:
        cfg_path = Path(__file__).resolve().parent.parent / "config" / "capability_policy.json"
        _DEFAULT_POLICY = CapabilityPolicy(policy_path=cfg_path if cfg_path.exists() else None, default_deny=False)
    return _DEFAULT_POLICY


__all__ = [
    "AgentPolicy",
    "Capability",
    "CapabilityGrant",
    "CapabilityPolicy",
    "JARVIS_TOOL_CAPABILITIES",
    "get_default_capability_policy",
    "required_capabilities_for_tool",
]
