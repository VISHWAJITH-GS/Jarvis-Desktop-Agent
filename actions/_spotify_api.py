"""
actions/_spotify_api.py — Thin, typed Spotify Web API client for JARVIS.

All HTTP, OAuth, and config imports are lazy/lightweight.
Secrets are read via memory.config_manager and passed through redact_secret()
before any logging. Every HTTP call has an explicit timeout.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

_API_BASE = "https://api.spotify.com/v1"
_TOKEN_URL = "https://accounts.spotify.com/api/token"
_DEFAULT_TIMEOUT = 5.0
_MAX_RETRY_AFTER_TOTAL = 5.0


class SpotifyErrorKind(str, Enum):
    NO_ACTIVE_DEVICE = "NO_ACTIVE_DEVICE"
    REGION_UNAVAILABLE = "REGION_UNAVAILABLE"
    PREMIUM_REQUIRED = "PREMIUM_REQUIRED"
    AUTH_EXPIRED = "AUTH_EXPIRED"
    RATE_LIMITED = "RATE_LIMITED"
    NETWORK = "NETWORK"
    NOT_FOUND = "NOT_FOUND"
    UNKNOWN = "UNKNOWN"


@dataclass
class SpotifyAPIResult:
    ok: bool
    status_code: int = 0
    data: Any = None
    error_kind: Optional[SpotifyErrorKind] = None
    message: str = ""
    retry_after: float = 0.0


def _redact(text: str) -> str:
    try:
        from memory.config_manager import redact_secret

        return redact_secret(str(text))
    except Exception:
        return "[REDACTED]"


def _get_credentials() -> dict[str, Any]:
    """Read Spotify OAuth and client credentials from env / config_manager."""
    creds: dict[str, Any] = {
        "client_id": os.environ.get("SPOTIFY_CLIENT_ID", "").strip(),
        "client_secret": os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip(),
        "access_token": os.environ.get("SPOTIFY_ACCESS_TOKEN", "").strip(),
        "refresh_token": os.environ.get("SPOTIFY_REFRESH_TOKEN", "").strip(),
        "expires_at": 0.0,
    }
    try:
        from memory import config_manager

        cfg = config_manager.load_api_keys()
        if not creds["client_id"]:
            creds["client_id"] = str(cfg.get("spotify_client_id") or "").strip()
        if not creds["client_secret"]:
            creds["client_secret"] = str(cfg.get("spotify_client_secret") or "").strip()
        if not creds["access_token"]:
            creds["access_token"] = str(cfg.get("spotify_access_token") or "").strip()
        if not creds["refresh_token"]:
            creds["refresh_token"] = str(cfg.get("spotify_refresh_token") or "").strip()
        creds["expires_at"] = float(cfg.get("spotify_token_expires_at") or 0.0)
    except Exception:
        pass
    return creds


def _save_tokens(access_token: str, refresh_token: str = "", expires_in: int = 3600) -> None:
    try:
        from memory import config_manager

        patch: dict[str, Any] = {
            "spotify_access_token": access_token,
            "spotify_token_expires_at": time.time() + max(60, int(expires_in)) - 30,
        }
        if refresh_token:
            patch["spotify_refresh_token"] = refresh_token
        config_manager._patch_config(**patch)
    except Exception as e:
        logger.debug(f"[SpotifyAPI] Failed to persist refreshed token: {_redact(str(e))}")


def refresh_access_token() -> Optional[str]:
    """Refresh user OAuth access token using stored refresh_token."""
    import base64
    import json
    import urllib.parse
    import urllib.request

    creds = _get_credentials()
    rt = creds["refresh_token"]
    cid = creds["client_id"]
    secret = creds["client_secret"]
    if not rt or not cid:
        return None

    body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": rt}).encode("utf-8")
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if secret:
        auth_b64 = base64.b64encode(f"{cid}:{secret}".encode("utf-8")).decode("utf-8")
        headers["Authorization"] = f"Basic {auth_b64}"
    else:
        body = urllib.parse.urlencode(
            {"grant_type": "refresh_token", "refresh_token": rt, "client_id": cid}
        ).encode("utf-8")

    req = urllib.request.Request(_TOKEN_URL, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=_DEFAULT_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        new_tok = str(payload.get("access_token") or "").strip()
        new_rt = str(payload.get("refresh_token") or "").strip()
        exp = int(payload.get("expires_in") or 3600)
        if new_tok:
            _save_tokens(new_tok, new_rt, exp)
            return new_tok
    except Exception as e:
        logger.debug(f"[SpotifyAPI] Token refresh error: {_redact(str(e))}")
    return None


def _get_client_credentials_token() -> Optional[str]:
    """Obtain an app-only Client Credentials token (search/catalog only)."""
    import base64
    import json
    import urllib.request

    creds = _get_credentials()
    cid, secret = creds["client_id"], creds["client_secret"]
    if not cid or not secret:
        return None

    auth_b64 = base64.b64encode(f"{cid}:{secret}".encode("utf-8")).decode("utf-8")
    req = urllib.request.Request(
        _TOKEN_URL,
        data=b"grant_type=client_credentials",
        headers={
            "Authorization": f"Basic {auth_b64}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_DEFAULT_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return str(payload.get("access_token") or "").strip() or None
    except Exception as e:
        logger.debug(f"[SpotifyAPI] Client credentials error: {_redact(str(e))}")
        return None


def _classify_http_error(status: int, payload: Any) -> SpotifyErrorKind:
    msg = ""
    reason = ""
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message") or "").lower()
            reason = str(err.get("reason") or "").upper()
        else:
            msg = str(err or payload.get("message") or "").lower()

    if status == 401:
        return SpotifyErrorKind.AUTH_EXPIRED
    if status == 429:
        return SpotifyErrorKind.RATE_LIMITED
    if status == 404:
        if reason == "NO_ACTIVE_DEVICE" or "no active device" in msg:
            return SpotifyErrorKind.NO_ACTIVE_DEVICE
        return SpotifyErrorKind.NOT_FOUND
    if status == 403:
        if reason == "PREMIUM_REQUIRED" or "premium" in msg or "restriction" in msg:
            return SpotifyErrorKind.PREMIUM_REQUIRED
        if "region" in msg or "country" in msg or "market" in msg or "unavailable" in msg:
            return SpotifyErrorKind.REGION_UNAVAILABLE
        return SpotifyErrorKind.PREMIUM_REQUIRED
    return SpotifyErrorKind.UNKNOWN


def request(
    method: str,
    path: str,
    *,
    params: Optional[dict[str, Any]] = None,
    json_body: Optional[dict[str, Any]] = None,
    allow_client_credentials: bool = False,
    timeout: float = _DEFAULT_TIMEOUT,
) -> SpotifyAPIResult:
    """
    Execute a Spotify Web API request with:
    - 401: transparent OAuth refresh + single retry
    - 429: Retry-After bounded backoff (<= 5s total), then RATE_LIMITED
    - Typed SpotifyErrorKind classification on every failure
    """
    import json
    import urllib.error
    import urllib.parse
    import urllib.request

    creds = _get_credentials()
    token = creds["access_token"]
    if token and creds["expires_at"] and time.time() >= creds["expires_at"] and creds["refresh_token"]:
        refreshed = refresh_access_token()
        if refreshed:
            token = refreshed

    if not token and allow_client_credentials:
        token = _get_client_credentials_token() or ""

    if not token:
        return SpotifyAPIResult(
            ok=False,
            status_code=401,
            error_kind=SpotifyErrorKind.AUTH_EXPIRED,
            message="Spotify is not authenticated.",
        )

    url = path if path.startswith("http") else f"{_API_BASE}{path}"
    if params:
        clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
        if clean_params:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(clean_params)}"

    body_bytes = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    refreshed_once = False
    slept_total = 0.0

    while True:
        headers = {"Authorization": f"Bearer {token}"}
        if body_bytes is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                raw = resp.read().decode("utf-8") if resp else ""
                data = json.loads(raw) if raw.strip() else {}
                return SpotifyAPIResult(ok=True, status_code=status, data=data)

        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 0) or 0)
            raw_err = ""
            try:
                raw_err = exc.read().decode("utf-8")
                err_payload = json.loads(raw_err) if raw_err.strip() else {}
            except Exception:
                err_payload = {"message": raw_err}

            if status == 401 and not refreshed_once:
                refreshed_once = True
                new_tok = refresh_access_token()
                if new_tok:
                    token = new_tok
                    continue
                if allow_client_credentials:
                    cc_tok = _get_client_credentials_token()
                    if cc_tok:
                        token = cc_tok
                        continue

            if status == 429:
                ra_hdr = exc.headers.get("Retry-After", "1") if exc.headers else "1"
                try:
                    wait_s = max(0.2, float(ra_hdr))
                except Exception:
                    wait_s = 1.0
                if slept_total + wait_s <= _MAX_RETRY_AFTER_TOTAL:
                    time.sleep(wait_s)
                    slept_total += wait_s
                    continue
                return SpotifyAPIResult(
                    ok=False,
                    status_code=429,
                    data=err_payload,
                    error_kind=SpotifyErrorKind.RATE_LIMITED,
                    message="Spotify rate limit reached. Falling back to local search.",
                    retry_after=wait_s,
                )

            kind = _classify_http_error(status, err_payload)
            err_msg = ""
            if isinstance(err_payload, dict):
                e_obj = err_payload.get("error")
                if isinstance(e_obj, dict):
                    err_msg = str(e_obj.get("message") or "")
                else:
                    err_msg = str(err_payload.get("message") or "")
            return SpotifyAPIResult(
                ok=False,
                status_code=status,
                data=err_payload,
                error_kind=kind,
                message=err_msg or f"Spotify API error ({status}).",
            )

        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return SpotifyAPIResult(
                ok=False,
                status_code=0,
                error_kind=SpotifyErrorKind.NETWORK,
                message=f"Network error contacting Spotify: {_redact(str(exc))}",
            )
        except Exception as exc:
            return SpotifyAPIResult(
                ok=False,
                status_code=0,
                error_kind=SpotifyErrorKind.UNKNOWN,
                message=f"Unexpected Spotify API error: {_redact(str(exc))}",
            )


def ensure_active_device(launch_fn: Callable[[], bool], poll_timeout: float = 8.0) -> Optional[str]:
    """
    Launch Spotify if needed, poll /v1/me/player/devices up to `poll_timeout` seconds,
    transfer playback to the discovered device, and return its device_id.
    """
    try:
        launch_fn()
    except Exception:
        pass

    deadline = time.monotonic() + poll_timeout
    while time.monotonic() <= deadline:
        res = request("GET", "/me/player/devices")
        if res.ok and isinstance(res.data, dict):
            devices = res.data.get("devices") or []
            if devices:
                active = next((d for d in devices if d.get("is_active")), None)
                chosen = active or devices[0]
                dev_id = str(chosen.get("id") or "")
                if dev_id:
                    if not chosen.get("is_active"):
                        request("PUT", "/me/player", json_body={"device_ids": [dev_id], "play": False})
                    return dev_id
        time.sleep(0.5)
    return None


# ── High-level endpoint wrappers ─────────────────────────────────────────────


def search_items(
    query: str,
    item_type: str = "track",
    limit: int = 10,
    market: str = "from_token",
) -> SpotifyAPIResult:
    params: dict[str, Any] = {"q": query, "type": item_type, "limit": limit}
    # market=from_token is valid for user OAuth; client_credentials omits it if no user token
    creds = _get_credentials()
    if creds.get("access_token"):
        params["market"] = market
    return request("GET", "/search", params=params, allow_client_credentials=True)


def get_user_playlists(limit: int = 50, max_pages: int = 4) -> SpotifyAPIResult:
    items: list[dict[str, Any]] = []
    offset = 0
    for _ in range(max_pages):
        res = request("GET", "/me/playlists", params={"limit": limit, "offset": offset})
        if not res.ok:
            return res
        page_items = (res.data or {}).get("items") or []
        items.extend(page_items)
        if not (res.data or {}).get("next") or len(page_items) < limit:
            break
        offset += limit
    return SpotifyAPIResult(ok=True, status_code=200, data={"items": items})


def get_user_albums(limit: int = 50, max_pages: int = 4) -> SpotifyAPIResult:
    items: list[dict[str, Any]] = []
    offset = 0
    for _ in range(max_pages):
        res = request("GET", "/me/albums", params={"limit": limit, "offset": offset})
        if not res.ok:
            return res
        page_items = (res.data or {}).get("items") or []
        for entry in page_items:
            alb = entry.get("album") if isinstance(entry, dict) and "album" in entry else entry
            if isinstance(alb, dict):
                items.append(alb)
        if not (res.data or {}).get("next") or len(page_items) < limit:
            break
        offset += limit
    return SpotifyAPIResult(ok=True, status_code=200, data={"items": items})


def get_current_user_id() -> Optional[str]:
    res = request("GET", "/me")
    if res.ok and isinstance(res.data, dict):
        return str(res.data.get("id") or "") or None
    return None


def get_playback_state() -> SpotifyAPIResult:
    return request("GET", "/me/player")


def start_playback(
    uris: Optional[list[str]] = None,
    context_uri: Optional[str] = None,
    device_id: Optional[str] = None,
) -> SpotifyAPIResult:
    body: dict[str, Any] = {}
    if context_uri:
        body["context_uri"] = context_uri
    elif uris:
        body["uris"] = uris
    params = {"device_id": device_id} if device_id else None
    return request("PUT", "/me/player/play", params=params, json_body=body)


def set_shuffle(state: bool, device_id: Optional[str] = None) -> SpotifyAPIResult:
    params: dict[str, Any] = {"state": "true" if state else "false"}
    if device_id:
        params["device_id"] = device_id
    return request("PUT", "/me/player/shuffle", params=params)


def add_to_queue(uri: str, device_id: Optional[str] = None) -> SpotifyAPIResult:
    params: dict[str, Any] = {"uri": uri}
    if device_id:
        params["device_id"] = device_id
    return request("POST", "/me/player/queue", params=params)


def set_connect_volume(percent: int, device_id: Optional[str] = None) -> SpotifyAPIResult:
    pct = max(0, min(100, int(percent)))
    params: dict[str, Any] = {"volume_percent": pct}
    if device_id:
        params["device_id"] = device_id
    return request("PUT", "/me/player/volume", params=params)


def get_album_tracks(album_id: str, limit: int = 50) -> SpotifyAPIResult:
    return request("GET", f"/albums/{album_id}/tracks", params={"limit": limit}, allow_client_credentials=True)


def get_playlist_tracks(playlist_id: str, limit: int = 50) -> SpotifyAPIResult:
    return request("GET", f"/playlists/{playlist_id}/tracks", params={"limit": limit})


def create_playlist(user_id: str, name: str, description: str = "", public: bool = False) -> SpotifyAPIResult:
    return request(
        "POST",
        f"/users/{user_id}/playlists",
        json_body={"name": name, "description": description, "public": public},
    )


def add_tracks_to_playlist(playlist_id: str, uris: list[str]) -> SpotifyAPIResult:
    return request("POST", f"/playlists/{playlist_id}/tracks", json_body={"uris": uris})
