# Current State of JARVIS (Mark-LVI)

**Audit Date:** 2026-12-20  
**Repository:** `d:\Projects\JARVIS` (commit `e891ecb`, dirty worktree: `M memory/tool_manifest.json`)  
**Environment:** Windows, Python `3.13.17` (`.venv` has Python `3.12.14` without `pytest`)

---

## 1. Executive Summary

JARVIS (Mark-LVI) is a Windows-first, voice-driven desktop AI assistant built on the Google Gemini Live API (`core/live_session.py`) with a local/third-party STT-LLM-TTS fallback pipeline (`providers/engine_pipeline.py`), a PyQt6 holographic HUD (`gui/`), and 96 auto-discovered tools (`89` in `actions/`, `7` in `plugins/`). **Maturity level: Beta (active heavy-churn prototype-to-daily-driver transition)** — core voice interaction, LLM routing, and safety primitives work in isolation, but recent refactors left broken tests, stale documentation, and architectural boundary regressions.

### 5 Strongest Areas
1. **LLM Quota & Fallback Engineering (`core/gemini.py`, `core/key_pool.py`)**: Throwaway Live-session lead rungs, 9-rung model ladders, per-`(key, model, pool)` exponential cooldowns, and automatic fallback to `PipelineEngine` keep one-shot calls resilient under free-tier quota limits.
2. **Audio & Voice Pipeline (`core/audio_manager.py`, `core/session_audio.py`, `core/echo.py`)**: Clean 16 kHz/24 kHz resampling, hot-swappable PortAudio device management, 8-band spectral echo subtraction, and sub-stepped 20 ms viseme lip-sync (`core/avatar.py`, `core/viseme.py`).
3. **User-Only Confirmation & Undo (`core/confirm.py`, `core/confirm_gate.py`, `core/undo.py`)**: Deterministic pre-LLM multilingual confirmation interception, dual confirmation (voice + HUD click) for `HIGH` tier actions, and a 10-deep thread-safe undo stack.
4. **Memory & Retrieval (`memory/memory_manager.py`, `memory/fts_store.py`, `memory/session_store.py`)**: Two-tier JSON + SQLite WAL/FTS5 store with BM25+RRF fusion, fact versioning (`superseded_by`), secret redaction, and prompt-injection quarantine.
5. **Lazy Tool Discovery (`core/action_loader.py`, `core/plugin_loader.py`, `memory/tool_manifest.json`)**: Manifest-cached discovery loads 89 actions in ~10 ms and 7 plugins in ~5–19 ms without importing heavy action modules at startup.

### 5 Weakest Areas
1. **Test Suite & Static Hygiene**: `pytest` fails collection on **16 of 128** test files due to deleted/moved modules (`core.skill_learning`, `plugins._whatsapp_web`, `ui.SlideDownAlert`); runnable `test_a*`–`test_j*` batches show **28 failures** across **457 tests**, and `ruff` reports **604** lint errors.
2. **Severe Documentation & Manifest Drift**: `docs/ACTIONS_AND_CONFIRMATION_LEVELS.md` lists **125** tools, **30 of which do not exist** in code, while `knowledge/` documents deleted modules (`core/skill_learning/`, `ui.py`, `plugins/modes.py`).
3. **Layering & Boundary Erosion**: `tests/test_import_boundaries.py` fails on **16** forbidden `core/` → `actions/`/`gui/` imports, and `tests/test_gemini_isolation.py` fails because `core/key_pool.py` imports `google.genai` directly.
4. **Split Permission Policies & Unredacted Tool Logs**: `core/permissions.py` (2,397 LOC) and `core/permissions_policy.py` enforce different policy tables, `SmallAgentRunner` has a broken `PluginRegistry` method call (`has_plugin`/`execute` vs `has`/`run`), and `core/tool_dispatcher.py` logs raw `args`/`result` to stdout without `redact_secret()`.
5. **File System & Explorer Fragility**: Hardcoded `Path.home()` folders miss Windows Known Folder / OneDrive redirection, `find_files` uses a live `os.walk` with silent 1,500-dir/4s cutoffs, and `get_largest_files` runs an unpruned `rglob("*")`.

### Single Biggest Risk
**Silent safety/regression drift caused by split enforcement paths and broken CI gates.** With 16 test files unable to collect, 28+ failing tests (including architectural boundary and golden-payload tests), and two separate permission engines (`core/permissions.py` vs `core/permissions_policy.py`), regressions in tool gating, plugin dispatch (`core/agents/runner.py:124-142`), and secret redaction (`core/tool_dispatcher.py:55`) can land undetected.

---

## 2. Subsystem Status Table

This table summarizes the implementation status, code evidence, known issues, test coverage, and OS support across all 24 JARVIS subsystems.

