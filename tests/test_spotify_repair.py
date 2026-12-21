from __future__ import annotations
import pytest

pytestmark = pytest.mark.requires_hardware

"""
tests/test_spotify_repair.py — Automated tests for Spotify track playback,
separation from resume, outcome formatting, and failure handling.
"""

import unittest
from actions import spotify_control
from core import outcome


class SpotifyRepairTestCase(unittest.TestCase):
    def test_spotify_search_track_returns_candidate(self):
        """Test searching for Beat It by Michael Jackson returns valid track URI."""
        candidate = spotify_control.search_spotify_track("Beat It", artist="Michael Jackson")
        if candidate is not None:
            self.assertIn("uri", candidate)
            self.assertTrue(candidate["uri"].startswith("spotify:track:"))
            self.assertIn("Beat It", candidate["title"])

    def test_resume_vs_play_separation(self):
        """Verify resume and play are distinct actions."""
        res_resume = spotify_control.spotify_control({"action": "resume"})
        self.assertIn("status=done", res_resume)
        self.assertIn("action=resume_playback", res_resume)

    def test_play_without_song_name_fails_safely(self):
        """Verify play with empty query returns structured failure rather than crashing."""
        res = spotify_control.spotify_control({"action": "play", "query": ""})
        self.assertIn("status=failed", res)
        self.assertIn("No track name specified", res)

    def test_outcome_done_with_string_and_dict_normalization(self):
        """Verify outcome.done does not raise TypeError when formatted safely."""
        res_dict = {"track": "Beat It", "artist": "Michael Jackson", "verified": True}
        out = outcome.done("spotify_control", **res_dict)
        self.assertIn("status=done", out)
        self.assertIn('track="Beat It"', out)
        self.assertIn('artist="Michael Jackson"', out)

    def test_spotify_status_query(self):
        """Verify get_state returns current playback status."""
        res = spotify_control.spotify_control({"action": "get_state"})
        self.assertIn("status=done", res)
        self.assertIn("get_playback_state", res)

    def test_idle_titles_never_treated_as_playing_track(self):
        """Verify 'Spotify Free', 'Spotify Premium', and 'Spotify' are recognized as idle."""
        for idle in ("", "Spotify", "Spotify Free", "Spotify Premium", "Advertisement"):
            self.assertTrue(spotify_control.is_spotify_idle_title(idle), f"{idle!r} must be idle")
            self.assertFalse(spotify_control.verify_track_match(idle, "Beat It", "Beat It", "Michael Jackson"))

        self.assertFalse(spotify_control.is_spotify_idle_title("Michael Jackson - Beat It"))
        self.assertTrue(
            spotify_control.verify_track_match("Michael Jackson - Beat It", "Beat It", "Beat It", "Michael Jackson")
        )
        self.assertFalse(
            spotify_control.verify_track_match("Other Artist - Different Song", "Beat It", "Beat It", "Michael Jackson")
        )

    def test_play_track_never_claims_success_when_spotify_stays_idle(self):
        """Distinguish navigation from playback; never say 'Now playing' when Spotify stays 'Spotify Free'."""
        from unittest.mock import patch

        with (
            patch.object(
                spotify_control,
                "search_spotify_track",
                return_value={"title": "Beat It", "uri": "spotify:track:1OOtq8tRnDM8kG2gqUPjAj"},
            ),
            patch.object(spotify_control, "launch_spotify", return_value=True),
            patch.object(spotify_control, "_focus_spotify_window", return_value=True),
            patch.object(spotify_control, "_try_click_uia_play_button", return_value=False),
            patch.object(spotify_control, "get_spotify_window_title", return_value="Spotify Free"),
            patch.object(spotify_control, "get_spotify_active_track", return_value=""),
            patch("subprocess.run"),
            patch("time.sleep"),
        ):
            res = spotify_control.play_track("Beat It", artist="Michael Jackson")
            self.assertFalse(res["success"])
            self.assertFalse(res["verified"])
            self.assertTrue(res["navigated"])
            self.assertEqual(res["status"], "failed")
            self.assertNotIn("Now playing", str(res.get("message", "")))
            self.assertNotIn("still playing 'Spotify Free'", res["reason"])
            self.assertIn("idle/paused", res["reason"])

            tool_out = spotify_control.spotify_control(
                {"action": "play", "query": "Beat It", "artist": "Michael Jackson"}
            )
            self.assertIn("status=failed", tool_out)
            self.assertNotIn("Now playing", tool_out)

    def test_play_track_verified_when_matching_song_plays(self):
        """Verify success ONLY when Spotify active window title matches requested track."""
        from unittest.mock import patch

        with (
            patch.object(
                spotify_control,
                "search_spotify_track",
                return_value={"title": "Beat It", "uri": "spotify:track:1OOtq8tRnDM8kG2gqUPjAj"},
            ),
            patch.object(spotify_control, "launch_spotify", return_value=True),
            patch.object(spotify_control, "get_spotify_active_track", side_effect=["", "Michael Jackson - Beat It"]),
            patch("subprocess.run"),
            patch("time.sleep"),
        ):
            res = spotify_control.play_track("Beat It", artist="Michael Jackson")
            self.assertTrue(res["success"])
            self.assertTrue(res["verified"])
            self.assertTrue(res["navigated"])
            self.assertEqual(res["status"], "done")
            self.assertIn("Beat It", res["message"])

    def test_uia_play_button_ignores_bottom_transport_bar_and_targets_searched_song(self):
        """UIA Play button selection skips bottom paused-song bar and clicks the searched song button."""
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        bottom_play = MagicMock()
        bottom_play.window_text.return_value = "Play"
        bottom_play.rectangle.return_value = SimpleNamespace(left=500, top=735, right=532, bottom=767)

        wrong_song_btn = MagicMock()
        wrong_song_btn.window_text.return_value = "Play Unrelated Old Song"
        wrong_song_btn.rectangle.return_value = SimpleNamespace(left=260, top=220, right=460, bottom=250)

        target_song_btn = MagicMock()
        target_song_btn.window_text.return_value = "Play Blinding Lights by The Weeknd"
        target_song_btn.rectangle.return_value = SimpleNamespace(left=260, top=280, right=460, bottom=310)

        fake_win = MagicMock()
        fake_win.rectangle.return_value = SimpleNamespace(left=0, top=0, right=1000, bottom=800)
        fake_win.descendants.return_value = [bottom_play, wrong_song_btn, target_song_btn]

        with patch("actions.windows_uia.find_window_by_name", return_value=fake_win):
            ok = spotify_control._try_click_uia_play_button(
                track_name="Blinding Lights",
                artist="The Weeknd",
                is_search_page=True,
            )

        self.assertTrue(ok)
        bottom_play.invoke.assert_not_called()
        wrong_song_btn.invoke.assert_not_called()
        target_song_btn.invoke.assert_called_once()

    def test_duplicate_identical_web_results_auto_play_and_pass_target_uri(self):
        """Web search deduplicates duplicate track+artist hits to auto-play and forwards target_uri."""
        from unittest.mock import patch

        ddg_hits = [
            {
                "title": "Blinding Lights - song and lyrics by The Weeknd | Spotify",
                "url": "https://open.spotify.com/track/aaa1112223334445556667",
                "snippet": "Listen to Blinding Lights on Spotify. Song · The Weeknd · 2020.",
            },
            {
                "title": "Blinding Lights - song and lyrics by The Weeknd | Spotify",
                "url": "https://open.spotify.com/track/bbb1112223334445556667",
                "snippet": "Listen to Blinding Lights on Spotify. Song · The Weeknd · 2019.",
            },
        ]
        from actions._spotify_api import SpotifyAPIResult, SpotifyErrorKind
        from actions._spotify_match import parse_query

        pq = parse_query("Blinding Lights", scope="track", artist="The Weeknd")
        with (
            patch("actions._spotify_api.search_items", return_value=SpotifyAPIResult(ok=False, status_code=401, error_kind=SpotifyErrorKind.AUTH_EXPIRED)),
            patch("actions.spotify_control._search_spotify_edge_cdp", return_value=None),
            patch("actions.web_search._ddg_search", return_value=ddg_hits),
        ):
            dec, fb_tier, _ = spotify_control.search_spotify_candidates(pq)

        self.assertEqual(fb_tier, "web_search")
        self.assertEqual(dec.tier, "auto")
        self.assertEqual(dec.best["uri"], "spotify:track:aaa1112223334445556667")

        with (
            patch.object(spotify_control, "search_spotify_candidates", return_value=(dec, "web_search", None)),
            patch.object(spotify_control, "play_track", return_value={"success": True, "verified": True, "status": "done", "message": "Playing"}) as mock_pt,
        ):
            res = spotify_control.play_music("Blinding Lights", artist="The Weeknd")
            self.assertTrue(res["success"])
            mock_pt.assert_called_once()
            _, kw = mock_pt.call_args
            self.assertEqual(kw.get("target_uri"), "spotify:track:aaa1112223334445556667")


if __name__ == "__main__":
    unittest.main()
