"""Asyncio + graphlib Python-native workflow execution engine & one-shot generator."""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from core import outcome
from core.workflows.models import (
    HISTORY_RETENTION_DAYS,
    MAX_CONCURRENT_API_REQUESTS,
    MAX_CONCURRENT_DESKTOP_ACTIONS,
    MAX_CONCURRENT_WORKFLOWS,
    WorkflowDefinition,
    WorkflowNode,
    WorkflowRunRecord,
)
from core.workflows.storage import WorkflowStorage, compute_next_schedule_run
from core.workflows.triggers import TriggerManager
from core.workflows.validator import (
    compute_execution_waves,
    evaluate_condition,
    requires_pre_approval,
    validate_workflow,
)

logger = logging.getLogger(__name__)

_SHORT_DELAY_THRESHOLD_S = 5.0
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_.-]+)\}")


def _lookup_dotted(context: dict[str, Any], path: str) -> Any:
    curr: Any = context
    for part in path.split("."):
        if isinstance(curr, dict) and part in curr:
            curr = curr[part]
        else:
            return None
    return curr


def _render_args(value: Any, context: dict[str, Any]) -> Any:
    if isinstance(value, str):
        def _repl(match: re.Match[str]) -> str:
            resolved = _lookup_dotted(context, match.group(1))
            return match.group(0) if resolved is None else str(resolved)

        return _PLACEHOLDER_RE.sub(_repl, value)
    if isinstance(value, dict):
        return {k: _render_args(v, context) for k, v in value.items()}
    if isinstance(value, list):
        return [_render_args(v, context) for v in value]
    return value


def _extract_result_parts(raw: Any) -> tuple[bool, str, dict[str, Any], str]:
    """Normalize ActionResult, dict, or string output into (ok, status, data, text)."""
    if isinstance(raw, outcome.ActionResult):
        if raw.status in (outcome.STATUS_BLOCKED, outcome.STATUS_NEEDS_CONFIRMATION):
            return False, "waiting_user", dict(raw.data or {}), raw.message or ""
        ok = bool(raw.success and raw.status == outcome.STATUS_DONE)
        return ok, raw.status, dict(raw.data or {}), raw.message or ""
    if isinstance(raw, dict):
        st = str(raw.get("status") or ("done" if raw.get("success") else "failed")).lower()
        if st in ("blocked", "needs_confirmation", "waiting_user"):
            return False, "waiting_user", dict(raw.get("data") or raw), str(raw.get("message") or raw.get("reason") or "")
        ok = st in ("done", "success", "ok") or bool(raw.get("success"))
        data = dict(raw.get("data") or raw)
        msg = str(raw.get("message") or raw.get("reason") or "")
        return ok, ("done" if ok else st), data, msg
    txt = str(raw or "")
    low = txt.lower()
    if "status=blocked" in low or "status=needs_confirmation" in low:
        return False, "waiting_user", {}, txt
    if "status=failed" in low or low.startswith(("failed", "error:", "unknown action")):
        return False, "failed", {}, txt
    if "status=unverified" in low:
        return False, "unverified", {}, txt
    return True, "done", {"text": txt}, txt


