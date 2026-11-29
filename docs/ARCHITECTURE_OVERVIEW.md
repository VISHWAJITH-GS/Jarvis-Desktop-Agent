# Jarvis-Desktop-Agent Architecture Overview

## 1. Layered Architecture (`arch/phase-2`)

Dependencies flow one way: `UI -> Runtime -> Services -> Adapters -> Domain`.

```mermaid
flowchart TD
    UI["UI Layer (ui.py, ui/, gui/)"] --> Runtime["Runtime Layer (core/live_session.py, core/permissions.py)"]
    Runtime --> Services["Services Layer (services/tracing/, memory/)"]
    Runtime --> Engines["Engines (core/gemini.py, providers/)"]
    Services --> Domain["Domain Core (core/domain/: stdlib only)"]
    Engines --> Domain
```

## 2. Key Subsystems
- **Domain Core (`core/domain/`)**: Pure Python (stdlib-only) dataclasses & protocols:
  - `result.py`: `ActionResult`, status enum (`done`, `unverified`, `failed`, `needs_confirmation`/`ask`, `started`, `blocked`, `unsupported`, `pending`), and `normalize_legacy_return`. Re-exported by `core/outcome.py`.
  - `llm.py`: `ImageInput`, `LLMRequest`, `LLMResponse`, `LLMClient`, `VisionService`.
  - `engine.py`: `Capabilities`, `Engine` protocol, `SessionState` machine (`IDLE`, `LISTENING`, `THINKING`, `ACTING`, `VERIFYING`, `SPEAKING`, `SLEEPING`, `ERROR`).
- **Safety & Compatibility (`core/permissions.py`, `core/confirm.py`, `core/undo.py`)**:
  - `ActionExecutionGuard.guard_and_execute` enforces permissions, confirmation gates, and tracks per-tool legacy returns (`LEGACY_RETURN_MODE = "compat" | "strict"`, default `"compat"`).
- **Observability (`services/tracing/tracer.py`)**:
  - `LocalTracer` writes local-only, secret-redacted, size-rotated JSONL turn traces.

## 3. Related Documentation
- [ARCHITECTURE_V2.md](ARCHITECTURE_V2.md) — Target V2 architecture & PR sequence
- [AUDIT.md](AUDIT.md) — Phase 0 dependency & god-module audit
- [concurrency.md](concurrency.md) — 8 thread boundaries & Qt/audio rules
- [PROGRESS.md](PROGRESS.md) — Refactor progress ledger
- `docs/adr/0001`–`0009` — Architecture Decision Records
