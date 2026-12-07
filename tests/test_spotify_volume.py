"""Unit tests for actions/_spotify_volume.py and spotify_volume tool (no real audio hardware)."""

from __future__ import annotations

from unittest.mock import patch

from actions import _spotify_volume
from actions.spotify_tools import spotify_volume


def test_parse_volume_cases():
    assert _spotify_volume.parse_volume("set spotify to 40%").action == "set"
    assert _spotify_volume.parse_volume("set spotify to 40%").percent == 40
    assert _spotify_volume.parse_volume("half volume").percent == 50
    assert _spotify_volume.parse_volume("focus").percent == 20
    assert _spotify_volume.parse_volume("turn it up a bit").action == "up"
    assert _spotify_volume.parse_volume("turn it up a bit").delta == 10
    assert _spotify_volume.parse_volume("way down").action == "down"
    assert _spotify_volume.parse_volume("way down").delta == 25
    assert _spotify_volume.parse_volume("mute spotify").action == "mute"
    assert _spotify_volume.parse_volume("unmute").action == "unmute"
    assert _spotify_volume.parse_volume({"action": "set", "percent": 75}).percent == 75


def test_set_get_and_duck_restore_idempotence_and_drift_guard():
    state = {"vol": 60, "muted": False}

    def fake_get():
        return state["vol"]

    def fake_set(pct):
        state["vol"] = max(0, min(100, int(pct)))
        return state["vol"]

    with (
        patch.object(_spotify_volume, "get_spotify_volume", side_effect=fake_get),
        patch.object(_spotify_volume, "set_spotify_volume", side_effect=fake_set),
        patch.object(_spotify_volume, "_is_spotify_ducking_enabled", return_value=True),
    ):
        ducker = _spotify_volume.SpotifyDucker(target_percent=20)
        assert ducker.duck() is True
        assert state["vol"] == 20
        # Idempotent second duck
        assert ducker.duck() is True
        assert state["vol"] == 20
        # Clean restore
        assert ducker.restore() is True
        assert state["vol"] == 60
        # Idempotent second restore
        assert ducker.restore() is False

        # Drift guard: user manually changes volume > 5% while ducked -> skip restore
        assert ducker.duck() is True
        assert state["vol"] == 20
        state["vol"] = 45
        assert ducker.restore() is False
        assert state["vol"] == 45


def test_spotify_volume_tool_pycaw_and_unsupported():
    with (
        patch.object(_spotify_volume, "get_spotify_volume", return_value=50),
        patch.object(_spotify_volume, "set_spotify_volume", return_value=40),
    ):
        out = spotify_volume({"query": "set spotify to 40%"})
        assert "status=done" in out
        assert "40%" in out

    # When both pycaw and Connect API are unavailable -> unsupported
    from actions._spotify_api import SpotifyAPIResult, SpotifyErrorKind

    with (
        patch.object(_spotify_volume, "get_spotify_volume", return_value=None),
        patch.object(_spotify_volume, "set_spotify_volume", return_value=None),
        patch("actions._spotify_api.set_connect_volume", return_value=SpotifyAPIResult(ok=False, status_code=404, error_kind=SpotifyErrorKind.NO_ACTIVE_DEVICE, message="No device")),
    ):
        out_unsup = spotify_volume({"action": "set", "percent": 35})
        assert "status=unsupported" in out_unsup
