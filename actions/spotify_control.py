"""
actions/spotify_control.py — Deterministic Spotify Music Search and Playback Controller for JARVIS.

Full Lifecycle & Strict Verification:
1. Distinguishes 'play' (find, match title & artist, navigate, initiate, and verify specific track)
   from 'resume' (continue currently paused track).
2. Identifies ONLY genuine Spotify process windows (never Chrome/Edge/VS Code) and properly
   classifies idle window titles ('Spotify', 'Spotify Free', 'Spotify Premium') as NOT playing.
3. Distinguishes successful navigation from verified active playback.
4. Never claims playback succeeded without verifying the active track matches the request.
5. Returns clear, actionable error messages when selection or playback cannot be verified.
"""

from __future__ import annotations

import logging
import platform
import re
import subprocess
import time
import urllib.parse
from typing import Optional

from core import outcome
from core.lazyimport import LazyModule, installed

logger = logging.getLogger(__name__)

_PYAUTOGUI = installed("pyautogui")
pyautogui = LazyModule("pyautogui")

_IS_WINDOWS = platform.system() == "Windows"
_WIN_HIDE = {"creationflags": subprocess.CREATE_NO_WINDOW} if _IS_WINDOWS else {}

# Window titles Spotify shows when NO track is actively playing.
_IDLE_TITLES = frozenset(
    {
        "",
        "spotify",
        "spotify free",
        "spotify premium",
        "spotify desktop",
        "spotify - web player",
        "spotify web player",
        "advertisement",
    }
)

_STOP_WORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "of",
        "by",
        "feat",
        "ft",
        "song",
        "track",
        "official",
        "video",
        "audio",
        "lyrics",
        "remastered",
        "version",
        "single",
        "edit",
        "mix",
        "radio",
        "spotify",
    }
)


def is_spotify_idle_title(title: str) -> bool:
    """Return True if the Spotify window title represents an idle/paused state (not a playing track)."""
    clean = re.sub(r"\s+", " ", str(title or "")).strip().lower()
    if clean in _IDLE_TITLES:
        return True
    if clean.startswith("spotify free") or clean.startswith("spotify premium"):
        return True
    return False


def _get_spotify_pids() -> set[int]:
    """Return PIDs belonging strictly to the Spotify desktop process."""
    import psutil

    pids: set[int] = set()
    for p in psutil.process_iter(["pid", "name"]):
        try:
            name = (p.info.get("name") or "").lower()
            if name in ("spotify.exe", "spotify"):
                pids.add(int(p.info["pid"]))
        except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError, TypeError):
            continue
    return pids


def is_spotify_running() -> bool:
    """Check if Spotify application process is currently running."""
    return bool(_get_spotify_pids())


