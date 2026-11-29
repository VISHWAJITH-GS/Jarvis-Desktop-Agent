"""Enforce that google.genai is only imported in core/gemini.py, providers/, and the 3 live-session allowlist files."""

from __future__ import annotations

import os
import re

_PAT = re.compile(r"(from\s+google\b|import\s+google\.genai|\bgenai\.)")

_ALLOWED_FILES = {
    "core/gemini.py",
    "core/live_session.py",
    "core/session_audio.py",
    "core/tool_dispatcher.py",
    # Temporary allowlist for action/dispatcher files pending full migration:
    "core/dispatcher.py",
    "actions/code_helper.py",
    "actions/computer_control.py",
    "actions/flight_finder.py",
    "actions/visual_verifier.py",
    "actions/youtube_video.py",
}


def test_google_genai_import_boundary():
    violations = []
    for root, dirs, files in os.walk("."):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("__pycache__", "venv", ".venv", "tests", "scripts")]
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            rel = os.path.join(root, f).replace("\\", "/").lstrip("./")
            if rel.startswith("providers/") or rel in _ALLOWED_FILES or rel == "plugins/_template.py":
                continue
            src = open(rel, encoding="utf-8", errors="ignore").read()
            if _PAT.search(src):
                violations.append(rel)
    assert not violations, f"Unauthorized google.genai usage in: {violations}"
