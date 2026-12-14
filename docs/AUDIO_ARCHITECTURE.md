# JARVIS — Full-Duplex High-Fidelity Bluetooth Audio Architecture

## Overview

JARVIS uses an **independent, dual-stream audio architecture** managed by `AudioManager` (`core/audio_manager.py`) and connected to Gemini Live (`core/live_session.py`, `models/gemini-3.1-flash-live-preview`) with an application-level `"Jarvis"` activation gate (`core/activation_gate.py`).

`Laptop Built-in Mic (16 kHz Mono PCM16) → AudioManager → Gemini Live API → Activation Gate → AudioManager (Resample + Mono→Stereo) → Bluetooth A2DP Stereo (48/44.1 kHz 2ch)`

## Root Causes Fixed

1. **Mono output stream**: `AudioManager._open_output_locked` previously opened `sd.RawOutputStream(..., channels=1)` at 24 kHz. It now opens `channels=2` at native stereo rates (`48000` / `44100` Hz) when supported and converts 24 kHz mono Gemini output via `mono_to_stereo_int16()`.
2. **Silent fallback to Windows default BT mic**: `_open_input_locked` and `resolve_input_device()` previously fell back to `device=None` (OS default) or a Bluetooth mic when no built-in mic was matched. Stereo Priority now blocks Bluetooth Classic microphones even if Windows sets a Bluetooth headset as the default recording device.
3. **Stream-probe HFP trigger**: `find_supported_rate()` now inspects device metadata and skips opening `sd.InputStream` on Bluetooth input endpoints.
4. **Default routing mode**: `DEFAULT_ROUTING_MODE` is now `stereo_priority` (previously `auto_hybrid`, which switched to Bluetooth HFP during conversation).

## Routing Modes

| Mode | Behavior |
|---|---|
| `stereo_priority` *(Default)* | Built-in/non-Bluetooth mic + Bluetooth A2DP stereo output. Never opens Bluetooth Classic microphones; avoids Bluetooth HFP output endpoints. |
| `intelligent_hybrid` | Uses Bluetooth LE Audio (`BTHLE` verified in CoreAudio metadata) if supported; otherwise falls back to built-in mic + stereo output. |
| `hands_free` | Explicit selection only. Permits Bluetooth microphone capture with a reduced-quality warning. |

## Endpoint Classification (`core/audio_devices.py`)

- `classify_endpoint(name, kind)` inspects Windows CoreAudio/MMDevice properties (`BTHLE`, `BTHENUM`/`BTHHFENUM`, `USB`, `HDAUDIO`) without opening audio streams.
- `is_le_audio_endpoint(name)` returns `True` only when CoreAudio/MMDevice metadata explicitly indicates LE Audio (`BTHLE` / `LE_AUDIO`), never inferring LE Audio from Bluetooth version or channel count.
- `prefer_a2dp_output(name)` avoids Bluetooth HFP output endpoints in Stereo Priority / Intelligent Hybrid.

## Audio Core UI (`gui/window_audio.py`)

- Displays routing mode, active mic, active output, capture/playback sample rates, playback channel count, Bluetooth profile, LE Audio capability, stream health, latency, stereo protection status, and a zero-extra-stream mic level meter (`input_level` computed inside `_wrapped_callback`).
- Includes **"Test Stereo Playback"** (`AudioManager.test_stereo_playback()`), playing distinct Left (440 Hz) → Right (660 Hz) tones while mic capture remains active.

## Hardware Limitations

- Classic Bluetooth (A2DP + HFP) cannot run stereo A2DP output and HFP microphone capture simultaneously on the same headset; opening a Bluetooth Classic microphone forces Windows and the headset into mono HFP mode.
- Other Windows applications (e.g. browser calls or Discord) can still trigger HFP if they open the Bluetooth headset microphone.
