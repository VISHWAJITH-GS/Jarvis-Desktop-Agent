"""Mocked HTTP & context-verification tests for actions/_spotify_api.py and spotify_control.py."""

from __future__ import annotations

import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

from actions import _spotify_api, spotify_control


def _http_error(code: int, payload: dict, headers: dict | None = None) -> urllib.error.HTTPError:
    body = io.BytesIO(json.dumps(payload).encode("utf-8"))
    return urllib.error.HTTPError(
        url="https://api.spotify.com/v1/me/player",
        code=code,
        msg="err",
        hdrs=headers or {},
        fp=body,
    )


def _ok_resp(payload: dict, status: int = 200):
    m = MagicMock()
    m.status = status
    m.read.return_value = json.dumps(payload).encode("utf-8")
    m.__enter__ = lambda self: self
    m.__exit__ = lambda self, *args: False
    return m


def test_401_refresh_and_retry():
    creds = {
        "client_id": "cid",
        "client_secret": "sec",
        "access_token": "expired_tok",
        "refresh_token": "rt_tok",
        "expires_at": 0.0,
    }
    with (
        patch.object(_spotify_api, "_get_credentials", return_value=creds),
        patch.object(_spotify_api, "refresh_access_token", return_value="fresh_tok") as mock_ref,
        patch(
            "urllib.request.urlopen",
            side_effect=[
                _http_error(401, {"error": {"message": "The access token expired"}}),
                _ok_resp({"ok": True}),
            ],
        ),
    ):
        res = _spotify_api.request("GET", "/me")
        assert res.ok is True
        assert mock_ref.called


def test_429_bounded_backoff_then_rate_limited():
    creds = {"client_id": "cid", "client_secret": "sec", "access_token": "tok", "refresh_token": "", "expires_at": 0.0}
    with (
        patch.object(_spotify_api, "_get_credentials", return_value=creds),
        patch("time.sleep"),
        patch(
            "urllib.request.urlopen",
            side_effect=[
                _http_error(429, {"error": {"message": "Rate limit"}}, headers={"Retry-After": "3"}),
                _http_error(429, {"error": {"message": "Rate limit"}}, headers={"Retry-After": "3"}),
            ],
        ),
    ):
        res = _spotify_api.request("GET", "/search")
        assert res.ok is False
        assert res.error_kind == _spotify_api.SpotifyErrorKind.RATE_LIMITED


def test_404_no_active_device_wakes_and_retries():
    with (
        patch.object(
            spotify_control,
            "search_spotify_candidates",
            return_value=(
                MagicMock(
                    tier="auto",
                    score=95.0,
                    reason="",
                    best={"title": "Random Access Memories", "artist": "Daft Punk", "id": "alb1", "uri": "spotify:album:alb1"},
                    alternatives=[],
                    candidates=[],
                ),
                "web_api",
                None,
            ),
        ),
        patch.object(_spotify_api, "start_playback", side_effect=[
            _spotify_api.SpotifyAPIResult(ok=False, status_code=404, error_kind=_spotify_api.SpotifyErrorKind.NO_ACTIVE_DEVICE, message="No active device"),
            _spotify_api.SpotifyAPIResult(ok=True, status_code=204, data={}),
        ]),
        patch.object(_spotify_api, "ensure_active_device", return_value="dev123") as mock_wake,
        patch.object(_spotify_api, "set_shuffle", return_value=_spotify_api.SpotifyAPIResult(ok=True)),
        patch.object(spotify_control, "_verify_context_playback", return_value=(True, "Give Life Back to Music")),
        patch("time.sleep"),
    ):
        res = spotify_control.play_music("play the album Random Access Memories by Daft Punk")
        assert mock_wake.called
        assert res["status"] == "done"
        assert res["verified"] is True


def test_403_premium_required_falls_back_with_reason():
    with (
        patch.object(
            spotify_control,
            "search_spotify_candidates",
            return_value=(
                MagicMock(
                    tier="auto",
                    score=92.0,
                    reason="",
                    best={"title": "Discovery", "artist": "Daft Punk", "id": "alb2", "uri": "spotify:album:alb2"},
                    alternatives=[],
                    candidates=[],
                ),
                "web_api",
                None,
            ),
        ),
        patch.object(
            _spotify_api,
            "start_playback",
            return_value=_spotify_api.SpotifyAPIResult(ok=False, status_code=403, error_kind=_spotify_api.SpotifyErrorKind.PREMIUM_REQUIRED, message="Premium required"),
        ),
        patch.object(spotify_control, "launch_spotify", return_value=True),
        patch.object(spotify_control, "_open_spotify_uri", return_value=True),
        patch.object(spotify_control, "get_spotify_active_track", return_value=""),
        patch("time.sleep"),
    ):
        res = spotify_control.play_music("play the album Discovery by Daft Punk")
        assert res["status"] == "unverified"
        assert "Premium" in res["reason"]


def test_context_verification_via_player_state_and_tracklist():
    with patch.object(
        _spotify_api,
        "get_playback_state",
        return_value=_spotify_api.SpotifyAPIResult(
            ok=True,
            status_code=200,
            data={"context": {"uri": "spotify:playlist:pl1"}, "item": {"name": "Track 1", "uri": "spotify:track:t1"}},
        ),
    ):
        ok, name = spotify_control._verify_context_playback("spotify:playlist:pl1", "playlist", "pl1")
        assert ok is True
        assert name == "Track 1"

    # Context URI missing -> tracklist fallback
    with (
        patch.object(
            _spotify_api,
            "get_playback_state",
            return_value=_spotify_api.SpotifyAPIResult(
                ok=True,
                status_code=200,
                data={"context": {}, "item": {"name": "Track 1", "uri": "spotify:track:t1"}},
            ),
        ),
        patch.object(
            _spotify_api,
            "get_album_tracks",
            return_value=_spotify_api.SpotifyAPIResult(
                ok=True,
                status_code=200,
                data={"items": [{"uri": "spotify:track:t1"}]},
            ),
        ),
    ):
        ok2, _ = spotify_control._verify_context_playback("spotify:album:a1", "album", "a1")
        assert ok2 is True
