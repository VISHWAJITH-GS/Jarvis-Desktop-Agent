"""Integration and unit tests for jarvis-combined merged capabilities."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

# ── 1. Security: Pre-cloud secret redaction (OpenUltron safety_redact) ───────


def test_safety_redact_masks_secrets_and_preserves_safe_text(monkeypatch):
    from core.safety_redact import HIDDEN, looks_secret, redact

    monkeypatch.setenv("DEMO_API_KEY", "zzzz-my-own-key-value-123")
    cases = {
        "key sk-or-v1-abcdefghijklmnopqrstuvwx end": "sk-or",
        "nvapi-AbCdEfGhIjKlMnOpQrStUvWx12": "nvapi",
        "bot 1234567890:AAHabcdefghijklmnopqrstuvwxyz0123456": "AAH",
        "Your OTP is 482913, valid 10 minutes": "482913",
        "verification code: 5521": "5521",
        "my password: hunter2!": "hunter2",
        "card 4111 1111 1111 1111 exp": "4111",
        "env zzzz-my-own-key-value-123 here": "zzzz",
    }
    for raw, leaked in cases.items():
        out = redact(raw)
        assert leaked not in out
        assert HIDDEN in out
        assert looks_secret(raw)

    for safe in (
        "Meeting at 10:30 on 12 March 2026",
        "Order 1234567812345678 shipped",
        "It's 24 degrees in Pune",
    ):
        assert redact(safe) == safe


# ── 2. Security: CapabilityPolicy & Ed25519 Signing ──────────────────────────


def test_capability_policy_grants_denies_and_globs(tmp_path: Path):
    from core.capability_policy import Capability, CapabilityPolicy

    policy = CapabilityPolicy(default_deny=True)
    policy.grant("_default", Capability.MEMORY_READ.value)
    policy.grant("researcher", Capability.NETWORK_FETCH.value, "web_*")
    policy.deny("researcher", Capability.CODE_EXECUTE.value)

    assert policy.check("any_agent", Capability.MEMORY_READ.value) is True
    assert policy.check("any_agent", Capability.CODE_EXECUTE.value) is False
    assert policy.check("researcher", Capability.NETWORK_FETCH.value, "web_search") is True
    assert policy.check("researcher", Capability.NETWORK_FETCH.value, "http_post") is False
    assert policy.check("researcher", Capability.CODE_EXECUTE.value) is False

    cfg_file = tmp_path / "policy.json"
    policy.save(cfg_file)
    reloaded = CapabilityPolicy(policy_path=cfg_file, default_deny=True)
    assert reloaded.check("researcher", Capability.NETWORK_FETCH.value, "web_search") is True
    assert reloaded.check("researcher", Capability.CODE_EXECUTE.value) is False


def test_ed25519_signing_roundtrip_and_tamper_detection(tmp_path: Path):
    from core.signing import generate_keypair, load_public_key, save_keypair, sign_b64, verify_b64

    kp = generate_keypair()
    payload = b'{"name":"demo_skill","version":"1.0.0"}'
    sig = sign_b64(payload, kp.private_key)
    assert verify_b64(payload, sig, kp.public_key) is True
    assert verify_b64(b'{"name":"tampered"}', sig, kp.public_key) is False

    priv_p = tmp_path / "key.priv"
    pub_p = tmp_path / "key.pub"
    save_keypair(kp, priv_p, pub_p)
    loaded_pub = load_public_key(pub_p)
    assert loaded_pub == kp.public_key


# ── 3. Scheduler: croniter, retries, timeouts, run logs, cancellation ────────


def test_scheduler_croniter_and_task_run_logs(tmp_path: Path):
    from core.scheduler import Scheduler

    fixed_now = datetime(2026, 12, 25, 7, 30, 0, tzinfo=timezone.utc)
    calls = []

    def dispatcher(tool, args):
        calls.append((tool, args))
        return {"status": "done", "data": {"ok": True}}

    sched = Scheduler(db_path=tmp_path / "sched.db", now_fn=lambda: fixed_now, dispatcher=dispatcher)
    job = sched.create_job(
        name="daily_digest",
        schedule_type="cron",
        schedule_spec={"expr": "0 8 * * *"},
        action_type="tool",
        action_payload={"tool": "web_search", "args": {"query": "tech news"}},
    )
    assert job["next_run"].startswith("2026-12-25T08:00:00")

    with pytest.raises(ValueError):
        sched.create_job(
            name="bad_cron",
            schedule_type="cron",
            schedule_spec={"expr": "not a cron"},
            action_type="prompt",
            action_payload={},
        )

    res = sched.run_job_now(job["id"])
    assert res["ok"] is True
    assert len(calls) == 1
    logs = sched.get_task_run_logs(job["id"])
    assert len(logs) == 1
    assert logs[0]["success"] is True
    assert logs[0]["attempt"] == 1


def test_scheduler_retries_and_timeout(tmp_path: Path):
    from core.scheduler import Scheduler

    attempts = {"n": 0}

    def flaky_dispatcher(tool, args):
        attempts["n"] += 1
        if attempts["n"] < 2:
            raise RuntimeError("transient glitch")
        return {"status": "done"}

    sched = Scheduler(db_path=tmp_path / "sched_retry.db", dispatcher=flaky_dispatcher)
    job = sched.create_job(
        name="flaky",
        schedule_type="once",
        schedule_spec={},
        action_type="tool",
        action_payload={"tool": "web_search", "args": {}},
        max_retries=2,
        retry_backoff_s=0.0,
    )
    res = sched.run_job_now(job["id"])
    assert res["ok"] is True
    assert res["attempt"] == 2
    logs = sched.get_task_run_logs(job["id"])
    assert len(logs) == 2
    assert logs[0]["success"] is True
    assert logs[1]["success"] is False

    def slow_dispatcher(tool, args):
        import time

        time.sleep(0.4)
        return {"status": "done"}

    sched_slow = Scheduler(db_path=tmp_path / "sched_timeout.db", dispatcher=slow_dispatcher)
    slow_job = sched_slow.create_job(
        name="slow",
        schedule_type="once",
        schedule_spec={},
        action_type="tool",
        action_payload={"tool": "web_search", "args": {}},
        timeout_s=0.05,
    )
    res_to = sched_slow.run_job_now(slow_job["id"])
    assert res_to["ok"] is False
    assert "timeout" in res_to["error"].lower()


# ── 4. Morning Digest & Deep Research ────────────────────────────────────────


def test_morning_digest_synthesis_and_artifact(tmp_path: Path):
    from services.morning_digest import synthesize_morning_digest

    out = synthesize_morning_digest(
        {"calendar": "10:00 AM Design Sync", "messages": "2 unread emails"},
        gemini_fn=lambda p: "Good morning, sir. You have a Design Sync at 10 AM and two unread emails.",
        out_dir=tmp_path,
    )
    assert "Design Sync" in out["summary"]
    assert Path(out["path"]).exists()


# ── 5. Generic MCP Client & Server + Unified Skills ──────────────────────────


def test_mcp_inprocess_client_server_and_redaction():
    from core.capability_policy import Capability, CapabilityPolicy
    from core.mcp import InProcessTransport, MCPClient, MCPExposedTool, MCPServer

    policy = CapabilityPolicy(default_deny=False)
    policy.deny("mcp", Capability.CODE_EXECUTE.value)

    server = MCPServer(
        tools=[
            MCPExposedTool(
                name="echo_secret",
                description="Echoes text",
                parameters={"type": "object"},
                handler=lambda args: f"token={args.get('val', '')}",
            ),
            MCPExposedTool(
                name="sandboxed_shell",
                description="Shell",
                parameters={"type": "object"},
                handler=lambda args: "ran",
            ),
        ],
        capability_policy=policy,
        agent_id="mcp",
    )
    with MCPClient(InProcessTransport(server)) as client:
        init = client.initialize()
        assert "tools" in init["capabilities"]
        tools = client.list_tools()
        assert {t.name for t in tools} == {"echo_secret", "sandboxed_shell"}

        res = client.call_tool("echo_secret", {"val": "sk-or-v1-abcdefghijklmnopqrstuvwx"})
        assert res["isError"] is False
        assert "sk-or" not in res["content"][0]["text"]
        assert "[hidden]" in res["content"][0]["text"]

        denied = client.call_tool("sandboxed_shell", {})
        assert denied["isError"] is True
        assert "missing capability" in denied["content"][0]["text"]


def test_unified_skill_registry_toml_json_and_signing(tmp_path: Path):
    from core.signing import generate_keypair, sign_b64
    from core.skills import SkillManifest, SkillStep, UnifiedSkillRegistry

    kp = generate_keypair()
    manifest = SkillManifest(
        name="daily_check",
        version="1.0.0",
        description="Run daily check",
        steps=[SkillStep(tool_name="system_status", arguments_template="{}")],
        required_capabilities=["memory:read"],
    )
    sig = sign_b64(manifest.manifest_bytes(), kp.private_key)

    toml_dir = tmp_path / "data"
    toml_dir.mkdir()
    (toml_dir / "daily_check.toml").write_text(
        f"""
