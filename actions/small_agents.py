"""Voice & HUD control actions for small operative agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.agents.runner import SmallAgentRunner
from core.agents.spec import discover_agent_specs, validate_spec_dict
from core.agents.state_store import AgentStateStore
from core.domain.result import ActionResult
from memory.config_manager import get_small_agents_enabled

_SPECS_DIR = Path(__file__).resolve().parent.parent / "agents" / "specs"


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
    _ = player
    if not get_small_agents_enabled():
        return ActionResult.done("run_agent_now", "Small agents are disabled.")
    name = str((parameters or {}).get("name", "")).strip()
    specs = discover_agent_specs(_SPECS_DIR)
    spec = specs.get(name)
    if spec is None:
        return ActionResult.failed("run_agent_now", f"Agent '{name}' not found.")
    return SmallAgentRunner().run(spec, unattended=False)


def set_agent_enabled(name: str, enabled: bool) -> ActionResult:
    path = _SPECS_DIR / f"{name}.toml"
    if not path.exists():
        return ActionResult.failed("set_agent_enabled", f"Agent '{name}' not found.")
    text = path.read_text(encoding="utf-8")
    if "enabled =" in text:
        lines = [f"enabled = {str(enabled).lower()}" if ln.strip().startswith("enabled =") else ln for ln in text.splitlines()]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        path.write_text(text.rstrip() + f"\nenabled = {str(enabled).lower()}\n", encoding="utf-8")
    return ActionResult.done("set_agent_enabled", f"Agent '{name}' {'resumed' if enabled else 'paused'}.")


def agent_last_result(parameters: dict[str, Any], player=None) -> ActionResult:
    _ = player
    name = str((parameters or {}).get("name", "")).strip()
    state = AgentStateStore().load(name)
    if not state.last_run:
        return ActionResult.done("agent_last_result", f"Agent '{name}' has not run yet.")
    return ActionResult.done("agent_last_result", state.last_result_summary or "No summary recorded.")


def create_agent_from_description(
    name: str,
    description: str,
    goal: str,
    schedule: str = "daily",
    allowed_tools: list[str] | None = None,
    confirmed: bool = False,
) -> ActionResult:
    tools = allowed_tools if allowed_tools is not None else [
        "sandboxed_shell",
        "version_control",
        "file_controller",
        "web_search",
        "notes_manager",
    ]
    validate_spec_dict(
        {
            "name": name,
            "description": description,
            "schedule": schedule,
            "goal": goal,
            "allowed_tools": tools,
        }
    )
    import json as _json
    safe_name = "".join(c if (c.isalnum() or c in "-_") else "_" for c in name.strip()) or "custom_agent"
    toml_body = (
        f"name = {_json.dumps(safe_name)}\n"
        f"description = {_json.dumps(description)}\n"
        f"schedule = {_json.dumps(schedule)}\n"
        f"goal = {_json.dumps(goal)}\n"
        f"allowed_tools = {_json.dumps(tools)}\n"
        f"max_steps = 5\n"
        f"max_runtime_s = 30.0\n"
        f'model_tier = "fast"\n'
        f'output = "hud_notification"\n'
        f'quiet_hours = "defer"\n'
        f"enabled = true\n"
    )
    if not confirmed:
        return ActionResult(
            status="needs_confirmation",
            action="create_agent_from_description",
            success=False,
            verified=False,
            message="Confirm saving new agent spec.",
            data={"toml": toml_body, "path": str(_SPECS_DIR / f"{name}.toml")},
        )
    _SPECS_DIR.mkdir(parents=True, exist_ok=True)
    (_SPECS_DIR / f"{name}.toml").write_text(toml_body, encoding="utf-8")
    return ActionResult.done("create_agent_from_description", f"Saved agent '{name}'.")
