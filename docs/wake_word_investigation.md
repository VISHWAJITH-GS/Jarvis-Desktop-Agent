# Wake Word Architecture & Investigation

## 1. Overview and Audio Feed Path
The wake word detection subsystem relies on `core.wake_word.WakeWordDetector` (which wraps `openwakeword.model.Model` or fallback spotters) to detect activation phrases such as "Hey Jarvis" or "Jarvis".

### Audio Routing & Single Stream Gating
In the current architecture:
1. `WakeWordDetector` does **not** manage its own independent audio input stream.
2. The sole audio input stream is managed by `core.audio_manager.AudioManager` and captured in `core.session_audio.LiveAudioMixin._listen_audio()`.
3. `LiveAudioMixin._listen_audio()` installs a sounddevice input callback (`_on_input_chunk` / `callback(indata, frames, time, status)`).
4. Inside this single input callback:
   ```python
   is_sleeping = (hasattr(self, "voice_state") and self.voice_state.is_sleeping) or (not self._awake)
   if is_sleeping:
       if self._wake_detector:
           self._wake_detector.feed(indata)
       return  # Does not stream to Gemini Live
   ```
5. **Critical Lifecycle Observation**:
   - Audio is **only fed to the wake word detector when sleeping**.
   - When the session is awake (`LISTENING` / `SPEAKING` / `THINKING`), `feed(indata)` is bypassed completely.
   - When the app starts up, `self._awake` is initialized to `True`. Wake word detection is inactive until the app enters sleep mode (e.g. idle timeout of 3 minutes or manual sleep command/toggle).

## 2. Frame Format, Sample Rate, and Dimensions
- **openWakeWord Specification**:
  - Model expectation: **16 kHz (16,000 samples/sec), 16-bit signed integer (`int16`), mono PCM**.
  - Frame dimension: `openwakeword.model.Model.predict()` processes audio chunks of 1280 samples (80 ms at 16 kHz), or accumulated buffers in increments of 1280 samples.
  - Channels: 1 (mono). If multi-channel input arrives, it must be downmixed to mono before conversion to `int16`.
- **Hardware Native Rates & Resampling**:
  - Devices may open at 44.1 kHz, 48 kHz, or 8 kHz (Bluetooth Hands-Free Profile / HFP).
  - `AudioManager._wrapped_callback` applies `audio_devices.resample_pcm_int16(data, src_rate, 16000)` when the underlying device native rate differs from 16000.
  - If a device's actual opened sample rate differs from the configured or requested rate, resampling must map precisely to 16 kHz mono `int16`.

## 3. Sleep / Wake State Transitions
- **Awake states**: `VoiceState.LISTENING`, `VoiceState.THINKING`, `VoiceState.SPEAKING`.
  - Mic frames are forwarded to Gemini Live audio queue (`_audio_in_queue`) or VAD / STT pipeline.
  - `_wake_detector.feed()` is not called.
- **Sleep state**: `VoiceState.SLEEPING` (`self._awake = False`).
  - Frames from the input stream are routed exclusively to `_wake_detector.feed(indata)`.
  - Upon wake word score exceeding `threshold` (default 0.20 or 0.50):
    - Detector callback triggers `_on_wake_detected()`.
    - Triggers transition `set_state(VoiceState.LISTENING)`.
    - Wakes UI and starts conversation greeting or sound cue.

## 4. Audio Input Modes & Bluetooth Mic Handling
The audio manager supports input routing modes configured in `config_manager`:
- `audio_input_mode`: `"auto"` (hybrid), `"bluetooth_only"`, or `"built_in_only"`.
- `allow_bluetooth_mic`: Boolean controlling whether Bluetooth HFP microphone is permitted for conversation.

### Hybrid Bluetooth Architecture & Sleep Input Switch
When operating with Bluetooth headphones/headset (such as OPPO Enco Buds2):
1. **During Conversation (`LISTENING`)**:
   - If `allow_bluetooth_mic=True`, the Bluetooth mic (`Headset (OPPO Enco Buds2)`) is opened for active speech input.
   - On Windows, activating the Bluetooth mic puts the Bluetooth link into Hands-Free Profile (HFP/SCO) mode, dropping audio output quality to mono 8/16 kHz.
2. **During Sleep (`SLEEPING`)**:
   - To restore high-fidelity A2DP stereo music playback while asleep, `AudioManager.switch_to_sleep_input()` is called.
   - `switch_to_sleep_input()` closes the Bluetooth mic stream and waits for HFP release.
   - It then attempts to open a secondary/built-in microphone (`_wake_mic_name` or `find_builtin_microphone()`).
3. **The Root Cause Failures Identified**:
   - **Failure 1 (Headset-Only Setup / Explicit Bluetooth Wake Mic)**:
     In `core/audio_devices.py:find_builtin_microphone(configured_name)`:
     ```python
     if matched and not is_bluetooth_device(matched):
         return matched
     ```
     If the user sets `MICROPHONE FOR WAKEUP WORD` to their Bluetooth headset (e.g., `Headset (OPPO Enco Buds2)`) because their PC has no built-in mic array, `find_builtin_microphone` explicitly **rejects** the configured device because it is Bluetooth! It then falls back to searching for built-in keywords ("array", "realtek", "intel"), which fails on desktop PCs, resulting in default fallback or failure.
   - **Failure 2 (UI Combo Does Not Switch Stream Immediately)**:
     In `gui/window_audio.py`, changing `_on_wake_mic_combo_changed` writes the config and sets `mgr._builtin_mic_name`, but **does not switch the active input stream** if Jarvis is currently in `SLEEPING` mode. The old stream remains attached to whatever mic was open previously.
   - **Failure 3 (Push-To-Talk Interaction)**:
     If Push-To-Talk is enabled, audio input stream gating or muting in some paths suppresses input data when the key is not pressed, preventing background wake word listening while sleeping.

## 5. Input Device Change Flow
When the user selects a new microphone in the Audio Settings drawer:
1. `_on_input_mic_combo_changed(text)` -> updates conversation microphone.
2. `_on_wake_mic_combo_changed(text)` -> updates wake word microphone.
3. If Jarvis is awake, conversation mic is active.
4. If Jarvis is asleep, wake mic should be active.
5. If the switch does not rebind or flush resampler buffers cleanly, or fails to acquire the requested device due to Bluetooth filtering or rate mismatch, the wake detector starves of audio frames.
