"""
actions/_spotify_volume.py — Per-app Spotify volume control, natural-language parsing,
presets, and voice ducking with drift guard.

No Qt imports. Lazy-imports pycaw/comtypes inside functions so startup cost is zero.
Degrades cleanly on macOS and Linux (returns None so callers can fall back to Connect API).
"""

from __future__ import annotations

import logging
import platform
import re
import threading
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)

VOLUME_PRESETS: dict[str, int] = {
    "mute": 0,
    "muted": 0,
    "silent": 0,
    "quiet": 15,
    "whisper": 15,
    "background": 20,
    "focus": 20,
    "study": 20,
    "low": 25,
    "soft": 25,
    "half": 50,
    "medium": 50,
    "normal": 55,
    "default": 55,
    "loud": 85,
    "high": 85,
    "max": 100,
    "maximum": 100,
    "full": 100,
}

_DEFAULT_STEP_SMALL = 10
_DEFAULT_STEP_LARGE = 25
_DRIFT_THRESHOLD_PERCENT = 5


@dataclass
class ParsedVolume:
    action: str  # "set" | "up" | "down" | "mute" | "unmute" | "get"
    percent: Optional[int] = None
    delta: int = 0


def parse_volume(text_or_params: Any) -> ParsedVolume:
    """
    Parse either natural-language volume text or a dict {action, percent/level}.
    Examples:
      - "set spotify to 40%" -> ParsedVolume(action="set", percent=40)
      - "half volume" -> ParsedVolume(action="set", percent=50)
      - "turn it up a bit" -> ParsedVolume(action="up", delta=10)
      - "way down" -> ParsedVolume(action="down", delta=25)
      - "mute spotify" -> ParsedVolume(action="mute", percent=0)
    """
    if isinstance(text_or_params, dict):
        p = text_or_params
        raw_text = str(p.get("query") or p.get("text") or p.get("command") or "").strip()
        raw_action = str(p.get("action") or "").strip().lower()
        raw_pct = p.get("percent") if p.get("percent") is not None else p.get("level")

        if raw_text and not raw_action and raw_pct is None:
            return parse_volume(raw_text)

        if raw_action in ("mute",):
            return ParsedVolume(action="mute", percent=0)
        if raw_action in ("unmute",):
            return ParsedVolume(action="unmute")
        if raw_action in ("get", "status", "read"):
            return ParsedVolume(action="get")
        if raw_action in ("up", "volume_up", "increase"):
            step = int(raw_pct) if raw_pct is not None else _DEFAULT_STEP_SMALL
            return ParsedVolume(action="up", delta=max(1, min(100, step)))
        if raw_action in ("down", "volume_down", "decrease"):
            step = int(raw_pct) if raw_pct is not None else _DEFAULT_STEP_SMALL
            return ParsedVolume(action="down", delta=max(1, min(100, step)))
        if raw_pct is not None:
            try:
                pct = max(0, min(100, int(round(float(raw_pct)))))
                return ParsedVolume(action="set", percent=pct)
            except Exception:
                pass
        if raw_text:
            return parse_volume(raw_text)
        return ParsedVolume(action="get")

    raw = str(text_or_params or "").strip().lower()
    if not raw:
        return ParsedVolume(action="get")

    if re.search(r"\bunmute\b", raw):
        return ParsedVolume(action="unmute")
    if re.search(r"\bmute\b", raw):
        return ParsedVolume(action="mute", percent=0)
    if re.search(r"\b(what(?:'s| is)|check|get|current)\b.*\bvolume\b", raw):
        return ParsedVolume(action="get")

    # Explicit percentage / number
    m_num = re.search(r"\b(\d{1,3})\s*%?", raw)
    if m_num and not re.search(r"\b(up|down|raise|lower|increase|decrease)\b", raw):
        pct = max(0, min(100, int(m_num.group(1))))
        return ParsedVolume(action="set", percent=pct)

    # Relative up/down
    is_large = bool(re.search(r"\b(way|a lot|much|significantly|big)\b", raw))
    step = int(m_num.group(1)) if m_num else (_DEFAULT_STEP_LARGE if is_large else _DEFAULT_STEP_SMALL)
    step = max(1, min(100, step))

    if re.search(r"\b(up|louder|raise|increase|higher|boost)\b", raw):
        return ParsedVolume(action="up", delta=step)
    if re.search(r"\b(down|quieter|softer|lower|decrease|reduce)\b", raw):
        return ParsedVolume(action="down", delta=step)

    # Named presets
    for name, val in VOLUME_PRESETS.items():
        if re.search(rf"\b{re.escape(name)}\b", raw):
            if name in ("mute", "muted", "silent"):
                return ParsedVolume(action="mute", percent=0)
            return ParsedVolume(action="set", percent=val)

    return ParsedVolume(action="get")