class WorkflowEngine:
    """In-process asyncio DAG executor with SQLite persistence and resource limits."""

    def __init__(
        self,
        storage: Optional[WorkflowStorage] = None,
        executor: Optional[Callable[[str, dict[str, Any], dict[str, Any]], Any]] = None,
        player: Any = None,
        *,
        short_delay_threshold_s: float = _SHORT_DELAY_THRESHOLD_S,
        battery_interval_s: float = 60.0,
    ) -> None:
        self.storage = storage or WorkflowStorage()
        self._executor = executor
        self.player = player
        self.short_delay_threshold_s = float(short_delay_threshold_s)

        self._lock = threading.RLock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_thread: Optional[threading.Thread] = None
        self._loop_ready = threading.Event()

        self._wf_sem: Optional[asyncio.Semaphore] = None
        self._desktop_sem: Optional[asyncio.Semaphore] = None
        self._api_sem: Optional[asyncio.Semaphore] = None

        self._cancel_events: dict[str, threading.Event] = {}
        self._killed = False

        self.triggers = TriggerManager(
            self.storage,
            on_trigger=self._on_triggered,
            on_resume_run=self._on_resume_waiting_run,
            battery_interval_s=battery_interval_s,
        )

    def start(self) -> None:
        """Start the single asyncio workflow thread and lazy trigger manager."""
        with self._lock:
            self._killed = False
            if self._loop_thread is None or not self._loop_thread.is_alive():
                self._loop_ready.clear()
                self._loop_thread = threading.Thread(
                    target=self._run_loop,
                    daemon=True,
                    name="jarvis-workflow-engine",
                )
                self._loop_thread.start()
                self._loop_ready.wait(timeout=3.0)
            self.triggers.start()
        try:
            self.storage.prune_old_runs(HISTORY_RETENTION_DAYS)
        except Exception:
            pass

    def stop(self) -> None:
        self.triggers.stop()
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
            loop = self._loop
            t = self._loop_thread
            self._loop = None
            self._loop_thread = None
        if loop and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        if t and t.is_alive():
            t.join(timeout=2.0)

    def kill_all(self) -> None:
        with self._lock:
            self._killed = True
            for ev in self._cancel_events.values():
                ev.set()

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._wf_sem = asyncio.Semaphore(MAX_CONCURRENT_WORKFLOWS)
        self._desktop_sem = asyncio.Semaphore(MAX_CONCURRENT_DESKTOP_ACTIONS)
        self._api_sem = asyncio.Semaphore(MAX_CONCURRENT_API_REQUESTS)
        self._loop_ready.set()
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None or not self._loop.is_running():
            self.start()
        assert self._loop is not None
        return self._loop

    def _log(self, msg: str) -> None:
        logger.info(msg)
        if self.player and hasattr(self.player, "write_log"):
            try:
                self.player.write_log(msg)
            except Exception:
                pass

    def _on_triggered(self, wf: WorkflowDefinition, payload: dict[str, Any]) -> None:
        if self._killed:
            return
        self.enqueue(wf, trigger_type=wf.trigger.type, trigger_payload=payload, unattended=True)

    def _on_resume_waiting_run(self, run_id: str) -> None:
        if self._killed:
            return
        loop = self._ensure_loop()
        asyncio.run_coroutine_threadsafe(self.resume_waiting_run(run_id), loop)

    def save_workflow(self, wf: WorkflowDefinition) -> tuple[bool, str]:
        ok, err = validate_workflow(wf)
        if not ok:
            return False, err
        next_run = compute_next_schedule_run(wf) if (wf.enabled and not wf.is_template) else None
        self.storage.save_workflow(wf, next_run_at=next_run)
        self.triggers.wakeup()
        return True, wf.id

    def delete_workflow(self, id_or_name: str) -> bool:
        deleted = self.storage.delete_workflow(id_or_name)
        if deleted:
            self.triggers.wakeup()
        return deleted

    def set_enabled(self, id_or_name: str, enabled: bool) -> bool:
        ok = self.storage.set_enabled(id_or_name, enabled)
        if ok:
            self.triggers.wakeup()
        return ok

    def cancel_run(self, run_id: str) -> bool:
        with self._lock:
            ev = self._cancel_events.get(run_id)
            if ev is not None:
                ev.set()
        run = self.storage.get_run(run_id)
        if run and run.status in ("pending", "waiting", "running"):
            run.status = "cancelled"
            run.finished_at = datetime.now(timezone.utc).isoformat()
            run.resume_at = None
            run.error = "Cancelled by user."
            self.storage.save_run(run)
            return True
        return ev is not None

    def enqueue(
        self,
        wf: WorkflowDefinition,
        *,
        trigger_type: str = "manual",
        trigger_payload: Optional[dict[str, Any]] = None,
        unattended: bool = False,
    ) -> str:
        run_id = f"run_{uuid.uuid4().hex[:10]}"
        run = WorkflowRunRecord(
            run_id=run_id,
            workflow_id=wf.id,
            workflow_name=wf.name,
            trigger_type=trigger_type,
            trigger_payload=dict(trigger_payload or {}),
            status="pending",
            context={"trigger": dict(trigger_payload or {}), "nodes": {}, "prev": {}},
        )
        self.storage.save_run(run)
        loop = self._ensure_loop()
        asyncio.run_coroutine_threadsafe(
            self.execute_workflow_async(wf, run=run, unattended=unattended),
            loop,
        )
        return run_id

    def run_sync(
        self,
        wf: WorkflowDefinition,
        *,
        trigger_type: str = "manual",
        trigger_payload: Optional[dict[str, Any]] = None,
        unattended: bool = False,
        timeout_s: float = 30.0,
    ) -> WorkflowRunRecord:
        run_id = f"run_{uuid.uuid4().hex[:10]}"
        run = WorkflowRunRecord(
            run_id=run_id,
            workflow_id=wf.id,
            workflow_name=wf.name,
            trigger_type=trigger_type,
            trigger_payload=dict(trigger_payload or {}),
            status="pending",
            context={"trigger": dict(trigger_payload or {}), "nodes": {}, "prev": {}},
        )
        self.storage.save_run(run)
        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(
            self.execute_workflow_async(wf, run=run, unattended=unattended),
            loop,
        )
        return fut.result(timeout=timeout_s)

    def _default_execute_tool(self, tool_name: str, args: dict[str, Any], ctx: dict[str, Any]) -> Any:
        from core.action_loader import get_default_registry

        registry = get_default_registry()
        return registry.execute(tool_name, args, ctx)

    async def resume_waiting_run(self, run_id: str, *, unattended: bool = True) -> Optional[WorkflowRunRecord]:
        run = self.storage.get_run(run_id)
        if not run or run.status != "waiting":
            return run
        wf = self.storage.get_workflow(run.workflow_id)
        if not wf:
            run.status = "failed"
            run.error = f"Workflow '{run.workflow_id}' no longer exists."
            run.finished_at = datetime.now(timezone.utc).isoformat()
            self.storage.save_run(run)
            return run
        return await self.execute_workflow_async(wf, run=run, unattended=unattended)

    def enqueue_resume(self, run_id: str, *, unattended: bool = False) -> bool:
        run = self.storage.get_run(run_id)
        if not run or run.status != "waiting":
            return False
        loop = self._ensure_loop()
        asyncio.run_coroutine_threadsafe(
            self.resume_waiting_run(run_id, unattended=unattended),
            loop,
        )
        return True

    async def execute_workflow_async(
        self,
        wf: WorkflowDefinition,
        *,
        run: Optional[WorkflowRunRecord] = None,
        unattended: bool = False,
    ) -> WorkflowRunRecord:
        """Execute *wf* in DAG waves using graphlib, with zero LLM calls."""
        if run is None:
            run = WorkflowRunRecord(
                run_id=f"run_{uuid.uuid4().hex[:10]}",
                workflow_id=wf.id,
                workflow_name=wf.name,
                trigger_type=wf.trigger.type,
                status="pending",
                context={"trigger": {}, "nodes": {}, "prev": {}},
            )

        ok, err = validate_workflow(wf)
        if not ok:
            run.status = "failed"
            run.error = err
            run.finished_at = datetime.now(timezone.utc).isoformat()
            self.storage.save_run(run)
            return run

        if unattended and not wf.pre_approved:
            sensitive = requires_pre_approval(wf)
            if sensitive:
                run.status = "needs_confirmation"
                run.error = f"Unattended workflow requires pre-approval for: {', '.join(sensitive)}"
                run.finished_at = datetime.now(timezone.utc).isoformat()
                self.storage.save_run(run)
                return run

        wf_sem = self._wf_sem or asyncio.Semaphore(MAX_CONCURRENT_WORKFLOWS)
        desktop_sem = self._desktop_sem or asyncio.Semaphore(MAX_CONCURRENT_DESKTOP_ACTIONS)
        api_sem = self._api_sem or asyncio.Semaphore(MAX_CONCURRENT_API_REQUESTS)

        cancel_ev = threading.Event()
        with self._lock:
            self._cancel_events[run.run_id] = cancel_ev

        waves = compute_execution_waves(wf)

        try:
            async with wf_sem:
                if self._killed or cancel_ev.is_set():
                    run.status = "cancelled"
                    run.finished_at = datetime.now(timezone.utc).isoformat()
                    self.storage.save_run(run)
                    return run

                run.status = "running"
                run.resume_at = None
                self.storage.save_run(run)
                self._log(f"SYS: Running workflow '{wf.name}' ({run.run_id})")

                for wave in waves:
                    if self._killed or cancel_ev.is_set():
                        run.status = "cancelled"
                        run.finished_at = datetime.now(timezone.utc).isoformat()
                        self.storage.save_run(run)
                        return run

                    pending_nodes = [
                        n for n in wave if run.node_states.get(n.id, {}).get("status") not in ("done", "skipped")
                    ]
                    if not pending_nodes:
                        continue

                    # Check for long persisted delays in this wave
                    long_delays = [
                        n for n in pending_nodes if n.kind == "delay" and n.delay_seconds > self.short_delay_threshold_s
                    ]
                    if long_delays and len(pending_nodes) == 1:
                        dnode = long_delays[0]
                        if dnode.condition is not None and not evaluate_condition(dnode.condition, run.context):
                            run.node_states[dnode.id] = {"status": "skipped", "success": True}
                            continue
                        run.node_states[dnode.id] = {"status": "done", "success": True, "delayed_s": dnode.delay_seconds}
                        resume_dt = datetime.now(timezone.utc) + timedelta(seconds=dnode.delay_seconds)
                        run.status = "waiting"
                        run.resume_at = resume_dt.isoformat()
                        self.storage.save_run(run)
                        self.triggers.wakeup()
                        return run

                    outcomes = await asyncio.gather(
                        *(
                            self._run_node(n, run, cancel_ev, desktop_sem, api_sem)
                            for n in pending_nodes
                        )
                    )
                    for node, state in outcomes:
                        run.node_states[node.id] = state
                        run.context.setdefault("nodes", {})[node.id] = state
                        if state.get("status") not in ("skipped",):
                            run.context["prev"] = state

                    if any(st.get("status") == "waiting_user" for _, st in outcomes):
                        wait_msgs = [
                            f"{n.id}: {st.get('error') or 'awaiting user input'}"
                            for n, st in outcomes
                            if st.get("status") == "waiting_user"
                        ]
                        run.status = "waiting"
                        run.resume_at = None
                        run.error = "; ".join(wait_msgs)
                        self.storage.save_run(run)
                        self._log(f"SYS: Workflow '{wf.name}' paused for user input — {run.error}")
                        return run

                    if any(st.get("status") == "failed" for _, st in outcomes):
                        failed_msgs = [
                            f"{n.id}: {st.get('error') or 'failed'}"
                            for n, st in outcomes
                            if st.get("status") == "failed"
                        ]
                        run.status = "failed"
                        run.error = "; ".join(failed_msgs)
                        run.finished_at = datetime.now(timezone.utc).isoformat()
                        self.storage.save_run(run)
                        return run

                    if self._killed or cancel_ev.is_set():
                        run.status = "cancelled"
                        run.finished_at = datetime.now(timezone.utc).isoformat()
                        self.storage.save_run(run)
                        return run

                run.status = "done"
                run.finished_at = datetime.now(timezone.utc).isoformat()
                # Release temporary execution context after completion while preserving summary states
                run.context = {}
                self.storage.save_run(run)
                self.storage.prune_old_runs(HISTORY_RETENTION_DAYS)
                self._log(f"SYS: Completed workflow '{wf.name}' ({run.run_id})")
                return run
        finally:
            with self._lock:
                self._cancel_events.pop(run.run_id, None)

    async def _run_node(
        self,
        node: WorkflowNode,
        run: WorkflowRunRecord,
        cancel_ev: threading.Event,
        desktop_sem: asyncio.Semaphore,
        api_sem: asyncio.Semaphore,
    ) -> tuple[WorkflowNode, dict[str, Any]]:
        if self._killed or cancel_ev.is_set():
            return node, {"status": "cancelled", "success": False, "error": "Cancelled"}

        # Skip if any dependency was skipped or failed
        for dep in node.depends_on:
            dep_st = run.node_states.get(dep, {}).get("status")
            if dep_st == "skipped":
                return node, {"status": "skipped", "success": True, "reason": f"Dependency '{dep}' skipped"}
            if dep_st != "done":
                return node, {"status": "failed", "success": False, "error": f"Dependency '{dep}' did not complete"}

        if node.condition is not None and not evaluate_condition(node.condition, run.context):
            return node, {"status": "skipped", "success": True, "reason": "Condition evaluated false"}

        if node.kind == "noop" or node.kind == "condition":
            return node, {"status": "done", "success": True, "data": {}}

        if node.kind == "delay":
            rem = float(node.delay_seconds)
            deadline = time.monotonic() + rem
            while time.monotonic() < deadline:
                if self._killed or cancel_ev.is_set():
                    return node, {"status": "cancelled", "success": False, "error": "Cancelled during delay"}
                await asyncio.sleep(min(0.1, max(0.01, deadline - time.monotonic())))
            return node, {"status": "done", "success": True, "data": {"delayed_s": node.delay_seconds}}

        sem: Optional[asyncio.Semaphore] = None
        if node.category == "desktop":
            sem = desktop_sem
        elif node.category == "api":
            sem = api_sem

        async def _execute_with_retries() -> dict[str, Any]:
            attempts = 1 + max(0, node.max_retries)
            last_err = ""
            for attempt in range(1, attempts + 1):
                if self._killed or cancel_ev.is_set():
                    return {"status": "cancelled", "success": False, "error": "Cancelled"}
                args = _render_args(copy.deepcopy(node.args), run.context)
                ctx = {
                    "player": self.player,
                    "cancel_event": cancel_ev,
                    "workflow_id": run.workflow_id,
                    "run_id": run.run_id,
                }
                try:
                    fn = self._executor or self._default_execute_tool
                    coro = asyncio.to_thread(fn, node.tool, args, ctx)
                    raw = await (asyncio.wait_for(coro, timeout=node.timeout_s) if node.timeout_s > 0 else coro)
                    ok, st, data, msg = _extract_result_parts(raw)
                    if ok:
                        return {
                            "status": "done",
                            "success": True,
                            "data": data,
                            "output": msg,
                            "attempt": attempt,
                        }
                    if st == "waiting_user":
                        return {
                            "status": "waiting_user",
                            "success": False,
                            "paused": True,
                            "data": data,
                            "output": msg,
                            "error": msg or f"Node '{node.id}' requires user action.",
                            "attempt": attempt,
                        }
                    last_err = msg or f"Tool '{node.tool}' returned status={st}"
                except asyncio.TimeoutError:
                    last_err = f"Timed out after {node.timeout_s}s"
                except Exception as exc:
                    last_err = str(exc)

                if attempt < attempts and not (self._killed or cancel_ev.is_set()):
                    await asyncio.sleep(min(2.0, 0.25 * attempt))
            return {"status": "failed", "success": False, "error": last_err, "attempt": attempts}

        if sem is not None:
            async with sem:
                return node, await _execute_with_retries()
        return node, await _execute_with_retries()


