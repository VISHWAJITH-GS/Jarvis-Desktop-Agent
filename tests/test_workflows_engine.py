"""Comprehensive tests for the lightweight Python-native workflow engine (core/workflows)."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from actions import workflows as wf_tool
from core import action_loader, gemini, outcome
from core.workflows import (
    WorkflowDefinition,
    WorkflowEngine,
    WorkflowRunRecord,
    WorkflowStorage,
    compute_execution_waves,
    generate_workflow_from_prompt,
    validate_workflow,
)


@pytest.fixture
def wf_env(tmp_path: Path):
    storage = WorkflowStorage(db_path=tmp_path / "workflows.db")
    calls: list[tuple[str, dict]] = []
    engine: WorkflowEngine | None = None

    def fake_exec(tool_name: str, args: dict, ctx: dict):
        calls.append((tool_name, dict(args)))
        return outcome.ActionResult.done(tool_name, data={"echo": args, "ok": True})

    engine = WorkflowEngine(storage=storage, executor=fake_exec, short_delay_threshold_s=0.5, battery_interval_s=1.0)
    yield storage, engine, calls
    engine.stop()


def test_simplified_morning_setup_and_dag_validation():
    wf = WorkflowDefinition.from_dict(
        {
            "name": "Morning Setup",
            "time": "08:00",
            "actions": [
                {"tool": "open_app", "app": "Chrome"},
                {"tool": "open_app", "app": "VS Code"},
                {"tool": "open_url", "url": "https://github.com"},
            ],
        }
    )
    ok, msg = validate_workflow(wf)
    assert ok, msg
    assert wf.trigger.type == "daily" and wf.trigger.config["time"] == "08:00"
    assert wf.nodes[0].tool == "open_app" and wf.nodes[0].args["app_name"] == "Chrome"
    assert wf.nodes[2].tool == "browser_control" and wf.nodes[2].args["url"] == "https://github.com"

    # Cycle detection via graphlib
    cyclic = WorkflowDefinition.from_dict(
        {
            "name": "Bad Cycle",
            "nodes": [
                {"id": "a", "tool": "system_status", "depends_on": ["b"]},
                {"id": "b", "tool": "system_status", "depends_on": ["a"]},
            ],
        }
    )
    ok_c, err_c = validate_workflow(cyclic)
    assert not ok_c and "cycle" in err_c.lower()


def test_generate_once_execute_repeatedly_with_zero_gemini_calls(wf_env):
    storage, engine, calls = wf_env
    sample_json = {
        "name": "Morning Setup",
        "trigger": {"type": "daily", "config": {"time": "08:00"}},
        "nodes": [
            {"id": "n1", "tool": "open_app", "args": {"app_name": "Chrome"}},
            {"id": "n2", "tool": "open_app", "args": {"app_name": "VS Code"}, "depends_on": ["n1"]},
        ],
    }
    with patch.object(gemini, "as_json", return_value=sample_json) as mock_gem:
        wf = generate_workflow_from_prompt("Every morning at 8 AM open Chrome and VS Code")
        mock_gem.assert_called_once()

    ok, _ = engine.save_workflow(wf)
    assert ok

    # Subsequent executions must NEVER call Gemini
    with patch.object(gemini, "as_json", side_effect=AssertionError("Must not call Gemini during run")), patch.object(
        gemini, "text", side_effect=AssertionError("Must not call Gemini during run")
    ):
        r1 = engine.run_sync(wf)
        r2 = engine.run_sync(wf)
    assert r1.status == "done" and r2.status == "done"
    assert len(calls) == 4


def test_parallel_api_waves_and_serialized_desktop_actions(tmp_path: Path):
    storage = WorkflowStorage(db_path=tmp_path / "par.db")
    active_api = 0
    max_api = 0
    active_desktop = 0
    max_desktop = 0
    lock = threading.Lock()

    def timed_exec(tool_name: str, args: dict, ctx: dict):
        nonlocal active_api, max_api, active_desktop, max_desktop
        with lock:
            if tool_name == "web_search":
                active_api += 1
                max_api = max(max_api, active_api)
            elif tool_name == "computer_control":
                active_desktop += 1
                max_desktop = max(max_desktop, active_desktop)
        time.sleep(0.08)
        with lock:
            if tool_name == "web_search":
                active_api -= 1
            elif tool_name == "computer_control":
                active_desktop -= 1
        return outcome.ActionResult.done(tool_name, data={"tool": tool_name})

    wf = WorkflowDefinition.from_dict(
        {
            "name": "Parallel Fanout",
            "nodes": [
                {"id": "api1", "tool": "web_search", "args": {"query": "a"}},
                {"id": "api2", "tool": "web_search", "args": {"query": "b"}},
                {"id": "api3", "tool": "web_search", "args": {"query": "c"}},
                {"id": "api4", "tool": "web_search", "args": {"query": "d"}},
                {"id": "ui1", "tool": "computer_control", "args": {"action": "wait"}, "depends_on": ["api1"]},
                {"id": "ui2", "tool": "computer_control", "args": {"action": "wait"}, "depends_on": ["api2"]},
            ],
        }
    )
    waves = compute_execution_waves(wf)
    assert [n.id for n in waves[0]] == ["api1", "api2", "api3", "api4"]

    engine = WorkflowEngine(storage=storage, executor=timed_exec)
    try:
        res = engine.run_sync(wf)
        assert res.status == "done"
        assert 2 <= max_api <= 3  # Capped at MAX_CONCURRENT_API_REQUESTS = 3
        assert max_desktop == 1  # Serialized at MAX_CONCURRENT_DESKTOP_ACTIONS = 1
    finally:
        engine.stop()


def test_conditions_placeholders_retries_and_unattended_guard(tmp_path: Path):
    storage = WorkflowStorage(db_path=tmp_path / "cond.db")
    attempts = {"flaky": 0}
    seen_args = {}

    def exec_fn(tool_name: str, args: dict, ctx: dict):
        seen_args[tool_name] = args
        if tool_name == "flaky_tool":
            attempts["flaky"] += 1
            if attempts["flaky"] == 1:
                raise RuntimeError("transient error")
            return outcome.ActionResult.done(tool_name, data={"report": "summary.txt"})
        return outcome.ActionResult.done(tool_name, data={"saved": True})

    wf = WorkflowDefinition.from_dict(
        {
            "name": "Conditional Pipeline",
            "nodes": [
                {"id": "n1", "tool": "flaky_tool", "args": {}, "max_retries": 1},
                {
                    "id": "n_ok",
                    "tool": "system_status",
                    "args": {"note": "{nodes.n1.data.report}"},
                    "depends_on": ["n1"],
                    "condition": "nodes.n1.success",
                },
                {
                    "id": "n_skip",
                    "tool": "weather_report",
                    "args": {},
                    "depends_on": ["n1"],
                    "condition": "!nodes.n1.success",
                },
                {"id": "n_after_skip", "tool": "web_search", "args": {}, "depends_on": ["n_skip"]},
            ],
        }
    )
    engine = WorkflowEngine(storage=storage, executor=exec_fn)
    try:
        run = engine.run_sync(wf)
        assert run.status == "done"
        assert attempts["flaky"] == 2
        assert seen_args["system_status"]["note"] == "summary.txt"
        assert run.node_states["n_skip"]["status"] == "skipped"
        assert run.node_states["n_after_skip"]["status"] == "skipped"

        # Sensitive action blocked when unattended without pre_approved=True
        sens_wf = WorkflowDefinition.from_dict(
            {
                "name": "Unattended Email",
                "trigger": {"type": "daily", "config": {"time": "09:00"}},
                "nodes": [{"id": "s1", "tool": "gmail_send", "args": {"to": "a@b.com"}}],
            }
        )
        blocked = engine.run_sync(sens_wf, unattended=True)
        assert blocked.status == "needs_confirmation"
    finally:
        engine.stop()


def test_persisted_delay_resume_cancellation_and_7day_retention(wf_env):
    storage, engine, calls = wf_env
    wf = WorkflowDefinition.from_dict(
        {
            "name": "Delayed Task",
            "nodes": [
                {"id": "first", "tool": "system_status", "args": {}},
                {"id": "wait_step", "kind": "delay", "delay_seconds": 2.0, "depends_on": ["first"]},
                {"id": "second", "tool": "web_search", "args": {"query": "done"}, "depends_on": ["wait_step"]},
            ],
        }
    )
    engine.save_workflow(wf)
    waiting_run = engine.run_sync(wf)
    assert waiting_run.status == "waiting"
    assert waiting_run.resume_at is not None
    assert [c[0] for c in calls] == ["system_status"]

    # Simulate time passing beyond resume_at and triggering resume
    future = datetime.now(timezone.utc) + timedelta(seconds=5)
    resumed_count = engine.triggers.check_schedules_once(now=future)
    assert resumed_count >= 1
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        cur = storage.get_run(waiting_run.run_id)
        if cur and cur.status == "done":
            break
        time.sleep(0.05)
    final_run = storage.get_run(waiting_run.run_id)
    assert final_run is not None and final_run.status == "done"
    assert [c[0] for c in calls] == ["system_status", "web_search"]

    # 7-day retention prunes old completed runs while keeping recent and waiting runs
    old_ts = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    storage.save_run(WorkflowRunRecord("old_done", wf.id, wf.name, status="done", created_at=old_ts))
    storage.save_run(WorkflowRunRecord("old_wait", wf.id, wf.name, status="waiting", created_at=old_ts))
    pruned = storage.prune_old_runs(retention_days=7)
    assert pruned == 1
    assert storage.get_run("old_done") is None
    assert storage.get_run("old_wait") is not None


def test_lazy_event_triggers_and_tool_entrypoint(tmp_path: Path, monkeypatch):
    storage = WorkflowStorage(db_path=tmp_path / "trig.db")
    fired: list[tuple[str, dict]] = []
    engine = WorkflowEngine(
        storage=storage,
        executor=lambda t, a, c: fired.append((t, dict(a))) or outcome.ActionResult.done(t),
    )
    engine.start()
    try:
        # Zero watchdog observers when no file_download workflows exist
        assert len(engine.triggers._fs_observers) == 0

        dl_dir = tmp_path / "downloads"
        dl_dir.mkdir()
        wf_dl = WorkflowDefinition.from_dict(
            {
                "name": "PDF Organizer",
                "trigger": {"type": "file_download", "config": {"path": str(dl_dir), "pattern": "*.pdf"}},
                "nodes": [{"id": "n1", "tool": "file_search", "args": {"query": "{trigger.filename}"}}],
            }
        )
        engine.save_workflow(wf_dl)
        assert len(engine.triggers._fs_observers) == 1

        # Simulate file event
        assert engine.triggers.handle_file_event(str(dl_dir / "invoice.pdf")) == 1
        assert engine.triggers.handle_file_event(str(dl_dir / "notes.txt")) == 0

        # App open trigger (delta detection)
        wf_app = WorkflowDefinition.from_dict(
            {
                "name": "On Notepad",
                "trigger": {"type": "app_open", "config": {"app": "notepad"}},
                "nodes": [{"id": "n1", "tool": "system_status", "args": {}}],
            }
        )
        engine.save_workflow(wf_app)
        assert engine.triggers.check_app_open_once({"explorer.exe"}) == 0
        assert engine.triggers.check_app_open_once({"explorer.exe", "notepad.exe"}) == 1

        # Battery trigger with hysteresis
        wf_bat = WorkflowDefinition.from_dict(
            {
                "name": "Low Battery",
                "trigger": {"type": "battery", "config": {"below_percent": 20}},
                "nodes": [{"id": "n1", "tool": "system_status", "args": {}}],
            }
        )
        engine.save_workflow(wf_bat)
        assert engine.triggers.check_battery_once(percent=50, plugged=False) == 0
        assert engine.triggers.check_battery_once(percent=18, plugged=False) == 1
        assert engine.triggers.check_battery_once(percent=17, plugged=False) == 0  # hysteresis

        # Deleting file workflow stops the lazy watchdog observer
        assert engine.delete_workflow(wf_dl.id) is True
        assert len(engine.triggers._fs_observers) == 0

        # Tool discovery & CLI/handler lifecycle
        (decl,) = action_loader._extract_tools_ast(Path(wf_tool.__file__))
        assert decl["name"] == "workflows"
        monkeypatch.setattr("actions.workflows.get_workflow_engine", lambda player=None: engine)
        tpl_out = wf_tool.workflows({"action": "templates"})
        assert "Morning Setup" in tpl_out
        created = wf_tool.workflows(
            {
                "action": "create",
                "name": "Quick Test",
                "actions": [{"tool": "system_status"}],
            }
        )
        assert "Saved workflow 'Quick Test'" in created
        listed = wf_tool.workflows({"action": "list"})
        assert "Quick Test" in listed
        started = wf_tool.workflows({"action": "run", "name": "Quick Test"})
        assert "Started workflow 'Quick Test'" in started
        paused = wf_tool.workflows({"action": "pause", "name": "Quick Test"})
        assert "Paused" in paused

        from core.permissions import ACTION_PERMISSIONS
        from core.risk_tiers import RiskTier, get_action_tier

        assert ACTION_PERMISSIONS["workflows"] == "normal"
        assert get_action_tier("workflows", {"action": "list"}) == RiskTier.LOW
        assert get_action_tier("workflows", {"action": "create"}) == RiskTier.LOW
        assert get_action_tier("workflows", {"action": "create", "pre_approved": True}) == RiskTier.MEDIUM
        assert get_action_tier("workflows", {"action": "delete"}) == RiskTier.HIGH
        assert get_action_tier("workflows", {"action": "open_designer"}) == RiskTier.LOW
        assert get_action_tier("workflows", {"action": "close_designer"}) == RiskTier.LOW
        assert get_action_tier("workflows", {"action": "designer_status"}) == RiskTier.LOW
    finally:
        engine.stop()


def test_designer_server_api_and_ui_persistence(tmp_path, monkeypatch):
    import json
    import threading
    import time
    import urllib.error
    import urllib.request

    from core.workflows.designer_server import create_designer_server
    from core.workflows.engine import WorkflowEngine

    monkeypatch.setattr(
        "core.gemini.as_json",
        lambda *a, **kw: {
            "name": "Morning Status",
            "trigger": {"type": "daily", "config": {"time": "08:00"}},
            "nodes": [{"id": "n1", "tool": "workflows", "args": {"action": "templates"}}],
        },
    )
    monkeypatch.setattr(
        WorkflowEngine,
        "_default_execute_tool",
        lambda self, tool_name, args, ctx: {"status": "done", "success": True, "data": {"tool": tool_name}},
    )

    db_path = tmp_path / "designer_api.db"
    httpd, app = create_designer_server(
        host="127.0.0.1",
        port=0,
        token="secret123",
        db_path=db_path,
        close_grace_s=0.1,
        disconnect_grace_s=0.2,
        orphan_timeout_s=10.0,
    )
    port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()

    def _req(path, method="GET", body=None, token="secret123"):
        url = f"http://127.0.0.1:{port}{path}"
        headers = {}
        if token:
            headers["X-Designer-Token"] = token
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, raw

    try:
        # 1. Unauthorized API access rejected
        try:
            _req("/api/tools", token=None)
            raise AssertionError("Expected 401 when token missing")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        # 2. Serves HTML designer UI with lifecycle hooks
        status, html = _req("/?token=secret123", token=None)
        assert status == 200
        assert "<html" in html.lower()
        assert "/api/events" in html
        assert "/api/client/close" in html
        assert "X-Designer-Token" in html

        # 3. Tools catalog
        status, tools_raw = _req("/api/tools")
        assert status == 200
        tools_payload = json.loads(tools_raw)
        assert isinstance(tools_payload.get("tools"), list)
        tool_names = {t.get("name") for t in tools_payload["tools"]}
        assert "workflows" in tool_names
        assert "open_app" in tool_names

        # 4. Validate valid & cyclic DAGs
        valid_wf = {
            "id": "wf_ui_test",
            "name": "UI Persist Test",
            "trigger": {"type": "manual", "config": {}},
            "ui": {"zoom": 1.15, "pan_x": 10},
            "nodes": [
                {
                    "id": "n1",
                    "tool": "workflows",
                    "args": {"action": "templates"},
                    "ui": {"x": 140, "y": 220},
                }
            ],
        }
        status, val_ok = _req("/api/validate", method="POST", body=valid_wf)
        assert status == 200
        assert json.loads(val_ok).get("ok") is True

        cyclic_wf = {
            "id": "wf_cycle",
            "name": "Cycle",
            "trigger": {"type": "manual", "config": {}},
            "nodes": [
                {"id": "a", "tool": "system_status", "depends_on": ["b"]},
                {"id": "b", "tool": "system_status", "depends_on": ["a"]},
            ],
        }
        status, val_bad = _req("/api/validate", method="POST", body=cyclic_wf)
        assert status == 200
        assert json.loads(val_bad).get("ok") is False

        # 5. Save & list workflow preserving ui metadata
        status, saved_raw = _req("/api/workflows", method="POST", body=valid_wf)
        assert status in (200, 201)
        _, list_raw = _req("/api/workflows")
        listed = json.loads(list_raw).get("workflows", [])
        match = next((w for w in listed if w.get("id") == "wf_ui_test"), None)
        assert match is not None
        assert match.get("ui", {}).get("zoom") == 1.15
        assert match["nodes"][0].get("ui", {}).get("x") == 140

        # 6. Generate workflow from natural language
        status, gen_raw = _req(
            "/api/generate",
            method="POST",
            body={"instruction": "every morning at 08:00 check system status"},
        )
        assert status == 200
        gen_data = json.loads(gen_raw)
        assert gen_data.get("workflow", {}).get("nodes")

        # 7. Run workflow & inspect run status
        status, run_raw = _req("/api/workflows/wf_ui_test/run", method="POST", body={})
        assert status in (200, 202)
        run_id = json.loads(run_raw)["run_id"]
        final_status = None
        for _ in range(40):
            _, rr = _req(f"/api/runs/{run_id}")
            rjson = json.loads(rr)
            run_obj = rjson.get("run") or rjson
            final_status = run_obj.get("status")
            if final_status in ("done", "completed", "failed", "cancelled"):
                break
            time.sleep(0.05)
        assert final_status == "done"

        # 8. Delete workflow
        status, _ = _req("/api/workflows/wf_ui_test", method="DELETE")
        assert status == 200
    finally:
        app.request_shutdown()
        httpd.shutdown()
        httpd.server_close()
        srv_thread.join(timeout=2.0)


def test_designer_server_auto_shutdown_lifecycle(tmp_path):
    import http.client
    import json
    import threading
    import time

    from core.workflows.designer_server import create_designer_server

    # Case A: SSE disconnect stops server automatically
    httpd_a, app_a = create_designer_server(
        host="127.0.0.1",
        port=0,
        token="tokA",
        db_path=tmp_path / "a.db",
        close_grace_s=0.05,
        disconnect_grace_s=0.12,
        orphan_timeout_s=5.0,
    )
    port_a = httpd_a.server_address[1]
    th_a = threading.Thread(target=httpd_a.serve_forever, daemon=True)
    th_a.start()
    conn = http.client.HTTPConnection("127.0.0.1", port_a, timeout=3.0)
    try:
        conn.request("GET", "/api/events?client_id=c1&token=tokA")
        resp = conn.getresponse()
        assert resp.status == 200
        resp.readline()  # initial SSE handshake line
        resp.close()
        conn.close()
        deadline = time.monotonic() + 2.5
        while th_a.is_alive() and time.monotonic() < deadline:
            time.sleep(0.03)
        assert not th_a.is_alive(), "Server did not auto-shutdown after last SSE client disconnected"
    finally:
        conn.close()
        if th_a.is_alive():
            app_a.request_shutdown()
            httpd_a.shutdown()
        httpd_a.server_close()

    # Case B: Explicit close beacon stops server promptly
    httpd_b, app_b = create_designer_server(
        host="127.0.0.1",
        port=0,
        token="tokB",
        db_path=tmp_path / "b.db",
        close_grace_s=0.05,
        disconnect_grace_s=5.0,
        orphan_timeout_s=5.0,
    )
    port_b = httpd_b.server_address[1]
    th_b = threading.Thread(target=httpd_b.serve_forever, daemon=True)
    th_b.start()
    sse_conn = http.client.HTTPConnection("127.0.0.1", port_b, timeout=3.0)
    beacon_conn = http.client.HTTPConnection("127.0.0.1", port_b, timeout=3.0)
    try:
        sse_conn.request("GET", "/api/events?client_id=c2&token=tokB")
        sresp = sse_conn.getresponse()
        assert sresp.status == 200
        sresp.readline()

        payload = json.dumps({"client_id": "c2"})
        beacon_conn.request(
            "POST",
            "/api/client/close?token=tokB",
            body=payload,
            headers={"Content-Type": "application/json"},
        )
        bresp = beacon_conn.getresponse()
        assert bresp.status == 200
        bresp.read()
        bresp.close()
        beacon_conn.close()
        sresp.close()
        sse_conn.close()

        deadline = time.monotonic() + 2.0
        while th_b.is_alive() and time.monotonic() < deadline:
            time.sleep(0.03)
        assert not th_b.is_alive(), "Server did not auto-shutdown after close beacon"
    finally:
        sse_conn.close()
        beacon_conn.close()
        if th_b.is_alive():
            app_b.request_shutdown()
            httpd_b.shutdown()
        httpd_b.server_close()

    # Case C: Orphan timeout shuts down server if browser never connects
    httpd_c, app_c = create_designer_server(
        host="127.0.0.1",
        port=0,
        token="tokC",
        db_path=tmp_path / "c.db",
        close_grace_s=0.05,
        disconnect_grace_s=0.05,
        orphan_timeout_s=0.15,
    )
    app_c.arm_orphan_timer()
    th_c = threading.Thread(target=httpd_c.serve_forever, daemon=True)
    th_c.start()
    try:
        deadline = time.monotonic() + 2.5
        while th_c.is_alive() and time.monotonic() < deadline:
            time.sleep(0.03)
        assert not th_c.is_alive(), "Server did not exit after orphan timeout"
    finally:
        if th_c.is_alive():
            app_c.request_shutdown()
            httpd_c.shutdown()
        httpd_c.server_close()


def test_designer_process_manager_and_workflows_tool(tmp_path):
    import re
    import urllib.request
    from pathlib import Path

    from actions import workflows as wf_tool
    from core.action_loader import _extract_tools_ast
    from core.workflows import engine as _wf_mod
    from core.workflows.designer_server import get_designer_manager
    from core.workflows.engine import WorkflowEngine
    from core.workflows.storage import WorkflowStorage

    # Verify AST schema exposes designer actions without importing runtime side effects
    extracted = _extract_tools_ast(Path(wf_tool.__file__))
    assert extracted
    action_enum = extracted[0]["parameters"]["properties"]["action"]["enum"]
    assert "open_designer" in action_enum
    assert "close_designer" in action_enum
    assert "designer_status" in action_enum

    prev_engine = _wf_mod._DEFAULT_WORKFLOW_ENGINE
    mgr = get_designer_manager()
    mgr.close_designer()

    engine = WorkflowEngine(storage=WorkflowStorage(tmp_path / "proc_mgr.db"))
    _wf_mod._DEFAULT_WORKFLOW_ENGINE = engine
    try:
        assert "stopped" in wf_tool.workflows({"action": "designer_status"}).lower()

        res = wf_tool.workflows({"action": "open_designer", "launch_browser": False})
        assert "http://127.0.0.1:" in res
        m = re.search(r"(http://127\.0\.0\.1:\d+/\?token=[A-Za-z0-9_-]+)", res)
        assert m, f"Expected designer URL in response, got: {res}"
        url = m.group(1)

        with urllib.request.urlopen(url, timeout=5.0) as resp:
            assert resp.status == 200
            assert "Workflow" in resp.read().decode("utf-8")

        assert mgr.is_running()
        assert "running" in wf_tool.workflows({"action": "designer_status"}).lower()

        closed_msg = wf_tool.workflows({"action": "close_designer"})
        assert "closed" in closed_msg.lower()
        assert not mgr.is_running()
        assert "stopped" in wf_tool.workflows({"action": "designer_status"}).lower()
    finally:
        mgr.close_designer()
        engine.stop()
        _wf_mod._DEFAULT_WORKFLOW_ENGINE = prev_engine


def test_workflow_partial_lookup_and_waiting_user_resume(tmp_path: Path):
    from core.workflows import engine as _wf_mod

    storage = WorkflowStorage(db_path=tmp_path / "pause_resume.db")
    step_calls: list[str] = []
    gate = {"unlocked": False}

    def exec_fn(tool_name: str, args: dict, ctx: dict):
        step_calls.append(f"{tool_name}:{args.get('stage', '')}")
        if args.get("stage") == "challenge" and not gate["unlocked"]:
            return outcome.ActionResult.blocked(
                tool_name,
                "Paused for manual verification prompt in visible browser.",
            )
        return outcome.ActionResult.done(tool_name, data={"stage": args.get("stage")})

    engine = WorkflowEngine(storage=storage, executor=exec_fn)
    prev_engine = _wf_mod._DEFAULT_WORKFLOW_ENGINE
    _wf_mod._DEFAULT_WORKFLOW_ENGINE = engine
    try:
        wf = WorkflowDefinition.from_dict(
            {
                "id": "wf_skillrack_daily",
                "name": "SkillRack Daily Challenge & Test",
                "trigger": {"type": "manual", "config": {}},
                "nodes": [
                    {"id": "open_skillrack", "tool": "browser_control", "args": {"stage": "open"}},
                    {
                        "id": "daily_challenge",
                        "tool": "browser_agent",
                        "args": {"stage": "challenge", "background": False},
                        "depends_on": ["open_skillrack"],
                    },
                    {
                        "id": "daily_test",
                        "tool": "browser_agent",
                        "args": {"stage": "test", "background": False},
                        "depends_on": ["daily_challenge"],
                    },
                ],
            }
        )
        ok, _ = engine.save_workflow(wf)
        assert ok

        # Partial & suffixed voice/name lookup
        assert storage.get_workflow("SkillRack").id == "wf_skillrack_daily"
        assert storage.get_workflow("SkillRack workflow").id == "wf_skillrack_daily"
        assert storage.get_workflow("nonexistent workflow") is None

        # First run opens portal, then pauses cleanly on human-verification gate
        paused_run = engine.run_sync(wf)
        assert paused_run.status == "waiting"
        assert paused_run.resume_at is None
        assert paused_run.node_states["open_skillrack"]["status"] == "done"
        assert paused_run.node_states["daily_challenge"]["status"] == "waiting_user"
        assert "daily_test" not in paused_run.node_states

        # Complete manual step, then continue via workflows(action="continue")
        gate["unlocked"] = True
        msg = wf_tool.workflows({"action": "continue", "name": "SkillRack"})
        assert "resumed" in msg.lower()

        deadline = time.monotonic() + 3.0
        cur = None
        while time.monotonic() < deadline:
            cur = storage.get_run(paused_run.run_id)
            if cur and cur.status == "done":
                break
            time.sleep(0.03)
        assert cur is not None and cur.status == "done"
        # open_skillrack was already done and should not execute a second time
        assert step_calls == [
            "browser_control:open",
            "browser_agent:challenge",
            "browser_agent:challenge",
            "browser_agent:test",
        ]
    finally:
        engine.stop()
        _wf_mod._DEFAULT_WORKFLOW_ENGINE = prev_engine
