"""JARVIS tool for creating, scheduling, triggering, and running lightweight Python workflows."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Optional

from core import outcome
from core.workflows import (
    WorkflowDefinition,
    generate_workflow_from_prompt,
    get_workflow_engine,
    validate_workflow,
)
from core.workflows.validator import requires_pre_approval

logger = logging.getLogger(__name__)


def _parse_definition(params: dict[str, Any]) -> WorkflowDefinition:
    raw_def = params.get("definition")
    if isinstance(raw_def, str):
        raw_def = json.loads(raw_def)
    if isinstance(raw_def, dict):
        return WorkflowDefinition.from_dict(raw_def)

    if params.get("nodes") or params.get("actions"):
        payload = {
            "id": params.get("workflow_id") or params.get("id"),
            "name": params.get("name") or "Custom Workflow",
            "description": params.get("description") or "",
            "trigger": params.get("trigger")
            or ({"type": "daily", "config": {"time": params["time"]}} if params.get("time") else {"type": "manual", "config": {}}),
            "nodes": params.get("nodes"),
            "actions": params.get("actions"),
            "pre_approved": bool(params.get("pre_approved", False)),
        }
        return WorkflowDefinition.from_dict(payload)

    instruction = str(params.get("instruction") or params.get("prompt") or params.get("goal") or "").strip()
    if not instruction:
        raise ValueError("Provide an 'instruction', 'definition', 'nodes', or 'actions'.")
    wf = generate_workflow_from_prompt(instruction)
    if params.get("name"):
        wf.name = str(params["name"]).strip()
    if params.get("time"):
        wf.trigger.type = "daily"
        wf.trigger.config = {"time": str(params["time"]).strip()}
    if params.get("pre_approved") is not None:
        wf.pre_approved = bool(params.get("pre_approved"))
    return wf


def workflows(parameters: Optional[dict[str, Any]] = None, player: Any = None, session_memory: Any = None, **kwargs: Any) -> str:
    """Manage and execute persistent DAG and event-triggered workflows."""
    p = dict(parameters or {})
    p.update(kwargs)
    action = str(p.get("action") or "list").strip().lower()

    try:
        engine = get_workflow_engine(player=player)

        if action in ("create", "generate", "add", "save"):
            wf = _parse_definition(p)
            ok, err = validate_workflow(wf)
            if not ok:
                return outcome.failed("workflows", err)

            sensitive = requires_pre_approval(wf)
            if sensitive and not wf.pre_approved and p.get("pre_approved") is not True:
                wf.pre_approved = False

            saved_ok, wf_id_or_err = engine.save_workflow(wf)
            if not saved_ok:
                return outcome.failed("workflows", wf_id_or_err)

            if wf.enabled and wf.trigger.type != "manual":
                engine.start()

            if player and hasattr(player, "write_log"):
                player.write_log(f"SYS: Saved workflow '{wf.name}' ({wf.id}) [trigger={wf.trigger.type}]")
            note = (
                f" Sensitive steps ({', '.join(sensitive)}) will ask before unattended runs unless pre-approved."
                if sensitive and not wf.pre_approved
                else ""
            )
            return f"Saved workflow '{wf.name}' (id: {wf.id}, trigger: {wf.trigger.type}, {len(wf.nodes)} steps).{note}"

        if action in ("run", "trigger", "execute", "start"):
            key = str(p.get("workflow_id") or p.get("id") or p.get("name") or p.get("goal") or p.get("instruction") or "").strip()
            if not key:
                return "Specify workflow_id or name to run."
            wf = engine.storage.get_workflow(key)
            if not wf:
                return outcome.failed("workflows", f"Workflow '{key}' was not found.")
            run_id = engine.enqueue(wf, trigger_type="manual", trigger_payload=dict(p.get("payload") or {}), unattended=False)
            if player and hasattr(player, "write_log"):
                player.write_log(f"SYS: Started workflow '{wf.name}' ({run_id})")
            return f"Started workflow '{wf.name}' (run_id: {run_id})."

        if action in ("continue", "resume_run", "continue_run"):
            run_id = str(p.get("run_id") or "").strip()
            if not run_id:
                key = str(p.get("workflow_id") or p.get("id") or p.get("name") or "").strip()
                wf_id = None
                if key:
                    wf = engine.storage.get_workflow(key)
                    if not wf:
                        return outcome.failed("workflows", f"Workflow '{key}' was not found.")
                    wf_id = wf.id
                waiting = engine.storage.list_runs(workflow_id=wf_id, status="waiting", limit=1)
                if not waiting:
                    return "No paused workflow run is waiting to continue."
                run_id = waiting[0].run_id
            if not engine.enqueue_resume(run_id, unattended=False):
                return f"Run '{run_id}' is not currently paused/waiting."
            if player and hasattr(player, "write_log"):
                player.write_log(f"SYS: Resumed workflow run ({run_id})")
            return f"Resumed paused workflow run '{run_id}'."

        if action in ("list", "show"):
            try:
                engine.triggers.wakeup()
            except Exception:
                pass
            wfs = engine.storage.list_workflows(include_templates=bool(p.get("include_templates", False)))
            if not wfs:
                return "No saved workflows yet. You can create one or inspect built-in templates."
            lines = [
                f"- {w.name} ({w.id}) | trigger={w.trigger.type} | {'enabled' if w.enabled else 'paused'} | {len(w.nodes)} nodes"
                for w in wfs
            ]
            summary = "\n".join(lines)
            if player and hasattr(player, "show_content"):
                player.show_content("Saved Workflows", summary)
            return f"Found {len(wfs)} workflow{'s' if len(wfs) != 1 else ''}:\n{summary}"

        if action in ("status", "history", "runs"):
            run_id = str(p.get("run_id") or "").strip()
            if run_id:
                run = engine.storage.get_run(run_id)
                if not run:
                    return f"Run '{run_id}' was not found."
                return f"Run {run.run_id} ({run.workflow_name}): status={run.status}" + (
                    f", resume_at={run.resume_at}" if run.resume_at else ""
                ) + (f", error={run.error}" if run.error else "")
            wf_id = str(p.get("workflow_id") or p.get("id") or "").strip() or None
            runs = engine.storage.list_runs(workflow_id=wf_id, limit=15)
            if not runs:
                return "No recent workflow runs recorded."
            lines = [f"- {r.workflow_name} ({r.run_id}): {r.status} [{r.trigger_type}]" for r in runs]
            text = "\n".join(lines)
            if player and hasattr(player, "show_content"):
                player.show_content("Workflow History", text)
            return f"Recent workflow runs ({len(runs)}):\n{text}"

        if action in ("enable", "resume"):
            run_id = str(p.get("run_id") or "").strip()
            key = str(p.get("workflow_id") or p.get("id") or p.get("name") or "").strip()
            if action == "resume" and run_id:
                if engine.enqueue_resume(run_id, unattended=False):
                    return f"Resumed workflow run '{run_id}'."
                return f"Run '{run_id}' is not currently waiting."
            if not key:
                return "Specify workflow_id or name."
            if not engine.set_enabled(key, True):
                return f"Workflow '{key}' was not found."
            engine.start()
            if action == "resume":
                wf = engine.storage.get_workflow(key)
                waiting = engine.storage.list_runs(workflow_id=wf.id if wf else None, status="waiting", limit=1)
                if waiting and engine.enqueue_resume(waiting[0].run_id, unattended=False):
                    return f"Enabled workflow '{key}' and resumed waiting run '{waiting[0].run_id}'."
            return f"Enabled workflow '{key}'."

        if action in ("disable", "pause"):
            key = str(p.get("workflow_id") or p.get("id") or p.get("name") or "").strip()
            if not key:
                return "Specify workflow_id or name."
            if not engine.set_enabled(key, False):
                return f"Workflow '{key}' was not found."
            return f"Paused workflow '{key}'."

        if action in ("cancel", "stop"):
            run_id = str(p.get("run_id") or "").strip()
            if not run_id:
                return "Specify run_id to cancel."
            ok = engine.cancel_run(run_id)
            return f"Cancelled workflow run '{run_id}'." if ok else f"Run '{run_id}' is not active."

        if action in ("delete", "remove"):
            key = str(p.get("workflow_id") or p.get("id") or p.get("name") or "").strip()
            if not key:
                return "Specify workflow_id or name to delete."
            if not engine.delete_workflow(key):
                return f"Workflow '{key}' was not found."
            return f"Deleted workflow '{key}'."

        if action in ("templates", "list_templates"):
            tpls = engine.storage.list_templates()
            lines = [f"- {t.name} ({t.id}): {t.description}" for t in tpls]
            text = "\n".join(lines)
            if player and hasattr(player, "show_content"):
                player.show_content("Workflow Templates", text)
            return f"Available templates:\n{text}"

        if action == "use_template":
            key = str(p.get("template_id") or p.get("name") or "").strip().lower()
            tpl = next(
                (t for t in engine.storage.list_templates() if t.id.lower() == key or t.name.lower() == key),
                None,
            )
            if not tpl:
                return f"Template '{key}' was not found."
            tpl.id = f"wf_{tpl.id.removeprefix('tpl_')}_{uuid.uuid4().hex[:6]}"
            tpl.is_template = False
            ok, res_id = engine.save_workflow(tpl)
            if not ok:
                return outcome.failed("workflows", res_id)
            engine.start()
            return f"Created workflow '{tpl.name}' from template (id: {res_id})."

        if action in ("open_designer", "designer", "design", "edit_visually", "visual_editor"):
            from core.workflows.designer_server import get_designer_manager

            key = str(p.get("workflow_id") or p.get("id") or p.get("name") or "").strip()
            wf_id = None
            if key:
                wf = engine.storage.get_workflow(key)
                wf_id = wf.id if wf else key
            info = get_designer_manager().open_designer(
                workflow_id=wf_id,
                db_path=engine.storage.db_path,
                launch_browser=bool(p.get("launch_browser", True)),
            )
            url = info.get("url") or ""
            if player and hasattr(player, "write_log"):
                player.write_log(f"SYS: Opened local workflow designer at {url}")
            return (
                f"Opened the visual workflow designer in your local browser at {url}. "
                "It runs only while the designer page is open and closes automatically when you close the page."
            )

        if action in ("close_designer", "stop_designer"):
            from core.workflows.designer_server import get_designer_manager

            closed = get_designer_manager().close_designer()
            try:
                engine.triggers.wakeup()
            except Exception:
                pass
            return (
                "Closed the local workflow designer server."
                if closed
                else "The local workflow designer is already stopped."
            )

        if action == "designer_status":
            from core.workflows.designer_server import get_designer_manager

            st = get_designer_manager().status()
            if st.get("running"):
                return f"Local workflow designer is running (pid={st.get('pid')}, url={st.get('url')})."
            return "Local workflow designer is stopped (no background process running)."

        return f"Unknown workflows action '{action}'."
    except Exception as exc:
        logger.warning("[Workflows] Tool error: %s", exc)
        return f"Workflow action '{action}' failed: {exc}"


TOOL = {
    "name": "workflows",
    "permission": "normal",
    "description": (
        "Lightweight persistent workflow & automation engine (generate once, run repeatedly without extra AI calls). "
        "Supports scheduled routines (daily/cron/interval), event triggers (file_download, app_open, battery, network), "
        "DAG parallel steps, conditional steps, delayed resume, templates, cancellation, and an on-demand n8n-style "
        "local browser visual workflow designer that automatically closes when the page closes."
    ),
    "brief": "Create, visually design in browser, schedule, trigger, run, inspect, and cancel automated workflows.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": [
                    "create",
                    "generate",
                    "run",
                    "list",
                    "status",
                    "history",
                    "enable",
                    "disable",
                    "pause",
                    "resume",
                    "continue",
                    "resume_run",
                    "cancel",
                    "delete",
                    "templates",
                    "use_template",
                    "open_designer",
                    "close_designer",
                    "designer_status",
                ],
                "description": "Workflow operation to perform.",
            },
            "instruction": {
                "type": "STRING",
                "description": "Natural-language automation instruction used once to generate a saved workflow.",
            },
            "name": {"type": "STRING", "description": "Workflow or template name."},
            "workflow_id": {"type": "STRING", "description": "Saved workflow ID."},
            "run_id": {"type": "STRING", "description": "Workflow execution run ID for status or cancel."},
            "template_id": {"type": "STRING", "description": "Template ID for use_template."},
            "time": {"type": "STRING", "description": "Optional daily HH:MM time (e.g. '08:00')."},
            "definition": {"type": "OBJECT", "description": "Structured workflow JSON definition."},
            "pre_approved": {"type": "BOOLEAN", "description": "Explicit user pre-approval for unattended sensitive steps."},
            "include_templates": {"type": "BOOLEAN", "description": "Include templates when listing."},
        },
        "required": ["action"],
    },
    "handler": workflows,
}
