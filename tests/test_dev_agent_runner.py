"""Tests for dev_agent project runner and truthful status (Problem 2A)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import actions.dev_agent as dev_agent


def test_static_html_entry_opens_browser_instead_of_subprocess(tmp_path: Path):
    index = tmp_path / "index.html"
    index.write_text("<html><body>Hello</body></html>", encoding="utf-8")

    with patch("webbrowser.open", return_value=True) as mock_open, \
         patch("subprocess.run") as mock_sub:
        out = dev_agent._run_project("index.html", tmp_path)

    mock_sub.assert_not_called()
    mock_open.assert_called_once()
    assert "command not found" not in out.lower()
    assert "browser" in out.lower() or "opened" in out.lower()


def test_missing_executable_detected_via_shutil_which(tmp_path: Path):
    with patch("shutil.which", return_value=None), \
         patch("subprocess.run") as mock_sub:
        out = dev_agent._run_project("nonexistent_cmd_xyz arg1", tmp_path)

    mock_sub.assert_not_called()
    assert "not found" in out.lower() or "not installed" in out.lower()


def test_node_missing_gives_clear_not_installed_error(tmp_path: Path):
    with patch("shutil.which", return_value=None), \
         patch("subprocess.run") as mock_sub:
        out = dev_agent._run_project("node app.js", tmp_path)

    mock_sub.assert_not_called()
    assert "node" in out.lower()
    assert "not installed" in out.lower() or "not found" in out.lower()
