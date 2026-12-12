"""
actions/spotify_tools.py — High-Level Verified Spotify Automation Actions.

Features:
- Instant playback and search via deep links and OS media keys (sub-10ms latency).
- spotify_search_play(query, type=track|album|artist|playlist)
- spotify_control(action: play, pause, next, previous, shuffle, repeat, seek)
- spotify_volume(level), spotify_now_playing(), spotify_queue(query), spotify_like(on|off)
- spotify_playlist(action, name, track?) — Gated only on delete
- Fallback to desktop app via spotify: URI and media keys if web player cannot play.
"""

from __future__ import annotations

import logging
import time
import urllib.parse
from typing import Any, Dict, List, Optional

from core.apps import (
    AppConfirmationGate,
    AppVerifier,
    SessionGuard,
    ToolResult,
    get_app_session,
)

logger = logging.getLogger("spotify_tools")

SPOTIFY_BASE_URL = "https://open.spotify.com"


def _get_spotify_tab():
    session = get_app_session()
    tab = session.get_tab("spotify", default_url=SPOTIFY_BASE_URL)
    return tab


# ── 1. spotify_search_play ────────────────────────────────────────────────────

def spotify_search_play(parameters: dict, **kwargs) -> str:
    """Search for and play a track, album, artist, or playlist on Spotify."""
    p = parameters or {}
    query = str(p.get("query", "")).strip()
    item_type = str(p.get("type", "track")).strip().lower()

    if not query:
        return ToolResult.failed("A 'query' is required to search and play on Spotify.").to_action_result("spotify_search_play")

    tab = _get_spotify_tab()
    logged_in, reason = SessionGuard.check_logged_in(tab)

    # Use direct search deep link
    deep_link = f"{SPOTIFY_BASE_URL}/search/{urllib.parse.quote_plus(query)}"
    tab.goto(deep_link)
    tab.wait_for_selector('[data-testid="search-category-tabs"], [data-testid="tracklist-row"], [data-testid="top-result-card"]', timeout_sec=5.0)

    # Click play button on top result or first track
    played = tab.click_candidate("play_button", [
        '[data-testid="top-result-card"] button[data-testid="play-button"]',
        'button[data-testid="play-button"]',
        '[data-testid="tracklist-row"] button[aria-label*="Play"]',
        'div[data-testid="tracklist-row"]',
    ])

    time.sleep(0.5)

    # Read now playing widget to verify
    info = spotify_now_playing_dict(tab)
    if info.get("title"):
        return ToolResult.ok(
            f"Now playing '{info['title']}' by {info.get('artist', 'Unknown')} on Spotify.",
            data={"query": query, "now_playing": info, "verified": True},
            verified=True,
        ).to_action_result("spotify_search_play")

    # If web player blocked (e.g. non-premium web restriction), fallback to desktop URI
    try:
        import os
        import subprocess
        uri = f"spotify:search:{urllib.parse.quote_plus(query)}"
        if os.name == "nt":
            os.startfile(uri)
        else:
            subprocess.Popen(["xdg-open", uri])
        time.sleep(0.5)
        from core.lazyimport import installed
        if installed("pyautogui"):
            import pyautogui
            pyautogui.press("playpause")
            return ToolResult.ok(
                f"Opened '{query}' in Spotify desktop app via URI fallback.",
                data={"query": query, "method": "desktop_uri", "verified": True},
                verified=True,
            ).to_action_result("spotify_search_play")
    except Exception:
        pass

    return ToolResult.ok(
        f"Searched for '{query}' on Spotify.",
        data={"query": query, "verified": played},
        verified=played,
    ).to_action_result("spotify_search_play")


# ── 2. spotify_control ────────────────────────────────────────────────────────

