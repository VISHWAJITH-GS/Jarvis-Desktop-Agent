# JARVIS Audio Architecture

## Overview

JARVIS uses **Gemini Live API directly for continuous audio streaming**, without any local wake-word detection, Whisper model, or separate speech recognition engine:

`Laptop Mic → AudioManager → Gemini Live API → Prefix-based AI processing → AudioManager → Bluetooth A2DP Stereo`

## Technical Working Process

1. **Audio capture:** Continuously captures audio from the laptop microphone at 16 kHz, 16-bit mono PCM.
2. **Audio streaming:** Streams audio chunks directly to Gemini Live (`models/gemini-3.1-flash-live-preview`) through a persistent WebSocket session authenticated with the Google API key.
3. **Speech understanding:** Gemini handles voice activity detection, speech understanding, context, and intent recognition natively.
4. **Command filtering:** Gemini's system instructions (`core/live_session.py`) determine whether the utterance begins with `"Jarvis"`. Otherwise, it remains completely silent.
5. **Response generation:** Gemini processes valid commands, requests tool execution when necessary, and generates native audio responses.
6. **Audio playback:** Receives 24 kHz mono PCM16 audio chunks and plays them through the selected output endpoint (e.g. Bluetooth A2DP stereo headphones or laptop speakers).
7. **Continuous operation:** Microphone capture, API communication, and audio playback run concurrently (`asyncio` + `threading`), with automatic session reconnection when required.

## Audio Configuration

| Parameter            | Configuration                   |
| -------------------- | ------------------------------- |
| Input device         | Laptop microphone array         |
| Input format         | 16 kHz, mono, PCM16             |
| Output format        | 24 kHz, mono, PCM16 from Gemini |
| Bluetooth profile    | A2DP stereo                     |
| Bluetooth microphone | Never opened                    |
| AI engine            | Gemini Live API                 |
| Authentication       | Google API key                  |
| Communication        | WebSocket                       |
| Wake-word engine     | Disabled                        |
| Local Whisper        | Not required                    |
| Local VAD            | Not required                    |
| Auto-sleep           | Disabled                        |
| Prefix recognition   | Gemini system instructions      |
| Processing           | Asyncio + Threading             |

## Module Roles

| Module | Role |
|---|---|
| `core/audio_manager.py` | Independent input/output audio streams and automatic device switching. |
| `core/audio_devices.py` | Audio device enumeration and resolution. |
| `core/audio_endpoints.py` | Laptop microphone + stereo output endpoint routing. |
| `core/session_audio.py` | Continuous audio forwarding between `AudioManager` and Gemini Live. |
| `core/live_session.py` | Strict `"Jarvis"` prefix system instruction; wake-word and auto-sleep disabled. |
| `gui/window_audio.py` | **AUDIO CORE** tab with routing, device selection, voice persona, mute (`F4`), and push-to-talk (wake-word and auto-sleep controls removed). |
| `main.py` | Concurrent audio & voice session startup. |