| Subsystem | Status | Evidence | Known Issues | Test Coverage | Platform Support |
|---|---|---|---|---|---|
| **Startup / Lifecycle** | **Working** | `main.py:12-104`, `core/runtime_env.py`, `core/platform_hooks.py` | Eager `psutil`/`QtMultimedia`/`pynvml` imports in `gui/base.py`, `gui/window.py:424` | Partial (`test_architecture_repair.py` broken; `runtime_env`, `platform_support` untested) | Windows, macOS, Linux |
| **Voice & Audio** | **Working** | `core/audio_manager.py`, `core/session_audio.py:55-707`, `core/audio_devices.py` | `test_08_selected_device_unavailable_during_init` fails; COM teardown crash `0x8001010d` under full-suite Windows runs (`docs/baseline/tests.md`) | Partial (`test_audio_routing.py`, `test_audio_manager_comprehensive.py`) | Windows (full), macOS/Linux (PortAudio) |
| **Wake Word** | **Partial** | `core/wake_word.py`, `core/live_session.py:211-213` | Disabled by default (`_wake_enabled=False`); `test_wake_word_defaults_and_matching` fails; requires optional `openwakeword` | Partial (`test_global_voice_controls.py`, `test_activation_gate.py` 3 failures) | Windows, macOS, Linux |
| **Echo Guard** | **Partial** | `core/echo.py`, `core/session_audio.py:114-129` | Tail suppression works; mid-speech voice barge-in is intentionally commented out (`core/session_audio.py:114-129`) | Partial (`test_echo_guard.py` — in `test_a..test_h` run) | Windows, macOS, Linux |
| **Gemini Live Session** | **Working** | `core/live_session.py:456-990`, `core/activation_gate.py` | Synchronous `_resolve_engine_caps()`/`_build_config()` on asyncio loop (`:731-732`); `TurnActivationGate` has 3 failing tests | Partial (`test_activation_gate.py`, `test_gemini_isolation.py` failing) | Windows, macOS, Linux |
| **Local Pipeline Engine** | **Working** | `providers/engine_pipeline.py`, `providers/schema.py` | `test_golden_local_budgeted` fails; limited by `max_tools`/`max_tool_chars` budgets | Partial (`test_golden_payloads.py` failing) | Windows, macOS, Linux |
| **LLM Routing / Ladders** | **Working** | `core/gemini.py:160-207`, `core/router.py`, `core/key_pool.py` | `core/key_pool.py` violates `google.genai` import isolation (`test_gemini_isolation.py` fails) | Partial (`test_dispatcher.py`, `test_gemini_isolation.py`) | Windows, macOS, Linux |
| **Providers** | **Partial** | `providers/` (11 files, 4,618 LOC): `stt_whisper.py`, `tts_piper.py`, `llm_openai.py`, `tts_elevenlabs.py` | `providers/tts_elevenlabs.py` appears unreferenced/dead (`0` callers); `tts_elevenlabs` untested | Partial (9/10 modules mentioned; `tts_elevenlabs` untested) | Windows, macOS, Linux |
| **HUD / GUI** | **Partial** | `ui/__init__.py`, `gui/facade.py`, `gui/window.py` (1,543 LOC), `gui/hud.py` (1,608 LOC) | 7 bare `pass` stubs (`gui/facade.py:65`, `gui/hud.py:433`, `gui/window_controls.py:967-977`); `open_confirmation_tiers`/`open_permissions_drawer` use `QTimer.singleShot` (`gui/facade.py:187-201`); `test_memory_actions_minimizes_to_left_dock` & `test_table_payload_renders_visible_rows` fail | Partial (16/24 `gui/` modules mentioned; 2 collection-broken UI tests) | Windows, macOS, Linux |
| **Avatar & Lip-Sync** | **Working** | `core/avatar.py`, `core/avatar_mesh.py`, `core/viseme.py`, `core/face_model.obj` | Imports `PyQt6.QtCore`/`QtGui` inside `core/avatar.py:33-34` | **No tests** (`avatar`, `avatar_mesh`, `viseme` untested) | Windows, macOS, Linux |
| **Phone Dashboard** | **Working** | `dashboard/server.py` (1,679 LOC), `dashboard/static/` | TLS **disabled by default** (serves plain HTTP `:8000` unless `dashboard_https: true`); `crypto.subtle` encryption unavailable over HTTP | Partial (`dashboard/server.py` covered in `test_dashboard*`) | Windows, macOS, Linux |
| **Tool Dispatch** | **Working** | `core/tool_dispatcher.py`, `core/action_loader.py`, `core/outcome.py` | Prints raw `args`/`result` to stdout without secret redaction (`core/tool_dispatcher.py:55,442,469`) | Partial (`test_dispatcher.py`, `test_golden_payloads.py` failing) | Windows, macOS, Linux |
| **Desktop Control (UIA)** | **Working** | `actions/windows_uia.py` (1,712 LOC), `actions/windows_control.py` (1,517 LOC), `actions/computer_control.py` | Windows-only UIA; `file_controller`/`windows_uia` Explorer fragility on virtualized views; Wayland input/focus unsupported | Partial (`test_desktop_and_browser_qa.py`) | Windows (full), macOS (perms), Linux (X11 only) |
| **Browser Automation** | **Partial** | `actions/browser_control.py`, `actions/browser/`, `actions/browser_session.py`, `actions/dom_distiller.py` | 4 failures in `test_hybrid_browser.py` (`test_05`, `test_15`, `test_16`, `test_19`); `test_repo_wide_guard_no_direct_webbrowser...` fails | Partial (`test_cdp_browser_engine.py`, `test_hybrid_browser.py`, `test_ego_space.py`) | Windows, macOS, Linux |
| **Memory (JSON + FTS5)** | **Working** | `memory/memory_manager.py`, `memory/fts_store.py`, `memory/session_store.py` | `test_sqlite_stores.py` broken at collection; 15 stale test/reminder `.py` files in `memory/reminders/` | Partial (`memory/` modules covered; `test_sqlite_stores.py` broken) | Windows, macOS, Linux |
| **Permissions / Confirmation** | **Partial** | `core/permissions.py` (2,397 LOC), `core/permissions_policy.py`, `core/risk_tiers.py`, `core/confirm.py` (1,375 LOC) | Split policy logic (`permissions.py` vs `permissions_policy.py`); `test_ui_confirm_banner_request_and_resolve` & `test_medium_tier_voice_cancellation` fail | Partial (`test_dual_confirmation.py`, `test_autonomous_agent_execution.py`; `test_safety_logic_comprehensive.py` broken) | Windows, macOS, Linux |
| **Undo** | **Working** | `core/undo.py` (`MAX_DEPTH=10`, `push_undo`, `undo_last`) | In-memory stack only (lost on restart); `write_file` snapshots capped at 1 MB; Windows-only trash restore | Partial (`test_characterization_safety.py`) | Windows (trash restore), macOS/Linux (partial) |
| **Routines** | **Working** | `core/routines/engine.py`, `actions/routines.py`, `memory/routines.db` | 1.0s `time.sleep` polling thread; legacy `.py` scripts still sitting in `memory/reminders/` | Partial (`test_routines*` in `test_k..test_z` not completed) | Windows, macOS, Linux |
| **Watchers** | **Partial** | `core/watchers.py` (`ContactWatcher`, `AntigravityWatcher`) | 1.2s (`wpndatabase.db`/UIA) and 1.8s polling fallbacks; WinRT toast listener is Windows-only | Partial (`test_dispatcher.py` watcher tests pass) | Windows (full), macOS/Linux (no WinRT) |
| **Background Workflow Dispatcher** | **Working** | `core/dispatcher.py`, `actions/workflow_dispatcher.py` | 0.5s queue poll + 1.0s approval poll; 3-key pool depends on user configuring worker keys | Partial (`test_dispatcher.py`, `test_dispatcher_workers.py` pass) | Windows, macOS, Linux |
| **TOML Agents** | **Broken** | `agents/specs/*.toml` (7 files), `core/agents/spec.py`, `core/agents/runner.py` | **Bug** in `core/agents/runner.py:124-142`: calls `preg.has_plugin()`/`preg.execute()` on `PluginRegistry`, which only has `has()`/`run()` — plugin calls fail; `agents/skillrack/__pycache__` is orphaned | Partial (`test_agents*` in `test_k..test_z` not completed) | Windows, macOS, Linux |
| **Skill Learning** | **Broken** | `skills/manifest.json` + stale `skills/*.json` | **`core/skill_learning/` and `core/skill_learner.py` do not exist**, breaking 3 test files at collection (`test_learning_memory.py`, `test_safety_logic_comprehensive.py`, `test_sqlite_stores.py`); `skills/` cluttered with test JSONs | Broken (3 test files fail collection) | Unknown |
| **Plugins** | **Working** | `core/plugin_loader.py`, `plugins/` (7 active plugins) | 6 WhatsApp plugin test files fail collection (`_whatsapp_web`, `_whatsapp_core`, `_whatsapp_ego`, `whatsapp_reader` removed in favor of `whatsapp_mcp.py`); `issue_todo` & `tech_news_display` untested | Partial (7/7 active plugins load; 6 WhatsApp tests broken) | Windows, macOS, Linux |
| **Observability** | **Working** | `services/tracing/tracer.py`, `services/tracing/benchmark_gate.py`, `core/telemetry_service.py`, `actions/tool_metrics.py` | `services/` has 0 direct unit tests; `tool_dispatcher.py` emits unredacted `str(args)[:50]` to `EventBus` | **No tests** for `services/` and `actions/tool_metrics.py` | Windows, macOS, Linux |

