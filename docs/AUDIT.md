# Phase 0 Architecture Audit (`Jarvis-Desktop-Agent`)

Generated before any code changes. All measurements and symbol references are from the current workspace state.

---

## 1. Discrepancies Between Prompt Assumptions & Current Codebase

1. **`main.py` and `ui.py` have already been partially split**:
   - `main.py` is **97 LOC** (composition & entrypoint); the voice session loop lives in `core/live_session.py` (1,027 LOC), `core/session_voice.py` (952 LOC), `core/session_audio.py` (565 LOC), `core/session_monitors.py` (312 LOC), and `core/tool_dispatcher.py` (435 LOC).
   - `ui.py` is **16 LOC** (thin compatibility facade); the GUI implementation lives in `gui/` and `ui/` (`ui/event_bus.py`, `ui/__init__.py`).
2. **Plugin contract**: Plugins use `PLUGIN = {...}` and `def run(parameters, player=None, session_memory=None) -> str` (whereas bundled `actions/*.py` use `TOOL = {...}`). Both are preserved.
3. **Dashboard transport**: `dashboard/server.py` (2,021 LOC) already runs HTTP on port `8000` (redirecting to HTTPS on `8001` with self-signed TLS + AES-256-GCM/PBKDF2).

---

## 2. Module Dependency Graph & God-Modules

### Package-Level Edges
- `main` -> `core`, `actions`, `memory`, `plugins`, `ui`
- `core` -> `memory`, `providers` (lazy, when non-Gemini provider selected), `ui` (via `player` callback/hooks)
- `actions` -> `core`, `memory`
- `plugins` -> `core`, `memory`
- `dashboard` -> `core`, `memory`
- `ui` (`ui.py`) -> `gui`, `ui/event_bus.py`

No module-level 2-cycles were detected by AST import analysis, though `core/platform_hooks.py` acts as a runtime service locator to break static `core -> actions` cycles.

### Largest Files (God-Modules, by LOC)
| File | LOC | Responsibility |
|---|---:|---|
| `core/permissions.py` | 2,212 | Permission registry, execution guard, audit log, rules |
| `dashboard/server.py` | 2,021 | FastAPI server, TLS, auth, WebSocket, file upload, command routing |
| `actions/windows_uia.py` | 1,891 | Windows UI Automation wrapper |
| `actions/_phone_link_driver.py` | 1,802 | Phone Link automation |
| `actions/dev_agent.py` | 1,776 | Built-in coding agent |
| `actions/windows_control.py` | 1,718 | Win32 window/process control |
| `actions/computer_settings.py` | 1,680 | 56+ system settings handlers |
| `providers/engine_pipeline.py` | 1,472 | Local STT -> LLM -> TTS pipeline |
| `core/audio_manager.py` | 1,465 | Sounddevice I/O, Bluetooth HFP/A2DP routing |
| `core/confirm.py` | 1,411 | Confirmation manager, lexicons, pending action store |
| `core/audio_devices.py` | 1,285 | Audio device enumeration & switching |
| `core/live_session.py` | 1,027 | Gemini Live WebSocket session & receive loop |
| `core/gemini.py` | 995 | Gemini client, model ladder, fallback |

---

## 3. Direct Gemini SDK / Type Usage Outside `core/gemini.py` & `providers/`

| File | Line(s) | Usage |
|---|---|---|
| `core/live_session.py` | 18–19, 323, 478, 508, 603 | `google.genai`, `types.LiveConnectConfig`, `types.RealtimeInputConfig`, `genai.Client(...)` |
| `core/dispatcher.py` | 127, 160–163 | `genai.Client(...)`, `google.genai.types` |
| `core/session_audio.py` | 13, 78 | `types.Blob(...)` |
| `core/tool_dispatcher.py` | 13 | `from google.genai import types` |
| `actions/code_helper.py` | 508, 532 | `types.Part.from_bytes(...)` |
| `actions/computer_control.py` | 754, 773 | `types.Part.from_bytes(...)` |
| `actions/flight_finder.py` | 175 | `from google.genai import types` |
| `actions/visual_verifier.py` | 228–229 | `types.Part.from_bytes(...)` |
| `actions/youtube_video.py` | 180 | `from google.genai import types` |

