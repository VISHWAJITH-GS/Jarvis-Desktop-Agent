# Voice and Audio Pipeline

## Overview

JARVIS captures 16 kHz mono `int16` audio for wake-word detection (`core/wake_word.py`) and live voice sessions (`core/session_audio.py`), and plays 24 kHz mono `int16` responses through `core/audio_manager.py`.

## Bluetooth routing policy

Opening an input stream (or even probing a test input stream) on a Bluetooth headset microphone forces Windows/macOS/Linux to switch the Bluetooth device from high-quality **A2DP stereo** to **HFP/HSP mono (hands-free)**, degrading playback quality for JARVIS and background media.

To prevent this:

1. **Bluetooth detection (`core/audio_devices.py`)**
   - `is_bluetooth(device)` / `is_bluetooth_device(name)` inspects OS endpoint metadata (Windows CoreAudio `BTHENUM` / `BTHHFENUM` / `BTHLE`, macOS `system_profiler SPAudioDataType`, Linux `pactl` `bluez_*` sources) with a short TTL cache, falling back to safe name heuristics (`Hands-Free`, `Headset`, `Bluetooth`, `AirPods`, `Buds`, `WH-`, `WF-`) while excluding USB/wired peripherals.
   - `find_builtin_mic()` / `find_builtin_microphone()` locates the laptop's internal microphone array and skips virtual and Bluetooth endpoints.

2. **No probing of Bluetooth inputs**
   - `_usable()` and `get_device_capabilities()` never open a test `InputStream` on Bluetooth input endpoints. Bluetooth inputs are marked `available, unverified` (`verified: False`).

3. **Policy resolution (`resolve_input_device(config, devices)`)**
   - Controlled by `audio.bt_mic_policy` (`auto` default, `always_builtin`, `follow_selection`) and `audio.input_device_explicit` in `memory/config_manager.py`.
   - In `auto` mode:
     - If `audio.input_device_explicit` is `True` and the user explicitly selected a Bluetooth mic in `AudioDeviceOverlay`, it is used in hands-free mode with a quality-drop warning.
     - Otherwise, if a Bluetooth output is active or the default/selected input is Bluetooth, JARVIS forces the built-in microphone so the Bluetooth output remains in A2DP stereo.
     - If no built-in microphone exists, JARVIS falls back to the Bluetooth microphone and emits a quality-drop warning.

4. **Hot-swap & A2DP restoration (`core/audio_manager.py`)**
   - Switching from a Bluetooth microphone back to a built-in microphone automatically closes and reopens the output stream so the OS returns from HFP to A2DP stereo.
   - Device-change polling (`_poll_device_changes_once`) detects Bluetooth connect/disconnect and default-device changes and triggers reconnects cleanly.