---

## 3. Architecture as Actually Implemented

JARVIS runs a **4-tier threading model** rooted in `main.py`, with a clean stdlib-only `core/domain/` layer, but several cross-layer imports in `core/` and `actions/` violate the documented one-directional architecture (`UI -> Runtime -> Services -> Adapters -> Domain`).

### Threading & Event-Loop Model
1. **Qt Main Thread** (`main.py:75-104`, `gui/facade.py:88-96`): Owns `QApplication`, `MainWindow`, `HoloAvatar` painting, overlays, and `ConfirmBanner`.
2. **Voice Asyncio Thread (`jarvis-voice-worker`)** (`main.py:78-100`, `core/live_session.py:696-858`): Single `asyncio.run(jarvis.run())` event loop running an `asyncio.TaskGroup` (`_watch_reconnect`, `_watch_stall`, `_send_realtime`, `_listen_audio`, `_receive_audio`, `_play_audio`, and 4 monitor coroutines + optional phone audio/command relays).
3. **Worker / Executor Threads** (`core/tool_dispatcher.py:373-400`): Tool calls offload to the default `ThreadPoolExecutor` via `loop.run_in_executor(None, ...)`.
4. **Dedicated Daemon & Real-Time Threads**:
   - PortAudio capture/playback callbacks (`core/session_audio.py:79-158`) push frames via `loop.call_soon_threadsafe(...)` and GIL-atomic float stores.
   - `WakeWordDetector` (`core/wake_word.py:296-315`), `TelemetryWorker(QThread)` (`core/telemetry_service.py:229-260`), `RoutineEngine` (`core/routines/engine.py:38`), `WatcherManager` (`core/watchers.py`), `BackgroundWorkflowDispatcher` (`core/dispatcher.py`), and `DashboardServer` (`dashboard/server.py`, FastAPI/Uvicorn on demand).

### Module Dependency & Invariant Violations

| Invariant | Status | Violations (File, Line, Severity) |
|---|---|---|
| **Stdlib-only `core/domain/`** | **PASS** | 0 violations. `core/domain/` (`briefing.py`, `display.py`, `engine.py`, `events.py`, `llm.py`, `result.py`) uses only Python stdlib + intra-package imports. |
| **User-only confirmation** | **PASS** | 0 bypasses found. `core/confirm.py`, `core/confirm_gate.py`, and `core/task_approval.py:70-76` enforce human voice/UI resolution. |
| **Qt-only-on-main-thread** | **PARTIAL (3 violations)** | 1. **[High]** `gui/facade.py:187-201`: `JarvisUI.open_confirmation_tiers` and `open_permissions_drawer` use `QTimer.singleShot(0, ...)` instead of `pyqtSignal`, which fails when called from worker threads.<br>2. **[Medium]** `core/telemetry_service.py:26, 54, 229`: Imports `PyQt6.QtCore` and defines `TelemetryWorker(QThread)` inside `core/`.<br>3. **[Low]** `core/avatar.py:33-34`: Imports `PyQt6.QtCore` and `PyQt6.QtGui` inside `core/` (painted on main thread by `gui/hud.py`). |
| **One-directional layering** | **FAIL (18 violations)** | `actions/` → `gui/`: **[Medium]** `actions/display_window.py:118`, `actions/jarvis_control.py:21` (`from gui import display_registry`).<br>`core/` → `gui/`/`actions/`/`plugins/` (**16 violations** confirmed by `test_import_boundaries.py`):<br>- **[Medium]** `core/session_monitors.py:175` (`gui.email_list`), `:88,106,143,155,213` (`plugins.*`), `:148,184,389,400` (`actions.*`)<br>- **[Medium]** `core/confirm.py:905` (`plugins.whatsapp_automation` — deleted module!)<br>- **[Medium]** `core/dispatcher.py:541` (`actions.background_browser`)<br>- **[Medium]** `core/live_session.py:1157` (`actions._spotify_volume`)<br>- **[Medium]** `core/risk_tiers.py:387,490` (`actions.whatsapp_gate`)<br>- **[Medium]** `core/tool_dispatcher.py:256,262,268,272` (`actions.gesture_control`)<br>- **[Medium]** `core/watchers.py:339` (`actions.notification_reader`)<br>- **[Medium]** `core/apps/browser_session.py:15` (`actions.browser_session`), `core/apps/verifier.py:70` (`actions.verify_outcome`) |
| **Google GenAI Isolation** | **FAIL (1 violation)** | **[Medium]** `core/key_pool.py` imports `google.genai` directly (`tests/test_gemini_isolation.py:59` fails). |
| **Lazy imports of optional features** | **MOSTLY PASS** | `providers/`, `core/wake_word.py`, and `dashboard/` are lazy. **[Low]** `gui/base.py:15,43-45,58` eagerly imports `psutil`, `QtMultimedia`, and `HoloAvatar`; `gui/window.py:424` eagerly initializes `pynvml`. |

---

## 4. Capabilities Inventory

JARVIS currently registers **96 active tools** (`89` actions + `7` plugins), down from the 125 documented in `docs/ACTIONS_AND_CONFIRMATION_LEVELS.md`.

### Implemented Capabilities

