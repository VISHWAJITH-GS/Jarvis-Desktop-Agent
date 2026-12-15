import tempfile
from pathlib import Path
from unittest.mock import patch

from actions.sandboxed_shell import (
    TOOL as SHELL_TOOL,
)
from actions.sandboxed_shell import (
    _is_destructive,
    run_shell_command,
)
from core import outcome


def _parse_res(raw: str) -> dict:
    nr = outcome.normalize_result(raw, "action")
    return {
        "status": nr.status,
        "success": nr.success,
        "raw": raw,
    }


def test_sandboxed_shell_execution_and_safety():
    assert SHELL_TOOL["name"] == "sandboxed_shell"
    props = SHELL_TOOL["parameters"]["properties"]
    assert "command" in props
    assert "timeout_sec" in props

    # Safe command execution
    res_cmd = run_shell_command("python -c \"print('test_shell_ok')\"")
    assert _parse_res(res_cmd)["status"] == "done"
    assert "test_shell_ok" in res_cmd

    # Destructive pattern detection
    assert _is_destructive("rm -rf /")
    assert _is_destructive("del /f /s /q C:\\*")
    assert _is_destructive("format D:")
    assert not _is_destructive("dir")
    assert not _is_destructive("pytest -v")

    # Destructive command without confirmation returns ask
    res_dest = run_shell_command("rm -rf /tmp/data", confirmed=False)
    assert "status=ask" in res_dest or "destructive" in res_dest
