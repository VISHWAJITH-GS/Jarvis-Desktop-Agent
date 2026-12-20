"""
actions/_windows_media.py — Universal Windows Media Session Discovery & Control.

Combines:
1. Windows Runtime GSMTC (GlobalSystemMediaTransportControlsSessionManager)
   via a persistent hidden PowerShell WinRT bridge (no extra pip packages needed).
2. pycaw active audio session + Win32 window title fallback for apps that do
   not register with GSMTC.
"""

from __future__ import annotations

import atexit
import base64
import json
import os
import subprocess
import sys
import threading
import time
from typing import Any, Optional

_LOCK = threading.Lock()
_PROC: Optional[subprocess.Popen] = None

_PS_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function AwaitOp($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(2000) | Out-Null
    if ($netTask.IsCompletedSuccessfully) { return $netTask.Result }
    return $null
}
$mgr = AwaitOp ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    $line = $line.Trim()
    if (-not $line) { continue }
    if ($line -eq 'EXIT') { break }
    try {
        if ($null -eq $mgr) {
            $mgr = AwaitOp ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
        }
        if ($line -eq 'LIST') {
            $arr = @()
            if ($null -ne $mgr) {
                $sessions = $mgr.GetSessions()
                foreach ($s in $sessions) {
                    $pb = $s.GetPlaybackInfo()
                    $props = AwaitOp ($s.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
                    $arr += @{
                        id = [string]$s.SourceAppUserModelId
                        status = [string]$pb.PlaybackStatus
                        title = if ($props) { [string]$props.Title } else { '' }
                        artist = if ($props) { [string]$props.Artist } else { '' }
                        album = if ($props) { [string]$props.AlbumTitle } else { '' }
                    }
                }
            }
            Write-Output (ConvertTo-Json -InputObject $arr -Compress)
        } elseif ($line.StartsWith('CMD ')) {
            $parts = $line.Substring(4) -split '\|', 2
            $act = $parts[0]
            $targetId = if ($parts.Length -gt 1) { $parts[1] } else { '' }
            $ok = $false
            if ($null -ne $mgr) {
                $sessions = $mgr.GetSessions()
                $target = $null
                foreach ($s in $sessions) {
                    if ($targetId -and ([string]$s.SourceAppUserModelId -eq $targetId)) { $target = $s; break }
                }
                if ($null -eq $target) { $target = $mgr.GetCurrentSession() }
                if ($null -eq $target -and $sessions.Count -gt 0) { $target = $sessions[0] }
                if ($null -ne $target) {
                    $op = switch ($act) {
                        'play' { $target.TryPlayAsync() }
                        'resume' { $target.TryPlayAsync() }
                        'pause' { $target.TryPauseAsync() }
                        'toggle' { $target.TryTogglePlayPauseAsync() }
                        'next' { $target.TrySkipNextAsync() }
                        'previous' { $target.TrySkipPreviousAsync() }
                        default { $null }
                    }
                    if ($null -ne $op) {
                        $res = AwaitOp $op ([bool])
                        $ok = [bool]$res
                    }
                }
            }
            Write-Output (ConvertTo-Json -InputObject @{ ok = $ok } -Compress)
        }
    } catch {
        Write-Output '[]'
    }
}
"""


def _friendly_source(app_id: str) -> str:
    raw = str(app_id or "").strip()
    low = raw.lower()
    if "spotify" in low:
        return "Spotify"
    if "ego" in low:
        return "Ego Lite"
    if "chrome" in low:
        return "Chrome"
    if "msedge" in low or "edge" in low:
        return "Edge"
    if "firefox" in low:
        return "Firefox"
    if "brave" in low:
        return "Brave"
    if "vlc" in low:
        return "VLC"
    if "zunevideo" in low or "movies" in low:
        return "Media Player"
    if "zunemusic" in low or "groove" in low:
        return "Groove Music"
    if "applemusic" in low:
        return "Apple Music"
    if "wmplayer" in low:
        return "Windows Media Player"
    base = raw.split("!")[0].split("\\")[-1].removesuffix(".exe").strip()
    return base.title() if base else "Media"


def _ensure_ps_worker() -> Optional[subprocess.Popen]:
    global _PROC
    if sys.platform != "win32":
        return None
    if _PROC is not None and _PROC.poll() is None:
        return _PROC
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        enc = base64.b64encode(_PS_SCRIPT.encode("utf-16le")).decode("ascii")
        _PROC = subprocess.Popen(
            ["powershell.exe", "-Sta", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
        return _PROC
    except Exception:
        _PROC = None
        return None


def shutdown_worker() -> None:
    global _PROC
    with _LOCK:
        if _PROC is not None:
            try:
                if _PROC.poll() is None and _PROC.stdin:
                    _PROC.stdin.write("EXIT\n")
                    _PROC.stdin.flush()
                    _PROC.wait(timeout=1.0)
            except Exception:
                try:
                    _PROC.kill()
                except Exception:
                    pass
            _PROC = None


atexit.register(shutdown_worker)


def _ps_rpc(cmd_line: str) -> Any:
    if sys.platform != "win32":
        return None
    with _LOCK:
        proc = _ensure_ps_worker()
        if proc is None or proc.stdin is None or proc.stdout is None:
            return None
        try:
            proc.stdin.write(cmd_line + "\n")
            proc.stdin.flush()
            out = proc.stdout.readline()
            if not out:
                shutdown_worker()
                return None
            return json.loads(out.strip())
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            globals()["_PROC"] = None
            return None


def _clean_browser_title(title: str) -> str:
    t = str(title or "").strip()
    for suffix in (
        " - YouTube - Google Chrome",
        " - Google Chrome",
        " - Microsoft Edge",
        " - Ego Lite",
        " - Ego",
        " - YouTube",
        " - VLC media player",
    ):
        if t.endswith(suffix):
            t = t[: -len(suffix)].strip()
    return t


def _active_audio_fallback(seen_sources: set[str]) -> list[dict[str, Any]]:
    """Use pycaw + Win32 window titles for audio apps that don't publish GSMTC."""
    if sys.platform != "win32":
        return []
    out: list[dict[str, Any]] = []
    try:
        from pycaw.pycaw import AudioUtilities
        import ctypes
        import ctypes.wintypes

        sessions = AudioUtilities.GetAllSessions()
        active_pids: dict[int, str] = {}
        for s in sessions:
            if getattr(s, "State", 0) == 1 and getattr(s, "Process", None) is not None:
                pid = int(s.Process.pid)
                name = str(s.Process.name() or "")
                if name:
                    active_pids[pid] = name
        if not active_pids:
            return []

        user32 = ctypes.windll.user32
        pid_titles: dict[int, str] = {}

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
        def _enum_cb(hwnd, _lp):
            if user32.IsWindowVisible(hwnd):
                pid_c = ctypes.wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_c))
                if pid_c.value in active_pids and pid_c.value not in pid_titles:
                    ln = user32.GetWindowTextLengthW(hwnd)
                    if ln > 0:
                        buf = ctypes.create_unicode_buffer(ln + 1)
                        user32.GetWindowTextW(hwnd, buf, ln + 1)
                        if buf.value.strip():
                            pid_titles[pid_c.value] = buf.value.strip()
            return True

        user32.EnumWindows(_enum_cb, 0)
        for pid, pname in active_pids.items():
            src = _friendly_source(pname)
            if src.lower() in seen_sources:
                continue
            raw_t = pid_titles.get(pid, "")
            title = _clean_browser_title(raw_t) if raw_t else src
            seen_sources.add(src.lower())
            out.append(
                {
                    "id": f"pid:{pid}",
                    "source": src,
                    "title": title,
                    "artist": src,
                    "album": "",
                    "status": "Playing",
                    "playing": True,
                    "backend": "audio",
                }
            )
    except Exception:
        pass
    return out


