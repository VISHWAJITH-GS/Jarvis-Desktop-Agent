"""Tests for Phase B Step 2b: action-aware tiers, caps/budgets, auto-pause, semaphore/deferral, tracer, chat_router, latency."""

from __future__ import annotations

import json
import statistics
import threading
import time

from core.agents.chat_router import DEFAULT_IDLE_TIMEOUT_S, AgentChatRouter
from core.agents.manager import AgentManager
from core.agents.runner import SmallAgentRunner
from core.agents.spec import AgentSpec
from core.agents.state_store import AgentStateStore
from core.domain.engine import SessionState
from core.permissions_policy import evaluate_policy
from core.risk_tiers import RiskTier, get_action_tier
from services.tracing.tracer import LocalTracer


class _FakeActionRegistry:
    def __init__(self, handlers: dict):
        self._handlers = handlers

    def has_action(self, name: str) -> bool:
        return name in self._handlers

    def execute(self, name: str, args: dict):
        return self._handlers[name](args)


def test_action_aware_risk_tiers_and_policy_notes_manager(tmp_path):
    # Risk tiers
    assert get_action_tier("gmail_status") == RiskTier.LOW
    assert get_action_tier("notes_manager", {"action": "list"}) == RiskTier.LOW
    assert get_action_tier("notes_manager", {"action": "add"}) == RiskTier.MEDIUM
    assert get_action_tier("notes_manager", {"action": "delete"}) == RiskTier.HIGH
    assert get_action_tier("notes_manager", {}) == RiskTier.MEDIUM  # missing action fails closed
    assert get_action_tier("reminder", {"action": "list"}) == RiskTier.LOW
    assert get_action_tier("reminder", {"action": "add"}) == RiskTier.MEDIUM
    assert get_action_tier("computer_settings", {"action": "status"}) == RiskTier.LOW
    assert get_action_tier("computer_settings", {"action": "shutdown"}) == RiskTier.HIGH

    # Policy evaluator
    assert evaluate_policy("notes_manager", {"action": "list"}).allowed is True
    assert evaluate_policy("notes_manager", {"action": "add"}).requires_confirm is True
    assert evaluate_policy("notes_manager", {}).allowed is False

    # End-to-end runner: list allowed unattended; add denied unattended & asks interactively
    store = AgentStateStore(tmp_path / "s.db")
    reg = _FakeActionRegistry({"notes_manager": lambda a: f"done: {a.get('action')}"})

    seq = {"n": 0}

    def eng_list(_p, _t):
        seq["n"] += 1
        return {"tool": "notes_manager", "args": {"action": "list"}} if seq["n"] == 1 else {"summary": "Listed."}

    runner = SmallAgentRunner(state_store=store, engine_fn=eng_list, action_registry=reg, tracer=LocalTracer(tmp_path / "t.jsonl"))
    res_list = runner.run(
        AgentSpec(name="n_list", description="d", schedule="manual", goal="g", allowed_tools=("notes_manager",)),
        unattended=True,
    )
    assert res_list.is_success()
    assert "Listed" in res_list.message

    seq["n"] = 0

    def eng_add(_p, _t):
        seq["n"] += 1
        return {"tool": "notes_manager", "args": {"action": "add", "text": "x"}} if seq["n"] == 1 else {"summary": "Denied add."}

    runner2 = SmallAgentRunner(state_store=store, engine_fn=eng_add, action_registry=reg, tracer=LocalTracer(tmp_path / "t2.jsonl"))
    res_add = runner2.run(
        AgentSpec(name="n_add", description="d", schedule="manual", goal="g", allowed_tools=("notes_manager",)),
        unattended=True,
    )
    assert "Denied add" in res_add.message
    assert store.get_runs("n_add")[0]["verdicts"][0]["allowed"] is False

    # Interactive chat asks confirmation for notes_manager add
    asked = []
    seq["n"] = 0
    runner3 = SmallAgentRunner(
        state_store=store,
        engine_fn=eng_add,
        action_registry=reg,
        confirm_fn=lambda t, a, _tier, _r: asked.append((t, a)) or True,
        tracer=LocalTracer(tmp_path / "t3.jsonl"),
    )
    reply = runner3.chat(
        AgentSpec(name="n_add", description="d", schedule="manual", goal="g", allowed_tools=("notes_manager",)),
        "add a note",
    )
    assert len(asked) == 1 and asked[0][0] == "notes_manager"
    assert reply


