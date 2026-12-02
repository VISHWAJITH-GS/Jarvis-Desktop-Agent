"""Tests for core.key_pool and its integration with gemini, live_session, dispatcher, and tracing."""

from __future__ import annotations

import json
import logging
import random
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from core.key_pool import KeyPool, key_fingerprint, key_pool_status
from memory import config_manager
from services.tracing.tracer import LocalTracer, TurnTrace


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeModels:
    def __init__(self, api_key: str, behavior: dict[tuple[str, str], Exception | str]) -> None:
        self.api_key = api_key
        self.behavior = behavior
        self.calls: list[str] = []

    def generate_content(self, model: str, contents=None, config=None):
        self.calls.append(model)
        outcome = self.behavior.get((self.api_key, model))
        if isinstance(outcome, Exception):
            raise outcome
        if callable(outcome):
            return outcome(self.api_key, model)
        return SimpleNamespace(text=f"ok:{self.api_key}:{model}")


class FakeClient:
    def __init__(self, api_key: str, timeout_ms: int, api_version: str | None, behavior: dict) -> None:
        self.api_key = api_key
        self.timeout_ms = timeout_ms
        self.api_version = api_version
        self.models = FakeModels(api_key, behavior)


def _make_pool(keys: list[str], clock: FakeClock | None = None, behavior: dict | None = None) -> tuple[KeyPool, FakeClock]:
    clk = clock or FakeClock()
    beh = behavior if behavior is not None else {}
    pool = KeyPool(
        keys_loader=lambda: list(keys),
        clock=clk,
        rng=random.Random(42),
        client_factory=lambda k, t, v: FakeClient(k, t, v, beh),
    )
    return pool, clk


def test_round_robin_even_across_3_keys():
    pool, _ = _make_pool(["key-A-11111111", "key-B-22222222", "key-C-33333333"])
    picked = [pool.next_key("gemini-2.5-flash", "rest")[0] for _ in range(9)]
    assert picked == [0, 1, 2, 0, 1, 2, 0, 1, 2]


def test_30_sequential_oneshot_calls_distribute_10_10_10():
    keys = ["AIzaSyFakeKeyOne11111111111111111", "AIzaSyFakeKeyTwo22222222222222222", "AIzaSyFakeKeyThr33333333333333333"]
    pool, _ = _make_pool(keys)
    counts = {k: 0 for k in keys}

    with patch("core.key_pool.get_key_pool", return_value=pool):
        from core import gemini

        for _ in range(30):
            resp = gemini.call("hello", tier=gemini.FAST, allow_live=False)
            assert resp is not None
            # resp.text is "ok:<key>:<model>"
            used_key = resp.text.split(":")[1]
            counts[used_key] += 1

    assert list(counts.values()) == [10, 10, 10]


def test_cooling_key_skipped_and_recovers_after_cooldown():
    pool, clk = _make_pool(["key-A-1111", "key-B-2222", "key-C-3333"])
    pool.report_failure(1, "gemini-2.5-flash", "rest", "quota")

    # Key 1 should be skipped while cooling
    picks = [pool.next_key("gemini-2.5-flash", "rest")[0] for _ in range(4)]
    assert 1 not in picks
    assert picks == [0, 2, 0, 2]

    # Advance past max jittered cooldown (300 * 1.15 = 345s)
    clk.advance(400.0)
    picks_after = [pool.next_key("gemini-2.5-flash", "rest")[0] for _ in range(6)]
    assert 1 in picks_after


def test_cooldown_is_per_key_model_pool():
    pool, _ = _make_pool(["key-A-1111", "key-B-2222", "key-C-3333"])
    pool.report_failure(0, "model-X", "rest", "quota")

    # Key 0 is cooling for (model-X, rest), so key 1 & 2 answer for model-X
    assert pool.next_key("model-X", "rest")[0] == 1
    assert pool.next_key("model-X", "rest")[0] == 2
    assert pool.next_key("model-X", "rest")[0] == 1

    # Key 0 is still healthy for model-Y (rest) and model-X (live)
    pool2, _ = _make_pool(["key-A-1111", "key-B-2222", "key-C-3333"])
    pool2.report_failure(0, "model-X", "rest", "quota")
    assert pool2.next_key("model-Y", "rest")[0] == 0
    pool3, _ = _make_pool(["key-A-1111", "key-B-2222", "key-C-3333"])
    pool3.report_failure(0, "model-X", "rest", "quota")
    assert pool3.next_key("model-X", "live")[0] == 0


