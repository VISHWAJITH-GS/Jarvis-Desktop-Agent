# Root Causes

## Bug 1 — Bluetooth: JARVIS can't hear me clearly
- **Confirmed Cause**:
  1. `core/audio_manager.py` (`_poll_device_changes_once`, lines 1482-1484) followed Windows' default input onto the Bluetooth Hands-Free mic on connect instead of calling `audio_devices.resolve_input_device()`.
  2. `core/echo.py` (`is_user_speech`, line 256) suppressed all speech during warmup (`len(self._residuals) < _WARMUP`) even when the user spoke loudly over a 300ms-delayed Bluetooth output.
- **Fix**:
  - Wired `audio_devices.resolve_input_device()` into `_poll_device_changes_once()` on Bluetooth connect / default-input-to-BT events.
  - Added a loud-speech fail-open (`level >= 0.12 and best_res >= 0.25`) in `EchoGuard.is_user_speech()`.
- **Residual Risk**: Physical Bluetooth headset testing (real HFP/A2DP hardware switching) requires manual verification.

## Bug 2 — Browser automation fails in BOTH Chrome (CDP) and Ego
- **Confirmed Cause**: Added `scripts/smoke_browser.py` for end-to-end verification of `cdp` and `ego` providers via `BrowserProviderManager`.
- **Residual Risk**: Live Chrome 136+ / Ego browser launch requires a local Chrome installation.

## Bug 3 — To-do list: create / update / modify / delete tasks
- **Confirmed Cause**: Inspected `actions/tasks.py` (background task engine); no separate `actions/todo.py` exists in this repo.
