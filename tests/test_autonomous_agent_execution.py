"""Phase 9 comprehensive tests: 15 scenarios for execution-first autonomous agent engine."""

from __future__ import annotations

import threading
import time

from core.agents.execution_models import FinalTaskStatus, ToolExecutionStatus
from core.agents.runner import SmallAgentRunner, cancel_active_execution
from core.agents.spec import AgentSpec
from core.agents.state_store import AgentStateStore


class _RichFakeRegistry:
    def __init__(self, decls: list[dict], handlers: dict):
        self._decls = {d["name"]: d for d in decls}
        self._handlers = handlers

    def get_tool_declarations(self) -> list[dict]:
        return list(self._decls.values())

    def has_action(self, name: str) -> bool:
        return name in self._handlers

    def execute(self, name: str, args: dict):
        return self._handlers[name](args)


def _make_reg():
    decls = [
        {
            "name": "web_search",
            "description": "Search web",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "query": {"type": "STRING", "description": "Search query"},
                    "limit": {"type": "INTEGER", "description": "Max results", "default": 3},
                },
                "required": ["query"],
            },
        },
        {
            "name": "get_time",
            "description": "Get current time",
            "parameters": {"type": "OBJECT", "properties": {"tz": {"type": "STRING"}}, "required": []},
        },
        {
            "name": "delete_file",
            "description": "Delete a file",
            "parameters": {"type": "OBJECT", "properties": {"target": {"type": "STRING"}}, "required": ["target"]},
        },
    ]
    return decls


