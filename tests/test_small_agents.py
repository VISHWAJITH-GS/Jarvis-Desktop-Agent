"""Tests for Small Operative Agents: specs, loop guard, state compression, safety, quiet hours."""

from __future__ import annotations

import pytest

from core.agents.runner import SmallAgentRunner
from core.agents.spec import AgentSpec, discover_agent_specs, validate_spec_dict
from core.agents.state_store import MAX_NOTES_CHARS, AgentState, AgentStateStore
from core.domain.events import EventBus
from core.domain.result import ActionResult


def test_discover_starter_agent_specs():
    specs = discover_agent_specs()
    for name in ("morning_brief", "email_triage", "system_watch", "daily_review"):
        assert name in specs
        assert specs[name].enabled is True


def test_spec_validation_rejects_invalid():
    with pytest.raises(ValueError, match="name"):
        validate_spec_dict({"goal": "do something"})
    with pytest.raises(ValueError, match="model_tier"):
        validate_spec_dict({"name": "a", "goal": "g", "model_tier": "ultra"})


def test_state_compression_bounds_notes(tmp_path):
    store = AgentStateStore(tmp_path / "states.db")
    long_notes = "x" * (MAX_NOTES_CHARS + 500)
    store.save(AgentState(name="test_agent", notes=long_notes))
    loaded = store.load("test_agent")
    assert len(loaded.notes) <= MAX_NOTES_CHARS


def test_runner_loop_guard_and_events(tmp_path):
    store = AgentStateStore(tmp_path / "states.db")
    bus = EventBus()
    sub_start = bus.subscribe("AGENT_RUN_START", lossless=True)
    sub_end = bus.subscribe("AGENT_RUN_END", lossless=True)

    spec = AgentSpec(
        name="loop_test",
        description="test",
        schedule="daily",
        goal="test loop",
        allowed_tools=("get_time",),
        max_steps=5,
    )
    runner = SmallAgentRunner(
        state_store=store,
        event_bus=bus,
        engine_fn=lambda _p, _t: {"tool": "get_time", "args": {}},
        tool_executor=lambda tool, _a: ActionResult.done(tool, "10:00 AM"),
    )
    res = runner.run(spec, unattended=True)
    assert res.is_success()
    assert "Loop guard" in res.message
    assert len(sub_start.drain()) == 1
    assert len(sub_end.drain()) == 1


def test_unattended_destructive_tool_is_denied(tmp_path):
    store = AgentStateStore(tmp_path / "states.db")
    spec = AgentSpec(
        name="unsafe_test",
        description="test",
        schedule="daily",
        goal="delete file",
        allowed_tools=("delete_file",),
    )
    runner = SmallAgentRunner(
        state_store=store,
        engine_fn=lambda _p, _t: {"tool": "delete_file", "args": {"target": "foo.txt"}},
    )
    res = runner.run(spec, unattended=True)
    assert "Denied unattended" in res.message


def test_quiet_hours_downgrades_speak_to_hud(tmp_path):
    store = AgentStateStore(tmp_path / "states.db")
    spec = AgentSpec(
        name="quiet_test",
        description="test",
        schedule="daily",
        goal="greet",
        output="speak",
        quiet_hours="defer",
    )
    runner = SmallAgentRunner(
        state_store=store,
        engine_fn=lambda _p, _t: {"summary": "Good morning."},
    )
    res = runner.run(spec, unattended=True, in_quiet_hours=True)
    assert res.data["output_mode"] == "hud_notification"
