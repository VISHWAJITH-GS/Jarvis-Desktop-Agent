"""Voice & HUD control actions for small operative agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from core.agents.chat_router import AgentChatRouter
from core.agents.manager import AgentManager
from core.agents.runner import SmallAgentRunner
from core.agents.spec import discover_agent_specs
from core.agents.state_store import AgentStateStore
from core.domain.result import ActionResult
from memory.config_manager import get_small_agents_enabled

_SPECS_DIR = Path(__file__).resolve().parent.parent / "agents" / "specs"
_CHAT_ROUTER: Optional[AgentChatRouter] = None


def get_chat_router() -> AgentChatRouter:
    global _CHAT_ROUTER
    if _CHAT_ROUTER is None:
        _CHAT_ROUTER = AgentChatRouter()
    return _CHAT_ROUTER


def _manager(specs_dir: Optional[Path] = None, state_store: Optional[AgentStateStore] = None) -> AgentManager:
    return AgentManager(specs_dir=specs_dir or _SPECS_DIR, state_store=state_store)


def list_agents(parameters: dict[str, Any] | None = None, player=None) -> ActionResult:
    _ = parameters, player
    if not get_small_agents_enabled():
        return ActionResult.done("list_agents", "Small agents are disabled.")
    specs = discover_agent_specs(_SPECS_DIR)
    if not specs:
        return ActionResult.done("list_agents", "No small agents configured.")
    names = [f"{s.name} ({'enabled' if s.enabled else 'paused'})" for s in specs.values()]
    return ActionResult.done("list_agents", "Agents: " + ", ".join(names), data={"agents": list(specs.keys())})


def run_agent_now(parameters: dict[str, Any], player=None) -> ActionResult:
    if not get_small_agents_enabled():
        return ActionResult.done("run_agent_now", "Small agents are disabled.")
    name = str((parameters or {}).get("name", "")).strip()
    specs = discover_agent_specs(_SPECS_DIR)
    spec = specs.get(name)
    if spec is None:
        return ActionResult.failed("run_agent_now", f"Agent '{name}' not found.")
    return SmallAgentRunner(specs_dir=_SPECS_DIR, player=player).run(spec, unattended=False)


def set_agent_enabled(name: str, enabled: bool) -> ActionResult:
    try:
        _manager().set_enabled(name, enabled)
        return ActionResult.done("set_agent_enabled", f"Agent '{name}' {'resumed' if enabled else 'paused'}.")
    except FileNotFoundError:
        return ActionResult.failed("set_agent_enabled", f"Agent '{name}' not found.")
    except Exception as exc:
        return ActionResult.failed("set_agent_enabled", f"Failed updating '{name}': {exc}")


def agent_last_result(parameters: dict[str, Any], player=None) -> ActionResult:
    _ = player
    name = str((parameters or {}).get("name", "")).strip()
    state = AgentStateStore().load(name)
    if not state.last_run:
        return ActionResult.done("agent_last_result", f"Agent '{name}' has not run yet.")
    return ActionResult.done("agent_last_result", state.last_result_summary or "No summary recorded.")


def create_agent_from_description(
    name: str = "",
    description: str = "",
    goal: str = "",
    schedule: str = "manual",
    allowed_tools: list[str] | None = None,
    steps: list[str] | None = None,
    allow_cloud_fallback: bool = False,
    confirmed: bool = False,
    *,
    specs_dir: Optional[Path] = None,
    registered_tools: Optional[set[str]] = None,
    engine_fn=None,
) -> ActionResult:
    """Draft a minimal-privilege agent spec via LLM, flag SENSITIVE/DESTRUCTIVE tools, save only on confirmation."""
    desc_text = (description or goal or "").strip()
    if not desc_text:
        return ActionResult.failed("create_agent_from_description", "Please provide a description for the agent.")

    mgr = _manager(specs_dir=specs_dir)
    if allowed_tools is not None and engine_fn is None:
        # Direct structured path (e.g. HUD inline form): still validate against registered tools if provided.
        avail = registered_tools if registered_tools is not None else None
        draft = mgr.draft_spec_from_description(
            desc_text,
            name=name or None,
            registered_tools=avail if avail is not None else set(allowed_tools),
            engine_fn=lambda _p: {
                "name": name or "custom_agent",
                "description": description or desc_text,
                "goal": goal or desc_text,
                "allowed_tools": list(allowed_tools),
                "steps": list(steps or []),
                "allow_cloud_fallback": bool(allow_cloud_fallback),
                "schedule": schedule,
                "model_tier": "fast",
                "output": "hud_notification",
            },
        )
    else:
        draft = mgr.draft_spec_from_description(
            desc_text,
            name=name or None,
            registered_tools=registered_tools,
            engine_fn=engine_fn,
        )

    spec = draft["spec"]
    toml_body = draft["toml"]
    flagged = draft["flagged_tools"]
    rejected = draft["rejected_tools"]

    if not confirmed:
        flag_note = ""
        if flagged:
            flag_note = " Flagged tools requiring approval: " + ", ".join(f"{f['tool']} ({f['risk']})" for f in flagged) + "."
        return ActionResult(
            status="needs_confirmation",
            action="create_agent_from_description",
            success=False,
            verified=False,
            message=f"Confirm saving agent '{spec.name}'.{flag_note}",
            data={
                "toml": toml_body,
                "path": str((specs_dir or _SPECS_DIR) / f"{spec.name}.toml"),
                "flagged_tools": flagged,
                "rejected_tools": rejected,
            },
        )

    mgr.create_spec(spec, overwrite=False)
    return ActionResult.done(
        "create_agent_from_description",
        f"Saved agent '{spec.name}'.",
        data={"name": spec.name, "flagged_tools": flagged, "rejected_tools": rejected},
    )


def agent_manage(parameters: dict[str, Any] | None = None, player=None) -> ActionResult:
    """Consolidated management tool for operative agents."""
    if not get_small_agents_enabled():
        return ActionResult.done("agent_manage", "Small agents are disabled.")

    p = dict(parameters or {})
    action = str(p.get("action") or "list").strip().lower()
    name = str(p.get("name") or "").strip()
    mgr = _manager()

    if action == "list":
        return list_agents(p, player=player)
    if action == "run_now":
        return run_agent_now(p, player=player)
    if action == "pause":
        return set_agent_enabled(name, False)
    if action == "resume":
        return set_agent_enabled(name, True)
    if action == "last_result":
        return agent_last_result(p, player=player)
    if action == "logs":
        if not name:
            return ActionResult.failed("agent_manage", "Agent name required for logs.")
        runs = mgr.get_logs(name, limit=int(p.get("limit", 10)))
        if not runs:
            return ActionResult.done("agent_manage", f"No run logs for '{name}'.", data={"logs": []})
        lines = [f"{r['outcome']}: {r['summary']}" for r in runs[:5]]
        return ActionResult.done("agent_manage", f"Recent logs for '{name}': " + " | ".join(lines), data={"logs": runs})
    if action == "edit":
        if not name:
            return ActionResult.failed("agent_manage", "Agent name required for edit.")
        updates = {k: p[k] for k in ("description", "goal", "schedule", "model_tier", "output", "enabled", "allowed_tools", "allow_cloud_fallback") if k in p}
        try:
            updated = mgr.update_spec(name, **updates)
            return ActionResult.done("agent_manage", f"Updated agent '{updated.name}'.")
        except Exception as exc:
            return ActionResult.failed("agent_manage", f"Edit failed: {exc}")
    if action == "delete":
        if not name:
            return ActionResult.failed("agent_manage", "Agent name required for delete.")
        if not bool(p.get("confirmed", False)):
            return ActionResult(
                status="needs_confirmation",
                action="agent_manage",
                success=False,
                verified=False,
                message=f"Confirm deleting agent '{name}'?",
                data={"action": "delete", "name": name},
            )
        ok = mgr.delete_spec(name)
        return ActionResult.done("agent_manage", f"Deleted agent '{name}'." if ok else f"Agent '{name}' not found.")
    if action == "duplicate":
        new_name = str(p.get("new_name") or "").strip()
        if not name or not new_name:
            return ActionResult.failed("agent_manage", "Both 'name' and 'new_name' are required for duplicate.")
        try:
            dup = mgr.duplicate_spec(name, new_name)
            return ActionResult.done("agent_manage", f"Duplicated '{name}' as '{dup.name}' (paused).")
        except Exception as exc:
            return ActionResult.failed("agent_manage", f"Duplicate failed: {exc}")
    if action == "create_from_description":
        return create_agent_from_description(
            name=name,
            description=str(p.get("description") or ""),
            goal=str(p.get("goal") or ""),
            schedule=str(p.get("schedule") or "manual"),
            allowed_tools=p.get("allowed_tools"),
            confirmed=bool(p.get("confirmed", False)),
        )
    return ActionResult.failed("agent_manage", f"Unknown agent_manage action '{action}'.")


def talk_to_agent(parameters: dict[str, Any] | None = None, player=None) -> ActionResult:
    """Switch sticky agent chat to a named operative agent."""
    _ = player
    if not get_small_agents_enabled():
        return ActionResult.done("talk_to_agent", "Small agents are disabled.")
    name = str((parameters or {}).get("name") or "").strip()
    spec = _manager().get_spec(name)
    if spec is None:
        return ActionResult.failed("talk_to_agent", f"Agent '{name}' not found.")
    get_chat_router().enter(spec.name)
    return ActionResult.done("talk_to_agent", f"Now talking to '{spec.name}'. Say 'back to Jarvis' anytime to exit.", data={"active_agent": spec.name})


def exit_agent_chat(parameters: dict[str, Any] | None = None, player=None) -> ActionResult:
    """Exit sticky agent chat and return to main Jarvis."""
    _ = parameters, player
    prev = get_chat_router().exit()
    if prev:
        return ActionResult.done("exit_agent_chat", f"Exited '{prev}'. Back to Jarvis.")
    return ActionResult.done("exit_agent_chat", "Already on main Jarvis.")


TOOLS = [
    {
        "name": "agent_manage",
        "description": "Manage operative agents: list, run_now, pause, resume, edit, delete, duplicate, logs, last_result, or create_from_description.",
        "permission": "normal",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "description": "One of: list, run_now, pause, resume, edit, delete, duplicate, logs, last_result, create_from_description.",
                },
                "name": {"type": "STRING", "description": "Agent name."},
                "new_name": {"type": "STRING", "description": "Target name for duplicate."},
                "description": {"type": "STRING", "description": "Plain-language description for create_from_description or edit."},
                "goal": {"type": "STRING", "description": "Agent goal for edit."},
                "schedule": {"type": "STRING", "description": "Schedule string for edit or create."},
                "confirmed": {"type": "BOOLEAN", "description": "Explicit user confirmation for create or delete."},
            },
            "required": ["action"],
        },
        "handler": agent_manage,
    },
    {
        "name": "talk_to_agent",
        "description": "Switch conversation into scoped chat with a specific operative agent until 'back to Jarvis'.",
        "permission": "read_only",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING", "description": "Name of the agent to talk to."},
            },
            "required": ["name"],
        },
        "handler": talk_to_agent,
    },
    {
        "name": "exit_agent_chat",
        "description": "Exit the active operative agent chat and return to main Jarvis.",
        "permission": "read_only",
        "parameters": {"type": "OBJECT", "properties": {}},
        "handler": exit_agent_chat,
    },
]