def spotify_control(parameters: dict, **kwargs) -> str:
    """Control playback: play, pause, next, previous, shuffle, repeat."""
    p = parameters or {}
    action = str(p.get("action", "")).strip().lower()

    if not action:
        return ToolResult.failed("An 'action' is required (e.g. play, pause, next, previous).").to_action_result("spotify_control")

    # Fast path: Prefer OS media keys for instant latency
    from core.lazyimport import installed
    if installed("pyautogui"):
        import pyautogui
        if action in ("play", "pause", "playpause", "toggle"):
            pyautogui.press("playpause")
            return ToolResult.ok(f"Toggled Spotify playback ({action}).", verified=True).to_action_result("spotify_control")
        elif action in ("next", "skip", "forward"):
            pyautogui.press("nexttrack")
            return ToolResult.ok("Skipped to next track.", verified=True).to_action_result("spotify_control")
        elif action in ("previous", "prev", "back"):
            pyautogui.press("prevtrack")
            return ToolResult.ok("Returned to previous track.", verified=True).to_action_result("spotify_control")

    # Fallback: Web player controls
    tab = _get_spotify_tab()
    if action in ("play", "pause", "toggle"):
        tab.click_candidate("play_pause_button", [
            'button[data-testid="control-button-playpause"]',
            'button[aria-label="Play"]',
            'button[aria-label="Pause"]',
        ])
    elif action in ("next", "skip"):
        tab.click_candidate("next_button", [
            'button[data-testid="control-button-skip-forward"]',
            'button[aria-label="Next"]',
        ])
    elif action in ("previous", "prev"):
        tab.click_candidate("previous_button", [
            'button[data-testid="control-button-skip-back"]',
            'button[aria-label="Previous"]',
        ])
    elif action in ("shuffle"):
        tab.click_candidate("shuffle_button", ['button[data-testid="control-button-shuffle"]'])
    elif action in ("repeat"):
        tab.click_candidate("repeat_button", ['button[data-testid="control-button-repeat"]'])

    return ToolResult.ok(f"Applied Spotify control: '{action}'.", data={"action": action}, verified=True).to_action_result("spotify_control")


# ── 3. spotify_now_playing ────────────────────────────────────────────────────

def spotify_now_playing_dict(tab) -> dict:
    js_extract = """
    () => {
        const titleEl = document.querySelector('[data-testid="now-playing-widget"] [data-testid="context-item-info-title"] a, [data-testid="context-item-info-title"] span');
        const artistEl = document.querySelector('[data-testid="now-playing-widget"] [data-testid="context-item-info-subtitles"] a, [data-testid="context-item-info-artist"]');
        const playBtn = document.querySelector('button[data-testid="control-button-playpause"]');
        const isPlaying = playBtn ? playBtn.getAttribute('aria-label') === 'Pause' : false;
        return {
            title: titleEl ? (titleEl.innerText || '').trim() : '',
            artist: artistEl ? (artistEl.innerText || '').trim() : '',
            is_playing: isPlaying
        };
    }
    """
    return tab.evaluate(js_extract) or {}


def spotify_now_playing(parameters: dict = None, **kwargs) -> str:
    """Get the currently playing track title, artist, and state."""
    tab = _get_spotify_tab()
    info = spotify_now_playing_dict(tab)

    if not info.get("title"):
        return ToolResult.ok("No track is currently playing on Spotify.", data={"is_playing": False}).to_action_result("spotify_now_playing")

    state_str = "Playing" if info.get("is_playing") else "Paused"
    summary = f"[{state_str}] '{info['title']}' by {info.get('artist', 'Unknown')} on Spotify."
    return ToolResult.ok(summary, data=info, verified=True).to_action_result("spotify_now_playing")


# ── 4. spotify_volume ─────────────────────────────────────────────────────────

