# 01 — Architecture, Threading, and Session Lifecycle

This document explains how JARVIS boots, how threads and event loops are isolated, how the `core/domain/` layer defines system-wide contracts, and how a live session connects, resumes, and recovers from errors.

---

## 1. Application Entrypoint (`main.py`)

`main.py` acts as the **composition root** for JARVIS:

1. **Runtime Environment Setup (`core/runtime_env.py`)**:
   - `ensure_windows_subprocess_patch()` and `ensure_utf8_console()` configure Windows subprocess handling and UTF-8 stdio encoding.
2. **Platform Hook Registration (`core/platform_hooks.py`)**:
   - `main.py` registers 10 runtime hooks at startup so `core/` modules can invoke `actions/` without circular imports:
     - `capture_screen`, `set_screen_glow_callback`
     - `get_system_status`, `SystemMonitor`
     - `ProactiveEngine`
     - `add_monitor`, `remove_monitor`, `list_monitors`, `monitor_check_all`
     - `fetch_news_sync`
   - Later, once `JarvisLive` is instantiated, `request_session_reconnect` and `speak` are also registered as hooks.
3. **Crash Recovery**:
   - Calls `plugins._focus_mode.restore_crash_state()` to clean up any leftover hosts-file blocks or DNS overrides if a previous process crashed while Focus Mode was active.
4. **UI & Worker Thread Launch**:
   - Instantiates `JarvisUI("face.png")` on the **main thread** (creating the single `QApplication` and `MainWindow`).
   - Spawns a daemon thread `jarvis-voice-worker` that:
     1. Blocks on `ui.wait_for_api_key()` until a valid Gemini API key (or configured local engine) is available.
     2. Starts a background thread `jarvis-startup-gmail-check` (`plugins/gmail_status.py`) to check Gmail via headless Ego browser automation.
     3. Instantiates `JarvisLive(ui)` and enters `asyncio.run(jarvis.run())`.
   - The main thread enters `ui.root.mainloop()` (`QApplication.exec()`), which runs until the window closes, setting `ui._is_closed = True`.

---

## 2. Threading & Concurrency Model

JARVIS enforces strict thread boundaries (`AGENTS.md`, `docs/concurrency.md`, `docs/adr/0006-concurrency-and-qt-boundaries.md`):

| Thread / Executor | Owner | Responsibilities | Strict Rules |
|---|---|---|---|
| **Qt Main Thread** | `ui.py` / `gui/` | Owns `QApplication`, `MainWindow`, `HoloAvatar` painting, overlays, and `ConfirmBanner`. | Never performs blocking I/O or network calls. |
| **Voice Asyncio Thread** (`jarvis-voice-worker`) | `core/live_session.py` | Single `asyncio` event loop running `JarvisLive.run()` and its `TaskGroup` coroutines (`_send_realtime`, `_listen_audio`, `_receive_audio`, `_play_audio`, monitors). | Never touches Qt widgets directly; offloads blocking work to executors. |
| **Audio Callback Threads** | `sounddevice` | Captures 16 kHz PCM mic frames and plays 24 kHz PCM speaker frames. | Never touches Qt or `asyncio` directly; communicates only via thread-safe queues (`call_soon_threadsafe` / `queue.Queue`). |
| **Worker / Executor Threads** | `ToolDispatcher`, `actions/`, `plugins/` | Executes tool handlers, file I/O, UIA, Playwright/CDP, and one-shot `gemini` calls. | Never creates or touches `PyQt6.QtWidgets` or `PyQt6.QtGui`. Updates UI only via `player` (`JarvisUI`) methods or `UIEventBus`. |
| **Daemon Subsystem Threads** | `WakeWordDetector`, `RoutineEngine`, `WatcherManager`, `dashboard/server.py` | Runs offline wake-word inference, 1s routine polling, WinRT/watchdog listeners, and FastAPI/Uvicorn HTTPS server. | Communicates back to `JarvisLive` via `asyncio.run_coroutine_threadsafe` or thread-safe callbacks. |

---

## 3. Domain Core (`core/domain/`)

`core/domain/` is a **stdlib-only** package (enforced by `tests/test_domain_boundaries.py`) with zero Qt, network, or OS imports:

