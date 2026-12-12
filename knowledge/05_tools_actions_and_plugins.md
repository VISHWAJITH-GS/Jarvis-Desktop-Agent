# 05 — Tools, Actions, Plugins, and Browser Automation

This document explains how JARVIS discovers tools, dispatches and verifies them, automates desktops and browsers, and runs built-in modes and plugins.

---

## 1. Auto-Discovery & Validation (`core/action_loader.py`, `core/plugin_loader.py`)

Adding a capability to JARVIS requires dropping a single `.py` file into `actions/` or `plugins/` (files starting with `_` are skipped as helper modules).

- **Actions (`core/action_loader.py`)**:
  - Scans `actions/*.py` for a module-level `TOOL` dict (`name`, `description`, `parameters`, `handler`, plus optional `behavior`, `scheduling`, `tier`, `brief`, `permission`).
  - Uses `LazyActionHandler` so action modules are **not imported until first invoked**, keeping startup fast.
  - Validates argument types and rejects unexpected arguments (`ActionRecord.validate_parameters`).
  - Invokes handlers via signature introspection, passing `parameters` plus whichever of `player`, `speak`, `response`, `session_memory` the handler declares.
- **Plugins (`core/plugin_loader.py`)**:
  - Scans `plugins/*.py` for `PLUGIN` dict and `run(parameters, player=None, session_memory=None) -> str`.
  - Re-reads `config_manager.get_plugin_enabled(name)` dynamically on every `get_tool_declarations()` and `run()` call, so toggling a plugin in the UI takes effect immediately without restarting.
  - Plugins may also declare `PLUGIN_SETTINGS` (rendered in `PluginSettingsOverlay`) and `PLUGIN["permissions"]`.

---

## 2. Tool Dispatch Pipeline (`core/tool_dispatcher.py`)

When the model emits a function call, `ToolDispatcher.execute_tool_inner()` executes the following pipeline:

1. **Telemetry & UI**: Emits `TOOL` event to `telemetry_service`, sets HUD state to `THINKING` / `ACTING`.
2. **Central Permission Gate**: Calls `resolve_action_policy(name, args)`. If `POLICY_DENY`, blocks execution immediately and logs to the audit DB.
3. **Learning Mode Safeguard**: If `LearningManager.is_learning_active()` is `True` (and `name != "skill_learner"`), blocks tool execution so JARVIS remains purely observant during user demonstrations.
4. **Built-in Fast Paths**:
   - `save_memory` / `recall_memory`
   - `undo` (`list` or `undo_last`)
   - `screen_process`: Enforces a `4.0s` cooldown + `_vision_busy` lock, triggers `show_screen_glow(2500)`, captures screen via `platform_hooks("capture_screen")`, and queues `live._pending_vision` so the screenshot is injected into the same exchange.
   - `system_status`, `dispatch_background_workflow`, `get_worker_status`, `cancel_background_task`, `resolve_worker_approval`, `watch_contact_messages`, `watch_antigravity_task`.
5. **Executor Offloading & Guarding**:
   - Routes `ActionRegistry` and `PluginRegistry` calls through `ActionExecutionGuard.guard_and_execute` in `loop.run_in_executor(None, ...)` so blocking I/O never stalls the voice `asyncio` loop.

---

## 3. Standardized `ActionResult` Contract (`core/outcome.py`, `core/domain/result.py`)

Computer-driving tools never assume success from a shell return code. Every tool reports a typed `ActionResult` status:

| Status | Meaning & Verification Rule |
|---|---|
| `done` | Action happened and was **verified** (e.g., process table shows new app, volume read back matches target, WhatsApp driver verified recipient). |
| `unverified` | Request went out (e.g., blind keystroke) and outcome could not be read back. Never spoken as guaranteed success. |
| `failed` | Action did not happen, with explicit error reason. |
| `needs_confirmation` (`ask`) | Action parked for user confirmation; nothing executed yet. |
| `started` | Long-running background work initiated; result follows asynchronously. |
| `blocked` | Denied by permission policy or security guard. |
| `unsupported` | Capability not supported on current OS/environment (e.g., Wayland). |
| `pending` | Queued / awaiting execution. |

