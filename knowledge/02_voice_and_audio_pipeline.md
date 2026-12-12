# 02 — Voice, Audio, Wake Word, and Turn Pipeline

This document details how audio enters JARVIS, how wake-word and Push-to-Talk gating work, how self-echo is cancelled, how transcripts are filtered, and how both Gemini Live and the Local Pipeline handle speech.

---

## 1. Audio Capture & Playback (`core/session_audio.py`, `core/audio_manager.py`)

### Sample Rates & Formats
- **Input (Microphone)**: `16,000 Hz` (`SEND_SAMPLE_RATE`), mono, `int16` PCM, `CHUNK_SIZE` frames.
- **Output (Speaker)**: `24,000 Hz` (`RECEIVE_SAMPLE_RATE`), mono, `int16` PCM.
- **Device Management (`core/audio_manager.py`, `core/audio_devices.py`)**:
  - Filters OS audio devices to working, verified endpoints and exposes them to the UI Audio Device Picker.
  - Guards hot-swapping devices with `audio_manager.transition_state` (`"idle"` vs transitioning), dropping frames cleanly during device switches and pushing verified latency (`output_latency`) back to `JarvisLive`.

### Audio Flow in `_listen_audio()`
Every `sounddevice` input callback checks gates in strict order:
1. **Mute / Disabled Gate**: If `voice_state.is_disabled` or `ui.muted`, return immediately.
2. **Stream Transition Gate**: If `audio_manager.transition_state != "idle"`, drop frame.
3. **Sleep / Wake-Word Gate**: If `voice_state.is_sleeping` or `not self._awake`:
   - **Zero audio leaves the machine.** Frames are routed *only* to `WakeWordDetector.feed(indata)` on its background thread.
4. **Speaking Gate**: While `self._is_speaking` is `True`, mic frames are not streamed to Gemini.
5. **Echo Tail Gate**: After `self._is_speaking` drops, speakers still contain buffered audio for `self._tail_until` (`output_latency + 0.25s`). During this window, `EchoGuard.is_user_speech()` filters out JARVIS's own voice while passing real user speech immediately.
6. **Streaming**: Surviving frames are pushed non-blockingly into `out_queue` (`_enqueue_mic_frame`), and `_send_realtime()` streams them to Gemini Live via `session.send_realtime_input(audio=types.Blob(...))`.

---

## 2. Self-Echo Guard (`core/echo.py`)

When speakers finish playing, `stream.write()` has already returned, meaning sound is still in the room. A naive volume threshold fails because speaker volume, mic placement, and headphones vary wildly.

`EchoGuard` solves this with two room-adaptive signals:
1. **Spectral Band-Energy Subtraction**:
   - Both playback (`note_output()` at 24 kHz) and mic input (`is_user_speech()` at 16 kHz) are converted to 8 log-spaced speech band energies (`_BAND_EDGES = (200, 400, 700, 1100, 1700, 2600, 3800, 5200, 7000)` Hz).
   - Recent output history (`1.5s`) is projected onto and subtracted from the mic block. Pure echo cancels out; a second human voice has different formants and survives subtraction.
2. **Learned Room Echo Gain**:
   - Tracks the 97th percentile of observed echo residuals (`_HEAD_Q = 97`, `_HEAD_MULT = 1.15`) and adapts to room reverberation (`_BLOCKS_NORMAL = 5` / ~320 ms, `_BLOCKS_NOISY = 12` / ~770 ms).
   - Re-learns automatically if volume changes or a hand covers the mic (`_RELEARN_RUN = 28`).

---

## 3. Voice State Machine & Wake Word (`core/voice_state.py`, `core/wake_word.py`, `core/session_voice.py`)

### Voice States (`VoiceStateManager`)
- **LISTENING (`active`)**: Mic open, streaming to the active engine.
- **SLEEPING**: Entered manually (`sleep_jarvis` tool), or automatically after `IDLE_SLEEP_TIMEOUT` (`180s` / 3 minutes of inactivity). Mic is closed to the cloud; only local wake-word detection runs.
- **MUTED / DISABLED**: Mic completely off; wake word cannot wake JARVIS from muted state.

### Local Hybrid Wake-Word Detector (`core/wake_word.py`)
Designed for **zero startup cost** (models are lazy-imported only when started) and **zero audio-thread latency** (`feed()` is a non-blocking queue push):
1. **Fast ONNX Path (`openwakeword`)**:
   - Evaluates pretrained models (e.g., `hey_jarvis`) or custom ONNX/TFLite files at threshold `0.200` (configurable default `0.120`).
