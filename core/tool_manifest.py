"""
Persistent manifest cache for action and plugin tool declarations.

Avoids importing every actions/*.py and plugins/*.py module at startup just to
read TOOL / PLUGIN metadata. Each file is keyed by its relative path (e.g.
"actions/open_app.py") with (mtime, size) staleness checks and atomic writes.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

MANIFEST_SCHEMA_VERSION = 1


def default_manifest_path(base_dir: Path | None = None) -> Path:
    root = base_dir or Path(__file__).resolve().parent.parent
    return root / "memory" / "tool_manifest.json"


def load_manifest(manifest_path: Path) -> dict[str, Any]:
    """Load the manifest JSON, returning an empty structure if missing/corrupt/outdated."""
    empty: dict[str, Any] = {"schema_version": MANIFEST_SCHEMA_VERSION, "files": {}}
    try:
        if not manifest_path.is_file():
            return empty
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return empty
        if data.get("schema_version") != MANIFEST_SCHEMA_VERSION:
            return empty
        files = data.get("files")
        if not isinstance(files, dict):
            return empty
        return {"schema_version": MANIFEST_SCHEMA_VERSION, "files": files}
    except Exception:
        return empty


def save_manifest_atomic(manifest_path: Path, data: dict[str, Any]) -> bool:
    """Atomically write the manifest via temp file + os.replace. Never raises."""
    try:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            dir=str(manifest_path.parent),
            prefix=".tool_manifest_",
            suffix=".tmp",
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, sort_keys=True)
            os.replace(tmp_path, manifest_path)
            return True
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            return False
    except Exception:
        return False