A compatibility shim (`normalize_legacy_return`) wraps legacy `str`/`dict` returns when `LEGACY_RETURN_MODE == "compat"`, tracked by a ratchet test (`tests/test_legacy_return_ratchet.py`).

---

## 4. Action Categories (`actions/`)

JARVIS includes 70+ action modules covering:
- **Desktop & OS Control**: `open_app.py`, `computer_control.py`, `computer_settings.py`, `windows_control.py`, `windows_uia.py` (UI Automation tree), `ui_tree_manager.py`, `takeover_desktop.py`, `computer_use_engine.py`, `visual_grounding.py`, `visual_verifier.py`, `verify_outcome.py`.
- **Files & Clipboard**: `file_controller.py`, `file_processor.py`, `clipboard_manager.py`, `page_to_file.py`, `copy_page_text_to_clipboard.py`.
- **Productivity & Comms**: `whatsapp_tools.py`, `whatsapp_gate.py`, `gmail_tools.py`, `phone_link.py`, `send_message.py`, `notification_reader.py`, `reminder.py`, `tasks.py`, `timers_stopwatch.py`, `routines.py`.
- **Media & Info**: `spotify_control.py`, `spotify_tools.py`, `media_control.py`, `video_player.py`, `youtube_video.py`, `web_search.py`, `deep_research.py`, `weather_report.py`, `flight_finder.py`.
- **Developer & Antigravity IDE**: `dev_agent.py`, `dev_tools.py`, `code_helper.py`, `leetcode_assistant.py`, `version_control.py`, `sandboxed_shell.py`, `antigravity_ide.py`, `antigravity_cdp.py`, `antigravity_files.py`, `antigravity_launcher.py`, `antigravity_review.py`, `antigravity_terminal.py`.
- **Gesture & Display**: `gesture_control.py` (using `models/gesture_recognizer.task`), `display_manager.py`, `display_window.py`.

---

## 5. Hybrid Browser Automation (`actions/browser/`)

`BrowserProviderManager` (`actions/browser/provider_manager.py`) coordinates two interchangeable browser engines (Edge is explicitly disallowed):
1. **`EgoLiteProvider` (`ego_provider.py`)**: Headless/lightweight browser automation used for background checks (e.g., `gmail_status.py`) and fast page operations.
2. **`CDPProvider` (`cdp_provider.py`)**: Chrome DevTools Protocol / Playwright driver for live, authenticated browser tabs.
- In `"auto"` mode, `BrowserProviderManager` prefers `ego` if healthy and automatically falls back to `chrome`/`cdp`.
- Paired with `actions/dom_distiller.py` (compact DOM extraction), `actions/vimium_c.py` (keyboard-hint navigation), `actions/signed_out_detector.py`, and `actions/browser_qa_agent.py`.

---

## 6. Key Plugins & Modes (`plugins/`)

- **Focus Mode (`plugins/modes.py`, `plugins/_focus_mode.py`)**:
  - Appends distraction domains (`instagram.com`, etc.) and `data/hosts_porn.txt` inside `# === BEGIN JARVIS FOCUS MODE ===` markers in the system hosts file.
  - Optionally sets Cloudflare Family DNS (`1.1.1.3` / `1.0.0.3`), detects browser DoH bypasses, politely closes distraction apps every 2.5s via `WM_CLOSE`/`SIGTERM` (protecting IDEs like VS Code, Antigravity, GitHub Desktop, and JARVIS PIDs), closes distraction browser tabs, and persists `data/focus_mode_state.json` for crash recovery.
