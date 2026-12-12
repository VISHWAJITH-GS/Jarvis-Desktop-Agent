"""
tests/test_three_bugs.py — Regression tests for Bug 1 (Bluetooth/EchoGuard), Bug 2 (Browser), Bug 3 (Tasks).
"""

from __future__ import annotations

import numpy as np

from core.echo import EchoGuard, band_energies


class TestBug1BluetoothEchoGuard:
    def test_loud_sustained_speech_not_dropped_during_warmup(self):
        eg = EchoGuard()
        sr = 16000
        # Simulate speaker playback 300ms ago
        ref_pcm = (np.sin(2 * np.pi * 440 * np.arange(1024) / sr) * 8000).astype(np.int16)
        eg._hist.append((1.0, band_energies(ref_pcm, sr), 0.25))

        # Simulate loud user speech at a different frequency (e.g. 1200 Hz) 300ms later
        user_pcm = (np.sin(2 * np.pi * 1200 * np.arange(1024) / sr) * 16000).astype(np.int16)
        assert eg.is_user_speech(user_pcm, sr, level=0.35, when=1.3) is True