2. **RMS-VAD-Gated Local Keyword Spotter (`faster-whisper`)**:
   - Used for wake words without a dedicated ONNX model (such as standalone `"Jarvis"`).
   - Cheap RMS energy VAD (`_VAD_SPEECH_RMS = 260.0`) keeps CPU near 0% during room silence, only running Whisper on short voiced segments (`0.18s`–`1.8s`).
   - Post-detection cooldown (`1.5s`) prevents double-triggering.

### Push-to-Talk & Global Hotkeys (`core/hotkey.py`, `core/global_input.py`)
- **Push-to-Talk**: Hold **Ctrl+Space** to open the mic; releasing closes it and signals end-of-turn to local pipelines.
- **Global Shortcuts** (configurable via `config_manager`):
  - Force Listening (`Ctrl+Alt+K`), Mute/Restore (`Ctrl+Alt+J`), Emergency Stop.

---

## 4. Speech Filtering, Fast Intent, and Turn Timers

- **Speech Filter (`core/speech_filter.py`)**:
  - Rejects filler noise (`um`, `uh`, `hmm`, single/two-letter artifacts) and foreign-script / foreign-token hallucinations (`ko`, `zh`, `ja`, `ru`, `ar`, `hi`, `ta`, or stray Latin tokens like `gracias`/`confirmo`) when those languages are not in `config_manager.get_stt_languages()`.
- **Fast-Intent Matcher (`core/fast_intent.py`)**:
  - `<5ms` regex fast-intent matcher that can auto-execute `READ_ONLY`/`NORMAL` commands directly without waiting for a full LLM round trip, while routing `SENSITIVE`/`DESTRUCTIVE` actions through confirmation.
- **Turn Stage Timers (`core/turn_timers.py`)**:
  - Monotonic nanosecond instrumentation across every turn stage: `vad_end` → `stt_final` → `route_done` → `llm_first_token` → `tool_done` → `tts_first_audio` → `playback_start`, persisted to SQLite WAL (`memory/turn_timings.db`) and emitted to the HUD.

---

## 5. Local / Alternative Pipeline Engine (`providers/engine_pipeline.py`)

When the user selects a local/third-party engine (or Gemini Live quota is exhausted), `PipelineEngine` implements the exact same interface as Gemini Live (`connect`, `send_realtime_input`, `send_client_content`, `send_tool_response`, `receive`, `close`) so **everything upstream works unchanged**.

```mermaid
flowchart LR
    Mic["16kHz Mic PCM"] --> VAD["Energy VAD (3.5x noise floor, 700ms silence)"]
    VAD --> STT["Whisper STT (warmed up at boot)"]
    STT --> LLM["Chat LLM (Ollama / OpenAI-compat, 24k char window)"]
    LLM -->|Tool Call| Guard["Loop Guards (dedup repeat + max 4 rounds)"]
    Guard -->|Async Task| Tools["ToolDispatcher"]
    LLM -->|Text Stream| Filter["Stream Think-Tag Filter"]
    Filter --> Chunker["Clause Chunker (6-10 words)"]
    Chunker --> TTS["Piper / ElevenLabs / System TTS"]
    TTS --> Play["24kHz Playback + Visemes"]
```

### Key Engineering Solutions in `PipelineEngine`
- **No-Deadlock Async Sends**: `send_tool_response()` records the result, schedules generation as an async task, and returns immediately so it never blocks `receive()`.
- **Cold-Start Warmup**: Runs a throwaway 0.1s silence recognition at startup (`warmup()`), cutting first-utterance Whisper latency from **8.92s → 1.16s**.
- **Energy VAD**: Continuously tracks the noise floor (fast downward, slow upward); speech is `3.5x` above floor (min `0.006`), `>= 250 ms` duration, and `700 ms` of trailing silence ends the turn (capped at `30.0s`).
- **Tool-Loop Guards**: Prevents small local models from calling the same tool repeatedly (answers repeats from cached output) and caps multi-tool chains at `_MAX_TOOL_ROUNDS = 4`.
- **Stream `<think>` Filter**: Strips `<think>...</think>` reasoning tokens on the fly across arbitrary chunk boundaries so internal reasoning is never spoken aloud or logged.
- **Clause Chunking & Multilingual Split**: Splits on `.!?` (requiring trailing whitespace) and CJK/Arabic/Devanagari punctuation `。！？؟۔।` (no whitespace required) for low-latency streaming TTS.