def list_all_media_sessions() -> list[dict[str, Any]]:
    """Return all active/paused media sessions across the laptop (Playing first)."""
    sessions: list[dict[str, Any]] = []
    seen_sources: set[str] = set()

    raw = _ps_rpc("LIST")
    if isinstance(raw, dict):
        raw = [raw]
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            app_id = str(item.get("id") or "").strip()
            status = str(item.get("status") or "Stopped").strip()
            title = str(item.get("title") or "").strip()
            artist = str(item.get("artist") or "").strip()
            album = str(item.get("album") or "").strip()
            src = _friendly_source(app_id)
            if not title and status.lower() not in ("playing", "paused"):
                continue
            seen_sources.add(src.lower())
            sessions.append(
                {
                    "id": app_id,
                    "source": src,
                    "title": title or src,
                    "artist": artist or album or src,
                    "album": album,
                    "status": status,
                    "playing": status.lower() == "playing",
                    "backend": "gsmtc",
                }
            )

    # Supplement with Spotify window check if not already in GSMTC
    if "spotify" not in seen_sources:
        try:
            from actions import spotify_control

            sp_title = spotify_control.get_spotify_window_title()
            if sp_title and not spotify_control.is_spotify_idle_title(sp_title):
                artist, title = (sp_title.split(" - ", 1) if " - " in sp_title else ("Spotify", sp_title))
                seen_sources.add("spotify")
                sessions.append(
                    {
                        "id": "spotify_win",
                        "source": "Spotify",
                        "title": title.strip(),
                        "artist": artist.strip(),
                        "album": "",
                        "status": "Playing",
                        "playing": True,
                        "backend": "window",
                    }
                )
        except Exception:
            pass

    # Supplement with pycaw active audio processes (VLC, local players, games, etc.)
    sessions.extend(_active_audio_fallback(seen_sources))

    # Playing sessions first, then paused/others
    sessions.sort(key=lambda s: (0 if s.get("playing") else 1, s.get("source", "")))
    return sessions


def control_media_session(action: str, app_id: str = "") -> tuple[bool, str]:
    """Control a specific GSMTC media session (or fall back to global media keys)."""
    act = str(action or "").lower().strip()
    if act in ("play", "resume", "pause", "toggle", "next", "previous"):
        res = _ps_rpc(f"CMD {act}|{app_id}")
        if isinstance(res, dict) and res.get("ok"):
            return True, f"Sent '{act}' to media session."

    # Fallback to global Windows media key
    key_map = {
        "play": "playpause",
        "resume": "playpause",
        "pause": "playpause",
        "toggle": "playpause",
        "next": "nexttrack",
        "previous": "prevtrack",
    }
    key = key_map.get(act)
    if key:
        try:
            import pyautogui

            pyautogui.press(key)
            return True, f"Sent global '{key}' media key."
        except Exception as exc:
            return False, f"Media key fallback failed: {exc}"
    return False, f"Unsupported media action: {act}"