def _fallback_generate_workflow(instruction: str) -> WorkflowDefinition:
    """Deterministic parser fallback when Gemini is unavailable."""
    text = (instruction or "").strip()
    trig: dict[str, Any] = {"type": "manual", "config": {}}

    m_time = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", text, re.I)
    if re.search(r"\bevery\s+(?:morning|day|daily)\b", text, re.I) and m_time:
        hh = int(m_time.group(1))
        mm = int(m_time.group(2) or 0)
        ampm = (m_time.group(3) or "").lower()
        if ampm == "pm" and hh < 12:
            hh += 12
        elif ampm == "am" and hh == 12:
            hh = 0
        trig = {"type": "daily", "config": {"time": f"{hh:02d}:{mm:02d}"}}
    elif re.search(r"\bdownload(?:ed|s)?\b", text, re.I):
        pat = "*.pdf" if "pdf" in text.lower() else "*"
        trig = {"type": "file_download", "config": {"path": "~/Downloads", "pattern": pat}}
    elif re.search(r"\bbattery\b", text, re.I):
        pct_m = re.search(r"(\d{1,2})\s*%", text)
        pct = int(pct_m.group(1)) if pct_m else 20
        trig = {"type": "battery", "config": {"below_percent": pct}}

    actions: list[dict[str, Any]] = []
    # Extract common app/site targets
    app_aliases = [
        ("chrome", "Chrome"),
        ("vs code", "Visual Studio Code"),
        ("vscode", "Visual Studio Code"),
        ("notepad", "Notepad"),
        ("spotify", "Spotify"),
        ("calculator", "Calculator"),
    ]
    low = text.lower()
    for kw, app_name in app_aliases:
        if kw in low:
            actions.append({"tool": "open_app", "args": {"app_name": app_name}})
    if "github" in low:
        actions.append({"tool": "browser_control", "args": {"action": "navigate", "url": "https://github.com"}})
    if not actions:
        actions.append({"tool": "system_status", "args": {}})

    title = text[:48].rstrip(".") or "Custom Workflow"
    return WorkflowDefinition.from_dict({"name": title, "trigger": trig, "actions": actions})