| Category | Implemented Tools (Evidence) | Reliability | Notes |
|---|---|---|---|
| **Desktop, Apps & Windows** | `open_app`, `windows_uia`, `windows_control`, `computer_control`, `computer_settings`, `computer_use`, `takeover_desktop`, `desktop_control` (`actions/desktop.py`), `clipboard_manager`, `display_window` | **Reliable** (Windows) / **Unverified** (macOS/Linux) | `takeover_desktop` / `computer_use` rely on live vision loops; Wayland unsupported. |
| **Files & Documents** | `file_controller`, `file_processor` | **Flaky** | Misses OneDrive/Known Folder redirection; `find_files` silently truncates at 1,500 dirs/4s. |
| **Browser & Web** | `browser_control`, `browser_profile`, `click_element`, `input_text`, `scroll_element`, `scroll_page`, `press_key`, `navigate_to`, `switch_tab`, `go_back`, `wait_page`, `observe_page`, `copy_page_text_to_clipboard`, `web_search`, `deep_research` | **Flaky** | Hybrid EgoLite/CDP engine; 4 tests failing in `test_hybrid_browser.py` and 1 in `test_ego_space.py`. |
| **Email, Calendar & Tasks** | `gmail_compose`, `gmail_delete`, `gmail_draft`, `gmail_manage`, `gmail_read`, `gmail_readonly`, `gmail_reply`, `gmail_search`, `gmail_send`, `google_calendar`, `google_tasks`, `email_manager` (plugin), `gmail_status` (plugin) | **Unverified** (live OAuth) / **Reliable** (unit) | Heavy overlap between `gmail_*` actions and `email_manager`/`gmail_status` plugins. |
| **Messaging & Notifications** | `whatsapp_mcp` (plugin), `notification_center` (`actions/notification_reader.py`), `watch_contact_messages`, `stop_watching_contact` | **Flaky** | Migrated from `whatsapp_web`/`whatsapp_desktop` to `whatsapp_mcp`; 6 WhatsApp test files broken. |
| **Media & Entertainment** | `spotify_control`, `spotify_like`, `spotify_now_playing`, `spotify_playlist`, `spotify_search_play`, `spotify_volume`, `media_control`, `video_player`, `youtube_video`, `show_tech_news_display` (plugin) | **Unverified** (live Spotify/YouTube) | `spotify_control` and `spotify_search_play` overlap. |
| **Developer & Code** | `code_helper`, `leetcode_assistant`, `sandboxed_shell`, `version_control`, `action_inspector`, `tool_performance_report` | **Flaky** | `test_code_typing_and_editors.py` has 4 failing tests; `test_action_inspector_unsupported_action` fails. |
| **Productivity, Notes & Memory** | `notes_manager` (plugin), `issue_todo` (plugin), `conversation_search` (plugin), `history`, `reminder`, `timers_stopwatch`, `student_briefing`, `create_routine`, `edit_routine`, `delete_routine`, `list_routines`, `configure_quiet_hours` | **Reliable** | `save_memory`, `recall_memory`, and `undo` are built-in `ToolDispatcher` paths. |
| **Autonomy, Agents & Gestures** | `start_task`, `steer_task`, `stop_task`, `task_status`, `list_tasks`, `dispatch_background_workflow`, `get_worker_status`, `cancel_background_task`, `resolve_worker_approval`, `agent_manage`, `talk_to_agent`, `exit_agent_chat`, `scheduler`, `workflow_recorder`, `enable_gesture_mode`, `disable_gesture_mode`, `enable_mouse_control`, `disable_mouse_control`, `get_gesture_status`, `watch_antigravity_task`, `stop_watching_antigravity`, `jarvis_control`, `security_privacy`, `screen_process`, `verify_outcome` | **Flaky** | `agent_manage` / `SmallAgentRunner` fails on plugin calls (`runner.py:124-142`); gesture mode requires optional `mediapipe`. |

### Documented but Missing (30 Tools in `docs/ACTIONS_AND_CONFIRMATION_LEVELS.md`)
- **IDE / Dev**: `antigravity_ide`, `antigravity_open`, `antigravity_prompt`, `antigravity_status`, `dev_agent`, `dev_tools`, `vscode_operator`
- **ChatGPT / Web**: `chatgpt_ask`, `chatgpt_continue`, `chatgpt_open_history`, `chatgpt_read_last`, `chatgpt_upload`
- **Comms / OS / Media**: `phone_link`, `send_message`, `telegram_manager`, `whatsapp_desktop`, `home_assistant`, `flight_finder`, `weather_report`, `weather_travel`, `game_updater`, `setup_browser`, `page_to_file` (only stale `.pyc` remains)
- **GenUI / Modes / Learning**: `create_interactive_display`, `update_interactive_display`, `modes`, `productivity`, `mcp_client`, `learned_skills`, `skill_learner`

---

## 5. File System and Explorer Handling (Focus Section)

JARVIS's file-system capabilities are split across `file_controller`, `windows_uia`, `open_app`, `file_processor`, and `desktop_control` (`actions/desktop.py`), using live `os.walk` scans over hardcoded `Path.home()` paths with no persistent file index or Windows Known Folder resolution.

