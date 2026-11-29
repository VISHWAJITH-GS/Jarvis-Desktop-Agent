# Jarvis-Desktop-Agent Architecture V2

## 1. Layering & Dependency Rules

One-directional dependencies: `UI -> Runtime -> Services -> Adapters -> Domain`.

### Runtime Import Graph & Hidden `platform_hooks` Dependencies
- `main.py` -> `core.runtime_env`, `core.platform_hooks`, `actions.*` (10 hooks registered: `capture_screen`, `set_screen_glow_callback`, `get_system_status`, `SystemMonitor`, `ProactiveEngine`, `add_monitor`, `remove_monitor`, `list_monitors`, `monitor_check_all`, `fetch_news_sync`), `core.live_session`, `core.prompt_builder`, `memory.config_manager`, `ui`.
- `core/live_session.py` -> `core/session_voice.py`, `core/session_audio.py`, `core/session_monitors.py`, `core/tool_dispatcher.py`, `core/gemini.py`.
- `dashboard/server.py` -> Port `8000` (HTTP) redirects to `SECURE_PORT = 8001` (HTTPS with self-signed cert); QR code encodes `https://<host>:8001` directly; commands encrypted with AES-256-GCM (PBKDF2).
- `ActionResult` enum (`core/outcome.py`): `pending`, `started`, `done`, `failed`, `unverified`, `needs_confirmation` (alias `ask`), `unsupported`, `blocked`.

```mermaid
flowchart TD
    UI["UI Layer (ui/, gui/)"] --> Runtime["Runtime Layer (runtime/orchestrator.py, runtime/tools/)"]
    Runtime --> Services["Services Layer (services/memory, policy, tracing)"]
    Runtime --> Engines["Engines Layer (engines/protocol.py, registry.py)"]
    Services --> Domain["Domain Core (core/domain/)"]
    Engines --> Domain
    Adapters["Platform & LLM Adapters (platform/, core/gemini.py)"] --> Domain
```

## 2. Core Specifications

1. **Domain Core (`core/domain/`)**: Pure Python dataclasses/protocols (`Turn`, `ToolCall`, `ActionResult`, `Capability`, `PermissionTier`, `Event`). Zero Qt, network, or OS imports.
2. **Typed `ActionResult` Enforcement**: All handlers migrate to return `ActionResult` directly (`done`, `unverified`, `failed`, `needs_confirmation`, `started`, `blocked`, `unsupported`, `pending`). A compatibility shim wraps legacy `str`/`dict` returns and increments a migration counter; CI gate enforces no new raw-only handlers.
3. **`LLMClient` & `VisionService` Interfaces**: Abstract the 9 files currently importing `google.genai` (`core/live_session.py`, `core/dispatcher.py`, `core/session_audio.py`, `core/tool_dispatcher.py`, `actions/code_helper.py`, `actions/computer_control.py`, `actions/flight_finder.py`, `actions/visual_verifier.py`, `actions/youtube_video.py`). `core/gemini.py` is the sole implementation site.
4. **Engine Protocol & Registry**: Formalize `connect`, `send_*`, `receive`, `close` + `Capabilities` (`vision`, `tools`, `tool_format`, `max_tools`, `audio_out`, `barge_in`, `non_blocking`, `resumption`) with shared model-ladder/cooldown state.
5. **Voice-Session State Machine**: Explicit states (`IDLE`, `LISTENING`, `THINKING`, `ACTING`, `VERIFYING`, `SPEAKING`, `SLEEPING`, `ERROR`) extracted from `core/live_session.py`, `core/session_voice.py`, `core/session_audio.py`, and `core/session_monitors.py`, with first-class cancellation and barge-in.
6. **Concurrency Rules**:
   - Qt Main Thread owns `QApplication`; workers emit intents via `ui/event_bus.py` signals only.
   - Single `asyncio` loop owns the engine session; blocking work runs in a bounded `ThreadPoolExecutor`.
   - `sounddevice` callbacks never touch Qt or `asyncio` directly (thread-safe queues only).
   - Cooperative cancellation with timeouts; `send_tool_response()` never blocks `receive()`.
7. **Replacing `core/platform_hooks.py`**: Inject explicit `PlatformServices` / `SessionHooks` dataclasses at composition time in `main.py`.

## 3. PR Sequence (Strangler-Fig)
1. **PR 1**: Baselines & characterization tests (`tests/golden/`, `tests/test_characterization_safety.py`, `docs/baseline/tests.md`).
2. **PR 2**: `core/domain/` + typed `ActionResult` shim & migration counter.
3. **PR 3**: `LLMClient` & `VisionService` interfaces isolating `google.genai` to `core/gemini.py`.
4. **PR 4**: `core/permissions.py` & `core/confirm.py` split.
5. **PR 5**: `dashboard/server.py` split (auth, TLS, routes, WS).
6. **PR 6**: `runtime/orchestrator.py` state machine extraction.
7. **PR 7**: Replace `core/platform_hooks.py` with explicit DI.
8. **PR 8**: `services/tracing/` structured local observability.
9. **PR 9**: `services/memory/` `MemoryStore` interface + SQLite FTS5 backend.
10. **PR 10**: `platform/` OS capability adapters.
