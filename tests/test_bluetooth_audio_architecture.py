"""Regression tests for Full-Duplex High-Fidelity Bluetooth Audio Architecture."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from core import audio_devices
from core.audio_manager import AudioManager
from memory import config_manager


def _make_fake_sd(devices: list[dict], opened_streams: list[dict]):
    class _FakeStream:
        def __init__(self, kind, **kwargs):
            self.kind = kind
            self.kwargs = kwargs
            self.samplerate = kwargs.get("samplerate", 48000)
            self.channels = kwargs.get("channels", 1)
            self.latency = 0.05
            self.written: list[bytes] = []
            opened_streams.append({"kind": kind, **kwargs})

        def start(self):
            pass

        def stop(self):
            pass

        def close(self):
            pass

        def write(self, data):
            self.written.append(data)

    def _query_devices(idx=None, kind=None):
        if idx is not None:
            return devices[idx]
        if kind == "input":
            for d in devices:
                if d.get("max_input_channels", 0) > 0:
                    return d
        if kind == "output":
            for d in devices:
                if d.get("max_output_channels", 0) > 0:
                    return d
        return devices

    return SimpleNamespace(
        InputStream=lambda **kw: _FakeStream("input", **kw),
        RawOutputStream=lambda **kw: _FakeStream("output", **kw),
        query_devices=_query_devices,
        query_hostapis=lambda: [{"name": "Windows WASAPI"}],
    )


def test_routing_mode_defaults_to_stereo_priority(tmp_path, monkeypatch):
    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config_manager, "CONFIG_FILE", str(cfg_file), raising=False)
    monkeypatch.setattr(config_manager, "load_api_keys", lambda: {})
    assert config_manager.get_audio_routing_mode() == config_manager.ROUTING_MODE_STEREO_PRIORITY


def test_routing_mode_aliases():
    assert config_manager._ROUTING_MODE_ALIASES["built_in_only"] == "stereo_priority"
    assert config_manager._ROUTING_MODE_ALIASES["auto_hybrid"] == "intelligent_hybrid"
    assert config_manager._ROUTING_MODE_ALIASES["bluetooth_only"] == "hands_free"


def test_mono_to_stereo_conversion_and_resampling():
    mono = np.array([1000, -1000, 2000, -2000], dtype=np.int16)
    stereo = audio_devices.mono_to_stereo_int16(mono)
    assert stereo.shape == (4, 2)
    assert np.array_equal(stereo[:, 0], mono)
    assert np.array_equal(stereo[:, 1], mono)

    res = audio_devices.resample_pcm_int16(mono, 24000, 48000)
    assert res.size == 8


def test_stereo_priority_rejects_bt_mic_when_no_builtin_exists():
    choice = audio_devices.resolve_input_device(
        {"audio_routing_mode": "stereo_priority"},
        devices=["Headset (OPPO Enco Buds2)"],
    )
    assert choice.device is None
    assert "Stereo Priority" in choice.reason


def test_intelligent_hybrid_falls_back_to_builtin_when_le_audio_unsupported():
    with patch.object(audio_devices, "is_le_audio_endpoint", return_value=False):
        choice = audio_devices.resolve_input_device(
            {"audio_routing_mode": "intelligent_hybrid"},
            devices=["Headset (OPPO Enco Buds2)", "Microphone Array (Realtek(R) Audio)"],
        )
    assert choice.device == "Microphone Array (Realtek(R) Audio)"
    assert choice.is_bluetooth is False


def test_hands_free_mode_requires_explicit_selection_and_warns():
    choice = audio_devices.resolve_input_device(
        {"audio_routing_mode": "hands_free"},
        devices=["Microphone Array (Realtek(R) Audio)", "Headset (OPPO Enco Buds2)"],
    )
    assert choice.device == "Headset (OPPO Enco Buds2)"
    assert choice.is_bluetooth is True
    assert choice.quality_drop_warning is True


def test_enumeration_never_opens_bluetooth_input_stream():
    opened: list[dict] = []
    devs = [
        {"name": "Headset (OPPO Enco Buds2)", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 16000.0, "hostapi": 0},
    ]
    fake_sd = _make_fake_sd(devs, opened)
    with patch.dict("sys.modules", {"sounddevice": fake_sd}):
        with patch.object(audio_devices, "is_bluetooth_device", return_value=True):
            rate = audio_devices.find_supported_rate(0, "input", 16000)
    assert rate == 16000
    assert opened == []


def test_startup_with_bt_headphones_and_default_bt_mic_forces_builtin_and_stereo_output():
    opened: list[dict] = []
    devs = [
        {"name": "Headset (OPPO Enco Buds2)", "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 16000.0, "hostapi": 0},
        {"name": "Microphone Array (Realtek(R) Audio)", "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 48000.0, "hostapi": 0},
        {"name": "Headphones (OPPO Enco Buds2)", "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0, "hostapi": 0},
    ]
    fake_sd = _make_fake_sd(devs, opened)
    mgr = AudioManager()
    with patch.dict("sys.modules", {"sounddevice": fake_sd}), \
         patch.object(audio_devices, "list_devices", side_effect=lambda kind, **_kw: ["Headset (OPPO Enco Buds2)", "Microphone Array (Realtek(R) Audio)"] if kind == "input" else ["Headphones (OPPO Enco Buds2)"]), \
         patch.object(audio_devices, "get_output_devices", return_value=["Headphones (OPPO Enco Buds2)"]), \
         patch.object(audio_devices, "get_current_default_endpoint", side_effect=lambda k: ("id1", "Headset (OPPO Enco Buds2)") if k == "input" else ("id2", "Headphones (OPPO Enco Buds2)")), \
         patch.object(audio_devices, "resolve_with_rate", side_effect=lambda name, kind: (1, 16000) if kind == "input" else (2, 48000)), \
         patch.object(audio_devices, "is_bluetooth_device", side_effect=lambda n: "oppo" in (n or "").lower()), \
         patch.object(audio_devices, "is_le_audio_endpoint", return_value=False), \
         patch.object(audio_devices, "get_connected_endpoints_snapshot", return_value={"Headphones (OPPO Enco Buds2)"}), \
         patch.object(config_manager, "get_audio_routing_mode", return_value="stereo_priority"), \
         patch.object(config_manager, "get_output_device", return_value="Headphones (OPPO Enco Buds2)"), \
         patch.object(config_manager, "get_builtin_microphone", return_value="Microphone Array (Realtek(R) Audio)"):
        status = mgr.initialize(start_monitor=False)

    assert status["input_device"] == "Microphone Array (Realtek(R) Audio)"
    assert status["output_device"] == "Headphones (OPPO Enco Buds2)"
    assert status["output_channels"] == 2
    assert status["stereo_protected"] is True
    assert all(s["device"] != 0 for s in opened if s["kind"] == "input")

    # Concurrent write_output (24k mono -> 48k 2ch stereo) + test_stereo_playback + shutdown
    pcm_24k = np.ones(240, dtype=np.int16).tobytes()
    assert mgr.write_output(pcm_24k) is True
    res = mgr.test_stereo_playback(seconds=0.05)
    assert res["ok"] is True
    assert res["channels"] == 2
    mgr.shutdown()
    assert mgr.initialized is False


def test_bluetooth_hotswap_connect_and_disconnect():
    opened: list[dict] = []
    devs = [
        {"name": "Microphone Array (Realtek(R) Audio)", "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 48000.0, "hostapi": 0},
        {"name": "Speakers (Realtek(R) Audio)", "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0, "hostapi": 0},
        {"name": "Headphones (OPPO Enco Buds2)", "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0, "hostapi": 0},
    ]
    fake_sd = _make_fake_sd(devs, opened)
    mgr = AudioManager(bt_settle_s=0.0)
    mgr._routing_mode = "stereo_priority"
    mgr._builtin_mic_name = "Microphone Array (Realtek(R) Audio)"
    mgr._last_snapshot = {"Speakers (Realtek(R) Audio)"}
    mgr._last_default_out = ("spk", "Speakers (Realtek(R) Audio)")
    mgr._last_default_in = ("mic", "Microphone Array (Realtek(R) Audio)")

    with patch.dict("sys.modules", {"sounddevice": fake_sd}), \
         patch.object(audio_devices, "get_connected_endpoints_snapshot", return_value={"Speakers (Realtek(R) Audio)", "Headphones (OPPO Enco Buds2)"}), \
         patch.object(audio_devices, "get_current_default_endpoint", side_effect=lambda k: ("bt", "Headphones (OPPO Enco Buds2)") if k == "output" else ("mic", "Microphone Array (Realtek(R) Audio)")), \
         patch.object(audio_devices, "is_bluetooth_device", side_effect=lambda n: "oppo" in (n or "").lower()), \
         patch.object(audio_devices, "is_le_audio_endpoint", return_value=False), \
         patch.object(audio_devices, "list_devices", side_effect=lambda kind, **_kw: ["Microphone Array (Realtek(R) Audio)"] if kind == "input" else ["Speakers (Realtek(R) Audio)", "Headphones (OPPO Enco Buds2)"]), \
         patch.object(audio_devices, "get_output_devices", return_value=["Speakers (Realtek(R) Audio)", "Headphones (OPPO Enco Buds2)"]), \
         patch.object(audio_devices, "resolve_with_rate", side_effect=lambda name, kind: (0, 16000) if kind == "input" else (2, 48000)), \
         patch.object(config_manager, "get_audio_routing_mode", return_value="stereo_priority"):
        switched = mgr._poll_device_changes_once()
        assert switched is True
        assert mgr.active_input_name == "Microphone Array (Realtek(R) Audio)"
        assert mgr.active_output_name == "Headphones (OPPO Enco Buds2)"

    # Simulate Bluetooth disconnect -> falls back to Speakers while preserving mic
    with patch.dict("sys.modules", {"sounddevice": fake_sd}), \
         patch.object(audio_devices, "get_connected_endpoints_snapshot", return_value={"Speakers (Realtek(R) Audio)"}), \
         patch.object(audio_devices, "get_current_default_endpoint", side_effect=lambda k: ("spk", "Speakers (Realtek(R) Audio)") if k == "output" else ("mic", "Microphone Array (Realtek(R) Audio)")), \
         patch.object(audio_devices, "is_bluetooth_device", side_effect=lambda n: "oppo" in (n or "").lower()), \
         patch.object(audio_devices, "is_le_audio_endpoint", return_value=False), \
         patch.object(audio_devices, "list_devices", side_effect=lambda kind, **_kw: ["Microphone Array (Realtek(R) Audio)"] if kind == "input" else ["Speakers (Realtek(R) Audio)"]), \
         patch.object(audio_devices, "get_output_devices", return_value=["Speakers (Realtek(R) Audio)"]), \
         patch.object(audio_devices, "resolve_with_rate", side_effect=lambda name, kind: (0, 16000) if kind == "input" else (1, 48000)), \
         patch.object(config_manager, "get_audio_routing_mode", return_value="stereo_priority"):
        switched_back = mgr._poll_device_changes_once()
        assert switched_back is True
        assert mgr.active_input_name == "Microphone Array (Realtek(R) Audio)"
        assert mgr.active_output_name == "Speakers (Realtek(R) Audio)"
    mgr.shutdown()