def test_same_rung_different_key_retry_before_model_downgrade():
    keys = ["key-A-1111", "key-B-2222", "key-C-3333"]
    # First REST rung in FAST is "gemini-3.5-flash-lite"
    first_rung = "gemini-3.5-flash-lite"
    behavior = {
        (keys[0], first_rung): RuntimeError("429 RESOURCE_EXHAUSTED"),
    }
    pool, clk = _make_pool(keys, behavior=behavior)

    with patch("core.key_pool.get_key_pool", return_value=pool):
        from core import gemini

        # Call 1 starts at key 0 -> 429 -> retries key 1 on the SAME rung (no model downgrade!)
        resp1 = gemini.call("hi", tier=gemini.FAST, allow_live=False)
        assert resp1 is not None
        assert resp1.text == f"ok:{keys[1]}:{first_rung}"

        # Subsequent calls rotate across keys 2 and 1 on the SAME first_rung
        resp2 = gemini.call("hi", tier=gemini.FAST, allow_live=False)
        resp3 = gemini.call("hi", tier=gemini.FAST, allow_live=False)
        assert resp2.text == f"ok:{keys[2]}:{first_rung}"
        assert resp3.text == f"ok:{keys[1]}:{first_rung}"

        # Clear fault on key 0 and advance past cooldown -> key 0 returns!
        behavior.pop((keys[0], first_rung), None)
        clk.advance(400.0)
        seen = {gemini.call("hi", tier=gemini.FAST, allow_live=False).text.split(":")[1] for _ in range(3)}
        assert keys[0] in seen


def test_all_keys_exhausted_reaches_fallback():
    keys = ["key-A-1111", "key-B-2222"]
    from core import gemini

    behavior = {}
    for k in keys:
        for m in gemini._LADDERS[gemini.FAST]:
            if m != gemini.LIVE:
                behavior[(k, m)] = RuntimeError("429 RESOURCE_EXHAUSTED")

    pool, _ = _make_pool(keys, behavior=behavior)
    with patch("core.key_pool.get_key_pool", return_value=pool):
        resp = gemini.call("hi", tier=gemini.FAST, allow_live=False)
        assert resp is None


def test_thread_safety_50_threads_200_calls():
    pool, _ = _make_pool(["key-0-aaaa", "key-1-bbbb", "key-2-cccc"])
    counts = [0, 0, 0]
    counts_lock = threading.Lock()
    errors: list[Exception] = []

    def worker():
        try:
            local = [0, 0, 0]
            for _ in range(200):
                picked = pool.next_key("gemini-2.5-flash", "rest")
                assert picked is not None
                local[picked[0]] += 1
            with counts_lock:
                for i in range(3):
                    counts[i] += local[i]
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    total = sum(counts)
    assert total == 50 * 200
    # Strict round-robin under lock should be within 1 of exact 1/3 each
    for c in counts:
        assert abs(c - total / 3) <= 50


def test_single_key_legacy_config_works(tmp_path, monkeypatch):
    cfg = tmp_path / "api_keys.json"
    cfg.write_text(json.dumps({"gemini_api_key": "AIzaSyLegacySingleKey1234567890"}), encoding="utf-8")
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.delenv("GEMINI_WORKER_KEY_1", raising=False)
    monkeypatch.delenv("GEMINI_WORKER_KEY_2", raising=False)
    monkeypatch.setattr(config_manager, "_is_keyring_available", lambda: False)

    pool = KeyPool()
    assert pool.size == 1
    assert pool.next_key("gemini-2.5-flash", "rest") == (0, "AIzaSyLegacySingleKey1234567890")
    assert pool.next_key("gemini-2.5-flash", "rest") == (0, "AIzaSyLegacySingleKey1234567890")


