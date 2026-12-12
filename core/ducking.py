"""
core/ducking.py — Per-Application Audio Ducking for MARK LVI / JARVIS (Linux PulseAudio/PipeWire)

Ducks background media applications (Spotify, YouTube, browser audio, etc.)
while JARVIS is speaking by adjusting individual PulseAudio/PipeWire sink-inputs
via `pactl`. Never changes the master volume.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_DUCK_RATIO = 0.25
DEBOUNCE_PAUSE_SECONDS = 0.15
SPEECH_MIN_DURATION = 0.10
MAX_DUCK_DURATION = 60.0

_STATE_DIR = Path.home() / ".jarvis"
_STATE_FILE = _STATE_DIR / "ducking_state.json"


def _list_sink_inputs() -> List[dict]:
    if not shutil.which("pactl"):
        return []
    try:
        proc = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True, timeout=4)
        if proc.returncode != 0:
            return []
    except Exception:
        return []

    inputs: List[dict] = []
    cur: Optional[dict] = None
    for line in proc.stdout.splitlines():
        s = line.strip()
        if s.startswith("Sink Input #"):
            if cur is not None:
                inputs.append(cur)
            cur = {"id": s.split("#", 1)[1].strip(), "pid": 0, "name": "", "volume": None}
        elif cur is not None:
            if s.startswith("application.process.id ="):
                try:
                    cur["pid"] = int(s.split("=", 1)[1].strip().strip('"'))
                except Exception:
                    pass
            elif s.startswith("application.name ="):
                cur["name"] = s.split("=", 1)[1].strip().strip('"')
            elif s.startswith("Volume:"):
                m = re.search(r"(\d+)%", s)
                if m:
                    cur["volume"] = int(m.group(1))
    if cur is not None:
        inputs.append(cur)
    return inputs


def _set_sink_input_volume(input_id: str, percent: int) -> None:
    if not shutil.which("pactl"):
        return
    try:
        subprocess.run(
            ["pactl", "set-sink-input-volume", str(input_id), f"{max(0, min(150, int(percent)))}%"],
            capture_output=True,
            timeout=3,
        )
    except Exception:
        pass


class AudioDucker:
    """Manages per-application audio sink-input attenuation during assistant speech."""

    def __init__(self, state_file: Optional[Path] = None):
        self._state_file = state_file or _STATE_FILE
        self._lock = threading.RLock()
        self._is_ducked = False
        self._duck_start_time: float = 0.0
        self._last_speech_time: float = 0.0
        self._speech_active = False
        self._snapshot: Dict[str, dict] = {}
        self._disabled = not bool(shutil.which("pactl"))
        self._restore_timer: Optional[threading.Timer] = None
        self._engage_timer: Optional[threading.Timer] = None
        self._watchdog_thread: Optional[threading.Thread] = None
        atexit.register(self._emergency_restore_atexit)
        self.recover_stale_state()

    def notify_speech_activity(self, is_speaking: bool) -> None:
        if self._disabled:
            return
        with self._lock:
            now = time.monotonic()
            if is_speaking:
                self._speech_active = True
                self._last_speech_time = now
                if self._restore_timer is not None:
                    self._restore_timer.cancel()
                    self._restore_timer = None
                if not self._is_ducked and self._engage_timer is None:
                    self._engage_timer = threading.Timer(SPEECH_MIN_DURATION, self._debounced_engage)
                    self._engage_timer.daemon = True
                    self._engage_timer.start()
            else:
                self._speech_active = False
                self._last_speech_time = now
                if self._engage_timer is not None:
                    self._engage_timer.cancel()
                    self._engage_timer = None
                if self._is_ducked and self._restore_timer is None:
                    self._restore_timer = threading.Timer(DEBOUNCE_PAUSE_SECONDS, self._debounced_restore)
                    self._restore_timer.daemon = True
                    self._restore_timer.start()

    def force_restore(self) -> None:
        with self._lock:
            self._speech_active = False
            for t in (self._restore_timer, self._engage_timer):
                if t is not None:
                    t.cancel()
            self._restore_timer = None
            self._engage_timer = None
            if self._is_ducked:
                self._perform_restore()

    def check_watchdog(self) -> None:
        with self._lock:
            if self._is_ducked and (time.monotonic() - self._duck_start_time) > MAX_DUCK_DURATION:
                logger.warning("[AudioDucker] Watchdog expired (>60s). Restoring background audio.")
                self._perform_restore()

    def recover_stale_state(self) -> None:
        if self._disabled:
            return
        try:
            if self._state_file.exists():
                snapshot = json.loads(self._state_file.read_text(encoding="utf-8"))
                if isinstance(snapshot, dict):
                    for sid, info in snapshot.items():
                        if isinstance(info, dict) and info.get("orig_vol") is not None:
                            _set_sink_input_volume(sid, int(info["orig_vol"]))
                self._state_file.unlink(missing_ok=True)
        except Exception:
            try:
                self._state_file.unlink(missing_ok=True)
            except Exception:
                pass

    def _debounced_engage(self) -> None:
        with self._lock:
            self._engage_timer = None
            if self._speech_active and not self._is_ducked:
                self._perform_duck()

    def _debounced_restore(self) -> None:
        with self._lock:
            self._restore_timer = None
            if not self._speech_active and self._is_ducked:
                self._perform_restore()

    def _perform_duck(self) -> None:
        duck_ratio = DEFAULT_DUCK_RATIO
        excludes: set[str] = set()
        try:
            from memory.config_manager import (
                get_ducking_enabled,
                get_ducking_exclude_apps,
                get_ducking_level,
            )

            if not get_ducking_enabled():
                return
            duck_ratio = max(0.0, min(1.0, get_ducking_level() / 100.0))
            excludes = {x.lower() for x in get_ducking_exclude_apps()}
        except Exception:
            pass

        my_pid = os.getpid()
        snap: Dict[str, dict] = {}
        for item in _list_sink_inputs():
            if item["pid"] == my_pid or item["volume"] is None:
                continue
            if item["name"].lower() in excludes:
                continue
            orig = int(item["volume"])
            if orig <= 5:
                continue
            ducked = max(5, int(round(orig * duck_ratio)))
            _set_sink_input_volume(item["id"], ducked)
            snap[item["id"]] = {"orig_vol": orig, "ducked_vol": ducked, "name": item["name"]}
        self._snapshot = snap
        self._is_ducked = bool(snap)
        if self._is_ducked:
            self._duck_start_time = time.monotonic()
            try:
                self._state_file.parent.mkdir(parents=True, exist_ok=True)
                self._state_file.write_text(json.dumps(snap), encoding="utf-8")
            except Exception:
                pass

    def _perform_restore(self) -> None:
        for sid, info in list(self._snapshot.items()):
            _set_sink_input_volume(sid, int(info["orig_vol"]))
        self._snapshot.clear()
        self._is_ducked = False
        try:
            self._state_file.unlink(missing_ok=True)
        except Exception:
            pass

    def _emergency_restore_atexit(self) -> None:
        if self._is_ducked:
            self.force_restore()


_DUCKER: Optional[AudioDucker] = None


def get_ducker() -> AudioDucker:
    global _DUCKER
    if _DUCKER is None:
        _DUCKER = AudioDucker()
    return _DUCKER


def notify_speech_activity(is_speaking: bool) -> None:
    get_ducker().notify_speech_activity(is_speaking)


def duck_background_audio() -> None:
    get_ducker().notify_speech_activity(True)


def restore_background_audio() -> None:
    get_ducker().force_restore()