[skill]
name = "daily_check"
version = "1.0.0"
description = "Run daily check"
required_capabilities = ["memory:read"]
signature = "{sig}"

[[skill.steps]]
tool_name = "system_status"
arguments_template = "{{}}"
""",
        encoding="utf-8",
    )

    json_dir = tmp_path / "app"
    json_dir.mkdir()
    (json_dir / "notes.json").write_text(
        json.dumps({"name": "notes_app", "description": "Open notes", "steps": [{"action": "open_app"}]}),
        encoding="utf-8",
    )

    reg = UnifiedSkillRegistry(public_key=kp.public_key, require_signature=False)
    discovered = reg.discover([toml_dir, json_dir])
    assert set(discovered.keys()) == {"daily_check", "notes_app"}
    assert reg.can_execute("daily_check") is True


# ── 6. Gemini Pilot Mode & Pilot Pill ────────────────────────────────────────


def test_pilot_mode_dsl_and_run_loop():
    from actions.pilot_mode import is_a_request, parse, run_pilot

    assert parse('click "Save (Button)" double') == (
        "click",
        {"id": None, "name": "Save", "double": True, "right": False},
    )
    assert parse('type "hello world"') == ("type", {"text": "hello world", "id": None})
    assert parse("scroll up") == ("scroll", {"keys": "pageup"})
    assert parse("wait 9999") == ("wait", {"ms": 3000})
    assert is_a_request("please open notepad") is True
    assert is_a_request("what time is it?") is False

    executed = []
    replies = iter(
        [
            'open "Notepad"\n',
            'type "Hello JARVIS"\ndone "Typed message in Notepad."',
        ]
    )
    res = run_pilot(
        "Open Notepad and type Hello JARVIS",
        model_fn=lambda _p: next(replies),
        screen_fn=lambda: '{"window": "Desktop", "elements": []}',
        exec_fn=lambda verb, args, _stop: executed.append((verb, args)) or "ok",
        start_watcher=False,
    )
    assert res["ok"] is True
    assert res["status"] == "done"
    assert [v for v, _ in executed] == ["open", "type"]


def test_pilot_pill_renders_transparent_corners():
    from gui.pilot_pill import KEY, H, W, mood, render

    im = render('click "Equals"', 3, 2.4, 7, 1.0)
    assert im.size == (W, H)
    assert im.getpixel((0, 0)) == KEY
    assert mood("done") == "done"
    assert mood("stopped") == "halt"
    assert mood("busy") == "busy"


# ── 7. Qt System Tray (offscreen smoke) ──────────────────────────────────────


def test_qt_tray_icon_offscreen_render_and_state():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    from gui.tray import JarvisTrayIcon

    app = QApplication.instance() or QApplication([])
    assert app is not None
    tray = JarvisTrayIcon(assistant_name="JARVIS")
    tray.set_state("THINKING", muted=False)
    assert "Thinking" in tray.toolTip()
    tray.set_state("LISTENING", muted=True)
    assert "Muted" in tray.toolTip()
    tray.deleteLater()


# ── 8. FastAPI v1 Endpoints (Auth & Responses) ───────────────────────────────


def test_dashboard_api_v1_endpoints():
    import time as _t

    from fastapi.testclient import TestClient

    from dashboard.server import DashboardServer

    srv = DashboardServer()
    tok = "test-bearer-token-123"
    srv._tokens[tok] = _t.time()
    client = TestClient(srv.app, client=("127.0.0.1", 50000))

    # Unauthenticated request must return 401
    r_unauth = client.get("/api/v1/pilot/status")
    assert r_unauth.status_code == 401

    headers = {"Authorization": f"Bearer {tok}"}
    for ep in (
        "/api/v1/scheduler/jobs",
        "/api/v1/scheduler/logs",
        "/api/v1/pilot/status",
        "/api/v1/skills",
        "/api/v1/mcp/servers",
    ):
        r = client.get(ep, headers=headers)
        assert r.status_code == 200, (ep, r.text)
        assert r.json()["ok"] is True

    r_tog = client.post("/api/v1/pilot/toggle", headers=headers)
    assert r_tog.status_code == 200
    assert r_tog.json()["ok"] is True


# ── 9. Pilot Cursor & 4-Tier Accurate Element Locator ────────────────────────


def test_pilot_cursor_emits_flight_brackets_and_click():
    from actions import desktop_input, pilot_cursor

    events = []
    desktop_input.set_cursor_observer(events.append)
    try:
        ok = pilot_cursor.click_with_cursor(
            420,
            260,
            target=(380.0, 240.0, 460.0, 280.0),
            verb="click",
            label="Save",
            step=2,
            perform_os_click=False,
        )
        assert ok is True
        states = [e["state"] for e in events if isinstance(e, dict)]
        assert "flying" in states
        assert states[-1] == "click"
        assert events[-1]["target"] == (380.0, 240.0, 460.0, 280.0)
        assert events[-1]["label"] == "Save"
        assert events[-1]["step"] == 2
    finally:
        desktop_input.set_cursor_observer(None)


def test_pilot_4tier_locator_uia_and_som():
    from PIL import Image

    from actions.pilot_mode import ScreenElement, locate_target

    elems = [
        ScreenElement(id=1, name="Cancel", control_type="Button", left=10, top=10, right=90, bottom=40),
        ScreenElement(id=2, name="Save Changes", control_type="Button", left=100, top=10, right=220, bottom=40),
        ScreenElement(id=3, name="", control_type="Button", left=240, top=10, right=280, bottom=40),
    ]

    # Tier 1: Exact #ID and fuzzy name
    assert locate_target("", target_id=2, elements=elems).center == (160, 25)
    assert locate_target("save", elements=elems).id == 2

    # Tier 2: Set-of-Marks picks unnamed icon button #3 via Vision tag
    dummy_img = Image.new("RGB", (400, 100), (20, 20, 20))
    som_hit = locate_target(
        "settings gear icon",
        elements=elems,
        capture_fn=lambda: (dummy_img, (0, 0)),
        vision_fn=lambda _img, _prompt: "3",
    )
    assert som_hit is not None
    assert som_hit.id == 3
    assert som_hit.center == (260, 25)


def test_pilot_mode_is_immediate_normal_policy_and_pill_thread_safe():
    import threading

    from actions.pilot_mode import parse, pilot_mode_handler
    from core.permissions import POLICY_ALLOW, ActionExecutionGuard, resolve_action_policy
    from core.risk_tiers import RiskTier, get_action_tier
    from gui.pilot_pill import update_pilot_pill

    assert parse("move #4") == ("move", {"id": 4, "name": "", "double": False, "right": False})
    assert parse('hover "Commit"') == ("move", {"id": None, "name": "Commit", "double": False, "right": False})

    pol, _ = resolve_action_policy("pilot_mode", {"goal": "click the commit button"})
    assert pol == POLICY_ALLOW
    assert get_action_tier("pilot_mode", {"action": "on"}) == RiskTier.LOW
    assert get_action_tier("pilot_mode", {"goal": "click the commit button"}) == RiskTier.LOW

    guard_res = ActionExecutionGuard.guard_and_execute(
        "pilot_mode",
        {"action": "on"},
        pilot_mode_handler,
        {},
    )
    assert guard_res.status == "done"
    assert "CONFIRMATION_PENDING" not in (guard_res.message or "")
    pilot_mode_handler({"action": "off"})

    err = []

    def _worker():
        try:
            update_pilot_pill("clicking", step=1, elapsed=0.2)
        except Exception as exc:
            err.append(exc)

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=2)
    assert err == []



