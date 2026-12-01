"""Enforce that google.genai is only imported in core/gemini.py, providers/, and the allowlist."""

from __future__ import annotations

import ast
import os

from core.version import VENDOR_REFERENCE_DIRS

_PINNED_ALLOWLIST = frozenset(
    {
        "core/gemini.py",
        "core/live_session.py",
        "core/session_audio.py",
        "core/tool_dispatcher.py",
        # Temporary allowlist for action/dispatcher files pending migration:
        "core/dispatcher.py",
        "actions/code_helper.py",
        "actions/computer_control.py",
        "actions/flight_finder.py",
        "actions/visual_verifier.py",
        "actions/youtube_video.py",
    }
)


def _uses_google_genai(source: str) -> bool:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "google" or alias.name.startswith("google.genai"):
                    return True
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "google" or node.module.startswith("google.genai"):
                return True
    return False


def test_google_genai_import_boundary():
    violations = []
    for root, dirs, files in os.walk("."):
        dirs[:] = [
            d
            for d in dirs
            if not d.startswith(".")
            and d not in ("__pycache__", "venv", ".venv", "tests", "scripts")
            and d not in VENDOR_REFERENCE_DIRS
        ]
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            rel = os.path.join(root, f).replace("\\", "/").lstrip("./")
            if rel.startswith("providers/") or rel in _PINNED_ALLOWLIST:
                continue
            src = open(rel, encoding="utf-8", errors="ignore").read()
            if _uses_google_genai(src):
                violations.append(rel)
    assert not violations, f"Unauthorized google.genai usage in: {violations}"


def test_allowlist_is_exact_pinned_set():
    expected = frozenset(
        {
            "core/gemini.py",
            "core/live_session.py",
            "core/session_audio.py",
            "core/tool_dispatcher.py",
            "core/dispatcher.py",
            "actions/code_helper.py",
            "actions/computer_control.py",
            "actions/flight_finder.py",
            "actions/visual_verifier.py",
            "actions/youtube_video.py",
        }
    )
    assert _PINNED_ALLOWLIST == expected