def test_01_simple_single_tool_task(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    reg = _RichFakeRegistry(_make_reg(), {"get_time": lambda _a: "done: 14:00 UTC"})
    step = {"n": 0}

    def eng(_p, _t):
        step["n"] += 1
        return {"tool": "get_time", "args": {}} if step["n"] == 1 else {"summary": "Time is 14:00 UTC."}

    res = SmallAgentRunner(state_store=store, engine_fn=eng, action_registry=reg).run(
        AgentSpec(name="t1", description="d", schedule="manual", goal="check time", allowed_tools=("get_time",)),
        unattended=True,
    )
    assert res.is_success()
    assert res.data["final_status"] == FinalTaskStatus.COMPLETED.value


def test_02_03_multi_step_sequential_tools(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    seen_queries = []
    reg = _RichFakeRegistry(
        _make_reg(),
        {
            "get_time": lambda _a: "done: 2026-12-01",
            "web_search": lambda a: seen_queries.append(a) or f"done: news for {a['query']} (limit={a['limit']})",
        },
    )
    prompts = []
    step = {"n": 0}

    def eng(p, _t):
        prompts.append(p)
        step["n"] += 1
        if step["n"] == 1:
            return {"tool": "get_time", "args": {}}
        if step["n"] == 2:
            assert "2026-12-01" in p
            return {"tool": "web_search", "args": {"query": "2026-12-01 headlines", "limit": "5"}}
        return {"summary": "Fetched headlines for 2026-12-01."}

    res = SmallAgentRunner(state_store=store, engine_fn=eng, action_registry=reg).run(
        AgentSpec(name="t2", description="d", schedule="manual", goal="sequential", allowed_tools=("get_time", "web_search"), max_steps=5),
        unattended=True,
    )
    assert res.is_success()
    assert seen_queries == [{"query": "2026-12-01 headlines", "limit": 5}]  # coerced int!


def test_04_first_tool_fails_and_recovers(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    attempts = {"n": 0}

    def flaky(_a):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return "failed: temporary error"
        return "done: recovered"

    reg = _RichFakeRegistry(_make_reg(), {"web_search": flaky})
    step = {"n": 0}

    def eng(_p, _t):
        step["n"] += 1
        return {"tool": "web_search", "args": {"query": "x"}} if step["n"] == 1 else {"summary": "Recovered."}

    res = SmallAgentRunner(state_store=store, engine_fn=eng, action_registry=reg).run(
        AgentSpec(name="t4", description="d", schedule="manual", goal="recover", allowed_tools=("web_search",)),
        unattended=True,
    )
    assert res.is_success()
    assert attempts["n"] == 2  # bounded auto-retry on LOW tool


def test_05_invalid_argument_validation_and_recovery(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    reg = _RichFakeRegistry(_make_reg(), {"web_search": lambda a: f"done: {a['query']}"})
    prompts = []
    step = {"n": 0}

    def eng(p, _t):
        prompts.append(p)
        step["n"] += 1
        if step["n"] == 1:
            return {"tool": "web_search", "args": {}}  # missing required 'query'
        if step["n"] == 2:
            return {"tool": "web_search", "args": {"query": "valid"}}
        return {"summary": "Done after arg fix."}

    res = SmallAgentRunner(state_store=store, engine_fn=eng, action_registry=reg).run(
        AgentSpec(name="t5", description="d", schedule="manual", goal="args", allowed_tools=("web_search",)),
        unattended=True,
    )
    assert res.is_success()
    assert "VALIDATION_ERROR" in prompts[1]


def test_06_malformed_json_repaired_and_recovered(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    reg = _RichFakeRegistry(_make_reg(), {"get_time": lambda _a: "done: 10:00"})
    step = {"n": 0}

    def eng(_p, _t):
        step["n"] += 1
        if step["n"] == 1:
            return "not json at all!!!"
        if step["n"] == 2:
            return 'Here is JSON:\n```json\n{"tool": "get_time", "args": {}}\n```'
        return {"summary": "Done after JSON repair."}

    res = SmallAgentRunner(state_store=store, engine_fn=eng, action_registry=reg).run(
        AgentSpec(name="t6", description="d", schedule="manual", goal="json", allowed_tools=("get_time",)),
        unattended=True,
    )
    assert res.is_success()


def test_07_plan_only_output_rejected_and_nudged(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    reg = _RichFakeRegistry(_make_reg(), {"get_time": lambda _a: "done: 12:00"})
    step = {"n": 0}

    def eng(_p, _t):
        step["n"] += 1
        if step["n"] == 1:
            return {"plan": ["Step 1: get time"], "summary": "I will get the time."}  # no tool!
        if step["n"] == 2:
            return {"tool": "get_time", "args": {}}
        return {"summary": "Executed time check."}

    res = SmallAgentRunner(state_store=store, engine_fn=eng, action_registry=reg).run(
        AgentSpec(name="t7", description="d", schedule="manual", goal="exec", allowed_tools=("get_time",)),
        unattended=True,
    )
    assert res.is_success()
    assert step["n"] == 3

    # If model NEVER calls a tool, must FAIL (not COMPLETED)
    res_fail = SmallAgentRunner(
        state_store=store,
        engine_fn=lambda _p, _t: {"summary": "I only made a plan."},
        action_registry=reg,
    ).run(
        AgentSpec(name="t7b", description="d", schedule="manual", goal="exec", allowed_tools=("get_time",), max_steps=3),
        unattended=True,
    )
    assert res_fail.is_success() is False
    assert res_fail.data["final_status"] == FinalTaskStatus.FAILED.value


def test_08_09_10_timeout_empty_and_loop_guard(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    reg = _RichFakeRegistry(
        _make_reg(),
        {
            "get_time": lambda _a: "",  # empty result!
            "web_search": lambda _a: (time.sleep(0.25) or "late"),
        },
    )
    prompts = []
    step = {"n": 0}

    def eng(p, _t):
        prompts.append(p)
        step["n"] += 1
        if step["n"] == 1:
            return {"tool": "get_time", "args": {}}
        if step["n"] == 2:
            return {"tool": "web_search", "args": {"query": "slow"}}
        return {"tool": "web_search", "args": {"query": "slow"}}  # repeated identical -> loop guard

    res = SmallAgentRunner(state_store=store, engine_fn=eng, action_registry=reg).run(
        AgentSpec(name="t8", description="d", schedule="manual", goal="edge", allowed_tools=("get_time", "web_search"), max_steps=5),
        unattended=True,
        tool_timeout_s=0.05,
    )
    assert "[EMPTY]" in prompts[1]
    assert "[TIMED_OUT]" in prompts[2]
    assert res.is_success() is False


def test_11_human_confirmation_interactive(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    reg = _RichFakeRegistry(_make_reg(), {"delete_file": lambda a: f"done: deleted {a['target']}"})
    step = {"n": 0}

    def eng(_p, _t):
        step["n"] += 1
        return {"tool": "delete_file", "args": {"target": "tmp.txt"}} if step["n"] == 1 else {"summary": "Deleted."}

    runner_ok = SmallAgentRunner(
        state_store=store,
        engine_fn=eng,
        action_registry=reg,
        confirm_fn=lambda t, a, _tier, _r: t == "delete_file" and a["target"] == "tmp.txt",
    )
    reply = runner_ok.chat(
        AgentSpec(name="t11", description="d", schedule="manual", goal="del", allowed_tools=("delete_file",)),
        "delete tmp.txt",
    )
    assert "Deleted" in reply


def test_12_13_budget_interrupt_and_resume(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    reg = _RichFakeRegistry(_make_reg(), {"get_time": lambda _a: "done: 11:00"})

    # Budget exceeded
    spec_budget = AgentSpec(name="t12", description="d", schedule="manual", goal="g", daily_token_budget=500, allowed_tools=("get_time",))
    st = store.load("t12")
    st.roll_daily()
    st.daily_tokens = 500
    store.save(st)
    res_b = SmallAgentRunner(state_store=store, engine_fn=lambda _p, _t: {"tool": "get_time", "args": {}}, action_registry=reg).run(spec_budget)
    assert "budget" in res_b.message.lower()

    # Interrupt and resume
    cancel = threading.Event()
    cancel.set()
    spec_res = AgentSpec(name="t13", description="d", schedule="manual", goal="g", steps=("Step A", "Step B"), allowed_tools=("get_time",))
    res_c = SmallAgentRunner(state_store=store, engine_fn=lambda _p, _t: {"tool": "get_time", "args": {}}, action_registry=reg).run(spec_res, cancel_event=cancel)
    assert res_c.data["final_status"] == FinalTaskStatus.CANCELLED.value
    task_id = res_c.data["task_id"]

    step = {"n": 0}
    res_r = SmallAgentRunner(
        state_store=store,
        engine_fn=lambda _p, _t: (step.__setitem__("n", step["n"] + 1) or ({"tool": "get_time", "args": {}} if step["n"] == 1 else {"summary": "Resumed and finished."})),
        action_registry=reg,
    ).run(spec_res, resume_task_id=task_id)
    assert res_r.is_success()


def test_14_stale_history_isolated_with_fresh_session(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    store.append_chat("t14", "assistant", "OLD FAILURE: Confirmation denied")
    prompts = []
    step = {"n": 0}
    reg = _RichFakeRegistry(_make_reg(), {"get_time": lambda _a: "done: 09:00"})

    def eng(p, _t):
        prompts.append(p)
        step["n"] += 1
        return {"tool": "get_time", "args": {}} if step["n"] == 1 else {"summary": "Fresh run ok."}

    reply = SmallAgentRunner(state_store=store, engine_fn=eng, action_registry=reg).chat(
        AgentSpec(name="t14", description="d", schedule="manual", goal="g", allowed_tools=("get_time",)),
        "check time",
        fresh_session=True,
    )
    assert "Fresh run ok" in reply
    assert "OLD FAILURE" not in prompts[0]


def test_15_execution_succeeds_but_final_verification_fails(tmp_path):
    store = AgentStateStore(tmp_path / "s.db")
    reg = _RichFakeRegistry(_make_reg(), {"get_time": lambda _a: "done: 09:00"})
    step = {"n": 0}

    def eng(_p, _t):
        step["n"] += 1
        return {"tool": "get_time", "args": {}} if step["n"] == 1 else {"summary": "Claimed done."}

    res = SmallAgentRunner(
        state_store=store,
        engine_fn=eng,
        action_registry=reg,
        verify_fn=lambda _rec: (False, "Expected output file not found"),
    ).run(
        AgentSpec(name="t15", description="d", schedule="manual", goal="g", allowed_tools=("get_time",)),
        unattended=True,
    )
    assert res.is_success() is False
    assert res.data["final_status"] == FinalTaskStatus.PARTIALLY_COMPLETED.value
    assert "Verification failed" in res.data["verification"]


def test_ui_confirm_banner_request_and_resolve():
    from core.confirm import request_ui_confirm, resolve_ui_confirm

    shown: list[tuple[str, str, str]] = []

    class _FakePlayer:
        def show_confirm(self, title: str, detail: str, tier: str = "MEDIUM") -> None:
            shown.append((title, detail, tier))
            threading.Thread(target=lambda: (time.sleep(0.02), resolve_ui_confirm(True)), daemon=True).start()

    assert request_ui_confirm("Agent 'x': delete_file", "target=foo", tier="HIGH", timeout_s=2.0, player=_FakePlayer()) is True
    assert len(shown) == 1
    assert shown[0][2] == "HIGH"

    # Fail closed when no UI player/callback is available
    assert request_ui_confirm("Agent 'x': delete_file", "target=foo", tier="HIGH", timeout_s=1.0, player=None) is False
