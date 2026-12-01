"""Measure voice-to-voice (or local pipeline) p50/p95 latency with and without background agents running.

Usage:
    python scripts/measure_voice_latency.py --samples 20
"""

from __future__ import annotations

import argparse
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.agents.runner import SmallAgentRunner
from core.agents.spec import AgentSpec
from core.agents.state_store import AgentStateStore
from core.domain.engine import SessionState
from services.tracing.tracer import LocalTracer


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def _run_voice_probe(samples: int, voice_state: dict[str, SessionState]) -> list[float]:
    latencies_ms: list[float] = []
    for _ in range(samples):
        voice_state["state"] = SessionState.LISTENING
        t0 = time.perf_counter()
        # Simulates the local voice-turn dispatch overhead (router check + state transition)
        voice_state["state"] = SessionState.THINKING
        time.sleep(0.01)
        voice_state["state"] = SessionState.SPEAKING
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        voice_state["state"] = SessionState.IDLE
        time.sleep(0.005)
    return latencies_ms


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure voice latency p50/p95 with and without background agents.")
    parser.add_argument("--samples", type=int, default=20, help="Number of voice turn samples per phase.")
    args = parser.parse_args()

    voice_state = {"state": SessionState.IDLE}
    baseline = _run_voice_probe(args.samples, voice_state)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        store = AgentStateStore(tmp_path / "latency_agents.db")
        stop = threading.Event()
        runner = SmallAgentRunner(
            state_store=store,
            engine_fn=lambda _p, _t: {"summary": "ok"},
            session_state_fn=lambda: voice_state["state"],
            tracer=LocalTracer(tmp_path / "latency_traces.jsonl"),
        )
        spec = AgentSpec(name="latency_probe", description="probe", schedule="manual", goal="probe", daily_run_cap=1000)

        def _bg() -> None:
            try:
                while not stop.is_set():
                    runner.run(spec, unattended=True, max_voice_wait_s=0.1)
            finally:
                store.close_thread_connection()

        worker = threading.Thread(target=_bg, daemon=True)
        worker.start()
        try:
            with_agents = _run_voice_probe(args.samples, voice_state)
        finally:
            stop.set()
            worker.join(timeout=2.0)
            store.close_thread_connection()

    print(f"Baseline (no agents): p50={statistics.median(baseline):.2f}ms  p95={_percentile(baseline, 95):.2f}ms")
    print(f"With agents running:  p50={statistics.median(with_agents):.2f}ms  p95={_percentile(with_agents, 95):.2f}ms")


if __name__ == "__main__":
    main()