### Tools Involved & Real Behavior
- **`file_controller` (`actions/file_controller.py:941-1034`)**:
  - **List**: `list_files(path="desktop", show_hidden=False)` (`:204-230`) runs non-recursive `target.iterdir()`, sorted, skipping `.` dotfiles (note: `file_controller()` at `:953` does not forward `show_hidden`).
  - **Find**: `find_files(name, extension, path="home", max_results=20)` (`:564-748`) runs a live `os.walk` with fuzzy scoring. `get_largest_files(path="downloads", count=10)` (`:751-777`) runs an **unpruned** `search_path.rglob("*")`.
  - **Read / Info / Manipulate**: `read_file` (`:417-434`, UTF-8, `max_chars=4000`), `get_file_info` (`:913-938`), `get_disk_usage` (`:780-809`), `create_file`/`write_file` (`:233-251, 437-473`), `create_folder` (`:254-269`), `delete_file` (`:272-299`, via `send2trash` + Windows `Shell.Application` `NameSpace(10)` `"UNDELETE"` undo), `empty_recycle_bin` (`:302-317`, `SHEmptyRecycleBinW`), `move_file`/`copy_file`/`rename_file` (`:320-414`), `organize_desktop` (`:812-910`). Has **no** "open file/folder in OS" action.
  - **Path guard**: `_is_safe_path` (`:106-112`) permits `Path.home()` and all existing Windows drive roots `A:\`–`Z:\`.
- **`windows_uia` (`actions/windows_uia.py:1336-1517`)**: `open_file_explorer_item(item_name, window=None, timeout=3.0)` attaches to `CabinetWClass` (`explorer.exe`), calls `os.startfile` if no Explorer window is open and the path exists (`:1360-1365`), otherwise searches UIA tree (`max_search_depth=6`), selects/invokes/double-clicks, and polls the window title/`"Address"` element for up to `3.0s`.
- **`open_app` (`actions/open_app.py:184-245, 503-516`)**: Launches apps, falls back to `os.startfile(app_name)` if `os.path.exists(app_name)`, or delegates to `windows_uia.open_file_explorer_item` when an Explorer window is active.
- **`file_processor` (`actions/file_processor.py:888-996`)**: Processes a single file (images via Gemini/Pillow, PDFs via `pdfplumber`/`PyPDF2` capped at 50k chars, `.docx`, `.pptx`, CSV/Excel via `pandas`, JSON/XML, `.py` execution with 30s timeout, audio/video via `pydub`/`ffmpeg`) and wraps output in `outcome.untrusted()`.
- **`desktop_control` (`actions/desktop.py:465-539`)**: Wallpaper management, desktop listing/stats, and `organize`/`clean` (skipping `.lnk`/`.url` files).
- **`page_to_file`**: **Removed** (`actions/page_to_file.py` is absent; only stale `.pyc` and dead references in `core/permissions.py:102`, `core/risk_tiers.py:217`, `core/task_approval.py:96` remain).

### Folder Resolution & OneDrive Redirection
- **No Windows Known Folders (`SHGetKnownFolderPath`) and no OneDrive redirection handling exist.**
- `actions/file_controller.py:115-185` (`_get_desktop`, `_get_downloads`, `_get_documents`, etc.) and `actions/desktop.py:44-49` hardcode `Path.home() / "<Folder>"` on Windows/macOS (only Linux checks `XDG_*_DIR`).
- **Impact**: On Windows systems with OneDrive Known Folder Move enabled (`%USERPROFILE%\OneDrive\Desktop` or `Documents`), JARVIS reads/writes the empty local `C:\Users\<user>\Desktop` instead of the user's real Desktop/Documents.

### Indexing, Search Algorithm, Ranking & Spoken Output
- **No Index**: Zero SQLite file index, Windows Search (`WSearch`), or Everything integration. All searches are live `os.walk` scans pruning `SKIP_SEARCH_DIRS` (`node_modules`, `.git`, `appdata`, `windows`, `program files`, etc., `actions/file_controller.py:476-502`).
- **Scoring (`_score_file_match`, `:512-561`)**:
  1. Substring match (`q_lower in f_lower`): `(1.0, True)`.
  2. Normalized alphanumeric match: `(0.95, True)`.
  3. Fuzzy composite: `0.60 * token_overlap + 0.40 * SequenceMatcher.ratio()` + `0.15` extension bonus (floored at `0.85` if `>=2` query tokens all overlap). Similarity threshold: `>= 0.38`.
- **Fallback & Ranking**: If `path` is `"global"`/`"all"`/`"computer"`, scans user folders + `cwd` + `home` + all `A:\`–`Z:\` drives. Otherwise falls back to Desktop/Documents/Downloads/`cwd`/`home` if 0 hits (`:667-681`). Exact hits short-circuit at `max_results` (up to 50) in **walk order** (no recency/frequency ranking); similar hits sort by score descending.
- **Ambiguity & Speech**: `file_controller` returns a newline-separated list (no interactive disambiguation) which the LLM summarizes verbally; `windows_uia.find_elements` returns `outcome.ask(...)` when multiple UIA items match.

### Performance, Failure Modes & Confirmation Tiers
- **Limits**: `find_files` caps each root at `max_dirs=1500`, `time_limit_sec=4.0` (fallback roots: `800` dirs, `2.5s`) without warning the user when truncated. `get_largest_files` has **no** dir/time cap (`rglob("*")`).
- **Failure Modes**: OneDrive redirection miss; silent truncation on deep trees; walk-order short-circuiting hiding better matches; Explorer UIA failure on scrolled/virtualized lists; `delete_file` refusing to run if `send2trash` is missing.
- **Confirmation Tiers**:

| Operation | `core/risk_tiers.py` | `core/permissions.py` | Notes |
|---|---|---|---|
| `file_controller`: `list`, `find`, `read`, `info`, `largest`, `disk_usage` | `LOW` | `IMMEDIATE` (`file:read`) | Read-only. |
| `file_controller`: `create_file`, `create_folder`, `write` | `LOW` (new) / `MEDIUM` (exists/overwrite) | `CONFIRMATION_REQUIRED` (`file:create_write`) | `permissions.py` gates all writes; `risk_tiers.py` allows new files at `LOW`. |
| `file_controller`: `move`, `copy`, `rename`, `organize_desktop` | `MEDIUM` | `CONFIRMATION_REQUIRED` (`file:move_rename`) | Uses `core.undo.push_undo`. |
| `file_controller`: `delete`, `empty_recycle_bin` | `HIGH` (protected) | `HIGH_IMPACT` (`file:delete`) | Cannot be downgraded to `LOW`. |
| `file_controller`: `format*` | `HIGH` (protected) | `FORBIDDEN` | Hard-blocked. |
| `windows_uia` / `open_app` | `LOW` | `IMMEDIATE` (`NORMAL`) | Elevated to `MEDIUM` by `whatsapp_gate` if sending. |
| `desktop_control` | `LOW` (`list`/`stats`) / `MEDIUM` (`organize`/`clean`) | `NORMAL` | Elevated to `HIGH` on `all`/`recursive`/`force`. |

### Gaps Against an Ideal Design
1. **Windows Known Folder Resolver**: Use `SHGetKnownFolderPath` (`FOLDERID_Desktop`, `Documents`, `Downloads`, `Pictures`, `Music`, `Videos`) to handle OneDrive and custom drive redirection automatically.
2. **Persistent File Index**: Background/incremental SQLite FTS5 index (or Windows Search / Everything adapter) for sub-50 ms queries instead of 4s `os.walk` scans.
3. **Recency, Frequency & Project Detection**: Rank results by `mtime`, access frequency, and active workspace/git-root proximity rather than filesystem walk order.
4. **Structured Query Parsing & Learned Aliases**: Parse filters (`ext:pdf`, `modified:today`, `size:>10MB`) and resolve user aliases ("my resume", "notes folder").

---

## 6. Reliability and Safety Review

JARVIS has strong foundational safety primitives (dual confirmation, `<<<UNTRUSTED>>>` wrapping, FTS5 quarantine, and secret redaction), but enforcement is fragmented between two permission modules and weakened by stdout logging and a broken agent-plugin bridge.

- **Permission Enforcement Split**: Live `ToolDispatcher` → `ActionRegistry`/`PluginRegistry` routes through `ActionExecutionGuard.guard_and_execute()` (`core/permissions.py:2016-2257`, default `POLICY_ASK`), whereas `SmallAgentRunner` (`core/agents/runner.py:341`) calls `core/permissions_policy.py:72-98` (`evaluate_policy`, default-deny) and auto-approves `RiskTier.MEDIUM` tools if listed in `spec.allowed_tools` (`:357-363`). `requires_confirmation()` (`core/permissions.py:2286-2341`) also allows `TRUST_LEVEL_TRUSTED`/`BALANCED` to skip confirmation on `CONFIRMATION_REQUIRED` when `sub_act` is omitted.
- **Confirmation Gate Coverage**: `HIGH` tier actions require voice + HUD click (`ConfirmationManager.request_action`, `core/confirm.py:625-629`) and fail closed if the HUD is unavailable. Built-in `ToolDispatcher` fast paths (`save_memory`, `recall_memory`, `undo`, `screen_process`, `dispatch_background_workflow`, `shutdown_jarvis`, etc.) run before `ActionRegistry` (`core/tool_dispatcher.py:86-370`); `shutdown_jarvis` explicitly calls `confirm_gate.request_action` (`:347-354`).
- **Prompt-Injection Defense**: `outcome.untrusted()` (`core/outcome.py:442-484`) wraps web, email, notification, shell, and file-processor outputs in `<<<UNTRUSTED>>>` markers and escapes embedded tags. `core/risk_tiers.py:625-641` elevates any action carrying `<<<UNTRUSTED>>>` to `RiskTier.HIGH`. `memory/fts_store.py:12,18-19` quarantines injection phrases from FTS5 indexing.
- **Secret Redaction Coverage**: `redact_secret()` (`memory/config_manager.py:83-105`) and `KeyPool.redact()` protect `audit.db`, `session_history.db`, `fts_store.py`, `LocalTracer`, `dashboard/server.py`, and `core/gemini.py`. **Gap**: `core/tool_dispatcher.py:55,442,469` prints raw `args` and `result` to stdout and emits `str(args)[:50]` to `EventBus` unredacted.
- **Crash Recovery**: `main.py` cleans up Focus Mode crash state (note: `plugins/_focus_mode.py` no longer exists, making that recovery path stale/removed), `SessionStore` persists turns, and `SessionResumptionConfig` stores Gemini Live resumption handles in RAM only (lost on process crash).
- **Dashboard TLS & Auth (`dashboard/server.py`)**:
  - **TLS is OFF by default**: Requires `"dashboard_https": true` in `config/api_keys.json` + certs in `config/certs/` (`:884-917`). When off, serves plain HTTP on `:8000` and browser `crypto.subtle` AES-256-GCM command encryption is unavailable.
  - **Auth**: 8-char pairing key (`600s` TTL, 6-try/300s lockout), PBKDF2-HMAC-SHA256 (`200,000` rounds), in-memory 1-hour `httponly`/`samesite=strict` tokens, IP allowlisting (`_is_allowed_ip`), and WebSocket `Origin` checks. `device_sessions` from `/api/device-login` have no expiration until explicitly revoked.

---

## 7. Performance and Resource Profile

Startup stays fast for tools via `memory/tool_manifest.json` (~10 ms for 89 actions), but idle background polling threads and eager GUI/hardware imports consume baseline resources.

- **Startup & Import Costs**:
  - **Fast**: `core/action_loader.py` loads 89 actions from `memory/tool_manifest.json` in `8–11 ms` (`0` action modules imported at startup); `core/plugin_loader.py` loads 7 plugins in `4–19 ms`.
  - **Heavy / Eager**: `gui/base.py:15,43-45,58` eagerly imports `PyQt6.QtMultimedia`, `psutil`, and `HoloAvatar`; `gui/window.py:424` eagerly initializes `pynvml`; `core/prompt_builder.py` pulls `numpy` transitively (~225 ms per `docs/baseline/tests.md`).
- **Idle Polling Threads & Intervals**:
  - `dashboard_commands` relay (`core/session_monitors.py:496`): `0.5s` timeout loop.
  - `BackgroundWorkflowDispatcher` (`core/dispatcher.py:403,504`): `0.5s` queue poll, `1.0s` approval poll.
  - `RoutineEngine` (`core/routines/engine.py:38,113`): `1.0s` `time.sleep` loop.
  - `ContactWatcher` (`core/watchers.py:239,254`): `1.2s` fallback poll (`wpndatabase.db` / UIA).
  - `AntigravityWatcher` (`core/watchers.py:699,707`): `1.8s` fallback poll.
  - `_run_reminder_monitor` (`core/session_monitors.py:434`): `5.0s` asyncio sleep.
  - `_run_system_monitor` (`core/session_monitors.py:322`): `10.0s` asyncio sleep.
  - `_run_proactive_mode` (`core/session_monitors.py:438`): `60.0s` check; `_run_background_monitor` (`:360,384`): `300s` initial, `1800s` interval.
  - *(Note: `plugins/_focus_mode.py`'s 2.5s poll documented in `readme.md` is no longer present in `plugins/`.)*
- **Per-Turn Latency Stages**: Mic capture (16 kHz PortAudio) → `EchoGuard` / `TurnActivationGate` → Gemini Live WebSocket (or `PipelineEngine`: VAD → Whisper STT → LLM → Piper/SAPI TTS) → `ToolDispatcher` (`ThreadPoolExecutor`) → `ActionExecutionGuard` → 24 kHz PCM sliced into 50 ms chunks (`2400` bytes) + 200 ms playback batches + 20 ms viseme lip-sync.
- **API Quota Exposure**: `core/key_pool.py` round-robins across configured Gemini keys with per-`(key, model, pool)` exponential cooldowns (`300s` quota, `30m` unavailable, `6h` gone in `core/gemini.py`). One-shot calls lead with `LIVE` (capped at `BoundedSemaphore(3)`) to preserve the REST text quota pool.
- **Blocking Calls on Asyncio Loop**: `core/live_session.py:731-732` runs `_resolve_engine_caps()` (up to ~1s network probe) and `_build_config()` (sync file reads) synchronously on the asyncio loop before `TaskGroup`; `core/session_monitors.py:21` calls `load_memory()` synchronously on the asyncio loop.

---

## 8. Technical Debt and Risk Register (Top 20)

| ID | Description | Evidence | Impact | Effort | Suggested Fix |
|---|---|---|---|---|---|
| **TD-01** | 16 test files fail collection (`ModuleNotFoundError` / `ImportError`) | `pytest -q` (`core.skill_learning`, `plugins._whatsapp_web`, `ui.SlideDownAlert`, `core.llm_client`) | **H** | **M** | Archive or rewrite stale tests for removed modules; add CI collection check. |
| **TD-02** | 28+ failing tests in runnable `test_a*`–`test_j*` suites | `pytest` (`test_activation_gate.py`, `test_golden_payloads.py`, `test_hybrid_browser.py`, `test_code_typing_and_editors.py`, etc.) | **H** | **M** | Fix regressions in `TurnActivationGate`, `browser_control`, and update golden payloads. |
| **TD-03** | `SmallAgentRunner` calls wrong `PluginRegistry` methods (`has_plugin`/`execute` vs `has`/`run`) | `core/agents/runner.py:124-142` vs `core/plugin_loader.py:132,141` | **H** | **S** | Change to `preg.has()` and `preg.run()`, and add unit test. |
| **TD-04** | `core/tool_dispatcher.py` logs raw `args` and `result` without `redact_secret()` | `core/tool_dispatcher.py:55,442,469` | **H** | **S** | Wrap logged `args` and `result` in `redact_secret()`. |
| **TD-05** | Split permission policy engines (`permissions.py` vs `permissions_policy.py`) | `core/permissions.py:2016` vs `core/permissions_policy.py:72`, `core/agents/runner.py:341` | **H** | **L** | Consolidate onto one policy evaluator and remove duplicate tables. |
| **TD-06** | `file_controller` & `desktop` miss OneDrive / Windows Known Folder redirection | `actions/file_controller.py:115-185`, `actions/desktop.py:44-49` | **H** | **S** | Use `SHGetKnownFolderPath` on Windows for Desktop/Documents/Downloads/Pictures/Music/Videos. |
| **TD-07** | `find_files` uses slow live `os.walk` with silent cutoffs; `get_largest_files` uses unpruned `rglob("*")` | `actions/file_controller.py:604-654, 761` | **M** | **M** | Add `SKIP_SEARCH_DIRS` pruning + timeout to `get_largest_files`; report truncation; plan SQLite/Windows Search index. |
| **TD-08** | 16 forbidden `core/` → `actions/`/`gui/` imports & `core/confirm.py:905` imports deleted `whatsapp_automation` | `tests/test_import_boundaries.py`, `core/confirm.py:905`, `core/session_monitors.py` | **M** | **M** | Route via `core/platform_hooks.py` or `ActionRegistry`; delete dead `whatsapp_automation` import. |
| **TD-09** | `core/key_pool.py` violates `google.genai` import isolation | `tests/test_gemini_isolation.py:59` | **M** | **S** | Move `genai.Client` creation behind `core/gemini.py` or adapter protocol. |
| **TD-10** | God-file: `core/permissions.py` (2,397 LOC) | `core/permissions.py` | **M** | **L** | Split into registry, policy evaluator, audit logger, and guard. |
| **TD-11** | God-files in GUI (`gui/display_windows.py` 2,171 LOC, `gui/telemetry_widgets.py` 1,625, `gui/hud.py` 1,608, `gui/window.py` 1,543, `gui/overlays.py` 1,481) | `gui/` | **M** | **L** | Extract pure-data models and widget subcomponents. |
| **TD-12** | God-files in config/actions/dashboard (`memory/config_manager.py` 1,916, `actions/windows_uia.py` 1,712, `dashboard/server.py` 1,679, `plugins/_productivity.py` 1,674) | `memory/`, `actions/`, `dashboard/`, `plugins/` | **M** | **L** | Decompose into cohesive submodules (e.g., `dashboard` routes/auth/crypto). |
| **TD-13** | Dashboard TLS disabled by default (`http://:8000`) | `dashboard/server.py:884-917, 1811-1834` | **H** | **S** | Enable self-signed HTTPS by default or warn prominently in UI when plaintext HTTP is active. |
| **TD-14** | `gui/facade.py:187-201` uses `QTimer.singleShot(0, ...)` instead of `pyqtSignal` | `gui/facade.py:187-201` | **M** | **S** | Replace with `pyqtSignal` slots on `MainWindow`. |
| **TD-15** | Overlapping/duplicated tools (Gmail: 9 `gmail_*` + `email_manager` + `gmail_status`; Spotify: `spotify_control` + `spotify_search_play`; Browser/Desktop: `computer_use` + `takeover_desktop` + `computer_control`) | `actions/`, `plugins/` | **M** | **M** | Consolidate overlapping schemas to shrink Gemini tool payload and routing ambiguity. |
| **TD-16** | `LEGACY_RETURN_MODE = "compat"` shim still active in `core/permissions.py` | `core/permissions.py:32-33`, `docs/baseline/tests.md` | **M** | **M** | Migrate remaining raw `str`/`dict` tools to `ActionResult` and flip to `"strict"`. |
| **TD-17** | Untested critical modules (`core/avatar.py`, `core/viseme.py`, `core/session_monitors.py`, `actions/file_processor.py`, `services/tracing/`) | `tests/` module scan | **M** | **M** | Add unit tests for `LocalTracer`, `BenchmarkGate`, `file_processor`, and `viseme`. |
| **TD-18** | 604 `ruff` lint errors (11 `F821` undefined-name, 6 `F822` undefined-export, 166 `F401`, 249 `I001`) | `ruff check . --statistics` | **L** | **S** | Fix `F821`/`F822` bugs immediately; run `ruff check --fix` for imports/formatting. |
| **TD-19** | Stale artifacts committed/present in repo (`memory/reminders/*.py` test scripts, `skills/*unit_test*.json`, `agents/skillrack/__pycache__`, `actions/__pycache__/page_to_file*.pyc`) | `memory/reminders/`, `skills/`, `agents/skillrack/` | **L** | **S** | Clean up test artifacts and gitignore runtime `skills/*.json` / `memory/reminders/`. |
| **TD-20** | Unpinned dependencies in `requirements.txt` (`send2trash`, `python-pptx`, `pdfplumber`, `PyPDF2`, `python-docx`, `google-api-python-client`, `youtube-transcript-api`, `nvidia-ml-py`) + `requirements.lock` drift | `requirements.txt` (10 unpinned of 45 lines) | **L** | **S** | Add upper/lower bounds in `requirements.txt` matching `requirements.lock`. |

