"""
services/file_index/rules.py — Directory pruning, secret exclusions, extension kinds, and project markers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

SKIP_SEARCH_DIRS: frozenset[str] = frozenset(
    {
        "node_modules",
        ".git",
        ".svn",
        ".hg",
        "appdata",
        "__pycache__",
        "$recycle.bin",
        "system volume information",
        "venv",
        ".venv",
        "env",
        ".cache",
        "temp",
        "tmp",
        "windows",
        "program files",
        "program files (x86)",
        ".gemini",
        ".idea",
        ".vscode",
        "dist",
        "build",
        ".next",
        ".nuget",
    }
)

SECRET_FILENAMES: frozenset[str] = frozenset({"api_keys.json", ".env"})
SECRET_EXTENSIONS: frozenset[str] = frozenset({".pem", ".key"})

EXT_TO_KIND: dict[str, str] = {
    # document
    ".pdf": "document",
    ".doc": "document",
    ".docx": "document",
    ".txt": "document",
    ".md": "document",
    ".rtf": "document",
    ".odt": "document",
    ".xls": "document",
    ".xlsx": "document",
    ".ppt": "document",
    ".pptx": "document",
    ".csv": "document",
    ".ods": "document",
    ".odp": "document",
    ".epub": "document",
    # image
    ".jpg": "image",
    ".jpeg": "image",
    ".png": "image",
    ".gif": "image",
    ".bmp": "image",
    ".webp": "image",
    ".svg": "image",
    ".ico": "image",
    ".heic": "image",
    ".tiff": "image",
    ".raw": "image",
    # video
    ".mp4": "video",
    ".avi": "video",
    ".mkv": "video",
    ".mov": "video",
    ".wmv": "video",
    ".flv": "video",
    ".webm": "video",
    ".m4v": "video",
    # audio
    ".mp3": "audio",
    ".wav": "audio",
    ".flac": "audio",
    ".aac": "audio",
    ".ogg": "audio",
    ".wma": "audio",
    ".m4a": "audio",
    ".opus": "audio",
    # code
    ".py": "code",
    ".js": "code",
    ".ts": "code",
    ".tsx": "code",
    ".jsx": "code",
    ".html": "code",
    ".css": "code",
    ".json": "code",
    ".xml": "code",
    ".yaml": "code",
    ".yml": "code",
    ".toml": "code",
    ".cpp": "code",
    ".c": "code",
    ".h": "code",
    ".hpp": "code",
    ".java": "code",
    ".cs": "code",
    ".go": "code",
    ".rs": "code",
    ".sh": "code",
    ".ps1": "code",
    ".sql": "code",
    # archive
    ".zip": "archive",
    ".rar": "archive",
    ".7z": "archive",
    ".tar": "archive",
    ".gz": "archive",
    ".bz2": "archive",
    ".xz": "archive",
    ".tgz": "archive",
    # installer
    ".exe": "installer",
    ".msi": "installer",
    ".msix": "installer",
    ".dmg": "installer",
    ".pkg": "installer",
    ".deb": "installer",
    ".rpm": "installer",
    ".appimage": "installer",
}

PROJECT_MARKERS: frozenset[str] = frozenset({".git", "pyproject.toml", "package.json"})


def should_skip_dir(dirname: str) -> bool:
    """Return True if a directory should be pruned during indexing or live walks."""
    low = (dirname or "").strip().lower()
    if not low:
        return True
    if low in SKIP_SEARCH_DIRS:
        return True
    if low.startswith("."):
        return True
    return False


def is_secret_path(path: Path | str) -> bool:
    """Return True if path refers to a secret file that must never be indexed."""
    p = Path(path)
    name_low = p.name.lower()
    ext_low = p.suffix.lower()

    if name_low in SECRET_FILENAMES:
        return True
    if name_low.startswith(".env."):
        return True
    if ext_low in SECRET_EXTENSIONS:
        return True

    # Explicitly catch config/api_keys.json even if tested with relative segments
    norm = str(p).replace("\\", "/").lower()
    if norm.endswith("/config/api_keys.json") or norm == "config/api_keys.json":
        return True
    return False


def classify_kind(ext: str, is_dir: bool = False) -> str:
    """Map file extension to canonical kind label."""
    if is_dir:
        return "folder"
    return EXT_TO_KIND.get((ext or "").lower(), "other")


def is_project_root(directory: Path) -> bool:
    """Return True if directory contains a project marker (.git, pyproject.toml, package.json)."""
    try:
        if not directory.is_dir():
            return False
        for marker in PROJECT_MARKERS:
            if (directory / marker).exists():
                return True
    except Exception:
        return False
    return False


def detect_project_root(path: Path, max_depth: int = 5) -> Optional[Path]:
    """Walk upward from path to find the nearest enclosing project root."""
    try:
        cur = path if path.is_dir() else path.parent
        for _ in range(max_depth):
            if is_project_root(cur):
                return cur
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
    except Exception:
        return None
    return None
