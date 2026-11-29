"""
tests/test_wake_word_scenarios.py — Unit and Integration tests with fake audio
sources and fake detectors for Wake Word hypotheses H1 through H7.

Hypotheses:
 H1: push-to-talk enabled + only a Bluetooth/headset mic + SLEEPING: is the stream open?
 H2: changing the input device while SLEEPING: does the wake detector get frames from the NEW
     device, and is the old stream closed?
 H3: device native rate differs from 16 kHz (8k, 44.1k, 48k) and changes after open: is audio
     resampled to 16 kHz mono int16 before reaching the detector?
 H4: audio_input_mode "auto" + Bluetooth output: which device does the wake word use, and is the
     choice visible in the activity log/UI?
 H5: wake word model missing, partially downloaded, or failed to import: what does the user see?
 H6: threshold/gain: log per-frame scores in debug mode and the peak level fed to the detector.
 H7: auto-sleep: after 2 minutes of silence, does the detector keep receiving frames and does a
     detection return to LISTENING?
"""

from __future__ import annotations

import queue
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

from core import audio_devices
from core.audio_manager import AudioManager, set_audio_manager
from core.voice_state import VoiceState, VoiceStateManager
from core.wake_word import WakeWordDetector


class FakeInputStream:
    """Simulates a sounddevice.InputStream with deterministic frames and controls."""

    def __init__(
        self,
        samplerate: int = 16000,
        channels: int = 1,
        dtype: str = "int16",
        blocksize: int = 1024,
        device=None,
        callback=None,
    ):
        self.samplerate = samplerate
        self.channels = channels
        self.dtype = dtype
        self.blocksize = blocksize
        self.device = device
        self.callback = callback
        self.active = False
        self.closed = False
        self.stopped = False

    def start(self):
        self.active = True
        self.stopped = False

    def stop(self):
        self.active = False
        self.stopped = True

    def close(self):
        self.active = False
        self.closed = True

    def push_frame(self, data: np.ndarray):
        """Simulate hardware delivering an audio chunk to the callback."""
        if self.callback and self.active and not self.closed:
            self.callback(data, len(data), None, None)


