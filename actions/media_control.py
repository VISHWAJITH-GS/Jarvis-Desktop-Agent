"""
actions/media_control.py — Universal Windows Media & Music Controller for JARVIS.

Capabilities:
- Play requested songs, artists, or genres
- Search for a song or artist without starting playback
- Pause / Resume playback across Spotify and Windows media sessions
- Skip to next track / Play previous track
- Adjust volume (up, down, set percentage)
- Identify currently playing media ("What song is playing?")
- Distinct handling of search vs play
"""

from __future__ import annotations

import time

from core import outcome
from core.lazyimport import LazyModule, installed
from actions import spotify_control, windows_control

_PYAUTOGUI = installed("pyautogui")
pyautogui = LazyModule("pyautogui")


def get_current_playing_media() -> outcome.ActionResult:
    """Identify currently playing media from Spotify or active media windows."""
    # Check Spotify first
    sp_title = spotify_control.get_spotify_window_title()
    if sp_title and not spotify_control.is_spotify_idle_title(sp_title):
        return outcome.ActionResult(
            status=outcome.STATUS_DONE,
            action="get_current_playing_media",
            success=True,
            verified=True,
            message=f"Currently playing on Spotify: '{sp_title}'.",
            data={"source": "Spotify", "title": sp_title},
            evidence=f"Retrieved from Spotify window title: '{sp_title}'",
        )

    # Check all laptop media sessions (GSMTC + active audio processes)
    try:
        from actions._windows_media import list_all_media_sessions

        sessions = list_all_media_sessions()
        if sessions:
            top = next((s for s in sessions if s.get("playing")), sessions[0])
            src = str(top.get("source") or "Media")
            title = str(top.get("title") or src)
            artist = str(top.get("artist") or "")
            label = f"{artist} - {title}" if (artist and artist.lower() != src.lower() and artist.lower() not in title.lower()) else title
            return outcome.ActionResult(
                status=outcome.STATUS_DONE,
                action="get_current_playing_media",
                success=True,
                verified=True,
                message=f"Currently playing on {src}: '{label}'.",
                data={"source": src, "title": label, "sessions": sessions},
                evidence=f"Detected {len(sessions)} media session(s) on laptop via {top.get('backend', 'gsmtc')}.",
            )
    except Exception:
        pass

    return outcome.ActionResult(
        status=outcome.STATUS_DONE,
        action="get_current_playing_media",
        success=True,
        verified=True,
        message="No media is currently playing (Spotify and media players are paused or idle).",
        data={"source": "None", "title": ""},
        evidence="No active media playback titles detected.",
    )


def media_control(parameters: dict = None, player=None, **kwargs) -> str:
    """Auto-discovered tool handler for universal music and media commands."""
    p = dict(parameters or {})
    p.update(kwargs)

    action = (p.get("action") or "play").lower().strip()
    query = (p.get("query") or p.get("song") or p.get("track") or "").strip()
    artist = (p.get("artist") or "").strip()

    if action in ("play", "play_song", "play_track", "start"):
        if not query:
            # If no song specified, resume playback
            return media_control({"action": "resume"}, player=player)
        return spotify_control.spotify_control({"action": "play", "query": query, "artist": artist}, player=player)

    if action in ("search", "find_song", "search_song"):
        return spotify_control.spotify_control({"action": "search", "query": query, "artist": artist}, player=player)

    if action in ("pause", "stop_music", "pause_music"):
        from actions._windows_media import control_media_session

        ok, _ = control_media_session("pause", app_id=str(p.get("app_id") or ""))
        if not ok and _PYAUTOGUI:
            pyautogui.press("playpause")
            time.sleep(0.3)
        return outcome.done("media_control", action="pause", message="Playback paused.")

    if action in ("resume", "continue_music", "resume_music", "unpause"):
        from actions._windows_media import control_media_session

        ok, _ = control_media_session("resume", app_id=str(p.get("app_id") or ""))
        if not ok and _PYAUTOGUI:
            pyautogui.press("playpause")
            time.sleep(0.3)
        return outcome.done("media_control", action="resume", message="Playback resumed.")

    if action in ("next", "skip", "next_track", "skip_track"):
        from actions._windows_media import control_media_session

        ok, _ = control_media_session("next", app_id=str(p.get("app_id") or ""))
        if not ok and _PYAUTOGUI:
            pyautogui.press("nexttrack")
        time.sleep(0.3)
        info = get_current_playing_media()
        return outcome.done("media_control", action="next", message=f"Skipped to next track ({info.message}).")

    if action in ("previous", "prev", "previous_track", "back"):
        from actions._windows_media import control_media_session

        ok, _ = control_media_session("previous", app_id=str(p.get("app_id") or ""))
        if not ok and _PYAUTOGUI:
            pyautogui.press("prevtrack")
        time.sleep(0.3)
        info = get_current_playing_media()
        return outcome.done("media_control", action="previous", message=f"Returned to previous track ({info.message}).")

    if action in (
        "current",
        "what_is_playing",
        "now_playing",
        "status",
        "identify",
        "get_current_playing_media",
        "current_playing",
    ):
        res = get_current_playing_media()
        return res.to_speech_text()

    if action in ("volume_up", "louder"):
        curr = windows_control.get_volume()
        target = min(100, curr + 10)
        return windows_control.windows_control({"action": "set_volume", "value": target})

    if action in ("volume_down", "softer", "quieter"):
        curr = windows_control.get_volume()
        target = max(0, curr - 10)
        return windows_control.windows_control({"action": "set_volume", "value": target})

    if action in ("set_volume", "volume"):
        val = p.get("value") or query or "50"
        return windows_control.windows_control({"action": "set_volume", "value": val})

    return outcome.failed("media_control", f"Unknown media action: '{action}'")


TOOL = {
    "name": "media_control",
    "description": (
        "Universal music and media player controller: "
        "- play: play a requested song or artist (e.g. 'Play AR Rahman songs', 'Play Beat It by Michael Jackson', query='...', artist='...'). "
        "- search: search for a song or artist without starting playback. "
        "- pause: pause music playback. "
        "- resume: resume paused music playback. "
        "- next: skip to next track. "
        "- previous: play previous track. "
        "- current: identify currently playing song ('What song is playing?'). "
        "- set_volume / volume_up / volume_down: adjust media volume. "
        "Use this tool whenever the user gives any music, media or playback command."
    ),
    "brief": "Plays songs, pauses, resumes, skips, controls volume, and identifies currently playing music.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "play | search | pause | resume | next | previous | current | set_volume | volume_up | volume_down",
            },
            "query": {
                "type": "STRING",
                "description": "Song title, artist, or query (e.g. 'AR Rahman songs', 'Beat It', 'shape of you').",
            },
            "artist": {
                "type": "STRING",
                "description": "Artist or performer name (e.g. 'AR Rahman', 'Michael Jackson').",
            },
            "value": {
                "type": "STRING",
                "description": "Volume percentage (0-100) if adjusting volume.",
            },
        },
        "required": ["action"],
    },
    "handler": media_control,
}