---

## 9. Documentation Drift

Existing docs lag significantly behind recent code refactors.

| Doc Claim | Actual Code Behavior | File Evidence | Which Should Change |
|---|---|---|---|
| `125` total tools (`111` Actions + `14` Plugins) | `96` discovered tools (`89` Actions + `7` Plugins); 30 doc tools missing in code; `issue_todo` missing in doc | `docs/ACTIONS_AND_CONFIRMATION_LEVELS.md:3`, `core/action_loader.py`, `core/plugin_loader.py` | **Doc** (regenerate from `tool_manifest.json` + `plugins/`) |
| `ui.py` is the main window module | `ui.py` does not exist; replaced by `ui/__init__.py` facade + `gui/` package | `AGENTS.md`, `readme.md`, `knowledge/README.md`, `pyproject.toml:55` | **Docs** (`AGENTS.md`, `readme.md`, `knowledge/`, `pyproject.toml`) |
| `core/skill_learning/` (`LearningManager`, `ObservationEngine`, etc.) implemented | `core/skill_learning/` and `core/skill_learner.py` do not exist | `knowledge/06_agents_workflows_and_learning.md:54-74`, `knowledge/05_tools_actions_and_plugins.md:29` | **Doc** (remove or mark removed/planned) |
| Focus Mode (`plugins/modes.py`, `plugins/_focus_mode.py`) & English Placement Mode | Neither file exists in `plugins/`; `main.py` crash-restore call absent | `readme.md:83-85, 108-118`, `knowledge/01_architecture_and_lifecycle.md:22` | **Doc** |
| `actions/whatsapp_tools.py`, `phone_link.py`, `send_message.py`, `page_to_file.py`, `dev_agent.py`, `antigravity_*.py` exist | None of these files exist in `actions/` (WhatsApp moved to `plugins/whatsapp_mcp.py`) | `knowledge/05_tools_actions_and_plugins.md:56-62` | **Doc** |
| Dashboard runs HTTPS on `:8001` by default | TLS disabled by default (`dashboard_https` unset → HTTP `:8000` only) | `docs/baseline/tests.md:23-24`, `dashboard/server.py:884-917` | **Doc** (or **Code** to enable HTTPS by default) |
| `docs/TYPING_DEBT.md` lists `157` mypy errors in `core/` | `mypy` on `core actions ... --explicit-package-bases` currently fails on `PyQt6/QtGui.pyi` syntax under Python 3.13 without `mypy.ini` exclusion | `docs/TYPING_DEBT.md:7`, `mypy` output | **Doc / Config** (`mypy.ini` / `pyproject.toml`) |

