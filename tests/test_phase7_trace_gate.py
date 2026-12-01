"""Phase 7 tests: BenchmarkGate (5-run replay, pass-rate, p95 <= +10% regression)."""

from __future__ import annotations

from services.tracing.benchmark_gate import BenchmarkGate


def test_benchmark_gate_approval_and_rollback():
    gate = BenchmarkGate(required_runs=5, max_p95_regression=0.10)
    ok = gate.evaluate(
        baseline_passes=[True] * 5,
        baseline_latencies_ms=[100.0, 105.0, 110.0, 115.0, 120.0],
        candidate_passes=[True] * 5,
        candidate_latencies_ms=[100.0, 105.0, 110.0, 115.0, 125.0],
    )
    assert ok.approved is True

    bad_rate = gate.evaluate(
        baseline_passes=[True] * 5,
        baseline_latencies_ms=[100.0] * 5,
        candidate_passes=[True, True, True, True, False],
        candidate_latencies_ms=[100.0] * 5,
    )
    assert bad_rate.approved is False
    assert bad_rate.reason == "pass_rate_drop"

    bad_lat = gate.evaluate(
        baseline_passes=[True] * 5,
        baseline_latencies_ms=[100.0] * 5,
        candidate_passes=[True] * 5,
        candidate_latencies_ms=[100.0, 100.0, 100.0, 100.0, 125.0],
    )
    assert bad_lat.approved is False
    assert bad_lat.reason == "p95_latency_regression"
