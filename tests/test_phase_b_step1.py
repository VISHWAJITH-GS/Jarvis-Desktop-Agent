"""Tests for Phase B Step 1: AgentSpec, AgentStateStore migrations/logs/chat, AgentManager, study_helper."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.agents.manager import AgentManager
from core.agents.spec import (
    AgentSpec,
    discover_agent_specs,
    serialize_spec_toml,
    validate_spec_dict,
)
from core.agents.state_store import MAX_CHAT_MESSAGES_PER_AGENT, AgentStateStore


def test_spec_connectors_hud_alias_and_safe_name():
    spec = validate_spec_dict(
        {
            "name": "test_agent-1",
            "goal": "Check notes",
            "connectors": ["notes", "gmail"],
            "output": "hud",
        }
    )
    assert spec.connectors == ("notes", "gmail")
    assert spec.output == "hud_notification"

    roundtrip = validate_spec_dict(
        __import__("tomllib").loads(serialize_spec_toml(spec))
    )
    assert roundtrip == spec

    for bad_name in ("../escape", "sub/dir", "bad\\name", ".hidden", "CON", "nul", "COM1", "lpt9", "a" * 65):
        with pytest.raises(ValueError):
            validate_spec_dict({"name": bad_name, "goal": "g"})


def test_study_helper_spec_discovered():
    specs = discover_agent_specs()
    assert "study_helper" in specs
    sh = specs["study_helper"]
    assert sh.enabled is True
    assert "notes_manager" in sh.allowed_tools


def test_state_store_idempotent_migrations_and_bounded_history(tmp_path):
    db = tmp_path / "states.db"
    store = AgentStateStore(db)
    # Re-running _init_db must be idempotent
    store._init_db()

    store.record_run(
        "alpha",
        duration_ms=12.5,
        steps=2,
        outcome="done",
        summary="Checked inbox",
        verdicts=[{"tool": "gmail_status", "allowed": True}],
        unattended=True,
    )
    runs = store.get_runs("alpha")
    assert len(runs) == 1
    assert runs[0]["outcome"] == "done"
    assert runs[0]["unattended"] is True

    for i in range(MAX_CHAT_MESSAGES_PER_AGENT + 10):
        store.append_chat("alpha", "user" if i % 2 == 0 else "assistant", f"msg-{i}")
    history = store.get_chat_history("alpha", limit=100)
    assert len(history) == MAX_CHAT_MESSAGES_PER_AGENT
    assert history[-1]["content"] == f"msg-{MAX_CHAT_MESSAGES_PER_AGENT + 9}"


def test_agent_manager_crud_duplicate_and_import_disabled_by_default(tmp_path):
    mgr = AgentManager(specs_dir=tmp_path / "specs", state_store=AgentStateStore(tmp_path / "s.db"))
    spec = AgentSpec(
        name="notes_watcher",
        description="Watch notes",
        schedule="daily",
        goal="Summarize notes",
        allowed_tools=("notes_manager",),
        enabled=True,
    )
    mgr.create_spec(spec)
    assert mgr.get_spec("notes_watcher") is not None

    updated = mgr.update_spec("notes_watcher", max_steps=8)
    assert updated.max_steps == 8

    paused = mgr.set_enabled("notes_watcher", False)
    assert paused.enabled is False

    dup = mgr.duplicate_spec("notes_watcher", "notes_watcher_copy")
    assert dup.enabled is False
    assert dup.allowed_tools == ("notes_manager",)

    exported = mgr.export_spec("notes_watcher")
    # Even if exported/imported TOML has enabled = true, import forces enabled = False
    imported = mgr.import_spec(exported.replace("enabled = false", "enabled = true").replace("notes_watcher", "imported_one"))
    assert imported.enabled is False

    with pytest.raises(ValueError, match="unsafe"):
        mgr.import_spec(exported, source_path=Path("../evil.toml"))
    with pytest.raises(ValueError, match="unsafe"):
        mgr.import_spec(exported, source_path=Path(".env"))
    with pytest.raises(ValueError, match="unsafe"):
        mgr.import_spec(exported, source_path=Path("C:/Windows/System32/evil.toml"))
    symlink_path = Path("linked.toml")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Path, "is_symlink", lambda self: self == symlink_path)
        with pytest.raises(ValueError, match="unsafe"):
            mgr.import_spec(exported, source_path=symlink_path)
    with pytest.raises(ValueError, match="maximum size"):
        mgr.import_spec("x = 1\n" + ("# " + "a" * 70000))

    # Case-insensitive collision and no-overwrite without confirmation
    with pytest.raises(FileExistsError):
        mgr.create_spec(AgentSpec(name="NOTES_WATCHER", description="d", schedule="daily", goal="g"))
    with pytest.raises(FileExistsError):
        mgr.import_spec(exported.replace("notes_watcher", "Imported_One"), overwrite=False)

    assert mgr.delete_spec("notes_watcher") is True
    assert mgr.get_spec("notes_watcher") is None


def test_draft_spec_rejects_invented_tools_and_flags_only_sensitive_destructive(tmp_path):
    mgr = AgentManager(specs_dir=tmp_path / "specs", state_store=AgentStateStore(tmp_path / "s.db"))
    registered = {"web_search", "weather_report", "gmail_send", "delete_file"}

    def fake_engine(_prompt: str):
        return {
            "name": "mail_cleanup",
            "description": "Search and clean",
            "goal": "Find info and send or delete",
            "allowed_tools": [
                "web_search",       # LOW (READ_ONLY) -> not flagged
                "weather_report",   # LOW (NORMAL) -> not flagged
                "gmail_send",       # MEDIUM (SENSITIVE) -> flagged
                "delete_file",      # HIGH (DESTRUCTIVE) -> flagged
                "invented_magic",   # not registered -> rejected
            ],
            "steps": ["Search web for topic", "Check weather", "Send summary"],
            "model_tier": "fast",
            "schedule": "manual",
            "output": "hud_notification",
        }

    result = mgr.draft_spec_from_description(
        "Search web, check weather, send email, delete files",
        registered_tools=registered,
        engine_fn=fake_engine,
    )
    assert result["requires_confirmation"] is True
    assert result["rejected_tools"] == ["invented_magic"]
    assert "invented_magic" not in result["spec"].allowed_tools
    assert result["spec"].steps == ("Search web for topic", "Check weather", "Send summary")

    flagged_names = {f["tool"]: f["risk"] for f in result["flagged_tools"]}
    assert flagged_names == {
        "gmail_send": "SENSITIVE",
        "delete_file": "DESTRUCTIVE",
    }
    assert "web_search" not in flagged_names
    assert "weather_report" not in flagged_names