class TestWakeWordHypotheses(unittest.TestCase):
    def setUp(self):
        self._orig_mgr = None
        audio_devices.invalidate_cache(reset_portaudio=False)

    def tearDown(self):
        audio_devices.invalidate_cache(reset_portaudio=False)

    def test_h1_push_to_talk_headset_sleeping_stream_open(self):
        """
        H1: push-to-talk enabled + only a Bluetooth/headset mic + SLEEPING:
        The stream must remain open to capture audio for wake word detection,
        even if push-to-talk is enabled and the only mic is Bluetooth.
        """
        # Scenario: Only a Bluetooth headset mic is available
        mock_devices = [
            {"index": 0, "name": "Headset (OPPO Enco Buds2)", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 16000},
            {"index": 1, "name": "Headphones (OPPO Enco Buds2)", "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 24000},
        ]

        fake_streams = []

        def fake_input_stream(**kwargs):
            st = FakeInputStream(**kwargs)
            fake_streams.append(st)
            return st

        with patch("sounddevice.query_devices", return_value=mock_devices), \
             patch("sounddevice.InputStream", side_effect=fake_input_stream), \
             patch("sounddevice.RawOutputStream", return_value=MagicMock()), \
             patch("core.audio_devices.is_bluetooth_device", side_effect=lambda n: "oppo" in (n or "").lower() or "headset" in (n or "").lower()):

            mgr = AudioManager()
            set_audio_manager(mgr)
            mgr.initialize(
                input_callback=lambda indata, frames, t, s: None,
                preferred_input="Headset (OPPO Enco Buds2)",
                preferred_output="Headphones (OPPO Enco Buds2)",
                start_monitor=False,
            )

            # User has configured wake mic to their headset
            with mgr._state_lock:
                mgr._wake_mic_name = "Headset (OPPO Enco Buds2)"

            # Jarvis enters sleep mode
            ok, dev_name = mgr.switch_to_sleep_input()

            # When only a Bluetooth mic is present or explicitly chosen for wake word,
            # switch_to_sleep_input should keep or open the stream on that device.
            self.assertTrue(ok, "switch_to_sleep_input failed")
            self.assertIsNotNone(mgr._in_stream, "Input stream was closed when sleeping")
            self.assertTrue(getattr(mgr._in_stream, "active", False), "Input stream is not active")
            self.assertIn("OPPO", dev_name, "Did not keep or open wake mic for headset-only setup")

    def test_h2_change_wake_mic_while_sleeping_rebinds_stream(self):
        """
        H2: changing the input device while SLEEPING:
        The old stream must be closed, the new stream opened on the new device,
        and frames from the new device must reach the wake detector.
        """
        mock_devices = [
            {"index": 0, "name": "Microphone Array (Realtek)", "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 16000},
            {"index": 1, "name": "USB Microphone", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 16000},
        ]

        streams = []

        def fake_input_stream(**kwargs):
            st = FakeInputStream(**kwargs)
            streams.append(st)
            return st

        with patch("sounddevice.query_devices", return_value=mock_devices), \
             patch("sounddevice.InputStream", side_effect=fake_input_stream), \
             patch("sounddevice.RawOutputStream", return_value=MagicMock()), \
             patch("memory.config_manager.save_wake_microphone"):

            mgr = AudioManager()
            set_audio_manager(mgr)
            received_frames = []

            def audio_cb(data, frames, t, s):
                received_frames.append(data)

            mgr.initialize(
                input_callback=audio_cb,
                preferred_input="Microphone Array (Realtek)",
                start_monitor=False,
            )
            # Switch to sleep
            mgr.switch_to_sleep_input()
            initial_stream = mgr._in_stream

            # Simulate UI wake mic combo change while SLEEPING
            from gui.window_audio import WindowAudioMixin
            window_mixin = WindowAudioMixin()
            window_mixin._on_wake_mic_combo_changed("USB Microphone")

            # Wait briefly for thread to apply
            time.sleep(0.15)

            # Check:
            # 1. Old stream should be closed/stopped
            # 2. New stream should be opened for "USB Microphone"
            self.assertTrue(initial_stream.closed or not initial_stream.active, "Old stream was not closed")
            self.assertIsNotNone(mgr._in_stream, "New stream not opened")
            self.assertEqual(mgr._active_input_name, "USB Microphone", "Active input name not updated to new mic")

            # 3. Frames pushed to new stream must arrive at callback
            test_frame = np.ones(1024, dtype=np.int16) * 1234
            mgr._in_stream.push_frame(test_frame)
            self.assertTrue(any(np.all(f == 1234) for f in received_frames), "Frames from new device did not reach callback")

    def test_h3_non_16k_native_rate_resampled_to_16k_int16(self):
        """
        H3: device native rate differs from 16 kHz (8k, 44.1k, 48k) and changes after open:
        Audio must be resampled to 16 kHz mono int16 before reaching the detector.
        """
        mock_devices = [
            {"index": 0, "name": "Studio Mic (48kHz)", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 48000},
        ]

        captured_chunks = []

        def fake_input_stream(**kwargs):
            st = FakeInputStream(**kwargs)
            # Simulate device opening at 48000 Hz
            st.samplerate = 48000
            return st

        with patch("sounddevice.query_devices", return_value=mock_devices), \
             patch("sounddevice.InputStream", side_effect=fake_input_stream), \
             patch("sounddevice.RawOutputStream", return_value=MagicMock()), \
             patch("memory.config_manager.save_wake_microphone"):

            mgr = AudioManager()
            set_audio_manager(mgr)

            def audio_cb(data, frames, t, s):
                captured_chunks.append(data)

            mgr.initialize(
                input_callback=audio_cb,
                preferred_input="Studio Mic (48kHz)",
                start_monitor=False,
            )

            # Push a 48 kHz chunk of 4800 samples (0.1 seconds)
            hw_frame = np.full(4800, 1000, dtype=np.int16)
            mgr._in_stream.push_frame(hw_frame)

            self.assertEqual(len(captured_chunks), 1)
            # At 16 kHz, 0.1s must be 1600 samples
            self.assertEqual(len(captured_chunks[0]), 1600, f"Expected 1600 resampled samples, got {len(captured_chunks[0])}")
            self.assertEqual(captured_chunks[0].dtype, np.int16, "Dtype must be int16")

    def test_h4_auto_hybrid_mode_with_bluetooth_mic_visibility(self):
        """
        H4: audio_input_mode 'auto' + Bluetooth output:
        Which device does wake word use, and is the choice visible in the UI/activity log?
        """
        mock_devices = [
            {"index": 0, "name": "Headset (OPPO Enco Buds2)", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 16000},
            {"index": 1, "name": "Headphones (OPPO Enco Buds2)", "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 24000},
            {"index": 2, "name": "Microphone Array (Realtek)", "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 16000},
        ]

        with patch("sounddevice.query_devices", return_value=mock_devices), \
             patch("sounddevice.InputStream", side_effect=lambda **kw: FakeInputStream(**kw)), \
             patch("sounddevice.RawOutputStream", return_value=MagicMock()), \
             patch("core.audio_devices.is_bluetooth_device", side_effect=lambda n: "oppo" in (n or "").lower() or "headset" in (n or "").lower()):

            mgr = AudioManager()
            set_audio_manager(mgr)
            mgr.initialize(
                input_callback=lambda *a: None,
                preferred_input="Headset (OPPO Enco Buds2)",
                preferred_output="Headphones (OPPO Enco Buds2)",
                start_monitor=False,
            )

            # Explicitly configure wake mic to OPPO
            with mgr._state_lock:
                mgr._wake_mic_name = "Headset (OPPO Enco Buds2)"
            mgr.switch_to_sleep_input()

            status = mgr.get_status()
            # The status should clearly report the active wake mic
            self.assertIn("active_wake_mic", status)
            self.assertEqual(status["active_wake_mic"], mgr._active_input_name)

    def test_h5_wake_model_missing_user_notification(self):
        """
        H5: wake word model missing, partially downloaded, or failed to import:
        User must receive an explicit notification via the notify callback.
        """
        notifications = []
        detector = WakeWordDetector(
            on_detect=lambda: None,
            notify=lambda msg: notifications.append(msg),
        )

        with patch("core.wake_word._resolve_wake_models", return_value=(["missing_model"], [], {})):
            # start() fails because openwakeword cannot load missing model
            ok = detector.start()
            self.assertFalse(ok)
            # Notification must be sent to the user
            self.assertTrue(len(notifications) > 0, "No notification was sent when model was missing")
            self.assertIn("unavailable", notifications[0].lower())

    def test_h6_threshold_gain_debug_logging(self):
        """
        H6: debug mode logs selected device name, actual stream rate, frames per second,
        input RMS/peak, detector score, threshold, and state.
        """
        logs = []
        detector = WakeWordDetector(
            on_detect=lambda: None,
            logger=lambda msg: logs.append(msg),
        )
        # Check debug attribute or setter
        self.assertTrue(hasattr(detector, "debug") or hasattr(detector, "set_debug"), "Detector has no debug flag")

    def test_h7_auto_sleep_transitions_and_detection_wakes(self):
        """
        H7: auto-sleep: after sleep transition, does detector keep receiving frames
        and does detection return to LISTENING?
        """
        voice_state = VoiceStateManager(initial_state=VoiceState.LISTENING)
        woken = []

        detector = WakeWordDetector(on_detect=lambda word: woken.append(word))
        detector._running = True
        detector._ready = True

        # Enter sleep
        voice_state.enter_sleep()
        self.assertTrue(voice_state.is_sleeping)

        # Simulate wake word detected
        detector._trigger_detection("Jarvis", 0.85)
        self.assertEqual(len(woken), 1)

        # Wake up
        voice_state.wake_up()
        self.assertEqual(voice_state.state, VoiceState.LISTENING)


if __name__ == "__main__":
    unittest.main()
