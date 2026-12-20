"""
services/file_index/known_folders.py — Cross-platform Known Folder resolution.

Uses Windows SHGetKnownFolderPath via ctypes for Desktop, Documents, Downloads,
Pictures, Music, and Videos (automatically handling OneDrive Known Folder Move
and custom drive redirection), with Linux XDG_*_DIR and Path.home() fallbacks.
"""

from __future__ import annotations

import ctypes
import os
import platform
import string
import uuid
from pathlib import Path
from typing import Callable, Optional

# Windows Known Folder GUIDs
_KNOWN_FOLDER_GUIDS: dict[str, str] = {
    "desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    "pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
    "music": "{4BD8D571-6D19-48D3-BE97-422220080E43}",
    "videos": "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}",
}

_XDG_ENV_VARS: dict[str, str] = {
    "desktop": "XDG_DESKTOP_DIR",
    "documents": "XDG_DOCUMENTS_DIR",
    "downloads": "XDG_DOWNLOAD_DIR",
    "pictures": "XDG_PICTURES_DIR",
    "music": "XDG_MUSIC_DIR",
    "videos": "XDG_VIDEOS_DIR",
}

_DEFAULT_SUBFOLDERS: dict[str, str] = {
    "desktop": "Desktop",
    "documents": "Documents",
    "downloads": "Downloads",
    "pictures": "Pictures",
    "music": "Music",
    "videos": "Videos",
}

KNOWN_FOLDER_NAMES = tuple(_DEFAULT_SUBFOLDERS.keys())


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_uuid(cls, guid_str: str) -> "_GUID":
        u = uuid.UUID(guid_str)
        data4 = (ctypes.c_ubyte * 8).from_buffer_copy(u.bytes[8:])
        return cls(u.time_low, u.time_mid, u.time_hi_version, data4)


def _sh_get_known_folder_path(guid_str: str) -> Optional[Path]:
    """Query Windows SHGetKnownFolderPath(REFKNOWNFOLDERID, 0, None, &ppszPath)."""
    if platform.system() != "Windows":
        return None
    try:
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        ole32 = ctypes.windll.ole32  # type: ignore[attr-defined]
    except Exception:
        return None

    guid = _GUID.from_uuid(guid_str)
    ppsz_path = ctypes.c_wchar_p()
    try:
        # KF_FLAG_DEFAULT = 0
        hr = shell32.SHGetKnownFolderPath(
            ctypes.byref(guid),
            0,
            None,
            ctypes.byref(ppsz_path),
        )
        if hr != 0 or not ppsz_path.value:
            return None
        return Path(ppsz_path.value)
    except Exception:
        return None
    finally:
        try:
            if ppsz_path:
                ole32.CoTaskMemFree(ppsz_path)
        except Exception:
            pass


def resolve_known_folder(
    name: str,
    *,
    win_resolver: Optional[Callable[[str], Optional[Path]]] = None,
    os_name: Optional[str] = None,
) -> Path:
    """Resolve a standard user folder ('desktop', 'documents', 'downloads', etc.)."""
    key = (name or "").strip().lower()
    if key == "home":
        return Path.home()
    if key not in _DEFAULT_SUBFOLDERS:
        raise ValueError(f"Unknown folder name: {name!r}")

    active_os = os_name or platform.system()

    if active_os == "Windows":
        guid_str = _KNOWN_FOLDER_GUIDS[key]
        resolver = win_resolver or _sh_get_known_folder_path
        resolved = resolver(guid_str)
        if resolved is not None and str(resolved).strip():
            return resolved

    if active_os == "Linux":
        xdg_var = _XDG_ENV_VARS[key]
        xdg_val = os.environ.get(xdg_var, "").strip()
        if xdg_val and Path(xdg_val).exists():
            return Path(xdg_val)

    return Path.home() / _DEFAULT_SUBFOLDERS[key]


def get_desktop() -> Path:
    return resolve_known_folder("desktop")


def get_downloads() -> Path:
    return resolve_known_folder("downloads")


def get_documents() -> Path:
    return resolve_known_folder("documents")


def get_pictures() -> Path:
    return resolve_known_folder("pictures")


def get_music() -> Path:
    return resolve_known_folder("music")


def get_videos() -> Path:
    return resolve_known_folder("videos")


def get_all_known_folders() -> dict[str, Path]:
    """Return mapping of canonical known folder names to resolved Paths."""
    return {name: resolve_known_folder(name) for name in KNOWN_FOLDER_NAMES}


def resolve_path_shortcut(raw: str) -> Path:
    """Resolve shortcuts ('desktop', 'desktop/notes/a.md', 'downloads', etc.) or a literal path."""
    shortcuts: dict[str, Path] = {
        "desktop": get_desktop(),
        "downloads": get_downloads(),
        "documents": get_documents(),
        "pictures": get_pictures(),
        "music": get_music(),
        "videos": get_videos(),
        "home": Path.home(),
    }
    cleaned = (raw or "").strip().strip('"').strip("'")
    if not cleaned:
        return get_desktop()
    lower = cleaned.lower()
    if lower in shortcuts:
        return shortcuts[lower]

    head, sep, rest = cleaned.replace("\\", "/").partition("/")
    if sep and head.lower() in shortcuts:
        rest = rest.strip("/")
        return shortcuts[head.lower()] / rest if rest else shortcuts[head.lower()]

    return Path(cleaned).expanduser()


def get_safe_roots() -> list[Path]:
    """Return allowed filesystem roots (home, known folders, and existing Windows drives)."""
    roots: list[Path] = [Path.home()]
    for folder in get_all_known_folders().values():
        if folder not in roots:
            roots.append(folder)
    if platform.system() == "Windows":
        for drive in string.ascii_uppercase:
            dp = Path(f"{drive}:\\")
            if dp.exists() and dp not in roots:
                roots.append(dp)
    return roots


def is_safe_path(target: Path, safe_roots: Optional[list[Path]] = None) -> bool:
    """Return True if target resolves inside an allowed root."""
    try:
        resolved = target.resolve()
        roots = safe_roots if safe_roots is not None else get_safe_roots()
        return any(resolved == r.resolve() or resolved.is_relative_to(r.resolve()) for r in roots)
    except Exception:
        return False