---

## 4. Global / Mutable Singletons & Cross-Thread Boundaries

### Global / Mutable State
- `core/undo.py`: `_stack: list[_Entry]`, `_lock`
- `core/platform_hooks.py`: global hook registry dict
- `memory/memory_manager.py`: `_short_term_context`, `_task_history`, `_lock`, `_mem_lock`, `_trim_notifier`
- `core/confirm.py`: pending confirmation store & lock
- `core/permissions.py`: `PermissionRegistry` & `ActionExecutionGuard` class-level state
- `core/action_loader.py` / `core/plugin_loader.py`: discovered registries cached per process

### Cross-Thread Boundaries
1. **Qt Main Thread** (`ui.py` / `gui/`): Owns `QApplication`. All UI updates from workers must go through `JarvisUI` signals (`ui/event_bus.py`).
2. **Voice Session Asyncio Thread** (`main.py` -> `core/live_session.py`): Runs `asyncio.run(jarvis.run())`.
3. **Audio Capture Thread** (`sounddevice.InputStream` in `core/audio_manager.py`): Feeds `EchoGuard`, `WakeWordDetector`, and asyncio audio queue.
4. **Audio Playback Thread** (`sounddevice.RawOutputStream` in `core/audio_manager.py`): Pulls 24 kHz PCM chunks and feeds `VisemeStream`.
5. **Wake Word Inference Thread** (`core/wake_word.py`): Runs OpenWakeWord while `SLEEPING`.
6. **Global Hotkey Thread** (`core/hotkey.py`): Keyboard listener.
7. **Tool Execution Worker Threads** (`core/tool_dispatcher.py`, `core/dispatcher.py`, `plugins/`): `ThreadPoolExecutor` / `threading.Thread`.
8. **Dashboard Server Thread** (`dashboard/server.py`): FastAPI/Uvicorn.

---

## 5. Tool Results & `ActionResult`

- `core/action_loader.py` and `core/plugin_loader.py` both route execution through `ActionExecutionGuard.guard_and_execute(...)`, which normalizes returns into `core.outcome.ActionResult`.
- However, individual `actions/*.py` and `plugins/*.py` handlers still frequently return raw `str` or `dict` values that `ActionExecutionGuard` wraps post-hoc, rather than constructing `ActionResult` directly with explicit `verified` / `evidence` fields.

---

## 6. Public Contracts That Must Not Break

| Contract | Location | Shape / Keys |
|---|---|---|
| Bundled Action `TOOL` | `actions/*.py` | `{"name", "description", "parameters", "handler"}` + optional `behavior`, `scheduling`, `tier`, `brief`, `permission` |
| Plugin `PLUGIN` | `plugins/*.py` | `{"name", "description", "parameters"}` + `run(parameters, player=None, session_memory=None) -> str` |
| Config file | `config/api_keys.json` | Accessed via `memory/config_manager.py` (`gemini_api_key`, device IDs, plugin enable/config, provider settings) |
| Long-term Memory | `memory/long_term.json` | Top-level keys: `identity`, `preferences`, `projects`, `relationships`, `wishes`, `notes` |
| `ActionResult` statuses | `core/outcome.py` | `done`, `unverified`, `failed`, `needs_confirmation` (`ask`), `started`, `blocked`, `unsupported`, `pending` |

---

## 7. Phase 0 Baseline Measurements

- **Python**: `3.13.17` (`pytest 9.2.0`)
- **Import timings**:
  - `core.action_loader`: `17.3 ms`
  - `core.plugin_loader`: `30.2 ms`
  - `core.prompt_builder`: `225.3 ms`
- **Tool declarations**: `16` declarations, `6,392` chars JSON payload.
- **Test suite**: `pytest -q --tb=no` (run in background; see Phase 0 response for final count).