- **`core/domain/result.py`** (re-exported by `core/outcome.py`):
  - Defines `ActionStatus` / `ActionResult` statuses: `pending`, `started`, `done`, `failed`, `unverified`, `needs_confirmation` (alias `ask`), `unsupported`, `blocked`.
  - Provides `normalize_legacy_return()` to wrap legacy `str`/`dict` tool returns into `ActionResult` when `LEGACY_RETURN_MODE == "compat"`.
- **`core/domain/llm.py`**:
  - Defines `ImageInput`, `LLMRequest`, `LLMResponse`, and protocols `LLMClient` and `VisionService`.
- **`core/domain/engine.py`**:
  - Defines `Capabilities` (describing whether an engine supports `vision`, `tools`, `tool_format`, `max_tools`, `audio_out`, `barge_in`, `non_blocking`, `resumption`), the `Engine` protocol (`connect`, `send_*`, `receive`, `close`), and the `SessionState` enum & transition table:
    - States: `IDLE`, `LISTENING`, `THINKING`, `ACTING`, `VERIFYING`, `SPEAKING`, `SLEEPING`, `ERROR`.
    - `JarvisLive.set_session_state()` validates transitions via `transition_state(prev, target)` and publishes `"session.state"` events to `EventBus`.
- **`core/domain/events.py`**:
  - Provides `EventBus` with bounded drop-oldest telemetry queues and lossless lifecycle events.

---

## 4. `JarvisLive` Session Lifecycle & Resumption

Inside `core/live_session.py`, `JarvisLive` inherits from three mixins:
- `LiveAudioMixin` (`core/session_audio.py`)
- `LiveMonitorsMixin` (`core/session_monitors.py`)
- `LiveVoiceMixin` (`core/session_voice.py`)

### Connection & TaskGroup
Inside `JarvisLive.run()`, an outer `while True` loop manages connection attempts and reconnects:
1. Determines whether to use **Gemini Live** (`_engine_mode() != "pipeline"`) or the **Local PipelineEngine** (`providers/engine_pipeline.py`).
2. Connects the session and enters an `asyncio.TaskGroup` running concurrent tasks:
   - `_watch_reconnect()`: Listens for `self._reconnect_event` (e.g., voice change, audio device change, engine switch).
   - `_watch_stall()`: Monitors `self._rx_deadline` (45s limit) if a turn was sent and the server has not responded.
   - `_send_realtime()` & `_listen_audio()`: Mic capture and streaming.
   - `_receive_audio()` & `_play_audio()`: Server response handling, tool dispatch, and speaker playback.
   - `_run_system_monitor()`, `_run_background_monitor()`, `_run_reminder_monitor()`, `_run_proactive_mode()`, `_run_sleep_watch()`.
   - `_relay_phone_audio()` (if `dashboard/server.py` is active).
3. On first connection (`not self._briefing_sent`), triggers `_send_startup_briefing()`.

### Session Resumption (RAM-Only)
- Gemini Live issues a `session_resumption` handle every few seconds.
- `JarvisLive` stores `self._resume_handle` **in RAM only** (never on disk).
- **Why RAM-only?** A dropped packet, voice change, or mic swap seamlessly restores the conversation without losing context. However, a fresh process launch starts clean so `_save_session_summary()` can run at shutdown and feed the next day's morning briefing.
- If the server rejects a stale resumption handle (`INVALID_ARGUMENT` / `NOT_FOUND`), `JarvisLive` clears `self._resume_handle = None` and immediately reconnects cleanly.

### Automatic Ladder & Local Fallback
- If Gemini Live fails with a quota or availability error, `_gemini.note_live_failure()` steps down `LIVE_MODELS` (`models/gemini-3.1-flash-live-preview` → fallback).
- If **all** Gemini Live models are exhausted (`RESOURCE_EXHAUSTED` / `429`), `JarvisLive` automatically configures and switches to the **Local Engine** (`ENGINE_LOCAL`, Ollama/Whisper), announces the fallback via `_pending_fallback_speech`, and keeps the assistant running.
- If preview API knobs (`_tuned_live` or `_enhanced_live` proactive audio) are rejected with `INVALID_ARGUMENT`, `JarvisLive` disables those flags and reconnects gracefully.
