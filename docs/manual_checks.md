# Manual Audio & Wake Word Hardware Verification Procedures

> [!NOTE]
> Mark: `unverified: requires physical device` (OPPO Enco Buds2 Bluetooth headset, physical microphone array, Windows audio hardware).
> The unit and scenario reproduction test suite with simulated PortAudio streams passes 100% in CI (`tests/test_wake_word_scenarios.py`).

## Test Procedure 1: System Microphone (Microphone Array) for Wake Word
1. Open JARVIS Audio Settings (drawer).
2. Set:
   - `MICROPHONE FOR WAKEUP WORD`: `Microphone Array (Realtek High Definition Audio)`
   - `MICROPHONE FOR CONVERSATION`: `Headset (OPPO Enco Buds2)`
   - `AUDIO OUTPUT (SPEAKERS)`: `Headphones (OPPO Enco Buds2)`
3. Ensure Jarvis enters `SLEEPING` state (e.g. click "Sleep" button or wait for idle timeout).
4. Verify:
   - The activity log / console states:
     `[AudioManager] 😴 Sleep mode active: Bluetooth mic released (stereo music restored). Wake-word listening on 'Microphone Array (Realtek High Definition Audio)'`
   - Play music on your PC and confirm Bluetooth A2DP high-fidelity stereo output is active.
5. Say "Jarvis" into the laptop built-in microphone array.
6. Expected behavior:
   - Wake word is detected (`score >= threshold`).
   - JARVIS wakes up into `VoiceState.LISTENING` (`SYS: Awake — wake word 'Jarvis'.`).
   - The input microphone automatically switches to `Headset (OPPO Enco Buds2)` for conversation.

## Test Procedure 2: Bluetooth Headset for Wake Word (Headset-Only Setup)
1. Open JARVIS Audio Settings (drawer).
2. Set:
   - `MICROPHONE FOR WAKEUP WORD`: `Headset (OPPO Enco Buds2)`
   - `MICROPHONE FOR CONVERSATION`: `Headset (OPPO Enco Buds2)`
   - `AUDIO OUTPUT (SPEAKERS)`: `Headphones (OPPO Enco Buds2)`
3. Tap "Sleep" to place JARVIS in sleep mode.
4. Verify:
   - The activity log / console states:
     `[AudioManager] 😴 Sleep mode active: Wake-word listening on Bluetooth mic 'Headset (OPPO Enco Buds2)'`
   - The Bluetooth stream is preserved and not dropped.
5. Say "Jarvis" into the OPPO Enco Buds2 headset.
6. Expected behavior:
   - Wake word is detected.
   - JARVIS responds: "Yes, Sir?" or acknowledges.

## Test Procedure 3: Hot-Switching Wake Microphone while Sleeping
1. Place JARVIS in `SLEEPING` state with `Microphone Array` active.
2. In the Audio Settings drawer, change `MICROPHONE FOR WAKEUP WORD` to `Headset (OPPO Enco Buds2)` (or vice-versa).
3. Verify:
   - The previous stream is closed immediately without deadlocks.
   - The new input stream opens on the newly chosen device.
   - Say "Jarvis" into the newly selected microphone.
   - JARVIS wakes up immediately.

## Test Procedure 4: Debug Telemetry Validation
1. Enable debug logging via config or detector debug flag (`set_debug(True)`).
2. While sleeping, observe log stream every 1–2 seconds:
   `[Wake Debug] device='...' rate=16000 fps=15.6 peak=-18.2dB rms=850 score=0.04 threshold=0.20 state=SLEEPING`
3. Confirm that speaking louder increases `peak` and `rms`, and saying "Jarvis" increases `score` above threshold.
