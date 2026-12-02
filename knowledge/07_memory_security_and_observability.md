# 07 — Memory, Configuration, Security, Undo, and Observability

This document explains how JARVIS stores and retrieves memory, manages configuration and secrets, enforces multi-tier permissions and user-only confirmations, supports instant undo, and records redacted local traces.

---

## 1. Two-Tier Memory Architecture (`memory/memory_manager.py`, `memory/fts_store.py`)

### JSON Long-Term & In-Memory Short-Term (`memory/memory_manager.py`)
- **Long-Term Store (`memory/long_term.json`)**:
  - Categories: `identity`, `preferences`, `projects`, `relationships`, `wishes`, `notes`.
  - **Storage vs. Prompt Budget**:
    - `MEMORY_MAX_CHARS = 200_000` (runaway guard on disk — nothing normal is silently deleted).
    - `PROMPT_CORE_CHARS = 900` + `PROMPT_INDEX_CHARS = 420` (max `PROMPT_MAX_PER_CATEGORY = 6` entries per category) injected into the system prompt at connect so sessions start fast.
    - Everything else is fetched on demand via `recall_memory` (`search_memory()`).
- **Short-Term & Task Memory**:
  - Thread-safe `_short_term_context` (active window/task state) and `_task_history` (last 100 steps with timestamp, action, status, verified flag).
- **Session Summaries**: At session end (`>= 3` turns), `LiveMonitorsMixin._save_session_summary()` summarizes the last 40 log lines via `gemini.text(..., gemini.SMART)` for the next session's context.

### SQLite WAL + FTS5 Memory Store (`memory/fts_store.py`)
- Uses SQLite `WAL` mode and `FTS5` (`tokenize='porter unicode61'`) for `facts_fts` and `episodes_fts`.
- **Fact Versioning**: `upsert_fact(key, value)` sets `superseded_by` on older rows for the same key so history is preserved without stale collisions.
- **Retrieval Gate (`should_retrieve`)**: `<1ms` filter skipping trivial greetings (`hi`, `hello`, `ok`, `thanks`, etc.).
- **Hybrid Ranking (`rrf_fuse`)**: Combines BM25 and cosine similarity ranks via Reciprocal Rank Fusion (`k = 60`), then packs results into `<reference_data>` within a `1500`-char budget.
- **Security**: Redacts secrets (`AIza...`, `sk-...`, `Bearer ...`, private keys) and quarantines prompt-injection patterns (`quarantined = 1`, excluded from FTS index).

---

## 2. Configuration & Secrets (`memory/config_manager.py`)

- All API keys and user settings live in `config/api_keys.json` (gitignored; template in `config/api_keys.template.json`).
- **Mtime Caching**: Reads are cached against file modification time so hot-reloading settings from UI drawers requires **no restart** and costs only a single `stat()` (~39 µs) per check.
- **Secret Redaction**: `redact_secret()` strips keys/tokens before logging in `dashboard/server.py`, `permissions.py`, `fts_store.py`, and `tracer.py`.

---

## 3. Permissions & Confirmation Gate (`core/permissions.py`, `core/confirm.py`, `core/risk_tiers.py`)

### Multi-Tier Permission Policy (`core/permissions.py`, `core/permissions_policy.py`)
Every tool is classified into a risk tier (`IMMEDIATE` / `READ_ONLY` / `NORMAL`, `CONFIRMATION_REQUIRED` / `SENSITIVE`, `HIGH_IMPACT` / `DESTRUCTIVE`, `FORBIDDEN`) and governed by a user-configurable policy (`ALLOW`, `ASK`, `DENY`) in the **PERMISSIONS** drawer:
- **AI Tamper-Proofing**: AI models and tool parameters **cannot** elevate or override permissions (`SecurityViolationError`). Destructive actions require a visual dialog before switching to `ALLOW`.
- **Timed Allows**: Users can temporarily `ALLOW` a sensitive action for $N$ minutes with automatic reversion.
- **Audit Log**: Append-only SQLite action audit log with automatic credential redaction.

### User-Only Confirmation Gate (`core/confirm.py`, `core/confirm_gate.py`)
1. When an action requires confirmation, `ActionExecutionGuard` / messaging tools park a `PendingAction` (expires after `TIMEOUT_SECONDS = 60.0s`).
2. The UI displays `ConfirmBanner` (`CONFIRM` / `CANCEL`) and JARVIS speaks the confirmation prompt.
3. **Pre-Model Interception**: User utterances are matched in code **before** the LLM sees them against multilingual lexicons (`CONFIRM_WORDS_BY_LANG` and `CANCEL_WORDS_BY_LANG` across `en`, `es`, `fr`, `de`, `it`, `pt`, `ru`, `hi`, `ta`, `zh`, `ja`).
4. **Strict Idempotency**: Each `PendingAction` is keyed by a unique ID and marked executed on first run so duplicates are impossible.

---

## 4. Shared Undo Stack (`core/undo.py`)

- Instead of asking *"are you sure?"* before reversible actions, handlers capture the "before" state and call `push_undo(label, undo_fn)` (microsecond lock-protected list append, `MAX_DEPTH = 10`).
- When the user says *"undo"*, `undo_last()` pops the entry **before** running `undo_fn()` so a failing reversal cannot be retried infinitely. `undo` with `action="list"` reads `history()`.

---

## 5. Local Observability (`services/tracing/tracer.py`, `core/telemetry_service.py`)

- **`LocalTracer` (`services/tracing/tracer.py`)**: Writes local-only structured JSONL `TurnTrace` records (`turn_id`, `engine`, `model_rung`, `latency_ms`, `payload_chars`, `tool_calls`, `timestamp`) with automatic secret redaction and 1 MB file rotation (`.1`).
- **`telemetry_service.py`**: Streams live `TOOL` and `agent_state` pills to the HUD telemetry widgets (`gui/telemetry_widgets.py`).
