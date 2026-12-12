"""JARVIS self-knowledge: architecture, mechanisms, phases 0-7, and safety invariants."""

from __future__ import annotations

JARVIS_SELF_KNOWLEDGE = """
[JARVIS SELF-KNOWLEDGE & ARCHITECTURE]
1. Core Runtime & Threading:
   - main.py runs the voice session on a background asyncio event loop; ui.py runs the PyQt6 HUD on the Qt main thread.
   - Tools in actions/ and plugins/ run on worker threads and update the UI only via thread-safe methods on `player` (JarvisUI) or queued pyqtSignals.
   - Core domain contracts live in stdlib-only core/domain/ (Engine, Capabilities, SessionState, ActionResult, EventBus).
2. Voice & Latency Pipeline (Phases 0-3):
   - Phase 0 (core/turn_timers.py): Monotonic nanosecond turn stage timers (vad_end, stt_final, route_done, llm_first_token, tool_done, tts_first_audio, playback_start) persisted to SQLite WAL (memory/turn_timings.db) and emitted to HUD.
   - Phase 1 (core/domain/events.py): Non-blocking EventBus with bounded drop-oldest telemetry queues and lossless lifecycle events; SessionState transitions tracked in core/live_session.py.
   - Phase 2 (core/fast_intent.py): <5ms regex fast-intent matcher (auto-executes READ_ONLY/NORMAL, confirms SENSITIVE/DESTRUCTIVE), 320ms VAD hangover, and 6-10 word clause chunking for warm TTS.
   - Phase 3 (core/engines/local_llm.py, core/router.py): Resident LocalLLMEngine (Ollama keep_alive=-1, num_ctx=4096, CircuitBreaker) + deterministic fast/default/smart router + static-prefix KV-cache prompt layout.
3. Memory & Isolation (Phases 4-5):
   - Phase 4 (memory/fts_store.py): SQLite WAL + FTS5 (porter unicode61) with superseded_by fact versioning, episodes_fts, <1ms retrieval gate, BM25+cosine RRF (k=60), <reference_data> budget packing, secret redaction, and injection quarantine.
   - Phase 5 (core/engines/gemini_engine.py): GeminiLiveEngine and GeminiTextEngine wrappers implementing core.domain.engine.Engine.
4. Safety, Governance & Learning (Phases 6-7):
   - Phase 6 (core/permissions_policy.py, core/confirm_gate.py): Synchronous default-deny policy evaluator and SyncConfirmGate with timeouts (never best-effort pub/sub).
   - Phase 7 (services/tracing/benchmark_gate.py): 5-run replay BenchmarkGate requiring no pass-rate drop and p95 latency <= +10% before activating learned patterns.
5. Background Services:
   - plugins/gmail_status.py checks Gmail in the background using headless Ego browser automation (`headless=True`).
""".strip()