- **English Placement Practice Mode (`plugins/modes.py`, `plugins/_english_mode.py`)**:
  - Applies an English-only prompt overlay mid-session with 6 interview scenarios (`self_intro`, `hr_round`, `project_explain`, `code_walkthrough`, `group_discussion`, `presentation`).
  - Limits feedback to `<= 2` corrections per turn (`Original`, `Polished Rewrite`, `Why`), tracks filler words, and saves flashcards to `memory/english_mistakes.json` for `player.show_quiz()`.
- **Other Plugins**: `whatsapp_automation.py`, `whatsapp_reader.py`, `email_manager.py`, `gmail_status.py`, `telegram_manager.py`, `home_assistant.py`, `mcp_client.py`, `notes_manager.py`, `productivity.py`, `weather_travel.py`, `conversation_search.py`.

---

## 7. Spotify Voice Pipeline (`actions/spotify_control.py`, `actions/_spotify_*.py`)

Spotify voice control is built across four import-light modules with strict verification and user-only confirmation:

- **Query Parsing & Candidate Scoring (`actions/_spotify_match.py`)**:
  - `parse_query()` extracts scope (`track`, `album`, `playlist`, `artist`), personal-library cues (`mine`, `"liked songs"`, `"discover weekly"`, `"daily mix N"`), `shuffle`, `queue`, and spoken variants (`live`, `remix`, `acoustic`, etc.).
  - `norm()` is multilingual-safe (NFKC, `feat`/`&`/number normalization, preserves non-Latin scripts, falls back to raw text if emptied).
  - `decide()` fetches up to 10 candidates (`market=from_token`), promotes playable editions if a candidate has `is_playable=False`, and classifies into confidence tiers:
    - `auto` (`score >= 85` and `margin >= 8`): plays immediately.
    - `ask` (`65 <= score < 85`, or close tie): parks a `PendingAction` with top candidates; user `"yes"`/`"confirm"` plays best, `"no"` or `"the second one"` selects the alternative.
    - `reject` (`score < 65` or `REGION_UNAVAILABLE`): refuses to guess and speaks a clear reason.
- **Typed Web API Client (`actions/_spotify_api.py`)**:
  - Classifies failures into `SpotifyErrorKind`: `NO_ACTIVE_DEVICE`, `REGION_UNAVAILABLE`, `PREMIUM_REQUIRED`, `AUTH_EXPIRED`, `RATE_LIMITED`, `NETWORK`, `NOT_FOUND`, `UNKNOWN`.
  - Handles `401` (OAuth token refresh + single retry), `429` (`Retry-After` bounded backoff up to ~5s then desktop-URI fallback), `404 NO_ACTIVE_DEVICE` (launch Spotify + poll `/v1/me/player/devices` up to ~8s + transfer playback), and `403 PREMIUM_REQUIRED` (desktop URI fallback with explanation).
  - **Required OAuth Scopes**: `user-read-playback-state`, `user-modify-playback-state`, `playlist-read-private`, `playlist-modify-private`, `user-library-read`.
- **Per-App Volume & Ducking (`actions/_spotify_volume.py`)**:
  - `spotify_volume` parses natural text or `{action, percent}`, preferring Windows `pycaw` per-app `ISimpleAudioVolume` (with verified readback) and falling back to Spotify Connect `volume_percent`, or `unsupported` on other platforms.
  - `SpotifyDucker` hooks into `set_speaking()` and `SessionState` transitions (controlled by `spotify_ducking` config toggle, default `True`), is idempotent and thread-safe, and skips restore if manual volume drift exceeds `5%`.
- **Permissions, Undo & Observability**:
  - Playback and volume tools are `NORMAL` (`allow`); `spotify_playlist` (`create`, `add`) is `SENSITIVE` (`confirm` by default).
  - Volume changes, shuffle toggles, and playlist additions push reversible entries to `core/undo.py`.
  - Match tier, score, and fallback tier are emitted via `telemetry_service` and recorded in `LocalTracer` with secret redaction.
