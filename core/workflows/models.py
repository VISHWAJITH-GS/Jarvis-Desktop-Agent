"""Data models and resource-limit constants for core.workflows."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

MAX_CONCURRENT_WORKFLOWS = 2
MAX_CONCURRENT_DESKTOP_ACTIONS = 1
MAX_CONCURRENT_API_REQUESTS = 3
MAX_RETRY_ATTEMPTS = 2
HISTORY_RETENTION_DAYS = 7
BATTERY_MONITOR_INTERVAL_S = 60.0
MAX_WORKFLOW_NODES = 25

DESKTOP_TOOLS = frozenset(
    {
        "computer_control",
        "computer_use",
        "windows_uia",
        "takeover_desktop",
        "pilot_mode",
        "click_element",
        "press_key",
        "input_text",
    }
)

API_TOOLS = frozenset(
    {
        "web_search",
        "deep_research",
        "browser_control",
        "gmail_search",
        "gmail_read",
        "gmail_send",
        "gmail_draft",
        "google_calendar",
        "google_tasks",
        "weather_report",
        "flight_finder",
        "youtube_video",
        "spotify_search_play",
        "spotify_control",
    }
)

VALID_TRIGGER_TYPES = frozenset(
    {
        "manual",
        "schedule",
        "daily",
        "cron",
        "interval",
        "file_download",
        "app_open",
        "battery",
        "network",
        "voice",
    }
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_tool_call(raw_tool: str, raw_item: Optional[dict[str, Any]] = None) -> tuple[str, dict[str, Any]]:
    """Map simplified routine keys (e.g. open_url, app) onto JARVIS tool parameters."""
    item = dict(raw_item or {})
    tool = str(raw_tool or item.get("tool") or "").strip()
    args = dict(item.get("args") or item.get("parameters") or {})
    if not args:
        for k, v in item.items():
            if k not in ("id", "kind", "tool", "depends_on", "condition", "delay_seconds", "max_retries", "timeout_s", "category"):
                args[k] = v

    low = tool.lower()
    if low == "open_url":
        tool = "browser_control"
        args.setdefault("action", "navigate")
    elif low == "open_app" and "app" in args and "app_name" not in args and "name" not in args:
        args["app_name"] = args.pop("app")
    return tool, args


def infer_node_category(tool: str, category: str = "auto") -> str:
    cat = (category or "auto").strip().lower()
    if cat in ("desktop", "api", "general"):
        return cat
    low = (tool or "").strip().lower()
    if low in DESKTOP_TOOLS:
        return "desktop"
    if low in API_TOOLS:
        return "api"
    return "general"


@dataclass
class TriggerSpec:
    type: str = "manual"
    config: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.type, "config": dict(self.config)}

    @classmethod
    def from_dict(cls, raw: Optional[dict[str, Any]]) -> "TriggerSpec":
        if not raw:
            return cls(type="manual", config={})
        t = str(raw.get("type") or "manual").strip().lower()
        cfg = raw.get("config")
        if not isinstance(cfg, dict):
            cfg = {k: v for k, v in raw.items() if k != "type"}
        return cls(type=t, config=dict(cfg))


@dataclass
class WorkflowNode:
    id: str
    kind: str = "action"  # "action" | "condition" | "delay" | "noop"
    tool: str = ""
    args: dict[str, Any] = field(default_factory=dict)
    depends_on: list[str] = field(default_factory=list)
    condition: Any = None
    delay_seconds: float = 0.0
    max_retries: int = 0
    timeout_s: float = 0.0
    category: str = "auto"
    ui: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.id = str(self.id or "").strip()
        self.kind = str(self.kind or "action").strip().lower()
        self.tool = str(self.tool or "").strip()
        self.depends_on = [str(d).strip() for d in (self.depends_on or []) if str(d).strip()]
        self.max_retries = max(0, min(MAX_RETRY_ATTEMPTS, int(self.max_retries or 0)))
        self.delay_seconds = max(0.0, float(self.delay_seconds or 0.0))
        self.timeout_s = max(0.0, float(self.timeout_s or 0.0))
        self.category = infer_node_category(self.tool, self.category)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "tool": self.tool,
            "args": dict(self.args),
            "depends_on": list(self.depends_on),
            "condition": self.condition,
            "delay_seconds": self.delay_seconds,
            "max_retries": self.max_retries,
            "timeout_s": self.timeout_s,
            "category": self.category,
            "ui": dict(self.ui),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any], default_id: str = "n1") -> "WorkflowNode":
        kind = str(raw.get("kind") or "").strip().lower()
        if not kind:
            if raw.get("delay_seconds") is not None and not raw.get("tool"):
                kind = "delay"
            elif raw.get("condition") is not None and not raw.get("tool"):
                kind = "condition"
            else:
                kind = "action"
        tool, args = normalize_tool_call(str(raw.get("tool") or ""), raw)
        return cls(
            id=str(raw.get("id") or default_id),
            kind=kind,
            tool=tool,
            args=args,
            depends_on=list(raw.get("depends_on") or []),
            condition=raw.get("condition"),
            delay_seconds=float(raw.get("delay_seconds") or 0.0),
            max_retries=int(raw.get("max_retries") or 0),
            timeout_s=float(raw.get("timeout_s") or 0.0),
            category=str(raw.get("category") or "auto"),
            ui=dict(raw.get("ui") or {}) if isinstance(raw.get("ui"), dict) else {},
        )


@dataclass
class WorkflowDefinition:
    id: str
    name: str
    nodes: list[WorkflowNode] = field(default_factory=list)
    trigger: TriggerSpec = field(default_factory=TriggerSpec)
    description: str = ""
    enabled: bool = True
    pre_approved: bool = False
    is_template: bool = False
    ui: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "trigger": self.trigger.to_dict(),
            "nodes": [n.to_dict() for n in self.nodes],
            "enabled": bool(self.enabled),
            "pre_approved": bool(self.pre_approved),
            "is_template": bool(self.is_template),
            "ui": dict(self.ui),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkflowDefinition":
        wf_id = str(data.get("id") or f"wf_{uuid.uuid4().hex[:8]}").strip()
        name = str(data.get("name") or "Untitled Workflow").strip()
        desc = str(data.get("description") or "").strip()

        raw_trig = data.get("trigger")
        if isinstance(raw_trig, dict):
            trigger = TriggerSpec.from_dict(raw_trig)
        elif data.get("time"):
            trigger = TriggerSpec(type="daily", config={"time": str(data["time"]).strip()})
        elif data.get("cron"):
            trigger = TriggerSpec(type="cron", config={"cron": str(data["cron"]).strip()})
        else:
            trigger = TriggerSpec(type="manual", config={})

        raw_nodes = data.get("nodes")
        nodes: list[WorkflowNode] = []
        if isinstance(raw_nodes, list) and raw_nodes:
            for idx, item in enumerate(raw_nodes, 1):
                nodes.append(WorkflowNode.from_dict(dict(item), default_id=f"n{idx}"))
        elif isinstance(data.get("actions"), list):
            prev_id: Optional[str] = None
            for idx, item in enumerate(data["actions"], 1):
                item_dict = dict(item)
                node_id = str(item_dict.get("id") or f"step_{idx}")
                if "depends_on" not in item_dict and prev_id is not None:
                    item_dict["depends_on"] = [prev_id]
                node = WorkflowNode.from_dict(item_dict, default_id=node_id)
                nodes.append(node)
                prev_id = node.id

        now = _utc_now_iso()
        return cls(
            id=wf_id,
            name=name,
            description=desc,
            trigger=trigger,
            nodes=nodes,
            enabled=bool(data.get("enabled", True)),
            pre_approved=bool(data.get("pre_approved", False)),
            is_template=bool(data.get("is_template", False)),
            ui=dict(data.get("ui") or {}) if isinstance(data.get("ui"), dict) else {},
            created_at=str(data.get("created_at") or now),
            updated_at=str(data.get("updated_at") or now),
        )


@dataclass
class WorkflowRunRecord:
    run_id: str
    workflow_id: str
    workflow_name: str
    trigger_type: str = "manual"
    trigger_payload: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"  # "pending" | "running" | "waiting" | "done" | "failed" | "cancelled" | "needs_confirmation"
    node_states: dict[str, dict[str, Any]] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)
    resume_at: Optional[str] = None
    started_at: str = field(default_factory=_utc_now_iso)
    finished_at: Optional[str] = None
    error: str = ""
    created_at: str = field(default_factory=_utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "workflow_id": self.workflow_id,
            "workflow_name": self.workflow_name,
            "trigger_type": self.trigger_type,
            "trigger_payload": dict(self.trigger_payload),
            "status": self.status,
            "node_states": dict(self.node_states),
            "resume_at": self.resume_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "created_at": self.created_at,
        }