---

## 10. Recommended Roadmap

### Horizon 1: Next 1 Week (Quick Wins)
1. **Fix `SmallAgentRunner` plugin dispatch (`TD-03`)**: Change `preg.has_plugin()`/`preg.execute()` to `preg.has()`/`preg.run()` in `core/agents/runner.py:124-142`. *Rationale:* Unblocks all TOML agent plugin calls. *Effort:* S. *Deps:* None.
2. **Redact `ToolDispatcher` stdout/telemetry logs (`TD-04`)**: Apply `redact_secret()` in `core/tool_dispatcher.py:55,442,469`. *Rationale:* Closes active credential leak path. *Effort:* S. *Deps:* None.
3. **Fix `gui/facade.py` `QTimer.singleShot` violations (`TD-14`)**: Convert `open_confirmation_tiers` and `open_permissions_drawer` to `pyqtSignal`. *Rationale:* Prevents worker-thread UI failures. *Effort:* S. *Deps:* None.
4. **Add Windows Known Folder resolver (`TD-06`)**: Implement `SHGetKnownFolderPath` in `actions/file_controller.py` and `actions/desktop.py` for OneDrive redirection. *Rationale:* Fixes silent Desktop/Documents misses on modern Windows. *Effort:* S. *Deps:* None.
5. **Fix `F821`/`F822` lint errors & clean stale test artifacts (`TD-18`, `TD-19`)**: Remove `memory/reminders/*.py` test scripts, `skills/*unit_test*.json`, and `core/confirm.py:905` dead import. *Effort:* S. *Deps:* None.

