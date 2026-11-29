# Jarvis-Desktop-Agent Architecture (`arch/phase-2` @ `9e36557`, 2026-11-29)

- **Gate status (from [PROGRESS.md](PROGRESS.md))**: Phase A (`done`), Phase B (`doing`), Phases C–H (`todo` / partial).

## 1. Current Module Map

```mermaid
flowchart TD
    Main["main.py"] --> UI["ui.py -> ui/, gui/"]
    Main --> Core["core/ (live_session, permissions, confirm, gemini)"]
    Main --> Actions["actions/"]
    Core --> Memory["memory/"]
    Core --> Domain["core/domain/ (stdlib only)"]
    Core --> Hooks["core/platform_hooks.py (10 runtime hooks)"]
    Core -.-> UI
    Actions --> Core
    Plugins["plugins/"] --> Core
    Dashboard["dashboard/server.py"] --> Core
    Tracing["services/tracing/tracer.py"] --> Domain
```

## 2. Verified File Inventory (`docs/baseline/evidence/24_arch_file_stats.txt`)
| File | Size (bytes) | LOC |
|---|---:|---:|
| [core/domain/result.py](../core/domain/result.py) | 6,207 | 204 |
| [core/domain/llm.py](../core/domain/llm.py) | 1,636 | 58 |
| [core/domain/engine.py](../core/domain/engine.py) | 2,405 | 62 |
| [services/tracing/tracer.py](../services/tracing/tracer.py) | 1,547 | 47 |
| [docs/concurrency.md](concurrency.md) | 1,048 | 10 |
| [docs/ARCHITECTURE_V2.md](ARCHITECTURE_V2.md) | 4,390 | 47 |
| [docs/AUDIT.md](AUDIT.md) | 6,818 | 113 |
| [docs/PROGRESS.md](PROGRESS.md) | 757 | 12 |

## 3. State Machine (`core/domain/engine.py`)
`SessionState` defines: `IDLE`, `LISTENING`, `THINKING`, `ACTING`, `VERIFYING` (introduced in `core/domain/engine.py`, not yet wired into `core/live_session.py`), `SPEAKING`, `SLEEPING`, `ERROR`.

## 4. Known Gaps
- **Isolation allowlist**: 10 files in `tests/test_gemini_isolation.py` (`core/gemini.py`, 3 live-session files, 6 action/dispatcher files).
- **Raw-return allowlist**: 42 files in `tests/legacy_return_allowlist.txt` (38 actions + 4 plugins); `LEGACY_RETURN_MODE` defaults to `"compat"`.
- **`core/platform_hooks.py`**: 10 runtime hooks registered in `main.py`.
- **God-module LOC**: `core/permissions.py` (`2,653` LOC vs `2,212`), `core/confirm.py` (`1,411` LOC), `dashboard/server.py` (`2,021` LOC).

## 5. Invariants & Enforcing Tests
- `core/domain/` imports stdlib only: `tests/test_domain_boundaries.py`
- `core.outcome.ActionResult is core.domain.ActionResult`: `tests/test_domain_boundaries.py`
- Legacy raw-only allowlist ratchet: `tests/test_legacy_return_ratchet.py`
- `google.genai` import boundary: `tests/test_gemini_isolation.py`
- Golden tool-declaration payloads: `tests/test_golden_payloads.py`
- Safety characterization (undo, confirm, permissions): `tests/test_characterization_safety.py`
- Tracer redaction & rotation: `tests/test_tracing.py`
- Doc link integrity: `tests/test_architecture_links.py`

## 6. Unverified
- `python main.py` GUI launch, live audio/mic, Linux (X11/Wayland), macOS.

## 7. Planned (see [PROGRESS.md](PROGRESS.md))
- **Phase C/D/F/G/H**: 7 high-risk handler migrations, 6-file `google.genai` migration, god-module splits, `platform_hooks` DI replacement, `MemoryStore` SQLite FTS5 backend, `platform/` OS adapters.
