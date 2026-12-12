"""
core/audio_endpoints.py — Linux PulseAudio / PipeWire audio endpoints and volume management.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from typing import Any, Optional

logger = logging.getLogger("jarvis.audio_endpoints")
DEFAULT_LABEL = "System default"


def _platform_is() -> str:
    return "Linux"


def _fold(text: str) -> str:
    try:
        from core.appidentity import fold
        return fold(text)
    except Exception:
        return "".join(c for c in str(text or "").lower() if c.isalnum())


def _is_wasapi_endpoint(name: str) -> bool:
    return False


def _endpoint_for(name: str) -> None:
    return None


def _get_devices_module() -> Any:
    from core import audio_devices
    return audio_devices


def _display_name(name: str, devices: Any) -> str:
    return _get_devices_module()._display_name(name, devices)


def _invalidate_cache() -> None:
    _get_devices_module().invalidate_cache()


def _run_pactl(args: list[str], timeout: int = 4) -> tuple[int, str]:
    if not shutil.which("pactl"):
        return 127, ""
    try:
        proc = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=timeout)
        return proc.returncode, (proc.stdout or "").strip()
    except Exception:
        return 1, ""


def get_current_default_endpoint(kind: str = "output") -> tuple[str | None, str | None]:
    """Return (endpoint_id, friendly_name) for current default Linux audio device."""
    cmd = "get-default-sink" if kind == "output" else "get-default-source"
    rc, ep_id = _run_pactl([cmd])
    if rc == 0 and ep_id:
        return (ep_id, ep_id)
    try:
        import sounddevice as sd
        info = sd.query_devices(kind=kind)
        if info and info.get("name"):
            return (None, _display_name(str(info["name"]).strip(), list(sd.query_devices())))
    except Exception:
        pass
    return (None, None)


def get_connected_endpoints_snapshot() -> set[str]:
    """Return set of active Linux PulseAudio/PipeWire sink and source names."""
    active: set[str] = set()
    for kind in ("sinks", "sources"):
        rc, out = _run_pactl(["list", kind, "short"])
        if rc == 0:
            for line in out.splitlines():
                cols = line.split("\t")
                if len(cols) >= 2 and ".monitor" not in cols[1]:
                    active.add(cols[1].strip())
    return active


def set_default_endpoint(device_name_or_id: str, kind: str = "output") -> bool:
    """Switch the default PulseAudio/PipeWire sink or source by name or substring."""
    target = (device_name_or_id or "").strip().lower()
    if not target:
        return False
    list_kind = "sinks" if kind == "output" else "sources"
    set_cmd = "set-default-sink" if kind == "output" else "set-default-source"
    rc, out = _run_pactl(["list", list_kind, "short"])
    if rc != 0:
        return False
    for line in out.splitlines():
        cols = line.split("\t")
        if len(cols) >= 2 and ".monitor" not in cols[1]:
            if target in cols[1].lower() or target in line.lower():
                rc2, _ = _run_pactl([set_cmd, cols[1].strip()])
                if rc2 == 0:
                    _invalidate_cache()
                    return True
    return False


def get_output_volume(name: str = "") -> Optional[int]:
    """Return current output sink volume (0-100) via pactl."""
    sink = name.strip() if name.strip() else "@DEFAULT_SINK@"
    rc, out = _run_pactl(["get-sink-volume", sink])
    if rc == 0:
        m = re.search(r"(\d+)%", out)
        if m:
            return int(m.group(1))
    return None


def set_output_volume(percent: int, name: str = "") -> bool:
    """Set output sink volume (0-100) via pactl."""
    pct = max(0, min(100, int(percent)))
    sink = name.strip() if name.strip() else "@DEFAULT_SINK@"
    rc, _ = _run_pactl(["set-sink-volume", sink, f"{pct}%"])
    return rc == 0