def _find_spotify_sink_inputs() -> list[dict]:
    """Return PulseAudio/PipeWire sink-input dicts belonging to Spotify."""
    import shutil
    import subprocess

    if not shutil.which("pactl"):
        return []
    try:
        proc = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True, timeout=4)
        if proc.returncode != 0:
            return []
    except Exception:
        return []

    results: list[dict] = []
    cur: Optional[dict] = None
    for line in proc.stdout.splitlines():
        s = line.strip()
        if s.startswith("Sink Input #"):
            if cur is not None and "spotify" in cur.get("name", "").lower():
                results.append(cur)
            cur = {"id": s.split("#", 1)[1].strip(), "name": "", "volume": None, "muted": False}
        elif cur is not None:
            if s.startswith("application.name =") or s.startswith("application.process.binary ="):
                val = s.split("=", 1)[1].strip().strip('"')
                if val:
                    cur["name"] = f"{cur['name']} {val}".strip()
            elif s.startswith("Mute:"):
                cur["muted"] = "yes" in s.lower()
            elif s.startswith("Volume:"):
                m = re.search(r"(\d+)%", s)
                if m:
                    cur["volume"] = int(m.group(1))
    if cur is not None and "spotify" in cur.get("name", "").lower():
        results.append(cur)
    return results


def get_spotify_volume() -> Optional[int]:
    """Read current Spotify per-app volume (0..100) via pactl, or None if unavailable."""
    items = _find_spotify_sink_inputs()
    for it in items:
        if it.get("volume") is not None:
            return max(0, min(100, int(it["volume"])))
    return None


def set_spotify_volume(percent: int) -> Optional[int]:
    """Set Spotify per-app volume (0..100) via pactl and return verified readback, or None."""
    import shutil
    import subprocess

    if not shutil.which("pactl"):
        return None
    target = max(0, min(100, int(percent)))
    items = _find_spotify_sink_inputs()
    if not items:
        return None
    for it in items:
        try:
            subprocess.run(
                ["pactl", "set-sink-input-volume", str(it["id"]), f"{target}%"],
                capture_output=True,
                timeout=3,
            )
        except Exception:
            continue
    return get_spotify_volume()


def mute_spotify(mute: bool) -> Optional[bool]:
    """Mute or unmute only Spotify's audio stream via pactl."""
    import shutil
    import subprocess

    if not shutil.which("pactl"):
        return None
    items = _find_spotify_sink_inputs()
    if not items:
        return None
    val = "1" if mute else "0"
    for it in items:
        try:
            subprocess.run(["pactl", "set-sink-input-mute", str(it["id"]), val], capture_output=True, timeout=3)
        except Exception:
            continue
    updated = _find_spotify_sink_inputs()
    return bool(updated[0]["muted"]) if updated else None


def _is_spotify_ducking_enabled() -> bool:
    try:
        from memory.config_manager import get_spotify_ducking_enabled

        return bool(get_spotify_ducking_enabled())
    except Exception:
        return True


class SpotifyDucker:
    """
    Thread-safe, idempotent voice ducker for Spotify with manual-change drift guard.
    """

    def __init__(self, target_percent: int = 20):
        self._lock = threading.RLock()
        self._target_percent = max(5, min(50, int(target_percent)))
        self._ducked = False
        self._saved_volume: Optional[int] = None
        self._ducked_to: Optional[int] = None

    def duck(self, target_percent: Optional[int] = None) -> bool:
        """Lower Spotify volume while JARVIS speaks/listens. Idempotent."""
        if not _is_spotify_ducking_enabled():
            return False
        with self._lock:
            if self._ducked:
                return True
            current = get_spotify_volume()
            if current is None:
                return False
            tgt = self._target_percent if target_percent is None else max(5, min(50, int(target_percent)))
            if current <= tgt:
                # Already quieter than duck target; nothing to lower
                return False
            actual = set_spotify_volume(tgt)
            if actual is None:
                return False
            self._saved_volume = current
            self._ducked_to = actual
            self._ducked = True
            return True

    def restore(self) -> bool:
        """
        Restore Spotify volume after speech ends.
        Idempotent, and skips restore if user manually changed volume while ducked (>5% drift).
        """
        with self._lock:
            if not self._ducked:
                return False
            saved = self._saved_volume
            ducked_to = self._ducked_to
            self._ducked = False
            self._saved_volume = None
            self._ducked_to = None

            if saved is None or ducked_to is None:
                return False

            current = get_spotify_volume()
            if current is not None and abs(current - ducked_to) > _DRIFT_THRESHOLD_PERCENT:
                logger.debug(
                    f"[SpotifyDucker] Skipping restore: user adjusted volume "
                    f"(expected ~{ducked_to}%, observed {current}%)."
                )
                return False

            return set_spotify_volume(saved) is not None


_default_ducker = SpotifyDucker()


def duck() -> bool:
    return _default_ducker.duck()


def restore() -> bool:
    return _default_ducker.restore()
