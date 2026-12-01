"""Phase 7 BenchmarkGate (5-run replay, no pass-rate drop, p95 <= +10%) & auto-rollback."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class GateResult:
    approved: bool
    reason: str
    baseline_pass_rate: float
    candidate_pass_rate: float
    baseline_p95_ms: float
    candidate_p95_ms: float


def _p95(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return float(ordered[idx])


class BenchmarkGate:
    """5-run replay gate before activating mined patterns or skill overlays."""

    def __init__(self, required_runs: int = 5, max_p95_regression: float = 0.10) -> None:
        self.required_runs = required_runs
        self.max_p95_regression = max_p95_regression

    def evaluate(
        self,
        baseline_passes: Sequence[bool],
        baseline_latencies_ms: Sequence[float],
        candidate_passes: Sequence[bool],
        candidate_latencies_ms: Sequence[float],
    ) -> GateResult:
        if len(candidate_passes) < self.required_runs or len(candidate_latencies_ms) < self.required_runs:
            return GateResult(
                approved=False,
                reason="insufficient_runs",
                baseline_pass_rate=0.0,
                candidate_pass_rate=0.0,
                baseline_p95_ms=0.0,
                candidate_p95_ms=0.0,
            )
        b_rate = sum(1 for p in baseline_passes if p) / max(1, len(baseline_passes))
        c_rate = sum(1 for p in candidate_passes if p) / max(1, len(candidate_passes))
        b_p95 = _p95(baseline_latencies_ms)
        c_p95 = _p95(candidate_latencies_ms)

        if c_rate < b_rate:
            return GateResult(False, "pass_rate_drop", b_rate, c_rate, b_p95, c_p95)
        if b_p95 > 0 and c_p95 > b_p95 * (1.0 + self.max_p95_regression):
            return GateResult(False, "p95_latency_regression", b_rate, c_rate, b_p95, c_p95)
        return GateResult(True, "approved", b_rate, c_rate, b_p95, c_p95)
