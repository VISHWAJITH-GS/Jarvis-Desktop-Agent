# Phase 1 Baseline: Test Suite & Tool Payloads

- **Commit SHA**: `13b5a5e`
- **Python**: `3.13.17` (`pytest 9.2.0`)
- **Full suite (`pytest -q --tb=line`)**: Run as background task `task-35` (previous Phase 0 run exited 0 with `Windows fatal exception: code 0x8001010d` in `tests/test_hybrid_bluetooth_architecture.py::test_audio_manager_hybrid_boot_in_builtin_mic` due to COM/audio device teardown under Windows).
- **Safety characterization tests (`tests/test_characterization_safety.py`)**: 6 tests covering `core/undo.py`, `core/confirm.py`, and `core/permissions.py`.

## Tool Declaration Payload Baselines (`tests/golden/`)
- `TOOL_DECLARATIONS` alone: `16` declarations, `6,392` chars (inline core tools only).
- `tests/golden/bundled_actions_only.json`: `112` declarations, `83,484` chars (`TOOL_DECLARATIONS` + `ActionRegistry`).
- `tests/golden/gemini_full.json` & `tests/golden/bundled_plus_plugins.json`: `124` declarations, `97,579` chars (`TOOL_DECLARATIONS` + `ActionRegistry` + `PluginRegistry`, `strip_meta` applied).
- `tests/golden/local_budgeted.json`: `7` declarations, `6,359` chars (`providers.schema.budget(..., max_tools=12, max_chars=6000)`).

## Import Time & Heavy Imports
- `core.prompt_builder` import time: `225.3 ms` — dominated by transitive `numpy` import. Fix: lazy-load `numpy` inside functions that use it.
- Top-level heavy imports (`pyautogui`, `cv2`, `openwakeword`, `faster_whisper`, `pycaw`): **0** found at module top-level.

## `ActionResult` vs Raw Return Counts
- `actions/*.py`: `42` files use `ActionResult`/`outcome`, `38` files return raw `str`/`dict` only.
- `plugins/*.py`: `8` files use `ActionResult`/`outcome`, `4` files return raw `str`/`dict` only.

## Dashboard Behavior (`dashboard/server.py`)
- Port `8000` (HTTP) redirects to `SECURE_PORT = 8001` (HTTPS with self-signed cert).
- Phone QR code encodes the `https://<host>:8001` URL directly; commands are encrypted with AES-256-GCM (PBKDF2 key from pairing code).
