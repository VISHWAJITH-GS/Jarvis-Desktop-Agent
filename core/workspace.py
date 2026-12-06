"""
Structured JARVIS workspace directory on the user's Desktop.

All user-facing files, notes, exports, images, and code created by JARVIS
default to Desktop/JARVIS WORKSPACE/<subdir> when a relative path is given.
"""

from __future__ import annotations

from pathlib import Path

SUBDIRS = ("Notes", "Documents", "Exports", "Images", "Code", "Logs", "Temp")


def get_jarvis_workspace_dir(subdir: str = "") -> Path:
    """Return Desktop/JARVIS WORKSPACE (or a named subfolder), creating it if needed."""
    ws = Path.home() / "Desktop" / "JARVIS WORKSPACE"
    target = ws / subdir if subdir else ws
    target.mkdir(parents=True, exist_ok=True)
    return target


def resolve_workspace_path(path_str: str, default_subdir: str = "Documents") -> Path:
    """Resolve a user-supplied path; relative paths are placed inside JARVIS WORKSPACE."""
    p = Path(path_str).expanduser()
    if p.is_absolute():
        p.parent.mkdir(parents=True, exist_ok=True)
        return p.resolve()
    base = get_jarvis_workspace_dir(default_subdir)
    out = (base / p).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    return out