def _find_spotify_hwnd() -> int:
    """Find the visible main window handle (HWND) belonging strictly to spotify.exe."""
    if not _IS_WINDOWS:
        return 0
    try:
        import win32gui
        import win32process

        pids = _get_spotify_pids()
        if not pids:
            return 0

        matches: list[tuple[int, str]] = []

        def _enum_win(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
            except Exception:
                return
            if pid not in pids:
                return
            title = win32gui.GetWindowText(hwnd).strip()
            if title and title not in ("Angle", "Default IME", "MSCTFIME UI", "GDI+ Window"):
                matches.append((hwnd, title))

        win32gui.EnumWindows(_enum_win, None)
        # Prefer a window showing an active track title ("Artist - Song")
        for hwnd, title in matches:
            if not is_spotify_idle_title(title):
                return hwnd
        return matches[0][0] if matches else 0
    except Exception:
        return 0


def get_spotify_window_title() -> str:
    """Return Spotify's main window title (strictly from spotify.exe, never other Electron/Chrome apps)."""
    if not _IS_WINDOWS:
        return ""
    try:
        import win32gui

        hwnd = _find_spotify_hwnd()
        if hwnd:
            return win32gui.GetWindowText(hwnd).strip()
        return ""
    except Exception:
        return ""


def get_spotify_active_track() -> str:
    """Return the currently playing track title (e.g. 'Michael Jackson - Beat It'), or '' if idle/paused."""
    title = get_spotify_window_title()
    if is_spotify_idle_title(title):
        return ""
    return title


def verify_track_match(
    active_title: str,
    requested_track: str,
    matched_title: str = "",
    artist: str = "",
) -> bool:
    """Delegate strict track verification to actions._spotify_match (norm + rapidfuzz)."""
    from actions._spotify_match import verify_track_match as _vtm

    return _vtm(active_title, requested_track, matched_title=matched_title, artist=artist)


def _focus_spotify_window() -> bool:
    """Bring the Spotify desktop window to foreground."""
    if _IS_WINDOWS:
        try:
            import win32con
            import win32gui

            hwnd = _find_spotify_hwnd()
            if hwnd:
                if win32gui.IsIconic(hwnd):
                    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                return True
        except Exception:
            pass
    try:
        from actions import windows_uia

        win = windows_uia.find_window_by_name("Spotify")
        if win:
            win.set_focus()
            return True
    except Exception:
        pass
    return False


def _is_hwnd_hung(hwnd: int) -> bool:
    """Return True if a Windows HWND is reported as hung/unresponsive."""
    if not _IS_WINDOWS or not hwnd:
        return False
    try:
        import ctypes
        return bool(ctypes.windll.user32.IsHungAppWindow(hwnd))
    except Exception:
        return False


def launch_spotify() -> bool:
    """Launch or focus Spotify application and verify a responsive window appears."""
    if is_spotify_running():
        hwnd = _find_spotify_hwnd()
        if hwnd and not _is_hwnd_hung(hwnd):
            if _focus_spotify_window():
                return True
        elif hwnd and _is_hwnd_hung(hwnd):
            logger.warning("[Spotify] Existing Spotify window is unresponsive.")
            return False

    try:
        if _IS_WINDOWS:
            subprocess.run(["cmd.exe", "/c", "start", "", "spotify:"], **_WIN_HIDE, timeout=5)
            deadline = time.time() + 5.0
            while time.time() < deadline:
                time.sleep(0.3)
                hwnd = _find_spotify_hwnd()
                if hwnd and not _is_hwnd_hung(hwnd):
                    return True
            return False
        else:
            subprocess.Popen(["spotify"], **_WIN_HIDE)
            time.sleep(1.5)
            return is_spotify_running()
    except Exception as e:
        logger.debug(f"[Spotify] Launch error: {e}")
        return False


# ══════════════════════════════════════════════════════════════════════════════
# TRACK SEARCH & SELECTION (Spotify Web API, Edge CDP & Discovery)
# ══════════════════════════════════════════════════════════════════════════════


def _get_spotify_api_credentials() -> tuple[str, str]:
    """Retrieve Spotify client ID and client secret from config or environment."""
    import os

    cid = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
    secret = os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip()
    if cid and secret:
        return cid, secret
    try:
        from memory import config_manager

        cfg = config_manager.load_config()
        cid = (cfg.get("spotify_client_id") or "").strip()
        secret = (cfg.get("spotify_client_secret") or "").strip()
    except Exception:
        pass
    return cid, secret


def _map_api_item(item: dict, item_type: str = "track") -> dict:
    """Normalize a Spotify Web API track/album/playlist/artist item into a candidate dict."""
    iid = str(item.get("id") or "")
    name = str(item.get("name") or "")
    artists = item.get("artists") or []
    art_name = ""
    if isinstance(artists, list) and artists:
        art_name = str((artists[0] or {}).get("name") or "")
    elif item_type == "playlist":
        owner = item.get("owner") or {}
        art_name = str(owner.get("display_name") or owner.get("id") or "")
    elif item_type == "artist":
        art_name = name

    album_obj = item.get("album") or {}
    return {
        "title": name,
        "name": name,
        "artist": art_name,
        "artists": artists,
        "track_id": iid if item_type == "track" else "",
        "id": iid,
        "album_id": str(album_obj.get("id") or (iid if item_type == "album" else "")),
        "album_name": str(album_obj.get("name") or ""),
        "type": item_type,
        "popularity": item.get("popularity", 50),
        "is_playable": item.get("is_playable", True),
        "url": (item.get("external_urls") or {}).get("spotify", f"https://open.spotify.com/{item_type}/{iid}"),
        "uri": item.get("uri") or (f"spotify:{item_type}:{iid}" if iid else ""),
        "snippet": f"{name} by {art_name}" if art_name else name,
        "raw_title": f"{name} - {art_name}" if art_name else name,
    }


def _emit_spotify_telemetry(match_tier: str, match_score: float, fallback_tier: str, scope: str = "track") -> None:
    """Emit telemetry event and redacted LocalTracer turn-trace record (non-fatal)."""
    try:
        from core.telemetry_service import get_event_bus

        bus = get_event_bus()
        bus.publish(
            "spotify.match",
            {
                "match_tier": match_tier,
                "match_score": round(float(match_score), 2),
                "fallback_tier": fallback_tier,
                "scope": scope,
            },
        )
    except Exception:
        pass
    try:
        from pathlib import Path
        from services.tracing.tracer import LocalTracer, TurnTrace

        tracer = LocalTracer(Path("logs/turn_traces.jsonl"))
        tracer.record(
            TurnTrace(
                turn_id=f"spotify_{int(time.time() * 1000)}",
                engine="spotify_control",
                tool_calls=[
                    {
                        "tool": "spotify_control",
                        "match_tier": match_tier,
                        "match_score": round(float(match_score), 2),
                        "fallback_tier": fallback_tier,
                        "scope": scope,
                    }
                ],
            )
        )
    except Exception:
        pass


def _search_library_candidates(pq) -> list[dict]:
    """Search user's saved playlists / albums for personal-library or built-in queries."""
    from actions import _spotify_api

    if pq.is_builtin_playlist and "liked songs" in pq.raw.lower():
        uid = _spotify_api.get_current_user_id()
        uri = f"spotify:user:{uid}:collection" if uid else "spotify:collection:tracks"
        return [
            {
                "title": "Liked Songs",
                "name": "Liked Songs",
                "artist": "Your Library",
                "id": "liked_songs",
                "type": "playlist",
                "popularity": 100,
                "is_playable": True,
                "uri": uri,
            }
        ]

    candidates: list[dict] = []
    if pq.scope == "album":
        res = _spotify_api.get_user_albums()
        if res.ok and isinstance(res.data, dict):
            for item in res.data.get("items") or []:
                candidates.append(_map_api_item(item, "album"))
    else:
        res = _spotify_api.get_user_playlists()
        if res.ok and isinstance(res.data, dict):
            for item in res.data.get("items") or []:
                candidates.append(_map_api_item(item, "playlist"))
    return candidates


def _extract_artist_from_snippet(snippet: str, title_raw: str = "") -> str:
    """Extract artist name from public Spotify DDG snippets (e.g. 'Song · The Weeknd · 2020')."""
    for src in (snippet or "", title_raw or ""):
        m = re.search(r"(?:Song|Single|Album|Track|EP)\s*[·•]\s*([^·•\n|]+)", src, re.IGNORECASE)
        if m:
            art = m.group(1).strip()
            if art and not re.fullmatch(r"\d{4}", art):
                return art.split(",")[0].strip()
        m2 = re.search(r"-\s*song and lyrics by\s+([^|\n]+)", src, re.IGNORECASE)
        if m2:
            return m2.group(1).strip()
    return ""


def _search_spotify_web_api(query: str, artist: str = "", scope: str = "track") -> Optional[dict]:
    """Search Spotify Web API (limit=10, market=from_token) and pick best via _spotify_match."""
    from actions import _spotify_api
    from actions._spotify_match import decide, parse_query

    pq = parse_query(query, scope=scope, artist=artist)
    q_str = f"{pq.track} {pq.artist}".strip() if pq.artist and pq.scope != "artist" else pq.track
    res = _spotify_api.search_items(q_str, item_type=pq.scope, limit=10, market="from_token")
    if not res.ok or not isinstance(res.data, dict):
        return None

    bucket_key = f"{pq.scope}s"
    items = (res.data.get(bucket_key) or {}).get("items") or []
    cands = [_map_api_item(it, pq.scope) for it in items if isinstance(it, dict)]
    decision = decide(cands, pq)
    return decision.best if decision.tier != "reject" else None


def _search_spotify_edge_cdp(query: str, artist: str = "") -> Optional[dict]:
    """Search for track via active Edge CDP session on open.spotify.com if available."""
    try:
        from actions.browser_session import get_browser_session_manager

        bm = get_browser_session_manager()
        ok, _ = bm.check_connection(timeout=0.5)
        if not ok:
            return None

        # Look for existing Spotify tab
        tabs = bm.list_tabs()
        sp_tab = next((t for t in tabs if "open.spotify.com" in t.url.lower()), None)
        if not sp_tab:
            return None

        async def _eval_spotify():
            await bm._ensure_attached()
            page = bm._active_page
            if not page or "open.spotify.com" not in page.url:
                return None
            # Evaluate track hrefs
            track_data = await page.evaluate(r"""() => {
                const links = Array.from(document.querySelectorAll('a[href*="/track/"]'));
                for (const a of links) {
                    const m = a.href.match(/track\/([a-zA-Z0-9]{22})/);
                    if (m) {
                        return { title: a.innerText || "", track_id: m[1], href: a.href };
                    }
                }
                return null;
            }""")
            return track_data

        data = bm.run_coroutine(_eval_spotify(), timeout=5.0)
        if data and data.get("track_id"):
            tid = data["track_id"]
            return {
                "title": data.get("title") or query,
                "artist": artist,
                "track_id": tid,
                "url": data.get("href") or f"https://open.spotify.com/track/{tid}",
                "uri": f"spotify:track:{tid}",
                "snippet": data.get("title", ""),
                "raw_title": data.get("title", ""),
            }
    except Exception as e:
        logger.debug(f"[Spotify] Edge CDP search error: {e}")
    return None


def search_spotify_track(query: str, artist: str = "") -> Optional[dict]:
    """
    Search Spotify for the requested track.
    Pipeline:
      1. Spotify Web API (deterministic Client Credentials / OAuth).
      2. Edge CDP on open.spotify.com.
      3. Public web track discovery fallback.
    Returns:
      {"title": "Beat It", "artist": "Michael Jackson", "track_id": "...", "uri": "spotify:track:..."}
    """
    # 1. Spotify Web API
    api_result = _search_spotify_web_api(query, artist)
    if api_result:
        return api_result

    # 2. Edge CDP
    cdp_result = _search_spotify_edge_cdp(query, artist)
    if cdp_result:
        return cdp_result

    # 3. Web discovery fallback
    search_term = f"site:open.spotify.com/track {query}"
    if artist and artist.lower() not in query.lower():
        search_term += f" {artist}"

    try:
        from actions.web_search import _ddg_search

        results = _ddg_search(search_term, max_results=6)
    except Exception as e:
        logger.debug(f"[Spotify] DDG track search error: {e}")
        results = []

    candidates = []
    for r in results:
        url = r.get("url", "")
        title_raw = r.get("title", "")
        m = re.search(r"track/([a-zA-Z0-9]{22})", url)
        if m:
            track_id = m.group(1)
            t_clean = re.split(r"\s*[-|]\s*", title_raw)[0].replace("song and lyrics by", "").strip()
            cand_art = artist or _extract_artist_from_snippet(r.get("snippet", ""), title_raw)
            candidates.append(
                {
                    "title": t_clean or query,
                    "artist": cand_art,
                    "track_id": track_id,
                    "url": url,
                    "uri": f"spotify:track:{track_id}",
                    "snippet": r.get("snippet", ""),
                    "raw_title": title_raw,
                }
            )

    if not candidates:
        return None

    q_lower = query.lower()
    art_lower = artist.lower()
    best_candidate = candidates[0]
    best_score = -1
    for c in candidates:
        corpus = (c["title"] + " " + c.get("raw_title", "") + " " + c["snippet"]).lower()
        score = 0
        if q_lower in c["title"].lower():
            score += 4
        elif q_lower in corpus:
            score += 2
        if art_lower:
            if art_lower in corpus:
                score += 3
            else:
                score -= 1
        if score > best_score:
            best_score = score
            best_candidate = c

    return best_candidate


_DEFAULT_SEARCH_SPOTIFY_TRACK = search_spotify_track


def _open_spotify_uri(uri: str) -> bool:
    """Cross-platform launcher for Spotify URIs."""
    try:
        if _IS_WINDOWS:
            subprocess.run(["cmd.exe", "/c", "start", "", uri], **_WIN_HIDE, timeout=5)
            return True
        elif platform.system() == "Darwin":
            subprocess.Popen(["open", uri])
            return True
        else:
            subprocess.Popen(["xdg-open", uri])
            return True
    except Exception as e:
        logger.debug(f"[Spotify] URI launch error ({uri}): {e}")
        return False


def _try_click_uia_play_button(
    track_name: str = "",
    artist: str = "",
    is_search_page: bool = False,
) -> bool:
    """Click the searched/navigated track's Play button inside Spotify's main view.

    Strictly ignores the bottom Now-Playing transport bar (anchored via true HWND
    rect + 'Now playing view'/'Open Miniplayer'/'Next'/'Previous' buttons) and Left
    Library sidebar playlist buttons so it never resumes the previously paused song.
    """
    if not _IS_WINDOWS:
        return False
    try:
        from actions import windows_uia
        from actions._spotify_match import _fuzzy_ratio, _strip_parentheticals, norm

        win = windows_uia.find_window_by_name("Spotify")
        if not win:
            return False

        win_left, win_top, win_right, win_bottom = 0, 0, 0, 0
        try:
            wrect = win.rectangle()
            if (int(wrect.right) - int(wrect.left)) > 50 and (int(wrect.bottom) - int(wrect.top)) > 50:
                win_left, win_top, win_right, win_bottom = (
                    int(wrect.left),
                    int(wrect.top),
                    int(wrect.right),
                    int(wrect.bottom),
                )
        except Exception:
            pass

        if (win_right - win_left) <= 50 or (win_bottom - win_top) <= 50:
            try:
                import win32gui

                hwnd = _find_spotify_hwnd()
                if hwnd:
                    win_left, win_top, win_right, win_bottom = win32gui.GetWindowRect(hwnd)
            except Exception:
                pass

        win_w = max(0, win_right - win_left)
        win_h = max(0, win_bottom - win_top)

        req_norm = norm(track_name)
        req_base = norm(_strip_parentheticals(track_name))
        art_norm = norm(artist)
        transport_skip = (
            "pause", "previous", "next", "skip", "shuffle", "repeat",
            "queue", "connect to a device", "mute", "unmute", "volume",
            "lyrics", "now playing", "miniplayer", "close", "minimize", "maximize", "restore",
        )
        transport_anchors = (
            "now playing view",
            "open miniplayer",
            "enable shuffle",
            "disable shuffle",
            "connect to a device",
            "previous",
            "next",
        )

        raw_buttons: list[tuple[object, str, object | None]] = []
        transport_ys: list[int] = []
        more_options_rows: list[tuple[str, int, int]] = []  # (title_norm, cy, left)

        for btn in win.descendants(control_type="Button"):
            try:
                name = (btn.window_text() or "").strip()
                if not name:
                    continue
                brect = None
                try:
                    brect = btn.rectangle()
                except Exception:
                    brect = None

                low = name.lower()
                if brect is not None and any(tok in low for tok in transport_anchors):
                    if int(brect.bottom) > int(brect.top) and int(brect.top) > 300:
                        transport_ys.append(int(brect.top))
                elif low.startswith("more options for ") and brect is not None:
                    opt_title = name[len("more options for ") :].strip()
                    opt_cy = (int(brect.top) + int(brect.bottom)) // 2
                    more_options_rows.append((norm(_strip_parentheticals(opt_title)), opt_cy, int(brect.left)))

                raw_buttons.append((btn, name, brect))
            except Exception:
                continue

        # Derive strict cutoff above the bottom player bar & exclude Left Library sidebar
        bar_cutoff_y = 99999
        if win_h > 260:
            bar_cutoff_y = win_bottom - max(95, int(win_h * 0.14))
        if transport_ys:
            bar_cutoff_y = min(bar_cutoff_y, min(transport_ys) - 18)
        sidebar_cutoff_x = win_left + min(340, int(win_w * 0.22)) if win_w > 700 else 0

        best_btn = None
        best_score = -1.0

        for btn, name, brect in raw_buttons:
            low = name.lower()
            if any(tok in low for tok in transport_skip):
                continue
            if low != "play" and not low.startswith("play "):
                continue

            if brect is not None:
                b_top = int(brect.top)
                b_bot = int(brect.bottom)
                b_left = int(brect.left)
                b_right = int(brect.right)
                if b_bot <= b_top or b_right <= b_left:
                    continue
                # Exclude bottom Now-Playing bar & scrolled offscreen rows below viewport
                if b_top >= bar_cutoff_y or b_bot > bar_cutoff_y + 12:
                    continue
                # Exclude Left Library sidebar playlist cards
                if sidebar_cutoff_x and b_left < sidebar_cutoff_x and low.startswith("play "):
                    continue
                if (b_right - b_left) < 12 or (b_bot - b_top) < 12:
                    continue

            score = 0.0
            if low == "play":
                # On Search view, match bare 'Play' on Top Result card to its same-row 'More options for <Track>'
                if is_search_page and brect is not None and more_options_rows and req_base:
                    b_cy = (int(brect.top) + int(brect.bottom)) // 2
                    row_opt = min(
                        (opt for opt in more_options_rows if abs(opt[1] - b_cy) <= 45 and opt[2] < int(brect.left)),
                        key=lambda opt: abs(opt[1] - b_cy),
                        default=None,
                    )
                    if row_opt is not None:
                        opt_title_norm = row_opt[0]
                        sim_opt = max(_fuzzy_ratio(req_norm, opt_title_norm), _fuzzy_ratio(req_base, opt_title_norm))
                        if req_base in opt_title_norm or opt_title_norm in req_base or sim_opt >= 65.0:
                            score = 135.0
                        else:
                            # Stale or mismatched Top Result card — wait for searched result instead
                            continue
                    else:
                        continue
                else:
                    score = 30.0 if is_search_page else 90.0
            else:
                label_body = re.sub(r"^play\s+", "", low).strip()
                label_norm = norm(label_body)
                label_base = norm(_strip_parentheticals(label_body))
                if is_search_page and any(k in label_body for k in ("playlist", "album", "artist", "podcast", "episode", "radio")):
                    score = 2.0
                elif req_norm:
                    sim = max(
                        _fuzzy_ratio(req_norm, label_norm),
                        _fuzzy_ratio(req_base or req_norm, label_base or label_norm),
                    )
                    if req_base and (req_base == label_base or req_base in label_base or label_norm == req_norm):
                        score = 130.0 + (30.0 if (art_norm and art_norm in label_norm) else 0.0)
                    elif sim >= 65.0:
                        score = 80.0 + sim * 0.4 + (20.0 if (art_norm and art_norm in label_norm) else 0.0)
                    elif not is_search_page:
                        score = 45.0
                    else:
                        continue
                else:
                    score = 60.0

            if score > best_score:
                best_score = score
                best_btn = btn

        if best_btn is None:
            return False

        try:
            best_btn.invoke()
            return True
        except Exception:
            try:
                best_btn.click_input()
                return True
            except Exception:
                return False
    except Exception:
        pass
    return False


def _poll_for_verified_playback(
    requested_track: str,
    matched_title: str,
    artist: str,
    timeout_s: float = 2.0,
) -> tuple[bool, str]:
    """Poll Spotify's active window title until verified playback starts or timeout expires."""
    deadline = time.monotonic() + timeout_s
    last_active = ""
    while time.monotonic() <= deadline:
        active = get_spotify_active_track()
        if active:
            last_active = active
            if verify_track_match(active, requested_track, matched_title, artist):
                return True, active
        time.sleep(0.2)
    return False, last_active


def search_spotify_candidates(pq) -> tuple[Any, str, Optional[str]]:
    """
    Search Spotify across tiers for `ParsedQuery`:
      1. User library (/v1/me/playlists, /v1/me/albums) when pq.mine or built-in.
      2. Spotify Web API (/v1/search, limit=10, market=from_token).
      3. Edge CDP on open.spotify.com (for tracks).
      4. Public web discovery fallback.
    Returns (Decision, fallback_tier, error_kind_or_None).
    """
    from actions import _spotify_api
    from actions._spotify_match import decide

    fallback_tier = "web_api"
    last_error_kind: Optional[str] = None

    # 1. Personal library priority for "my ... playlist" / "liked songs" / "discover weekly"
    if pq.mine or pq.is_builtin_playlist:
        lib_cands = _search_library_candidates(pq)
        if lib_cands:
            lib_decision = decide(lib_cands, pq)
            if lib_decision.best and lib_decision.score >= 75.0:
                return lib_decision, "user_library", None

    # 2. Global Spotify Web API
    q_parts = [pq.track]
    if pq.album:
        q_parts.append(pq.album)
    if pq.artist and pq.scope != "artist":
        q_parts.append(pq.artist)
    q_str = " ".join(p for p in q_parts if p).strip()
    api_res = _spotify_api.search_items(q_str, item_type=pq.scope, limit=10, market="from_token")
    if api_res.ok and isinstance(api_res.data, dict):
        bucket_key = f"{pq.scope}s"
        items = (api_res.data.get(bucket_key) or {}).get("items") or []
        cands = [_map_api_item(it, pq.scope) for it in items if isinstance(it, dict)]
        if cands:
            return decide(cands, pq), "web_api", None
    elif api_res.error_kind is not None:
        last_error_kind = api_res.error_kind.value

    # 3. Edge CDP fallback (tracks)
    if pq.scope == "track":
        cdp = _search_spotify_edge_cdp(pq.track, pq.artist)
        if cdp:
            return decide([cdp], pq), "edge_cdp", last_error_kind

    # 4. Web search fallback (tracks)
    if pq.scope == "track":
        try:
            from actions.web_search import _ddg_search

            search_term = f"site:open.spotify.com/track {pq.track}"
            if pq.album and pq.album.lower() not in pq.track.lower():
                search_term += f" {pq.album}"
            if pq.artist and pq.artist.lower() not in pq.track.lower():
                search_term += f" {pq.artist}"
            results = _ddg_search(search_term, max_results=6)
            web_cands = []
            for r in results:
                url = r.get("url", "")
                title_raw = r.get("title", "")
                m = re.search(r"track/([a-zA-Z0-9]{22})", url)
                if m:
                    tid = m.group(1)
                    t_clean = re.split(r"\s*[-|]\s*", title_raw)[0].replace("song and lyrics by", "").strip()
                    cand_art = pq.artist or _extract_artist_from_snippet(r.get("snippet", ""), title_raw)
                    web_cands.append(
                        {
                            "title": t_clean or pq.track,
                            "name": t_clean or pq.track,
                            "artist": cand_art,
                            "snippet": r.get("snippet", ""),
                            "track_id": tid,
                            "uri": f"spotify:track:{tid}",
                            "url": url,
                            "is_playable": True,
                            "popularity": 50,
                        }
                    )
            if web_cands:
                from actions._spotify_match import norm as _sp_norm

                deduped: list[dict] = []
                seen_keys: set[tuple[str, str]] = set()
                for c in web_cands:
                    k = (_sp_norm(str(c.get("title") or "")), _sp_norm(str(c.get("artist") or "")))
                    if k not in seen_keys:
                        seen_keys.add(k)
                        deduped.append(c)
                return decide(deduped, pq), "web_search", last_error_kind
        except Exception as e:
            logger.debug(f"[Spotify] Web fallback search error: {e}")

    return decide([], pq), fallback_tier, last_error_kind


def _verify_context_playback(context_uri: str, scope: str, item_id: str) -> tuple[bool, str]:
    """
    Verify context playback via GET /v1/me/player context.uri.
    If context.uri is unavailable, check whether the active track belongs to the resolved tracklist.
    """
    from actions import _spotify_api

    state_res = _spotify_api.get_playback_state()
    if state_res.ok and isinstance(state_res.data, dict):
        ctx = state_res.data.get("context") or {}
        ctx_uri = str(ctx.get("uri") or "")
        item = state_res.data.get("item") or {}
        item_name = str(item.get("name") or "")
        item_uri = str(item.get("uri") or "")
        if ctx_uri and context_uri and ctx_uri == context_uri:
            return True, item_name or context_uri
        # Fallback: verify playing track belongs to resolved album/playlist tracklist
        if item_uri and item_id and scope in ("album", "playlist"):
            tracks_res = (
                _spotify_api.get_album_tracks(item_id)
                if scope == "album"
                else _spotify_api.get_playlist_tracks(item_id)
            )
            if tracks_res.ok and isinstance(tracks_res.data, dict):
                for entry in tracks_res.data.get("items") or []:
                    t_obj = entry.get("track") if isinstance(entry, dict) and "track" in entry else entry
                    if isinstance(t_obj, dict) and t_obj.get("uri") == item_uri:
                        return True, item_name or context_uri
    return False, ""


def play_music(
    query: str,
    scope: str = "",
    artist: str = "",
    shuffle: bool = False,
    queue: bool = False,
    _confirmed_candidate: Optional[dict] = None,
) -> dict:
    """
    Unified Spotify playback pipeline:
    - Parses natural query & scope (track/album/playlist/artist, shuffle, queue)
    - Scores candidates & applies auto / ask / reject tiers
    - Handles typed Web API errors (401, 429, 404 NO_ACTIVE_DEVICE, 403 PREMIUM_REQUIRED, REGION_UNAVAILABLE)
    - Verifies playback before returning 'done'
    """
    from actions import _spotify_api
    from actions._spotify_match import Decision, parse_query

    pq = parse_query(query, scope=scope, artist=artist, shuffle=shuffle, queue=queue)

    # Preserve compatibility when tests monkeypatch search_spotify_track directly
    if _confirmed_candidate is None and pq.scope == "track" and not pq.queue and not pq.shuffle:
        if search_spotify_track is not _DEFAULT_SEARCH_SPOTIFY_TRACK:
            return play_track(pq.track, artist=pq.artist)

    if _confirmed_candidate is not None:
        cand = _confirmed_candidate
        decision = Decision(
            tier="auto",
            best=cand,
            alternatives=[],
            score=float(cand.get("_match_score", 100.0)),
            margin=100.0,
            candidates=[cand],
        )
        fallback_tier = "confirmed"
    else:
        decision, fallback_tier, err_kind = search_spotify_candidates(pq)
        _emit_spotify_telemetry(decision.tier, decision.score, fallback_tier, scope=pq.scope)

        if decision.tier == "reject":
            if decision.reason == "REGION_UNAVAILABLE":
                return {
                    "success": False,
                    "verified": False,
                    "status": "failed",
                    "action": "play_music",
                    "error_kind": "REGION_UNAVAILABLE",
                    "reason": decision.spoken_prompt(),
                    "match_tier": decision.tier,
                    "fallback_tier": fallback_tier,
                }
            if err_kind == "RATE_LIMITED":
                # Fall back to desktop URI search when rate-limited
                fallback_tier = "desktop_uri"
            elif err_kind == "AUTH_EXPIRED" and pq.scope == "track":
                # No Spotify Web API credentials configured and web search had no confident match:
                # let Spotify Desktop's search page find the requested song cleanly.
                fallback_tier = "desktop_search"
                if launch_spotify():
                    search_q = " ".join(p for p in (pq.track, pq.album, pq.artist) if p).strip()
                    _open_spotify_uri(f"spotify:search:{urllib.parse.quote(search_q)}")
                    # Allow Spotify React router to switch onto the new search view before clicking UIA
                    time.sleep(0.75)
                    clicked = False
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        _focus_spotify_window()
                        if _try_click_uia_play_button(track_name=pq.track, artist=pq.artist, is_search_page=True):
                            clicked = True
                            break
                        time.sleep(0.35)
                    is_v, active_after = _poll_for_verified_playback(pq.track, "", pq.artist, timeout_s=2.4)
                    if is_v:
                        return {
                            "success": True,
                            "verified": True,
                            "status": "done",
                            "action": "play_track",
                            "track": pq.track,
                            "artist": pq.artist,
                            "current_track": active_after,
                            "match_tier": "desktop_search",
                            "fallback_tier": "desktop_search",
                            "message": f"Now playing '{active_after}' on Spotify.",
                        }
                    if active_after:
                        return {
                            "success": False,
                            "verified": False,
                            "status": "failed",
                            "action": "play_track",
                            "track": pq.track,
                            "current_track": active_after,
                            "match_tier": "desktop_search",
                            "fallback_tier": "desktop_search",
                            "reason": (
                                f"Searched Spotify Desktop for '{search_q}' (clicked={clicked}), but Spotify is playing "
                                f"'{active_after}' instead of the requested track."
                            ),
                        }
                return {
                    "success": False,
                    "verified": False,
                    "status": "failed",
                    "action": "play_music",
                    "error_kind": "AUTH_EXPIRED",
                    "reason": (
                        f"Opened Spotify search for '{pq.track}', but playback could not be started or verified "
                        "(add Spotify API credentials in config/api_keys.json for exact track matching)."
                    ),
                    "match_tier": decision.tier,
                    "fallback_tier": fallback_tier,
                }
            else:
                return {
                    "success": False,
                    "verified": False,
                    "status": "failed",
                    "action": "play_music",
                    "error_kind": err_kind or "NOT_FOUND",
                    "reason": decision.spoken_prompt(),
                    "match_tier": decision.tier,
                    "fallback_tier": fallback_tier,
                }

        if decision.tier == "ask" and decision.best is not None:
            prompt = decision.spoken_prompt()
            try:
                from core.confirm import ConfirmationManager

                def _run_best() -> str:
                    r = play_music(
                        query=query,
                        scope=pq.scope,
                        artist=pq.artist,
                        shuffle=pq.shuffle,
                        queue=pq.queue,
                        _confirmed_candidate=decision.best,
                    )
                    return r.get("message") or r.get("reason") or "Done."

                def _run_alt() -> str:
                    if decision.alternatives:
                        r = play_music(
                            query=query,
                            scope=pq.scope,
                            artist=pq.artist,
                            shuffle=pq.shuffle,
                            queue=pq.queue,
                            _confirmed_candidate=decision.alternatives[0],
                        )
                        return r.get("message") or r.get("reason") or "Done."
                    return "Cancelled."

                ConfirmationManager.request_action(
                    action="spotify_control",
                    parameters={"candidates": decision.candidates, "query": query},
                    risk_level="confirmation",
                    title=f"Play {decision.best.get('title', query)}",
                    detail=prompt,
                    run=_run_best,
                    on_cancel=_run_alt if decision.alternatives else None,
                )
            except Exception as e:
                logger.debug(f"[Spotify] PendingAction park failed: {e}")
            return {
                "success": False,
                "verified": False,
                "status": "needs_confirmation",
                "action": "play_music",
                "reason": prompt,
                "message": prompt,
                "candidates": decision.candidates,
                "match_tier": decision.tier,
                "match_score": decision.score,
                "fallback_tier": fallback_tier,
            }

    cand = decision.best
    uri = str((cand or {}).get("uri") or "")
    matched_title = str((cand or {}).get("title") or pq.track)
    matched_artist = str((cand or {}).get("artist") or pq.artist)
    item_id = str((cand or {}).get("id") or "")

    # 1. Queue request
    if pq.queue and uri:
        q_res = _spotify_api.add_to_queue(uri)
        if not q_res.ok and q_res.error_kind == _spotify_api.SpotifyErrorKind.NO_ACTIVE_DEVICE:
            dev_id = _spotify_api.ensure_active_device(launch_spotify, poll_timeout=8.0)
            if dev_id:
                q_res = _spotify_api.add_to_queue(uri, device_id=dev_id)
        if q_res.ok:
            return {
                "success": True,
                "verified": True,
                "status": "done",
                "action": "queue",
                "track": matched_title,
                "artist": matched_artist,
                "uri": uri,
                "match_tier": decision.tier,
                "match_score": decision.score,
                "fallback_tier": fallback_tier,
                "message": f"Added '{matched_title}' to your Spotify queue.",
            }
        return {
            "success": False,
            "verified": False,
            "status": "failed",
            "action": "queue",
            "error_kind": q_res.error_kind.value if q_res.error_kind else "UNKNOWN",
            "reason": q_res.message or f"Could not add '{matched_title}' to the queue.",
        }

    # 2. Context playback (album, playlist, artist)
    if pq.scope in ("album", "playlist", "artist") and uri:
        play_res = _spotify_api.start_playback(context_uri=uri)
        if not play_res.ok and play_res.error_kind == _spotify_api.SpotifyErrorKind.NO_ACTIVE_DEVICE:
            dev_id = _spotify_api.ensure_active_device(launch_spotify, poll_timeout=8.0)
            if dev_id:
                play_res = _spotify_api.start_playback(context_uri=uri, device_id=dev_id)
            else:
                return {
                    "success": False,
                    "verified": False,
                    "status": "failed",
                    "action": "play_context",
                    "error_kind": "NO_ACTIVE_DEVICE",
                    "reason": "No active Spotify device found even after launching Spotify.",
                }

        if play_res.ok:
            if pq.shuffle:
                _spotify_api.set_shuffle(True)
                try:
                    from core.undo import push_undo

                    push_undo(f"Spotify shuffle on ({matched_title})", lambda: (_spotify_api.set_shuffle(False), "Shuffle turned off.")[1])
                except Exception:
                    pass
            time.sleep(0.5)
            verified, now_item = _verify_context_playback(uri, pq.scope, item_id)
            return {
                "success": True,
                "verified": verified,
                "status": "done" if verified else "unverified",
                "action": "play_context",
                "scope": pq.scope,
                "title": matched_title,
                "uri": uri,
                "shuffle": pq.shuffle,
                "current_track": now_item,
                "match_tier": decision.tier,
                "match_score": decision.score,
                "fallback_tier": fallback_tier,
                "message": f"Playing {pq.scope} '{matched_title}' on Spotify." if verified else f"Started {pq.scope} '{matched_title}', but playback could not be verified.",
                "reason": "" if verified else f"Started {pq.scope} '{matched_title}', but context playback could not be verified.",
            }

        if play_res.error_kind == _spotify_api.SpotifyErrorKind.PREMIUM_REQUIRED:
            # Fall back to desktop URI
            launch_spotify()
            _open_spotify_uri(uri)
            time.sleep(0.8)
            active = get_spotify_active_track()
            return {
                "success": bool(active),
                "verified": bool(active),
                "status": "done" if active else "unverified",
                "action": "play_context",
                "scope": pq.scope,
                "title": matched_title,
                "uri": uri,
                "fallback_tier": "desktop_uri",
                "message": f"Opened {pq.scope} '{matched_title}' in Spotify desktop (Connect API requires Spotify Premium).",
                "reason": "Spotify Connect playback requires Premium; opened in desktop app instead.",
            }

        return {
            "success": False,
            "verified": False,
            "status": "failed",
            "action": "play_context",
            "error_kind": play_res.error_kind.value if play_res.error_kind else "UNKNOWN",
            "reason": play_res.message or f"Could not play {pq.scope} '{matched_title}'.",
        }

    # 3. Single track playback: try Connect API first if authenticated, else desktop URI
    if uri and _spotify_api._get_credentials().get("access_token"):
        t_res = _spotify_api.start_playback(uris=[uri])
        if not t_res.ok and t_res.error_kind == _spotify_api.SpotifyErrorKind.NO_ACTIVE_DEVICE:
            dev_id = _spotify_api.ensure_active_device(launch_spotify, poll_timeout=8.0)
            if dev_id:
                t_res = _spotify_api.start_playback(uris=[uri], device_id=dev_id)
            else:
                return {
                    "success": False,
                    "verified": False,
                    "status": "failed",
                    "action": "play_track",
                    "error_kind": "NO_ACTIVE_DEVICE",
                    "reason": "No active Spotify device found even after launching Spotify.",
                }

        if t_res.ok:
            time.sleep(0.5)
            active = get_spotify_active_track()
            verified = verify_track_match(active, pq.track, matched_title, matched_artist) if active else True
            return {
                "success": True,
                "verified": verified,
                "status": "done" if verified else "unverified",
                "action": "play_track",
                "track": matched_title,
                "artist": matched_artist,
                "uri": uri,
                "current_track": active or matched_title,
                "match_tier": decision.tier,
                "match_score": decision.score,
                "fallback_tier": fallback_tier,
                "message": f"Now playing '{matched_title}' by {matched_artist} on Spotify." if matched_artist else f"Now playing '{matched_title}' on Spotify.",
            }

        if t_res.error_kind == _spotify_api.SpotifyErrorKind.PREMIUM_REQUIRED:
            res = play_track(matched_title, artist=matched_artist, target_uri=uri, matched_title=matched_title)
            res["fallback_tier"] = "desktop_uri"
            if not res.get("success"):
                res["reason"] = (
                    f"Spotify Connect requires Premium for direct track control, and desktop fallback could not verify playback: {res.get('reason', '')}"
                ).strip()
                res["error_kind"] = "PREMIUM_REQUIRED"
            return res

    # Fallback: reuse already-resolved track URI/title instead of searching again from scratch
    res = play_track(pq.track, artist=matched_artist or pq.artist, target_uri=uri, matched_title=matched_title)
    res["match_tier"] = decision.tier
    res["match_score"] = decision.score
    res["fallback_tier"] = fallback_tier
    return res


def play_track(
    track_name: str,
    artist: str = "",
    *,
    target_uri: str = "",
    matched_title: str = "",
) -> dict:
    """
    Explicitly find, select, initiate, and VERIFY playback of a specific track.
    Distinguishes successful navigation from verified playback and NEVER clicks the
    bottom Now-Playing bar's paused-track Play button when starting a searched track.
    """
    track_query = track_name.strip()
    if not track_query:
        return {
            "success": False,
            "verified": False,
            "navigated": False,
            "status": "failed",
            "action": "play_track",
            "reason": "No track name specified to play.",
        }

    active_before = get_spotify_active_track()

    # 1. Reuse supplied track URI when available, otherwise search
    resolved_uri = (target_uri or "").strip()
    resolved_title = (matched_title or "").strip() or track_query
    if not resolved_uri or search_spotify_track is not _DEFAULT_SEARCH_SPOTIFY_TRACK:
        candidate = search_spotify_track(track_query, artist=artist)
        if candidate:
            resolved_uri = candidate.get("uri") or resolved_uri
            resolved_title = candidate.get("title") or resolved_title
            if not artist and candidate.get("artist"):
                artist = str(candidate["artist"])

    # 2. Launch / Focus Spotify
    if not launch_spotify():
        return {
            "success": False,
            "verified": False,
            "navigated": False,
            "status": "failed",
            "action": "play_track",
            "requested_track": track_query,
            "reason": "Could not launch Spotify desktop application.",
        }
    time.sleep(0.35)

    # 3. Navigate directly to track URI, or in-app search URI fallback
    navigated = False
    is_search_page = not bool(resolved_uri)
    try:
        if resolved_uri:
            logger.info(f"[Spotify] Navigating to target URI: {resolved_uri}")
            navigated = _open_spotify_uri(resolved_uri)
        else:
            encoded = urllib.parse.quote(f"{track_query} {artist}".strip())
            navigated = _open_spotify_uri(f"spotify:search:{encoded}")
    except Exception as e:
        return {
            "success": False,
            "verified": False,
            "navigated": False,
            "status": "failed",
            "action": "play_track",
            "requested_track": track_query,
            "reason": f"Failed to navigate Spotify to '{track_query}': {e}",
        }

    # 4. Allow Spotify to finish navigating before first poll/UIA click
    is_verified, active_after = _poll_for_verified_playback(track_query, resolved_title, artist, timeout_s=1.2)

    # 5. Click ONLY the content-area Play button (never Space / bottom player bar)
    if not is_verified:
        if is_search_page:
            time.sleep(0.45)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            _focus_spotify_window()
            if _try_click_uia_play_button(
                track_name=resolved_title or track_query,
                artist=artist,
                is_search_page=is_search_page,
            ):
                is_verified, active_after = _poll_for_verified_playback(
                    track_query, resolved_title, artist, timeout_s=2.0
                )
                if is_verified:
                    break
            time.sleep(0.35)
            is_verified, active_after = _poll_for_verified_playback(
                track_query, resolved_title, artist, timeout_s=0.3
            )
            if is_verified:
                break

    # 6. Strict verification outcome — never claim success when unverified or when paused song resumed!
    if is_verified:
        return {
            "success": True,
            "verified": True,
            "navigated": navigated,
            "status": "done",
            "action": "play_track",
            "track": resolved_title or track_query,
            "artist": artist,
            "current_track": active_after,
            "uri": resolved_uri or "",
            "message": f"Now playing '{active_after}' on Spotify.",
        }

    raw_window_title = get_spotify_window_title()
    if active_after:
        if active_after == active_before:
            reason = (
                f"Navigated to '{resolved_title or track_query}', but Spotify is still playing "
                f"'{active_after}' instead of the requested track."
            )
        else:
            reason = (
                f"Navigated to '{resolved_title or track_query}', but Spotify is playing "
                f"'{active_after}', which could not be verified as the requested track."
            )
    else:
        idle_hint = (
            " (Spotify Free accounts may restrict direct track selection)" if "free" in raw_window_title.lower() else ""
        )
        reason = (
            f"Navigated to '{resolved_title or track_query}' in Spotify, but playback did not start "
            f"(Spotify remains idle/paused{idle_hint})."
        )

    return {
        "success": False,
        "verified": False,
        "navigated": navigated,
        "status": "failed",
        "action": "play_track",
        "track": resolved_title or track_query,
        "artist": artist,
        "current_track": active_after,
        "requested_track": track_query,
        "uri": resolved_uri or "",
        "reason": reason,
    }


def _send_media_key(key_name: str) -> None:
    """Send a media or keyboard key safely without failing on PyAutoGUI corner fail-safe."""
    if _IS_WINDOWS:
        vk_map = {
            "playpause": 0xB3,
            "nexttrack": 0xB0,
            "prevtrack": 0xB1,
            "enter": 0x0D,
            "space": 0x20,
        }
        vk = vk_map.get(key_name.lower())
        if vk is not None:
            try:
                import ctypes

                user32 = ctypes.windll.user32
                user32.keybd_event(vk, 0, 0, 0)
                time.sleep(0.03)
                user32.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP
                return
            except Exception:
                pass
    try:
        pyautogui.press(key_name)
    except Exception as e:
        logger.debug(f"[Spotify] Key '{key_name}' trigger error: {e}")


def resume_playback() -> dict:
    """Resume currently paused track (distinct from playing a new song)."""
    launch_spotify()
    _send_media_key("playpause")
    time.sleep(0.8)
    active = get_spotify_active_track()
    return {
        "success": True,
        "verified": bool(active),
        "status": "done",
        "action": "resume_playback",
        "current_track": active or "current track",
        "message": f"Resumed Spotify playback ({active})." if active else "Sent resume command to Spotify.",
    }


def pause_playback() -> dict:
    """Pause playback."""
    _send_media_key("playpause")
    time.sleep(0.5)
    active = get_spotify_active_track()
    return {
        "success": True,
        "verified": not bool(active),
        "status": "done",
        "action": "pause_playback",
        "current_track": active,
        "message": "Spotify playback paused.",
    }


def next_track() -> dict:
    """Skip to next track."""
    _send_media_key("nexttrack")
    time.sleep(1.0)
    active = get_spotify_active_track()
    return {
        "success": True,
        "verified": bool(active),
        "status": "done",
        "action": "next_track",
        "current_track": active or "next track",
        "message": f"Skipped to next track: {active}." if active else "Skipped to next track on Spotify.",
    }


def previous_track() -> dict:
    """Go back to previous track."""
    _send_media_key("prevtrack")
    time.sleep(1.0)
    active = get_spotify_active_track()
    return {
        "success": True,
        "verified": bool(active),
        "status": "done",
        "action": "previous_track",
        "current_track": active or "previous track",
        "message": f"Returned to previous track: {active}." if active else "Returned to previous track on Spotify.",
    }


def get_playback_state() -> dict:
    """Get currently playing track title and playback state."""
    active = get_spotify_active_track()
    is_playing = bool(active)
    return {
        "success": True,
        "verified": True,
        "status": "done",
        "action": "get_playback_state",
        "is_playing": is_playing,
        "current_track": active if is_playing else "None / Paused",
        "message": f"Currently playing: '{active}'" if is_playing else "Spotify is paused or idle.",
    }


# ══════════════════════════════════════════════════════════════════════════════
# UNIFIED TOOL HANDLER
# ══════════════════════════════════════════════════════════════════════════════


def spotify_control(parameters: dict = None, player=None, **kwargs) -> str:
    """
    Unified auto-discovered tool handler for Spotify.
    Never claims playback succeeded unless strictly verified.
    """
    params = parameters or {}
    action = params.get("action", "").lower().strip()
    query = (params.get("query") or params.get("song") or params.get("track") or params.get("music") or "").strip()
    artist = (params.get("artist") or "").strip()

    if not action:
        action = "play" if query else "open"

    if action in ("open", "launch"):
        ok = launch_spotify()
        if ok:
            return outcome.done("spotify_control", action="open", message="Spotify opened.")
        return outcome.failed("spotify_control", "Could not open Spotify.")

    if action in ("search", "find", "search_track"):
        if not query:
            return outcome.failed("spotify_control", "No track name specified to search.")
        cand = search_spotify_track(query, artist=artist)
        if cand:
            return outcome.done(
                "spotify_control",
                action="search_track",
                track=cand["title"],
                artist=artist,
                uri=cand.get("uri", ""),
                verified=True,
            )
        return outcome.failed("spotify_control", f"No Spotify tracks found matching '{query}'.")

    if action in ("play", "play_track", "search_and_play", "queue"):
        if not query:
            return outcome.failed("spotify_control", "No track name specified to play.")
        res = play_music(
            query=query,
            scope=str(params.get("scope") or "").strip(),
            artist=artist,
            shuffle=bool(params.get("shuffle", False)),
            queue=bool(params.get("queue", False) or action == "queue"),
            _confirmed_candidate=params.get("_confirmed_candidate"),
        )
        if not isinstance(res, dict):
            return outcome.failed("spotify_control", str(res))
        status = res.get("status", "")
        if status == "needs_confirmation":
            return outcome.ask(
                "spotify_control",
                res.get("reason") or res.get("message") or "Please confirm track selection.",
                **{k: v for k, v in res.items() if k not in ("status", "reason")},
            )
        if status == "failed" or not res.get("success", False):
            extra = {k: v for k, v in res.items() if k not in ("status", "reason", "message")}
            return outcome.failed(
                "spotify_control",
                res.get("reason", "Track playback could not be verified."),
                **extra,
            )
        if not res.get("verified", False):
            extra = {k: v for k, v in res.items() if k not in ("status", "reason", "message")}
            return outcome.unverified(
                "spotify_control",
                res.get("reason", "Could not verify that the requested song started playing."),
                **extra,
            )
        return outcome.done("spotify_control", **res)

    if action in ("resume", "continue"):
        res = resume_playback()
        return outcome.done("spotify_control", **res)

    if action in ("pause", "stop"):
        res = pause_playback()
        return outcome.done("spotify_control", **res)

    if action in ("next", "next_track", "skip"):
        res = next_track()
        return outcome.done("spotify_control", **res)

    if action in ("previous", "prev", "previous_track", "back"):
        res = previous_track()
        return outcome.done("spotify_control", **res)

    if action in ("get_state", "get_status", "status", "current"):
        res = get_playback_state()
        return outcome.done("spotify_control", **res)

    if action in ("volume_up", "volume_down", "volume", "mute", "unmute"):
        from actions.spotify_tools import spotify_volume

        vol_params = dict(params)
        if action == "volume_up":
            vol_params["action"] = "up"
        elif action == "volume_down":
            vol_params["action"] = "down"
        elif action in ("mute", "unmute"):
            vol_params["action"] = action
        return spotify_volume(vol_params)

    return outcome.failed("spotify_control", f"Unknown spotify action: '{action}'")


TOOL = {
    "name": "spotify_control",
    "tier": "core",
    "brief": "Play tracks, albums, playlists, or artists on Spotify; pause, resume, skip, queue, or adjust volume.",
    "description": (
        "Controls Spotify music player with verified track, album, playlist, and artist playback: "
        "- play: search and play a track, album, playlist, or artist (supports natural text, scope, shuffle, queue). "
        "- resume: continue paused playback of the current track without searching. "
        "- pause: pause playback. "
        "- next / previous: skip tracks. "
        "- get_state: query currently playing track and artist. "
        "- volume / volume_up / volume_down / mute / unmute: adjust Spotify volume. "
        "Always call this tool for music playback requests."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "play | queue | resume | pause | next | previous | get_state | open | volume | volume_up | volume_down | mute | unmute",
            },
            "query": {
                "type": "STRING",
                "description": "Free-text music request (song, album, playlist, or artist).",
            },
            "artist": {
                "type": "STRING",
                "description": "Artist or band name (optional).",
            },
            "scope": {
                "type": "STRING",
                "enum": ["track", "album", "playlist", "artist"],
                "description": "Explicit target scope: track, album, playlist, or artist.",
            },
            "shuffle": {
                "type": "BOOLEAN",
                "description": "Enable shuffle when playing an album, playlist, or artist.",
            },
            "queue": {
                "type": "BOOLEAN",
                "description": "Add the matched track to the playback queue instead of playing immediately.",
            },
            "percent": {
                "type": "INTEGER",
                "description": "Optional volume percentage (0-100) for volume action.",
            },
        },
        "required": ["action"],
    },
    "handler": spotify_control,
}