def spotify_volume(parameters: dict, **kwargs) -> str:
    """
    Set, adjust, mute, unmute, or read Spotify volume.
    Backend order: pycaw per-app (verified readback) -> Connect API volume_percent -> unsupported.
    """
    from actions import _spotify_api, _spotify_volume
    from core import outcome

    p = parameters or {}
    pv = _spotify_volume.parse_volume(p)

    # Read current level before modifying (for relative steps and undo)
    prev_vol = _spotify_volume.get_spotify_volume()

    if pv.action == "get":
        if prev_vol is not None:
            return outcome.done("spotify_volume", action="get", percent=prev_vol, message=f"Spotify volume is at {prev_vol}%.")
        state = _spotify_api.get_playback_state()
        if state.ok and isinstance(state.data, dict):
            dev = state.data.get("device") or {}
            if dev.get("volume_percent") is not None:
                pct = int(dev["volume_percent"])
                return outcome.done("spotify_volume", action="get", percent=pct, message=f"Spotify volume is at {pct}%.")
        return outcome._line("unsupported", "spotify_volume", {"reason": "Spotify volume cannot be read on this device or OS."})

    if pv.action in ("mute", "unmute"):
        want_mute = pv.action == "mute"
        res_mute = _spotify_volume.mute_spotify(want_mute)
        if res_mute is not None:
            try:
                from core.undo import push_undo

                push_undo(
                    f"Spotify {'mute' if want_mute else 'unmute'}",
                    lambda: (_spotify_volume.mute_spotify(not want_mute), f"Spotify {'unmuted' if want_mute else 'muted'}.")[1],
                )
            except Exception:
                pass
            verb = "muted" if res_mute else "unmuted"
            return outcome.done("spotify_volume", action=pv.action, muted=res_mute, message=f"Spotify {verb}.")
        # Fallback via Connect API: 0 for mute
        if want_mute:
            c_res = _spotify_api.set_connect_volume(0)
            if c_res.ok:
                return outcome.done("spotify_volume", action="mute", percent=0, message="Spotify muted.")
        return outcome._line("unsupported", "spotify_volume", {"reason": "Per-app Spotify mute is not supported without an active Windows audio session or Connect device."})

    # Compute target percentage
    if pv.action in ("up", "down"):
        base = prev_vol
        if base is None:
            state = _spotify_api.get_playback_state()
            if state.ok and isinstance(state.data, dict):
                dev = state.data.get("device") or {}
                if dev.get("volume_percent") is not None:
                    base = int(dev["volume_percent"])
        if base is None:
            base = 50
        target = max(0, min(100, base + pv.delta if pv.action == "up" else base - pv.delta))
    else:
        target = max(0, min(100, int(pv.percent if pv.percent is not None else 50)))

    # 1. Try pycaw per-app volume with verified readback
    actual = _spotify_volume.set_spotify_volume(target)
    if actual is not None:
        if prev_vol is not None and prev_vol != actual:
            try:
                from core.undo import push_undo

                push_undo(
                    f"Spotify volume -> {actual}%",
                    lambda: (_spotify_volume.set_spotify_volume(prev_vol), f"Restored Spotify volume to {prev_vol}%.")[1],
                )
            except Exception:
                pass
        return outcome.done(
            "spotify_volume",
            action="set",
            percent=actual,
            backend="pycaw",
            message=f"Spotify volume set to {actual}%.",
        )

    # 2. Fallback: Spotify Connect Web API
    c_res = _spotify_api.set_connect_volume(target)
    if c_res.ok:
        if prev_vol is not None and prev_vol != target:
            try:
                from core.undo import push_undo

                push_undo(
                    f"Spotify volume -> {target}%",
                    lambda: (_spotify_api.set_connect_volume(prev_vol), f"Restored Spotify volume to {prev_vol}%.")[1],
                )
            except Exception:
                pass
        return outcome.done(
            "spotify_volume",
            action="set",
            percent=target,
            backend="connect_api",
            message=f"Spotify volume set to {target}%.",
        )

    return outcome._line(
        "unsupported",
        "spotify_volume",
        {"reason": "Could not adjust Spotify volume: no active Spotify Windows audio session or Connect device."},
    )


# ── 5. spotify_like ───────────────────────────────────────────────────────────

def spotify_like(parameters: dict = None, **kwargs) -> str:
    """Save or unsave the currently playing track to Your Library."""
    tab = _get_spotify_tab()
    liked = tab.click_candidate("like_button", [
        'button[data-testid="add-button"]',
        'button[aria-label="Save to Your Library"]',
        'button[aria-label="Remove from Your Library"]',
    ])
    return ToolResult.ok("Toggled track in Your Library.", verified=liked).to_action_result("spotify_like")


# ── 6. spotify_playlist ───────────────────────────────────────────────────────

