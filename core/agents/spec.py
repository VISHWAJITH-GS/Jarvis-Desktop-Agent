"""Declarative TOML spec loader and validator for small operative agents."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VALID_MODEL_TIERS = ("fast", "default", "smart")
VALID_OUTPUT_MODES = ("speak", "hud_notification", "hud", "both", "silent")
VALID_QUIET_MODES = ("defer", "silent", "exact")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_WINDOWS_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


def validate_agent_name(name: str) -> str:
    """Validate an agent name as a safe filename/identifier (no path traversal or Windows reserved names)."""
    cleaned = str(name or "").strip()
    if not cleaned:
        raise ValueError("Agent spec missing required 'name'")
    if not _SAFE_NAME_RE.match(cleaned):
        raise ValueError(
            f"Invalid agent name {cleaned!r}: must start with alphanumeric and contain only [A-Za-z0-9_-] (max 64 chars)"
        )
    if cleaned.lower() in _WINDOWS_RESERVED_NAMES:
        raise ValueError(f"Invalid agent name {cleaned!r}: reserved Windows device name")
    return cleaned


@dataclass(frozen=True)
class AgentSpec:
    name: str
    description: str
    schedule: str
    goal: str
    allowed_tools: tuple[str, ...] = ()
    connectors: tuple[str, ...] = ()
    steps: tuple[str, ...] = ()
    max_steps: int = 5
    max_runtime_s: float = 30.0
    model_tier: str = "fast"
    memory_namespace: str = "default"
    output: str = "hud_notification"
    quiet_hours: str = "defer"
    enabled: bool = True
    allow_cloud_fallback: bool = False
    daily_run_cap: int = 24
    daily_token_budget: int = 50_000
    auto_pause_failures: int = 3
    extra: dict[str, Any] = field(default_factory=dict)


def validate_spec_dict(data: dict[str, Any]) -> AgentSpec:
    name = validate_agent_name(str(data.get("name", "")))
    description = str(data.get("description", "")).strip()
    schedule = str(data.get("schedule", "daily")).strip()
    goal = str(data.get("goal", "")).strip()
    if not goal:
        raise ValueError(f"Agent spec '{name}' missing required 'goal'")

    raw_tools = data.get("allowed_tools", [])
    if not isinstance(raw_tools, (list, tuple)):
        raise ValueError(f"Agent spec '{name}' allowed_tools must be a list")
    allowed_tools = tuple(str(t).strip() for t in raw_tools if str(t).strip())

    raw_connectors = data.get("connectors", [])
    if not isinstance(raw_connectors, (list, tuple)):
        raise ValueError(f"Agent spec '{name}' connectors must be a list")
    connectors = tuple(str(c).strip() for c in raw_connectors if str(c).strip())

    raw_steps = data.get("steps", [])
    if not isinstance(raw_steps, (list, tuple)):
        raise ValueError(f"Agent spec '{name}' steps must be a list")
    steps = tuple(str(s).strip() for s in raw_steps if str(s).strip())[:12]

    max_steps = int(data.get("max_steps", 5))
    if max_steps < 1 or max_steps > 20:
        raise ValueError(f"Agent spec '{name}' max_steps must be between 1 and 20")

    max_runtime_s = float(data.get("max_runtime_s", 30.0))
    if max_runtime_s <= 0 or max_runtime_s > 600.0:
        raise ValueError(f"Agent spec '{name}' max_runtime_s must be between 0 and 600")

    model_tier = str(data.get("model_tier", "fast")).strip().lower()
    if model_tier not in VALID_MODEL_TIERS:
        raise ValueError(f"Invalid model_tier {model_tier!r}")

    output = str(data.get("output", "hud_notification")).strip().lower()
    if output not in VALID_OUTPUT_MODES:
        raise ValueError(f"Invalid output mode {output!r}")
    if output == "hud":
        output = "hud_notification"

    quiet_hours = str(data.get("quiet_hours", "defer")).strip().lower()
    if quiet_hours not in VALID_QUIET_MODES:
        raise ValueError(f"Invalid quiet_hours {quiet_hours!r}")

    return AgentSpec(
        name=name,
        description=description,
        schedule=schedule,
        goal=goal,
        allowed_tools=allowed_tools,
        connectors=connectors,
        steps=steps,
        max_steps=max_steps,
        max_runtime_s=max_runtime_s,
        model_tier=model_tier,
        memory_namespace=str(data.get("memory_namespace", name)).strip() or name,
        output=output,
        quiet_hours=quiet_hours,
        enabled=bool(data.get("enabled", True)),
        allow_cloud_fallback=bool(data.get("allow_cloud_fallback", False)),
        daily_run_cap=max(1, int(data.get("daily_run_cap", 24))),
        daily_token_budget=max(500, int(data.get("daily_token_budget", 50_000))),
        auto_pause_failures=max(1, int(data.get("auto_pause_failures", 3))),
    )


def serialize_spec_toml(spec: AgentSpec) -> str:
    """Serialize an AgentSpec to valid TOML using stdlib json formatting."""
    lines = [
        f"name = {json.dumps(spec.name)}",
        f"description = {json.dumps(spec.description)}",
        f"schedule = {json.dumps(spec.schedule)}",
        f"goal = {json.dumps(spec.goal)}",
        f"allowed_tools = {json.dumps(list(spec.allowed_tools))}",
        f"connectors = {json.dumps(list(spec.connectors))}",
        f"steps = {json.dumps(list(spec.steps))}",
        f"max_steps = {int(spec.max_steps)}",
        f"max_runtime_s = {float(spec.max_runtime_s)}",
        f"model_tier = {json.dumps(spec.model_tier)}",
        f"memory_namespace = {json.dumps(spec.memory_namespace)}",
        f"output = {json.dumps(spec.output)}",
        f"quiet_hours = {json.dumps(spec.quiet_hours)}",
        f"enabled = {'true' if spec.enabled else 'false'}",
        f"allow_cloud_fallback = {'true' if spec.allow_cloud_fallback else 'false'}",
        f"daily_run_cap = {int(spec.daily_run_cap)}",
        f"daily_token_budget = {int(spec.daily_token_budget)}",
        f"auto_pause_failures = {int(spec.auto_pause_failures)}",
    ]
    return "\n".join(lines) + "\n"


def load_agent_spec(path: Path) -> AgentSpec:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    return validate_spec_dict(data)


def discover_agent_specs(specs_dir: Path | None = None) -> dict[str, AgentSpec]:
    root = specs_dir or (Path(__file__).resolve().parent.parent.parent / "agents" / "specs")
    if not root.exists():
        return {}
    specs: dict[str, AgentSpec] = {}
    for toml_file in sorted(root.glob("*.toml")):
        try:
            spec = load_agent_spec(toml_file)
            specs[spec.name] = spec
        except Exception:
            continue
    return specs
