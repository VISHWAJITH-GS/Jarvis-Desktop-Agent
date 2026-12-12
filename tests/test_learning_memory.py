"""
tests/test_learning_memory.py — Tests for A1 (SessionStore), A2 (Fact Memory), and A3 (SkillLearner).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from core import outcome
from core.skill_learner import SkillLearner
from memory import memory_manager
from memory.session_store import SessionStore


class TestSessionStore:
    def test_record_search_fts_and_like_fallback(self, tmp_path: Path):
        store = SessionStore(db_path=tmp_path / "hist.db")
        store.record_turn("s1", "user", "Let's deploy the fastapi service", language="en")
        store.record_turn("s1", "assistant", "Deploying fastapi now", tool_calls=[{"name": "deploy", "args": {"api_key": "AIzaSyDummySecretKey1234567890123456789"}, "status": "done"}])

        fts_hits = store.search("fastapi", use_fts=True)
        like_hits = store.search("fastapi", use_fts=False)
        assert len(fts_hits) == 2
        assert len(like_hits) == 2
        assert "AIzaSyDummy" not in json.dumps(fts_hits)

    def test_retention_zero_never_stores_and_prune(self, tmp_path: Path):
        store = SessionStore(db_path=tmp_path / "hist.db")
        assert store.record_turn("s1", "user", "secret", retention_days=0) is None
        assert store.recent(10) == []

        old_ts = (datetime.now(timezone.utc) - timedelta(days=200)).isoformat()
        store.record_turn("s1", "user", "old turn", timestamp=old_ts, retention_days=180)
        deleted = store.prune_expired(retention_days=180)
        assert deleted == 1
        assert store.recent(10) == []


class TestStructuredFactMemory:
    def test_migration_preserves_old_facts(self):
        legacy = {
            "identity": {"name": "Vishwajith"},
            "preferences": {"editor": {"value": "VS Code", "updated_at": "2026-01-01T00:00:00"}},
        }
        migrated = memory_manager.migrate_memory_schema(legacy)
        assert migrated["schema_version"] == 2
        assert migrated["identity"]["name"]["value"] == "Vishwajith"
        assert migrated["identity"]["name"]["source"] == "imported"
        assert migrated["preferences"]["editor"]["value"] == "VS Code"

    def test_contradiction_versions_old_fact(self, tmp_path: Path):
        mem_file = tmp_path / "long_term.json"
        with patch.object(memory_manager, "MEMORY_PATH", mem_file):
            r1 = memory_manager.record_fact("city", "Bengaluru", category="identity")
            assert r1["changed"] is True
            r2 = memory_manager.record_fact("city", "Hyderabad", category="identity")
            assert r2["changed"] is True
            assert r2["superseded"]["old_value"] == "Bengaluru"
            mem = memory_manager.load_memory()
            assert mem["identity"]["city"]["value"] == "Hyderabad"
            assert mem["identity"]["city"]["supersedes"] == "Bengaluru"
            assert len(mem["_superseded"]) == 1

    def test_inferred_requires_3_observations_and_approval(self, tmp_path: Path):
        mem_file = tmp_path / "long_term.json"
        with patch.object(memory_manager, "MEMORY_PATH", mem_file):
            assert memory_manager.record_inferred_observation("preferences", "response_style", "short")["promoted"] is False
            assert memory_manager.record_inferred_observation("preferences", "response_style", "short")["promoted"] is False
            res = memory_manager.record_inferred_observation("preferences", "response_style", "short")
            assert res["promoted"] is True
            pending = memory_manager.list_inferred_pending()
            assert len(pending) == 1
            assert memory_manager.approve_inferred_fact("response_style", "preferences") is True
            assert memory_manager.list_inferred_pending() == []


class TestSkillLearner:
    def test_detect_threshold_and_replay_with_failure_review(self, tmp_path: Path):
        learner = SkillLearner(skills_dir=tmp_path / "skills")
        assert learner.detect_skill_candidate([{"tool": "a", "status": "done"}, {"tool": "b", "status": "done"}]) is None

        seq = [
            {"tool": "open_app", "args": {"app": "{app_name}"}, "status": "done"},
            {"tool": "wait", "args": {"s": "1"}, "status": "done"},
            {"tool": "focus", "args": {"app": "{app_name}"}, "status": "done"},
        ]
        cand = learner.detect_skill_candidate(seq, mode="ask")
        assert cand is not None

        learner.save_skill("launch_app", "Launch and focus an app", cand["steps"], trigger_phrases=["launch app"])
        matches = learner.match_skills("launch app")
        assert len(matches) == 1

        # Replay success
        ok_res = learner.run_skill("launch_app", params={"app_name": "Spotify"}, dispatcher=lambda t, a: outcome.done(t))
        assert ok_res["ok"] is True

        # 3 consecutive failures -> needs_review
        for _ in range(3):
            fail_res = learner.run_skill("launch_app", params={"app_name": "Spotify"}, dispatcher=lambda t, a: outcome.failed(t, "denied"))
            assert fail_res["ok"] is False
        assert learner.load_skill("launch_app")["needs_review"] is True