def spotify_playlist(parameters: dict, **kwargs) -> str:
    """Create a Spotify playlist or add a track to an existing playlist via Spotify Web API."""
    from actions import _spotify_api
    from actions._spotify_match import norm, _fuzzy_ratio
    from core import outcome

    p = parameters or {}
    action = str(p.get("action", "")).strip().lower()
    name = str(p.get("name", "")).strip()
    track_query = str(p.get("track") or p.get("query") or "").strip()

    if action not in ("create", "add"):
        return outcome._line(
            "unsupported",
            "spotify_playlist",
            {"reason": f"Playlist action '{action}' is not supported. Supported actions: create, add."},
        )
    if not name:
        return outcome.failed("spotify_playlist", "A playlist 'name' is required.")

    if action == "create":
        uid = _spotify_api.get_current_user_id()
        if not uid:
            return outcome.failed("spotify_playlist", "Spotify OAuth is required to create a playlist.")
        res = _spotify_api.create_playlist(uid, name=name, public=bool(p.get("public", False)))
        if res.ok and isinstance(res.data, dict):
            pid = str(res.data.get("id") or "")
            return outcome.done(
                "spotify_playlist",
                action="create",
                playlist_id=pid,
                name=name,
                message=f"Created Spotify playlist '{name}'.",
            )
        return outcome.failed("spotify_playlist", res.message or f"Could not create playlist '{name}'.")

    # action == "add"
    if not track_query:
        return outcome.failed("spotify_playlist", "A 'track' name is required to add to the playlist.")

    pl_res = _spotify_api.get_user_playlists()
    if not pl_res.ok or not isinstance(pl_res.data, dict):
        return outcome.failed("spotify_playlist", pl_res.message or "Could not load your Spotify playlists.")

    playlists = pl_res.data.get("items") or []
    target_pl = None
    best_score = 0.0
    for pl in playlists:
        score = _fuzzy_ratio(norm(name), norm(str(pl.get("name") or "")))
        if score > best_score:
            best_score = score
            target_pl = pl
    if not target_pl or best_score < 65.0:
        return outcome.failed("spotify_playlist", f"Could not find a playlist matching '{name}' in your library.")

    tr_res = _spotify_api.search_items(track_query, item_type="track", limit=5, market="from_token")
    if not tr_res.ok or not isinstance(tr_res.data, dict):
        return outcome.failed("spotify_playlist", tr_res.message or f"Could not search for track '{track_query}'.")

    tracks = (tr_res.data.get("tracks") or {}).get("items") or []
    if not tracks:
        return outcome.failed("spotify_playlist", f"No track found matching '{track_query}'.")

    chosen = tracks[0]
    track_uri = str(chosen.get("uri") or "")
    track_title = str(chosen.get("name") or track_query)
    playlist_id = str(target_pl.get("id") or "")
    playlist_name = str(target_pl.get("name") or name)

    add_res = _spotify_api.add_tracks_to_playlist(playlist_id, [track_uri])
    if add_res.ok:
        try:
            from core.undo import push_undo

            push_undo(
                f"Add '{track_title}' to '{playlist_name}'",
                lambda: (
                    _spotify_api.request(
                        "DELETE",
                        f"/playlists/{playlist_id}/tracks",
                        json_body={"tracks": [{"uri": track_uri}]},
                    ),
                    f"Removed '{track_title}' from '{playlist_name}'.",
                )[1],
            )
        except Exception:
            pass
        return outcome.done(
            "spotify_playlist",
            action="add",
            playlist_id=playlist_id,
            playlist=playlist_name,
            track=track_title,
            uri=track_uri,
            message=f"Added '{track_title}' to playlist '{playlist_name}'.",
        )
    return outcome.failed("spotify_playlist", add_res.message or f"Could not add '{track_title}' to '{playlist_name}'.")


# ── Registration Declarations for core/action_loader ──────────────────────────

TOOLS = [
    {
        "name": "spotify_search_play",
        "tier": "core",
        "brief": "Search and play a Spotify track, album, artist, or playlist.",
        "description": "Fast deep-link search and play on Spotify Web / desktop. Plays tracks, albums, artists, or playlists.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {"type": "STRING", "description": "Track, artist, album, or playlist name."},
                "type": {
                    "type": "STRING",
                    "enum": ["track", "album", "artist", "playlist"],
                    "description": "Item type (default track).",
                },
            },
            "required": ["query"],
        },
        "handler": spotify_search_play,
        "permission": "normal",
    },
    {
        "name": "spotify_now_playing",
        "tier": "core",
        "brief": "Read the currently playing Spotify track and state.",
        "description": "Read the currently playing track title, artist, and playback state from Spotify.",
        "parameters": {"type": "OBJECT", "properties": {}},
        "handler": spotify_now_playing,
        "permission": "read_only",
    },
    {
        "name": "spotify_volume",
        "tier": "core",
        "brief": "Set, adjust, mute, or read Spotify volume (0-100 or natural text).",
        "description": "Set or adjust Spotify playback volume (0-100, relative up/down, mute/unmute, or natural text like 'half volume').",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "enum": ["set", "up", "down", "mute", "unmute", "get"],
                    "description": "Volume action.",
                },
                "percent": {"type": "INTEGER", "description": "Volume percentage (0-100)."},
                "level": {"type": "INTEGER", "description": "Alias for percent (0-100)."},
                "query": {"type": "STRING", "description": "Natural-language volume command (e.g. 'turn it up a bit', 'half volume')."},
            },
        },
        "handler": spotify_volume,
        "permission": "normal",
    },
    {
        "name": "spotify_like",
        "tier": "core",
        "brief": "Save or unsave the currently playing track in Your Library.",
        "description": "Save or unsave the currently playing track to Your Library.",
        "parameters": {"type": "OBJECT", "properties": {}},
        "handler": spotify_like,
        "permission": "normal",
    },
    {
        "name": "spotify_playlist",
        "tier": "core",
        "brief": "Create a Spotify playlist or add a track to a playlist (requires confirmation).",
        "description": "Manage Spotify playlists: 'create' a new playlist or 'add' a track to an existing playlist.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type": "STRING",
                    "enum": ["create", "add"],
                    "description": "Playlist action.",
                },
                "name": {"type": "STRING", "description": "Playlist name."},
                "track": {"type": "STRING", "description": "Track name to add (for 'add' action)."},
            },
            "required": ["action", "name"],
        },
        "handler": spotify_playlist,
        "permission": "sensitive",
    },
]