def generate_workflow_from_prompt(instruction: str, *, use_gemini: bool = True) -> WorkflowDefinition:
    """Convert a voice/text routine request into a validated WorkflowDefinition once."""
    text = (instruction or "").strip()
    if not text:
        raise ValueError("Instruction cannot be empty.")

    if use_gemini:
        try:
            from core import gemini

            prompt = (
                "Convert this user automation request into a compact JSON workflow definition for JARVIS.\n"
                f'Request: "{text}"\n\n'
                "Allowed trigger.type: manual, daily, schedule, cron, interval, file_download, app_open, battery, network.\n"
                "For daily use trigger.config={'time':'HH:MM'}. For file_download use {'path':'~/Downloads','pattern':'*'}.\n"
                "Each node has: id, kind ('action'|'delay'|'condition'), tool (e.g. open_app, browser_control, "
                "file_search, web_search, system_status, computer_control, windows_uia), args (object), depends_on (list of ids).\n"
                "Return ONLY valid JSON with keys: name, description, trigger, nodes."
            )
            data = gemini.as_json(prompt, tier=gemini.SMART)
            if isinstance(data, dict):
                wf = WorkflowDefinition.from_dict(data)
                ok, _ = validate_workflow(wf)
                if ok:
                    return wf
        except Exception:
            logger.debug("[Workflows] Gemini generator unavailable; using deterministic fallback.")

    return _fallback_generate_workflow(text)


_DEFAULT_WORKFLOW_ENGINE: Optional[WorkflowEngine] = None
_ENGINE_LOCK = threading.Lock()


def get_workflow_engine(player: Any = None) -> WorkflowEngine:
    global _DEFAULT_WORKFLOW_ENGINE
    with _ENGINE_LOCK:
        if _DEFAULT_WORKFLOW_ENGINE is None:
            _DEFAULT_WORKFLOW_ENGINE = WorkflowEngine(player=player)
        elif player is not None and _DEFAULT_WORKFLOW_ENGINE.player is None:
            _DEFAULT_WORKFLOW_ENGINE.player = player
        return _DEFAULT_WORKFLOW_ENGINE
