"""Tests for LeetCode + HackerRank coaching tool (actions/leetcode_assistant.py)."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import actions.leetcode_assistant as lc
from actions._leetcode_knowledge import PATTERNS, ROADMAP, TOPICS
from actions._leetcode_progress import LeetCodeProgressStore


def test_tool_schema_and_no_pyqt6():
    assert lc.TOOL["name"] == "leetcode_assistant"
    assert lc.TOOL["tier"] == "extra"
    assert callable(lc.TOOL["handler"])
    for mod_path in (
        "actions/leetcode_assistant.py",
        "actions/_leetcode_knowledge.py",
        "actions/_leetcode_progress.py",
    ):
        src = Path(mod_path).read_text(encoding="utf-8")
        assert "PyQt6" not in src


def test_knowledge_completeness():
    assert len(PATTERNS) >= 18
    assert len(TOPICS) >= 18
    assert ROADMAP["target_problems"]["total"] == 280
    for key, pat in PATTERNS.items():
        assert pat.get("template"), f"{key} missing template"
        assert len(pat.get("problems", [])) >= 5, f"{key} has fewer than 5 problems"


def test_progress_store_and_spaced_repetition(tmp_path: Path):
    store = LeetCodeProgressStore(db_path=tmp_path / "lc.db")
    r1 = store.log_result("Two Sum", platform="LeetCode", difficulty="Easy", topics=["Hashing"], outcome="solved", time_minutes=10)
    assert r1["next_review"] == 0.0

    r2 = store.log_result("Word Ladder", platform="LeetCode", difficulty="Hard", topics=["Graphs"], outcome="stuck", time_minutes=25)
    assert r2["next_review"] > time.time()

    stats = store.get_stats()
    assert stats["solved_total"] == 1
    assert stats["total_logged"] == 2

    due = store.get_due_revisions(now=time.time() + 3 * 86400)
    assert any(d["title"] == "Word Ladder" for d in due)


def test_actions_and_hint_progression():
    lc._assistant_instance = None
    with patch("core.gemini.text", return_value="Mocked coaching response"):
        r_pat = lc.leetcode_assistant({"action": "explain_pattern", "pattern": "sliding_window"})
        assert "status=done" in r_pat

        r_rm = lc.leetcode_assistant({"action": "roadmap"})
        assert "status=done" in r_rm

        r_cmp = lc.leetcode_assistant({"action": "platform_compare"})
        assert "status=done" in r_cmp

        h1 = lc.leetcode_assistant({"action": "hint", "problem": "Two Sum"})
        h2 = lc.leetcode_assistant({"action": "hint", "problem": "Two Sum"})
        assert "hint_level=1" in h1
        assert "hint_level=2" in h2