### Horizon 2: Next 1 Month (Stabilization & Explorer Upgrade)
1. **Repair or retire the 16 broken test files & 28 failing tests (`TD-01`, `TD-02`)**: Restore green CI on `pytest` + `test_import_boundaries.py` + `test_gemini_isolation.py` (`TD-08`, `TD-09`). *Effort:* M. *Deps:* Week 1 cleanup.
2. **Enable Dashboard HTTPS by default (`TD-13`)**: Default `dashboard_https` to `true` with auto-generated cert or clear UI warning. *Effort:* S. *Deps:* None.
3. **File System & Explorer Phase 1 (`TD-07`)**: Prune `get_largest_files`, report `find_files` truncation honestly, add recency/mtime ranking and structured filter parsing (`ext:`, `modified:`). *Effort:* M. *Deps:* Week 1 Known Folder resolver.
4. **Regenerate `ACTIONS_AND_CONFIRMATION_LEVELS.md` & `knowledge/` from code**: Automate doc generation from `tool_manifest.json` + `plugins/`. *Effort:* M. *Deps:* None.

### Horizon 3: Next Quarter (Architecture & Scale)
1. **Persistent File Index & Windows Search / Everything Adapter**: Replace live `os.walk` with a SQLite FTS5 file index + Windows Search fallback for instant file lookup and project-root detection. *Effort:* L. *Deps:* Month 1 Explorer Phase 1.
2. **Consolidate Permission Engines (`TD-05`, `TD-10`)**: Unify `core/permissions.py` (2,397 LOC) and `core/permissions_policy.py`, and flip `LEGACY_RETURN_MODE` to `"strict"` (`TD-16`). *Effort:* L. *Deps:* Green test suite.
3. **Decompose God-Files & Deduplicate Overlapping Tools (`TD-11`, `TD-12`, `TD-15`)**: Split `gui/` and `dashboard/server.py`, and merge overlapping Gmail/Spotify/Desktop tools. *Effort:* L. *Deps:* Green test suite.

---

## 11. Open Questions

1. **Test Suite Scope & `test_k*`–`test_z*` Runtime**: Why did `pytest` exit early with code `0` and no summary around 58% during full-suite runs (`task-23` / `task-127`), and what are the exact pass/fail counts for `test_k*`–`test_z*`? (Requires isolating the crashing test — likely COM/PyQt teardown as noted in `docs/baseline/tests.md`.)
2. **Removed Features (`core/skill_learning/`, `plugins/modes.py`, `actions/page_to_file.py`, 30 tools)**: Were these intentionally deprecated/removed, or moved to another branch? Human confirmation is needed before deleting their 16 broken test files and doc sections.
3. **Live Hardware & OAuth Capabilities**: Mic/speaker hot-switching, EchoGuard barge-in tuning, wake-word false-positive rates, live Gmail/Calendar/Tasks OAuth, Spotify control, and WhatsApp MCP end-to-end delivery are **UNVERIFIED** statically and require live Windows desktop testing with active credentials and audio hardware.
4. **Dashboard Default Security**: Should `dashboard_https` default to `True` (requiring users to accept a self-signed cert on phone) or remain `False` for local-LAN convenience?
5. **`.venv` vs System Python**: `.venv` is Python `3.12.14` without `pytest`, whereas system Python is `3.13.17` with `pytest`/`ruff`/`mypy`. Which interpreter is the intended development target?

---

## Appendix: How This Report Was Produced

- **Date:** 2026-12-20
- **Git Commit:** `e891ecb` (worktree had `M memory/tool_manifest.json`)
- **OS & Python:** Windows, System Python `3.13.17` (`.venv` Python `3.12.14`)
- **Commands Run & Outputs Observed:**
  - `git rev-parse --short HEAD; git status -s; python --version`
  - `git log --since="60 days ago" --oneline -n 60` and churn aggregation
  - PowerShell LOC/file-count scan across `core/`, `actions/`, `plugins/`, `providers/`, `gui/`, `memory/`, `services/`, `dashboard/`, `agents/`, `ui/`, `tools/`, `tests/`, `scripts/`, `skills/`
  - `pytest -q --durations=10` → 16 collection errors (`ImportError`/`ModuleNotFoundError`)
  - `pytest --collect-only -q` (ignoring 16 broken files) → `794 tests collected in 5.99s`
  - `pytest` on `test_a*`–`test_h*` (excluding `test_architecture_repair.py`, `test_hud_clock_timer_audio.py`) → `22 failed, 381 passed, 1 warning, 20 subtests passed in 111.78s`
  - `pytest tests/test_hud_clock_timer_audio.py -v` → `4 passed in 18.52s`
  - `pytest` on `test_h*`–`test_j*` (`task-139`) → `6 failed, 44 passed, 18 subtests passed in 13.35s`
  - `pytest tests/test_gemini_isolation.py` → `1 failed, 1 passed` (`core/key_pool.py`)
  - `pytest tests/test_import_boundaries.py` → `1 failed` (16 forbidden imports in `core/`)
  - `ruff check . --statistics` → `604` errors (`249 I001`, `166 F401`, `64 F841`, `36 F541`, `18 E741`, `14 F811`, `12 E731`, `11 F821`, `9 E401`, `7 W291`, `6 F822`, `5 W293`, `4 E702`, `2 E701`, `1 E713`)
  - `mypy core actions plugins providers gui memory services dashboard --explicit-package-bases --ignore-missing-imports` → blocked by `PyQt6/QtGui.pyi` syntax error under Python 3.13
  - Python AST/discovery scripts for `TOOL`/`PLUGIN` dicts (`89` actions + `7` plugins = `96`), TODO/stub scan (`0` TODO/FIXME/HACK/XXX, `0` `NotImplementedError`, `7` bare `pass` stubs), dead-module scan (`16` unreferenced files: `15` in `memory/reminders/` + `providers/tts_elevenlabs.py`), and test-mention coverage per package.
- **Could Not Check / Timed Out:**
  - Full uninterrupted `pytest` completion for `test_k*`–`test_z*` (`task-183` timed out >120s and was cancelled; full-suite run `task-23` exited early at ~58%).
  - Live runtime behavior requiring audio hardware, webcam (`mediapipe`), Google OAuth, Spotify desktop, or WhatsApp MCP bridge.