def test_auth_failed_key_disabled_until_config_reload(tmp_path, monkeypatch):
    cfg = tmp_path / "api_keys.json"
    cfg.write_text(
        json.dumps({"gemini_api_keys": ["AIzaSyKeyOne11111111", "AIzaSyKeyTwo22222222"]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)

    pool = KeyPool()
    assert pool.size == 2
    pool.report_failure(0, "gemini-2.5-flash", "rest", "auth")

    # Key 0 is disabled
    assert [pool.next_key("gemini-2.5-flash", "rest")[0] for _ in range(3)] == [1, 1, 1]

    # Simulate config file update (new mtime_ns + new key)
    cfg.write_text(
        json.dumps({"gemini_api_keys": ["AIzaSyKeyNew11111111", "AIzaSyKeyTwo22222222"]}),
        encoding="utf-8",
    )
    pool.reload(force=True)
    picks = [pool.next_key("gemini-2.5-flash", "rest")[0] for _ in range(2)]
    assert 0 in picks and 1 in picks


def test_no_raw_key_in_logs_or_traces(tmp_path, caplog):
    secret = "AIzaSySuperSecretFakeKey9876543210"
    pool, _ = _make_pool([secret, "AIzaSyAnotherFakeKey123456789012"])

    with caplog.at_level(logging.INFO, logger="core.key_pool"):
        pool.report_failure(0, "gemini-2.5-flash", "rest", "quota")
        pool.report_failure(0, "gemini-2.5-flash", "rest", "auth")
        st = pool.status()

    for rec in caplog.records:
        assert secret not in rec.getMessage()
    assert secret not in json.dumps(st)
    assert st["keys"][0]["fingerprint"] == key_fingerprint(secret)

    # Tracer redaction + new fields
    trace_file = tmp_path / "trace.jsonl"
    tracer = LocalTracer(trace_file)
    tracer.record(
        TurnTrace(
            turn_id="t-key",
            engine="gemini",
            model_rung=f"err:{secret}",
            key_index=0,
            pool="rest",
        )
    )
    content = trace_file.read_text(encoding="utf-8")
    assert secret not in content
    assert '"key_index": 0' in content
    assert '"pool": "rest"' in content


def test_live_session_quota_rotates_key_and_clears_resume_handle():
    from core.live_session import JarvisLive

    pool, _ = _make_pool(["key-L0-1111", "key-L1-2222", "key-L2-3333"])
    live = object.__new__(JarvisLive)
    live.ui = MagicMock()
    live._resume_handle = "resume-handle-abc"
    live._live_key_index = 0
    live._live_key = "key-L0-1111"

    with patch("core.key_pool.get_key_pool", return_value=pool):
        outcome = live._handle_live_key_error(
            "models/gemini-3.1-flash-live-preview",
            "429 RESOURCE_EXHAUSTED",
        )

    assert outcome == "rotated"
    assert live._resume_handle is None
    assert live._live_key_index == 1
    assert live._live_key == "key-L1-2222"


def test_live_session_all_keys_exhausted_triggers_exhausted():
    from core.live_session import JarvisLive
    from core import gemini

    pool, _ = _make_pool(["key-L0-1111", "key-L1-2222"])
    # Pre-exhaust all keys on all LIVE_MODELS except current
    for m in gemini.LIVE_MODELS:
        pool.report_failure(0, m, "live", "quota")
        pool.report_failure(1, m, "live", "quota")

    live = object.__new__(JarvisLive)
    live.ui = MagicMock()
    live._resume_handle = "resume-handle-xyz"
    live._live_key_index = 0
    live._live_key = "key-L0-1111"

    with patch("core.key_pool.get_key_pool", return_value=pool):
        outcome = live._handle_live_key_error(gemini.LIVE_MODELS[0], "429 RESOURCE_EXHAUSTED")

    assert outcome == "exhausted"
    assert live._resume_handle is None


def test_dispatcher_prefers_isolated_keys_and_avoids_live_key():
    from core.dispatcher import GeminiPoolManager

    pool, _ = _make_pool(["key-0-main", "key-1-w1", "key-2-w2"])
    pool.set_live_key_index(0)
    mgr = GeminiPoolManager()

    with patch("core.key_pool.get_key_pool", return_value=pool):
        idx_m, _ = mgr.get_client_with_index("main")
        idx_w1, _ = mgr.get_client_with_index("worker_1")
        idx_w2, _ = mgr.get_client_with_index("worker_2")
        assert (idx_m, idx_w1, idx_w2) == (0, 1, 2)

        # Cool Worker-1's preferred key (1); Worker-1 should borrow key 2, NOT live key 0!
        pool.report_failure(1, "gemini-2.5-flash", "rest", "quota")
        idx_w1_fallback, _ = mgr.get_client_with_index("worker_1")
        assert idx_w1_fallback == 2

        # Cool key 2 as well -> only live key 0 is healthy, so Worker-1 may borrow key 0
        pool.report_failure(2, "gemini-2.5-flash", "rest", "quota")
        idx_w1_last_resort, _ = mgr.get_client_with_index("worker_1")
        assert idx_w1_last_resort == 0


def test_key_pool_status_helper():
    pool, _ = _make_pool(["AIzaSyKeyA1111111111", "AIzaSyKeyB2222222222"])
    pool.report_failure(1, "gemini-2.5-flash", "rest", "quota")
    with patch("core.key_pool.get_key_pool", return_value=pool):
        st = key_pool_status()
    assert st["total_keys"] == 2
    assert st["keys"][0]["state"] == "healthy"
    assert st["keys"][1]["state"] == "cooling"
    assert "rest:gemini-2.5-flash" in st["keys"][1]["cooldowns"]
