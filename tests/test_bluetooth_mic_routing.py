"""
tests/test_bluetooth_mic_routing.py — Unit tests for Bluetooth-aware mic routing.

All hardware/OS calls are mocked; no real audio devices are opened.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from core import audio_devices
from core.audio_manager import AudioManager


def _bt_lookup(name: str) -> bool:
    low = (name or "").lower()
    if "usb" in low or "wired" in low:
        return False
    return any(k in low for k in ("wh-1000xm5", "wf-1000xm5", "airpods", "buds", "hands-free", "bluetooth", "headset"))


class TestBluetoothRoutingPolicy:
    def test_auto_policy_uses_builtin_when_bt_output_and_bt_default_input(self):
        devices = ["Headset (WH-1000XM5)", "Microphone Array (Realtek(R) Audio)"]
        cfg = {
            "audio": {
                "bt_mic_policy": "auto",
                "input_device_explicit": False,
                "input_device": "Headset (WH-1000XM5)",
                "output_device": "Headphones (WH-1000XM5)",
            }
        }
        with (
            patch.object(audio_devices, "is_bluetooth_device", side_effect=_bt_lookup),
            patch.object(audio_devices, "is_output_bluetooth", return_value=True),
            patch.object(audio_devices, "get_output_devices", return_value=["Headphones (WH-1000XM5)"]),
        ):
            choice = audio_devices.resolve_input_device(cfg, devices=devices)

        assert choice.device == "Microphone Array (Realtek(R) Audio)"
        assert choice.is_bluetooth is False
        assert choice.quality_drop_warning is False

    def test_explicit_bt_mic_selected_uses_bt_with_warning(self):
        devices = ["Headset (WH-1000XM5)", "Microphone Array (Realtek(R) Audio)"]
        cfg = {
            "audio": {
                "bt_mic_policy": "auto",
                "input_device_explicit": True,
                "input_device": "Headset (WH-1000XM5)",
                "output_device": "Headphones (WH-1000XM5)",
            }
        }
        with patch.object(audio_devices, "is_bluetooth_device", side_effect=_bt_lookup):
            choice = audio_devices.resolve_input_device(cfg, devices=devices)

        assert choice.device == "Headset (WH-1000XM5)"
        assert choice.is_bluetooth is True
        assert choice.quality_drop_warning is True

    def test_no_builtin_mic_falls_back_to_bt_with_warning(self):
        devices = ["Headset (WH-1000XM5)"]
        cfg = {
            "audio": {
                "bt_mic_policy": "auto",
                "input_device_explicit": False,
                "input_device": "",
                "output_device": "Headphones (WH-1000XM5)",
            }
        }
        with (
            patch.object(audio_devices, "is_bluetooth_device", side_effect=_bt_lookup),
            patch.object(audio_devices, "is_output_bluetooth", return_value=True),
            patch.object(audio_devices, "get_output_devices", return_value=["Headphones (WH-1000XM5)"]),
        ):
            choice = audio_devices.resolve_input_device(cfg, devices=devices)

        assert choice.device == "Headset (WH-1000XM5)"
        assert choice.is_bluetooth is True
        assert choice.quality_drop_warning is True

    def test_bluetooth_inputs_never_probed_during_verification(self):
        fake_devs = [
            {"name": "Headset (WH-1000XM5)", "hostapi": 0, "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 16000},
            {"name": "Microphone Array (Realtek(R) Audio)", "hostapi": 0, "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 48000},
        ]
        fake_apis = [{"name": "Windows DirectSound"}]
        with (
            patch("sounddevice.query_devices", side_effect=lambda idx=None: fake_devs[idx] if idx is not None else fake_devs),
            patch("sounddevice.query_hostapis", return_value=fake_apis),
            patch.object(audio_devices, "is_bluetooth_device", side_effect=_bt_lookup),
            patch.object(audio_devices, "find_supported_rate", return_value=16000) as mock_probe,
        ):
            assert audio_devices._usable(0, "input") is True
            mock_probe.assert_not_called()

            assert audio_devices._usable(1, "input") is True
            mock_probe.assert_called_once()

    def test_switching_bt_mic_to_builtin_reopens_output_stream(self):
        mgr = AudioManager(bt_settle_s=0.0)
        mgr._active_input_name = "Headset (WH-1000XM5)"
        mgr._active_output_name = "Headphones (WH-1000XM5)"
        mgr._preferred_output = "Headphones (WH-1000XM5)"
        mgr._out_stream = MagicMock()

        with (
            patch.object(audio_devices, "match_device_name", return_value="Microphone Array (Realtek(R) Audio)"),
            patch.object(audio_devices, "is_bluetooth_device", side_effect=_bt_lookup),
            patch.object(mgr, "_open_input_locked", return_value=True),
            patch.object(mgr, "_close_output_locked") as mock_close_out,
            patch.object(mgr, "_open_output_locked", return_value=True) as mock_open_out,
            patch("memory.config_manager.save_input_device"),
            patch("memory.config_manager.save_input_device_explicit"),
        ):
            res = mgr.switch_input("Microphone Array (Realtek(R) Audio)", persist=True)

        assert res["success"] is True
        mock_close_out.assert_called_once()
        mock_open_out.assert_called_once_with("Headphones (WH-1000XM5)", reason="restore_a2dp")

    def test_is_bluetooth_accepts_dict_and_string(self):
        with patch.object(audio_devices, "is_bluetooth_device", side_effect=_bt_lookup):
            assert audio_devices.is_bluetooth({"name": "WH-1000XM5"}) is True
            assert audio_devices.is_bluetooth("Logitech USB Headset") is False
            assert audio_devices.find_builtin_mic is not None
