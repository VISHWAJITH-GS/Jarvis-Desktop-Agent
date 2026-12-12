"""
tests/test_automation.py — Tests for B1-B6 (Scheduler, Workflows, Unattended Safety, Kill Switch).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core import outcome
from core.scheduler import Scheduler, validate_workflow


class TestSchedulerAndSafety:
    def test_due_job_runs_with_injected_clock(self, tmp_path: Path):
        now = [datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)]
        calls: list[tuple[str, dict]] = []

        def _disp(tool: str, args: dict):
            calls.append((tool, args))
            return outcome.done(tool)

        sched = Scheduler(
            db_path=tmp_path / "sched.db",
            now_fn=lambda: now[0],
            dispatcher=_disp,
            permission_lookup=lambda t: "read_only",
        )
        job = sched.create_job(
            name="Morning check",
            schedule_type="interval",
            schedule_spec={"seconds": 60},
            action_type="tool",
            action_payload={"tool": "web_search", "args": {"q": "news"}},
        )
        assert sched.tick() == []
        now[0] += timedelta(seconds=61)
        ran = sched.tick()
        assert len(ran) == 1
        assert ran[0]["ok"] is True
        assert calls == [("web_search", {"q": "news"})]

    def test_sensitive_step_refused_without_pre_approval(self, tmp_path: Path):
        sched = Scheduler(
            db_path=tmp_path / "sched.db",
            dispatcher=lambda t, a: outcome.done(t),
            permission_lookup=lambda t: "destructive" if t == "delete_file" else "read_only",
        )
        job = sched.create_job(
            name="Unsafe cleanup",
            schedule_type="once",
            schedule_spec={},
            action_type="tool",
            action_payload={"tool": "delete_file", "args": {"path": "/tmp/x"}},
            pre_approved=False,
        )
        res = sched.run_job_now(job["id"])
        assert res["ok"] is False
        assert res["status"] == "pending_confirmation"

    def test_kill_switch_stops_runs(self, tmp_path: Path):
        sched = Scheduler(db_path=tmp_path / "sched.db", dispatcher=lambda t, a: outcome.done(t))
        job = sched.create_job(
            name="Ping",
            schedule_type="once",
            schedule_spec={},
            action_type="tool",
            action_payload={"tool": "ping", "args": {}},
        )
        sched.kill_all()
        res = sched.run_job_now(job["id"])
        assert res["ok"] is False
        assert res["status"] == "killed"

    def test_workflow_validation_rejects_over_10_steps_and_loops(self):
        ok, _ = validate_workflow([{"tool": "a"} for _ in range(11)])
        assert ok is False
        ok2, _ = validate_workflow([{"tool": "a", "loop": 5}])
        assert ok2 is False
        ok3, _ = validate_workflow([{"tool": "a"}, {"tool": "b", "if": "done"}])
        assert ok3 is True
