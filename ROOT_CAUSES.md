# Root Causes & Fixes

## Problem 1 — Interactive display window opens blank
- **Evidence:**
  - `gui/display_renderers.py` (`render_text`, line 581): when `payload.raw` and `payload.items` are empty, `render_text` passed `""` to `_build_prose_widget`, rendering an empty blank pane.
  - `gui/display_renderers.py` (`build_content_widget`, line 600): if a renderer raised an exception and `payload.raw` was empty, it fell back to `render_text` with empty text, again producing a blank pane.
  - `gui/window_panels.py` (`_show_content`, line 189): had no `try/except` around `sniff()` / `build_content_widget()`, so any exception in the slot left the panel blank.
  - `gui/window_panels.py` (`_show_code_job`, line 358): referenced `self._content_display.verticalScrollBar()`, which raised `AttributeError: 'MainWindow' object has no attribute '_content_display'` after `_content_display` was replaced by `_content_host`.
- **Fix:**
  - `render_text` now renders a visible `"No content received."` placeholder when text is empty.
  - `build_content_widget` renders a visible error label (`C.ERR`) when a renderer fails and `raw` is empty.
  - `_show_content` wraps rendering in `try/except`, logs the traceback, ensures `widget.setVisible(True)`, and shows an in-window error label on failure.
  - `_show_code_job` lazily creates/reuses `self._code_job_display` (`QTextEdit`) inside `self._content_host_lay`.

## Problem 2A — Task progress display: wrong results and placeholders
- **Evidence:**
  - `actions/dev_agent.py` (`_run_project`, lines 365–398): executed every `run_command` via `subprocess.run(parts)`. For static web projects (`index.html`), this raised `FileNotFoundError: [WinError 2]`. For other commands (e.g. `node`, `npm`), it did not check `shutil.which` before launching.
  - `actions/dev_agent.py` (lines 581, 1692): contained literal placeholder strings `"the coding model"` and `"Coding with the background-request models."`.
- **Fix:**
  - `_run_project` now detects `.html`/`.htm` entries (including `start index.html` / `open index.html`) and opens them via `webbrowser.open(uri)` instead of `subprocess.run`, returning an explicit `[unverified]` browser-launch message.
  - `_run_project` resolves executables via `shutil.which` before launching and returns a clear `"not installed or not on PATH"` message for missing `node`/`npm`/`npx` or other commands.
  - Replaced placeholder strings with `"gemini-2.5-flash"` / `"Coding with Gemini fallback ladder."`.

## Problem 3 — Worker-1 and Worker-2 do not execute tasks properly
- **Evidence:**
  - `core/dispatcher.py` (`dispatch_background_workflow`, line 309): called `self.queue.put_nowait(task)` directly from executor threads without `loop.call_soon_threadsafe`, which does not wake the asyncio event loop.
  - `core/dispatcher.py` (`resolve_worker_approval`, line 591; `cancel_background_task`, line 610): called `task.approval_event.set()` directly from executor threads without `call_soon_threadsafe`.
  - `core/dispatcher.py` (`_execute_task`, line 443): `await task.approval_event.wait()` had no timeout and could hang forever.
  - `core/dispatcher.py` (`GeminiPoolManager.get_client_with_index`, lines 173–181): missing worker keys fell back to `"DUMMY_KEY_FOR_TESTING"` without warning or fallback to `get_gemini_key()`.
  - `core/dispatcher.py` (`start`, line 243): returned early if `self._running` was True even if the event loop changed or worker tasks had exited.
- **Fix:**
  - Added `_enqueue_threadsafe` and `_set_event_threadsafe` using `self._loop.call_soon_threadsafe` when called from non-loop threads.
  - Added `APPROVAL_TIMEOUT_S = 60.0` with `asyncio.wait_for(...)` in `_execute_task`, transitioning to `STATE_CANCELLED` with a timeout reason.
  - Updated `GeminiPoolManager.get_client_with_index` to log a warning on missing `GEMINI_KEY_WORKER_1`/`2` and fall back to `get_gemini_key()`.
  - Updated `start()` to restart worker tasks if the loop changed or workers exited.