def test_engine_policy_local_default_and_cloud_opt_in(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    cloud_calls = {"n": 0}

    def cloud_fn(_p, _t):
        cloud_calls["n"] += 1
        return {"summary": "From cloud."}

    # Default allow_cloud_fallback=False -> skips when local unavailable
    runner = SmallAgentRunner(
        state_store=store,
        local_engine_fn=lambda _p, _t: None,
        cloud_engine_fn=cloud_fn,
        tracer=LocalTracer(tmp_path / "t.jsonl"),
    )
    spec_private = AgentSpec(name="priv", description="d", schedule="manual", goal="g", allow_cloud_fallback=False)
    res_skip = runner.run(spec_private, unattended=True)
    assert "Skipped" in res_skip.message
    assert cloud_calls["n"] == 0

    # Opt-in allow_cloud_fallback=True -> uses cloud
    spec_optin = AgentSpec(name="pub", description="d", schedule="manual", goal="g", allow_cloud_fallback=True)
    res_ok = runner.run(spec_optin, unattended=True)
    assert "From cloud" in res_ok.message
    assert cloud_calls["n"] == 1


def test_daily_run_cap_token_budget_and_auto_pause(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    specs_dir = tmp_path / "specs"
    mgr = AgentManager(specs_dir=specs_dir, state_store=store)
    hud_notices: list[tuple[str, str]] = []

    class _FakePlayer:
        def show_content(self, title: str, text: str) -> None:
            hud_notices.append((title, text))

    spec = AgentSpec(
        name="flaky",
        description="d",
        schedule="manual",
        goal="g",
        daily_run_cap=5,
        daily_token_budget=50_000,
        auto_pause_failures=2,
        allow_cloud_fallback=False,
    )
    mgr.create_spec(spec)

    cancel = threading.Event()
    cancel.set()
    runner = SmallAgentRunner(
        state_store=store,
        engine_fn=lambda _p, _t: {"summary": "ok"},
        specs_dir=specs_dir,
        player=_FakePlayer(),
        tracer=LocalTracer(tmp_path / "t.jsonl"),
    )
    runner.run(spec, unattended=True, cancel_event=cancel)
    assert mgr.get_spec("flaky").enabled is True
    res2 = runner.run(spec, unattended=True, cancel_event=cancel)
    assert res2.data["auto_paused"] is True
    assert mgr.get_spec("flaky").enabled is False
    assert len(hud_notices) == 1
    assert store.get_runs("flaky")[0]["outcome"] == "auto_paused"

    # Daily run cap check
    spec_cap = AgentSpec(name="capped", description="d", schedule="manual", goal="g", daily_run_cap=1)
    runner_ok = SmallAgentRunner(
        state_store=store,
        engine_fn=lambda _p, _t: {"summary": "ok"},
        tracer=LocalTracer(tmp_path / "t2.jsonl"),
    )
    runner_ok.run(spec_cap, unattended=True)
    res_capped = runner_ok.run(spec_cap, unattended=True)
    assert "daily run cap" in res_capped.message


def test_concurrency_semaphore_and_voice_deferral_with_max_wait(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    sem = threading.Semaphore(1)
    sem.acquire()  # simulate busy slot

    runner = SmallAgentRunner(
        state_store=store,
        engine_fn=lambda _p, _t: {"summary": "ok"},
        concurrency_semaphore=sem,
        tracer=LocalTracer(tmp_path / "t.jsonl"),
    )
    res_busy = runner.run(
        AgentSpec(name="busy", description="d", schedule="manual", goal="g"),
        unattended=True,
        concurrency_timeout_s=0.05,
    )
    assert res_busy.status == "unverified"
    assert "concurrency limit" in res_busy.message
    sem.release()

    # Voice deferral waits while LISTENING, proceeds after max_voice_wait_s
    t0 = time.monotonic()
    runner_defer = SmallAgentRunner(
        state_store=store,
        engine_fn=lambda _p, _t: {"summary": "waited"},
        session_state_fn=lambda: SessionState.LISTENING,
        tracer=LocalTracer(tmp_path / "t2.jsonl"),
    )
    res_wait = runner_defer.run(
        AgentSpec(name="defer", description="d", schedule="manual", goal="g"),
        unattended=True,
        max_voice_wait_s=0.12,
    )
    elapsed = time.monotonic() - t0
    assert res_wait.is_success()
    assert elapsed >= 0.10


def test_local_tracer_and_thread_safe_sqlite(tmp_path):
    trace_path = tmp_path / "agent_traces.jsonl"
    store = AgentStateStore(tmp_path / "s.db")
    runner = SmallAgentRunner(
        state_store=store,
        engine_fn=lambda _p, _t: {"summary": "sk-1234567890123456789012345 ok"},
        tracer=LocalTracer(trace_path),
    )

    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        try:
            runner.run(AgentSpec(name=f"w{idx}", description="d", schedule="manual", goal="g"), unattended=True)
        except Exception as exc:
            errors.append(exc)
        finally:
            store.close_thread_connection()

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    lines = trace_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 4
    first = json.loads(lines[0])
    assert "latency_ms" in first
    assert "[REDACTED]" not in first["turn_id"]


def test_chat_router_sticky_idle_auto_exit_and_back_to_jarvis(tmp_path):
    now = {"t": 100.0}
    store = AgentStateStore(tmp_path / "s.db")
    router = AgentChatRouter(state_store=store, idle_timeout_s=300.0, clock_fn=lambda: now["t"])
    assert DEFAULT_IDLE_TIMEOUT_S == 300.0

    router.enter("email_triage")
    assert router.active_agent == "email_triage"
    router.record_turn("email_triage", "user", "check mail")
    assert len(router.get_history("email_triage")) == 1

    assert router.is_exit_command("back to Jarvis") is True
    assert router.is_exit_command("Jarvis, exit agent chat") is True
    assert router.is_exit_command("summarize my emails") is False

    # Idle auto-exit after > 300s
    now["t"] += 301.0
    assert router.active_agent is None


def test_fake_engine_voice_latency_no_contention(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    voice_state = {"s": SessionState.IDLE}

    def _measure_voice_turns(n: int = 20) -> list[float]:
        latencies = []
        for _ in range(n):
            voice_state["s"] = SessionState.LISTENING
            t0 = time.perf_counter()
            time.sleep(0.005)
            latencies.append((time.perf_counter() - t0) * 1000.0)
            voice_state["s"] = SessionState.IDLE
        return latencies

    baseline = statistics.median(_measure_voice_turns())

    stop = threading.Event()

    def _bg_agent_loop():
        runner = SmallAgentRunner(
            state_store=store,
            engine_fn=lambda _p, _t: {"summary": "bg"},
            session_state_fn=lambda: voice_state["s"],
            tracer=LocalTracer(tmp_path / "bg.jsonl"),
        )
        spec = AgentSpec(name="bg", description="d", schedule="manual", goal="g", daily_run_cap=100)
        while not stop.is_set():
            runner.run(spec, unattended=True, max_voice_wait_s=0.05)

    t = threading.Thread(target=_bg_agent_loop, daemon=True)
    t.start()
    with_agents = statistics.median(_measure_voice_turns())
    stop.set()
    t.join(timeout=2.0)

    # Background agents must not materially degrade voice-turn p50 latency
    assert with_agents < baseline + 5.0
