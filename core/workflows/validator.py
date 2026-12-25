"""DAG validation, topological wave planning, and safe condition evaluation."""

from __future__ import annotations

import graphlib
import re
from typing import Any

from core.workflows.models import (
    MAX_RETRY_ATTEMPTS,
    MAX_WORKFLOW_NODES,
    VALID_TRIGGER_TYPES,
    WorkflowDefinition,
    WorkflowNode,
)

_HHMM_RE = re.compile(r"^(?:[01]?\d|2[0-3]):[0-5]\d$")


def _valid_cron(expr: str) -> bool:
    expr = (expr or "").strip()
    if not expr:
        return False
    try:
        from croniter import croniter

        return bool(croniter.is_valid(expr))
    except ImportError:
        parts = expr.split()
        return len(parts) in (5, 6)


def validate_workflow(wf: WorkflowDefinition) -> tuple[bool, str]:
    """Validate workflow definition, trigger config, and DAG acyclicity via graphlib."""
    if not isinstance(wf, WorkflowDefinition):
        return False, "Workflow must be a WorkflowDefinition."
    if not wf.name or not wf.name.strip():
        return False, "Workflow name cannot be empty."
    if not wf.nodes:
        return False, "Workflow must define at least one node."
    if len(wf.nodes) > MAX_WORKFLOW_NODES:
        return False, f"Workflow exceeds maximum node limit ({MAX_WORKFLOW_NODES})."

    trig_type = (wf.trigger.type or "").strip().lower()
    if trig_type not in VALID_TRIGGER_TYPES:
        return False, f"Unsupported trigger type '{wf.trigger.type}'."
    tcfg = wf.trigger.config or {}
    if trig_type in ("daily", "schedule"):
        t_val = str(tcfg.get("time") or "").strip()
        due_val = str(tcfg.get("due_at") or tcfg.get("run_at") or "").strip()
        if t_val and not _HHMM_RE.match(t_val):
            return False, f"Invalid daily schedule time '{t_val}' (expected HH:MM)."
        if not t_val and not due_val:
            return False, f"Trigger '{trig_type}' requires 'time' (HH:MM) or 'due_at'."
    elif trig_type == "cron":
        expr = str(tcfg.get("cron") or tcfg.get("expr") or "").strip()
        if not _valid_cron(expr):
            return False, f"Invalid cron expression '{expr}'."
    elif trig_type == "interval":
        try:
            sec = float(tcfg.get("interval_seconds") or tcfg.get("seconds") or 0)
        except (TypeError, ValueError):
            sec = 0.0
        if sec <= 0:
            return False, "Interval trigger requires positive 'interval_seconds'."
    elif trig_type == "battery":
        try:
            pct = float(tcfg.get("below_percent", tcfg.get("threshold", 20)))
        except (TypeError, ValueError):
            pct = -1
        if not 1 <= pct <= 100:
            return False, "Battery trigger threshold must be between 1 and 100."

    seen_ids: set[str] = set()
    for node in wf.nodes:
        if not node.id:
            return False, "Every workflow node must have a non-empty id."
        if node.id in seen_ids:
            return False, f"Duplicate workflow node id '{node.id}'."
        seen_ids.add(node.id)
        if node.kind not in ("action", "condition", "delay", "noop"):
            return False, f"Unsupported node kind '{node.kind}' on node '{node.id}'."
        if node.kind == "action" and not node.tool:
            return False, f"Action node '{node.id}' must specify a tool name."
        if node.max_retries > MAX_RETRY_ATTEMPTS:
            return False, f"Node '{node.id}' retries exceed limit ({MAX_RETRY_ATTEMPTS})."

    graph: dict[str, set[str]] = {}
    for node in wf.nodes:
        missing = [dep for dep in node.depends_on if dep not in seen_ids]
        if missing:
            return False, f"Node '{node.id}' depends on unknown node(s): {', '.join(missing)}."
        if node.id in node.depends_on:
            return False, f"Node '{node.id}' cannot depend on itself."
        graph[node.id] = set(node.depends_on)

    try:
        sorter = graphlib.TopologicalSorter(graph)
        sorter.prepare()
        while sorter.is_active():
            ready = sorter.get_ready()
            if not ready:
                break
            sorter.done(*ready)
    except graphlib.CycleError as exc:
        return False, f"Workflow DAG contains a dependency cycle: {exc}"

    return True, "ok"


def compute_execution_waves(wf: WorkflowDefinition) -> list[list[WorkflowNode]]:
    """Return topologically ordered waves of independent nodes that can run concurrently."""
    by_id = {n.id: n for n in wf.nodes}
    graph = {n.id: set(n.depends_on) for n in wf.nodes}
    sorter = graphlib.TopologicalSorter(graph)
    sorter.prepare()
    waves: list[list[WorkflowNode]] = []
    while sorter.is_active():
        ready_ids = sorted(sorter.get_ready())
        waves.append([by_id[nid] for nid in ready_ids])
        sorter.done(*ready_ids)
    return waves


def _lookup_path(context: dict[str, Any], path: str) -> Any:
    curr: Any = context
    for part in (path or "").split("."):
        if not part:
            continue
        if isinstance(curr, dict):
            curr = curr.get(part)
        else:
            curr = getattr(curr, part, None)
        if curr is None:
            return None
    return curr


def evaluate_condition(cond: Any, context: dict[str, Any]) -> bool:
    """Safely evaluate declarative workflow conditions without eval()."""
    if cond is None:
        return True
    if isinstance(cond, bool):
        return cond
    if isinstance(cond, str):
        expr = cond.strip()
        if not expr:
            return True
        negate = expr.startswith("!")
        key = expr[1:].strip() if negate else expr
        if key == "prev.success":
            val = bool((context.get("prev") or {}).get("success"))
        else:
            val = bool(_lookup_path(context, key))
        return (not val) if negate else val
    if isinstance(cond, dict):
        if "all" in cond and isinstance(cond["all"], list):
            return all(evaluate_condition(c, context) for c in cond["all"])
        if "any" in cond and isinstance(cond["any"], list):
            return any(evaluate_condition(c, context) for c in cond["any"])
        path = str(cond.get("path") or cond.get("var") or "").strip()
        if not path and "node" in cond:
            path = f"nodes.{cond['node']}.status"
        actual = _lookup_path(context, path)
        if "equals" in cond:
            return actual == cond["equals"]
        op = str(cond.get("op") or "truthy").strip().lower()
        target = cond.get("value")
        if op == "truthy":
            return bool(actual)
        if op == "falsy":
            return not bool(actual)
        if op in ("eq", "=="):
            return actual == target
        if op in ("ne", "!="):
            return actual != target
        if op in ("in",):
            return actual in (target or ())
        if op in ("contains",):
            return str(target or "") in str(actual or "")
        try:
            if op in ("gt", ">"):
                return float(actual) > float(target)
            if op in ("gte", ">="):
                return float(actual) >= float(target)
            if op in ("lt", "<"):
                return float(actual) < float(target)
            if op in ("lte", "<="):
                return float(actual) <= float(target)
        except (TypeError, ValueError):
            return False
    return False


def requires_pre_approval(wf: WorkflowDefinition) -> list[str]:
    """Return tool names in *wf* that are sensitive/destructive and require user pre-approval."""
    from core.risk_tiers import RiskTier, get_action_tier

    flagged: list[str] = []
    for node in wf.nodes:
        if node.kind != "action" or not node.tool:
            continue
        tier = get_action_tier(node.tool, node.args)
        if tier in (RiskTier.MEDIUM, RiskTier.HIGH):
            if node.tool not in flagged:
                flagged.append(node.tool)
    return flagged
