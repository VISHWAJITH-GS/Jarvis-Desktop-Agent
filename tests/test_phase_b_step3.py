"""Tests for Phase B Step 3: agent_manage, talk_to_agent, exit_agent_chat, RoutineEngine agent action, flags-off."""

from __future__ import annotations

import threading
import time

from actions import small_agents
from core.agents.spec import AgentSpec
from core.agents.state_store import AgentStateStore
from core.domain.result import ActionResult
from core.routines.engine import RoutineEngine
from core.routines.store import RoutineRecord


def test_agent_manage_flags_off_matches_today(monkeypatch):
    monkeypatch.setattr(small_agents, "get_small_agents_enabled", lambda: False)
    res1 = small_agents.agent_manage({"action": "list"})
    res2 = small_agents.talk_to_agent({"name": "email_triage"})
    assert "disabled" in res1.message.lower()
    assert "disabled" in res2.message.lower()


def test_agent_manage_crud_and_chat_switching(tmp_path, monkeypatch):
    specs_dir = tmp_path / "specs"
    store = AgentStateStore(tmp_path / "s.db")
    monkeypatch.setattr(small_agents, "get_small_agents_enabled", lambda: True)
    monkeypatch.setattr(small_agents, "_SPECS_DIR", specs_dir)
    monkeypatch.setattr(small_agents, "AgentStateStore", lambda: store)
    monkeypatch.setattr(small_agents, "_CHAT_ROUTER", None)

    from core.agents.manager import AgentManager

    mgr = AgentManager(specs_dir=specs_dir, state_store=store)
    mgr.create_spec(AgentSpec(name="alpha", description="d", schedule="daily", goal="g"))

    res_list = small_agents.agent_manage({"action": "list"})
    assert "alpha" in res_list.message

    assert "paused" in small_agents.agent_manage({"action": "pause", "name": "alpha"}).message
    assert mgr.get_spec("alpha").enabled is False
    assert "resumed" in small_agents.agent_manage({"action": "resume", "name": "alpha"}).message
    assert mgr.get_spec("alpha").enabled is True

    assert "Updated" in small_agents.agent_manage({"action": "edit", "name": "alpha", "max_steps": 7}).message
    assert "Duplicated" in small_agents.agent_manage({"action": "duplicate", "name": "alpha", "new_name": "alpha_copy"}).message
    assert mgr.get_spec("alpha_copy").enabled is False

    # Delete requires confirmation
    del_unconf = small_agents.agent_manage({"action": "delete", "name": "alpha_copy", "confirmed": False})
    assert del_unconf.status == "needs_confirmation"
    assert mgr.get_spec("alpha_copy") is not None
    del_ok = small_agents.agent_manage({"action": "delete", "name": "alpha_copy", "confirmed": True})
    assert "Deleted" in del_ok.message
    assert mgr.get_spec("alpha_copy") is None

    # Chat switching
    t_res = small_agents.talk_to_agent({"name": "alpha"})
    assert t_res.is_success()
    assert small_agents.get_chat_router().active_agent == "alpha"
    e_res = small_agents.exit_agent_chat()
    assert "Back to Jarvis" in e_res.message
    assert small_agents.get_chat_router().active_agent is None


def test_create_from_description_drafts_validates_flags_and_requires_confirm(tmp_path):
    specs_dir = tmp_path / "specs"
    res_unconf = small_agents.create_agent_from_description(
        name="mailer",
        description="Search web and send email",
        confirmed=False,
        specs_dir=specs_dir,
        registered_tools={"web_search", "gmail_send"},
        engine_fn=lambda _p: {
            "name": "mailer",
            "description": "Search web and send email",
            "goal": "Search and send",
            "allowed_tools": ["web_search", "gmail_send", "fake_tool"],
            "schedule": "manual",
        },
    )
    assert res_unconf.status == "needs_confirmation"
    assert res_unconf.data["rejected_tools"] == ["fake_tool"]
    assert res_unconf.data["flagged_tools"][0]["tool"] == "gmail_send"
    assert not (specs_dir / "mailer.toml").exists()

    res_conf = small_agents.create_agent_from_description(
        name="mailer",
        description="Search web and send email",
        confirmed=True,
        specs_dir=specs_dir,
        registered_tools={"web_search", "gmail_send"},
        engine_fn=lambda _p: {
            "name": "mailer",
            "description": "Search web and send email",
            "goal": "Search and send",
            "allowed_tools": ["web_search", "gmail_send"],
            "schedule": "manual",
        },
    )
    assert res_conf.is_success()
    assert (specs_dir / "mailer.toml").exists()


def test_routine_engine_agent_action_runs_on_background_thread(tmp_path, monkeypatch):
    done = threading.Event()
    caller_tid = threading.get_ident()
    worker_tid = {"id": None}

    class _FakeRunner:
        def __init__(self, player=None):
            self.player = player

        def run(self, spec, unattended=True, in_quiet_hours=False):
            worker_tid["id"] = threading.get_ident()
            done.set()
            return ActionResult.done(spec.name, "Scheduled run ok.", data={"output_mode": "hud_notification"})

    class _FakeMgr:
        def get_spec(self, name: str):
            return AgentSpec(name=name, description="d", schedule="daily", goal="g", enabled=True)

    monkeypatch.setattr("memory.config_manager.get_small_agents_enabled", lambda: True)
    monkeypatch.setattr("core.agents.runner.SmallAgentRunner", _FakeRunner)
    monkeypatch.setattr("core.agents.manager.AgentManager", _FakeMgr)

    engine = RoutineEngine(store=None)
    rec = RoutineRecord(
        id="r1",
        title="Morning Agent",
        schedule_type="daily",
        schedule_config={"time": "08:00"},
        action_type="agent",
        action_config={"agent_name": "email_triage"},
    )
    engine._execute_routine_action(rec)
    assert done.wait(timeout=2.0)
    assert worker_tid["id"] is not None
    assert worker_tid["id"] != caller_tid
