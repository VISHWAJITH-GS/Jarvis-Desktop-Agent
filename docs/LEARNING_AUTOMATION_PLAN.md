# Learning & Memory + Automation Implementation Plan

## Phase A: Learning & Memory
- **A1 (Searchable History)**: Add `memory/session_store.py` (SQLite FTS5 + LIKE fallback, redaction via `redact_secret`, retention & clear_history). Add `actions/history.py` (`history` tool: `search`, `recent`, `session_summary`). Wire turn recording & session-end summary into `main.py` / `core/gemini.py`.
- **A2 (Structured Fact Memory)**: Extend `memory/memory_manager.py` with schema v2 migration for `memory/long_term.json`, rich fact metadata (`category`, `source`, `confidence`, `first_seen`, `last_confirmed`, `evidence_count`, `supersedes`), contradiction handling, `difflib` consolidation/decay, and 3-observation inferred preferences requiring approval.
- **A3 (Learned Skills)**: Add `core/skill_learner.py` (JSON skills in `memory/skills/`, parameterized tool sequences, no exec) and `actions/learned_skills.py` (`list`, `show`, `run`, `rename`, `delete`, `enable`, `disable`, `export`). Replay via normal dispatcher/permissions; 3-failure review & version rollback.
- **A4 (Memory UI)**: Extend `MemoryOverlay` in `gui/overlays.py` with tabs (`Facts`, `Inferred`, `Skills`, `History`), Edit/Forget/Approve, Export JSON, Wipe-all, and activity log indicator.

## Phase B: Automation
- **B1 (Persistent Scheduler)**: Add `core/scheduler.py` (lazy single background thread, SQLite job store, one-off/interval/daily/weekly/cron-subset, missed-run policy, concurrency cap 2) and `actions/scheduler.py` (`create`, `list`, `pause`, `resume`, `delete`, `run_now`, `history`, `dry_run`).
- **B2 (Triggers)**: Polling triggers in `core/scheduler.py` for folder change, process start/stop, system thresholds (CPU/RAM/battery/disk with hysteresis), and idle/active transitions with cooldowns.
- **B3 (Workflows)**: Ordered workflow steps (max 10, no loops) with `if` status conditions and `{prev.data.x}` output passing.
- **B4 (Safety & Audit)**: Unattended runs restricted to `READ_ONLY`/`NORMAL` unless pre-approved at creation; audit log, undo journal tagging, hourly/failure limits, and global kill switch.
- **B5 (Delivery & UI)**: HUD/voice/Telegram delivery respecting DND/Focus/Sleep; add `AutomationsOverlay` in `gui/overlays.py`.
- **B6 (Background Tasks)**: Minimal isolated runner reusing scheduler workers with HUD chip & cancel.

## Verification & Docs
- Add `tests/test_learning_memory.py` and `tests/test_automation.py`.
- Run `pytest`, `mypy`, and benchmarks (discovery time, declaration size, 200-fact prompt size).
- Update `README.md`, `CHANGELOG.md`, `docs/ARCHITECTURE.md`, `SECURITY.md`.
