"""Tests for BackgroundWorkflowDispatcher (Problem 3: Worker-1 and Worker-2)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import time
from unittest.mock import patch

import pytest

from core.dispatcher import (
    BackgroundWorkflowDispatcher,
    STATE_CANCELLED,
    STATE_DONE,
    STATE_FAILED,
    STATE_QUEUED,
    STATE_RUNNING,
    STATE_WAITING_APPROVAL,
)


def _fresh_dispatcher() -> BackgroundWorkflowDispatcher:
    d = BackgroundWorkflowDispatcher(player=None, live_session=None)
    return d


def test_concurrent_two_workers_and_third_queues():
    """(a) Two tasks run concurrently on W1/W2 and a third queues until a slot frees."""
    async def _run():
        d = _fresh_dispatcher()
        loop = asyncio.get_running_loop()
        d.start(loop=loop)

        started: list[str] = []
        release = asyncio.Event()

        async def fake_step(worker_name, task, step):
            started.append(f"{worker_name}:{task.goal}")
            await release.wait()
            return {"ok": True}

        try:
            with patch.object(d, "_run_step_action", side_effect=fake_step):
                r1 = d.dispatch_background_workflow("Task 1", ["step 1"])
                r2 = d.dispatch_background_workflow("Task 2", ["step 1"])
                r3 = d.dispatch_background_workflow("Task 3", ["step 1"])

                await asyncio.sleep(0.05)
                assert len(started) == 2
                assert d.tasks[r3["task_id"]].status == STATE_QUEUED

                release.set()
                for _ in range(40):
                    if all(d.tasks[r["task_id"]].status == STATE_DONE for r in (r1, r2, r3)):
                        break
                    await asyncio.sleep(0.02)

                assert d.tasks[r1["task_id"]].status == STATE_DONE
                assert d.tasks[r2["task_id"]].status == STATE_DONE
                assert d.tasks[r3["task_id"]].status == STATE_DONE
                assert len(started) == 3
        finally:
            d.stop()

    asyncio.run(_run())


def test_transient_failure_retries_twice_then_fails():
    """(b) A transient failure retries twice (3 attempts total), then fails with the reason."""
    async def _run():
        d = _fresh_dispatcher()
        loop = asyncio.get_running_loop()
        d.start(loop=loop)

        attempts = 0

        async def failing_step(worker_name, task, step):
            nonlocal attempts
            attempts += 1
            raise RuntimeError("transient network timeout")

        try:
            with patch.object(d, "_run_step_action", side_effect=failing_step):
                r = d.dispatch_background_workflow("Failing task", ["step 1"])
                for _ in range(150):
                    if d.tasks[r["task_id"]].status == STATE_FAILED:
                        break
                    await asyncio.sleep(0.03)

                task = d.tasks[r["task_id"]]
                assert attempts == 3
                assert task.status == STATE_FAILED
                assert "transient network timeout" in (task.error or "")
        finally:
            d.stop()

    asyncio.run(_run())


def test_approval_gate_approve_and_timeout():
    """(c) Sensitive step pauses for approval, resumes on approve, cancels on timeout."""
    async def _run():
        d = _fresh_dispatcher()
        loop = asyncio.get_running_loop()
        d.start(loop=loop)

        async def ok_step(worker_name, task, step):
            return {"ok": True}

        try:
            with patch.object(d, "_run_step_action", side_effect=ok_step):
                # 1. Approve flow
                r1 = d.dispatch_background_workflow(
                    "Sensitive approve",
                    [{"title": "Delete temp file", "action": "delete_file", "params": {}}],
                )
                for _ in range(30):
                    if d.tasks[r1["task_id"]].status == STATE_WAITING_APPROVAL:
                        break
                    await asyncio.sleep(0.02)
                assert d.tasks[r1["task_id"]].status == STATE_WAITING_APPROVAL

                d.resolve_worker_approval(r1["task_id"], True)
                for _ in range(30):
                    if d.tasks[r1["task_id"]].status == STATE_DONE:
                        break
                    await asyncio.sleep(0.02)
                assert d.tasks[r1["task_id"]].status == STATE_DONE

                # 2. Timeout flow (with short patched timeout)
                with patch("core.dispatcher.APPROVAL_TIMEOUT_S", 0.05):
                    r2 = d.dispatch_background_workflow(
                        "Sensitive timeout",
                        [{"title": "Delete temp file 2", "action": "delete_file", "params": {}}],
                    )
                    for _ in range(30):
                        if d.tasks[r2["task_id"]].status in (STATE_CANCELLED, STATE_FAILED):
                            break
                        await asyncio.sleep(0.02)
                    assert d.tasks[r2["task_id"]].status in (STATE_CANCELLED, STATE_FAILED)
                    assert "timeout" in (d.tasks[r2["task_id"]].error or "").lower()
        finally:
            d.stop()

    asyncio.run(_run())


def test_dispatch_from_executor_thread():
    """(d) Dispatching from an executor thread wakes the event loop and executes."""
    async def _run():
        d = _fresh_dispatcher()
        loop = asyncio.get_running_loop()
        d.start(loop=loop)

        async def ok_step(worker_name, task, step):
            return {"ok": True}

        try:
            with patch.object(d, "_run_step_action", side_effect=ok_step):
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    r = await loop.run_in_executor(
                        pool,
                        lambda: d.dispatch_background_workflow("Thread task", ["step 1"]),
                    )
                for _ in range(40):
                    if d.tasks[r["task_id"]].status == STATE_DONE:
                        break
                    await asyncio.sleep(0.02)
                assert d.tasks[r["task_id"]].status == STATE_DONE
        finally:
            d.stop()

    asyncio.run(_run())


def test_worker_exception_does_not_kill_worker():
    """(e) An unhandled exception in _execute_task marks the task FAILED and worker keeps running."""
    async def _run():
        d = _fresh_dispatcher()
        loop = asyncio.get_running_loop()
        d.start(loop=loop)

        call_count = 0

        async def flaky_execute(worker_name, task):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise RuntimeError("boom")
            task.status = STATE_DONE

        try:
            with patch.object(d, "_execute_task", side_effect=flaky_execute):
                r1 = d.dispatch_background_workflow("Crash task", ["step 1"])
                for _ in range(30):
                    if d.tasks[r1["task_id"]].status == STATE_FAILED:
                        break
                    await asyncio.sleep(0.02)
                assert d.tasks[r1["task_id"]].status == STATE_FAILED

                r2 = d.dispatch_background_workflow("Next task", ["step 1"])
                for _ in range(30):
                    if d.tasks[r2["task_id"]].status == STATE_DONE:
                        break
                    await asyncio.sleep(0.02)
                assert d.tasks[r2["task_id"]].status == STATE_DONE
        finally:
            d.stop()

    asyncio.run(_run())


def test_missing_worker_key_warns_and_falls_back(caplog):
    """(f) A missing worker key produces a clear warning and a graceful fallback."""
    d = _fresh_dispatcher()
    with patch("core.dispatcher.get_key_pool", create=True), \
         patch("core.key_pool.get_key_pool") as mock_pool, \
         patch("core.dispatcher.get_gemini_worker_key_1", return_value=""), \
         patch("core.dispatcher.get_gemini_key", return_value="fallback_key"):
        mock_pool.return_value.next_key.return_value = None
        mock_pool.return_value.redact.side_effect = lambda s: s
        idx, client = d.pool.get_client_with_index("worker_1")
        assert idx is None
        assert client is not None
        assert any("worker_1" in rec.message.lower() or "missing" in rec.message.lower() for rec in caplog.records)
