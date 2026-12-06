"""Tests for VSCode Operator MCP integration."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from core.risk_tiers import RiskTier, get_action_tier
from services.vscode_operator.client import (
    VSCodeOperatorClient,
    VSCodeOperatorUnreachable,
    parse_mcp_response,
)


def test_parse_mcp_response_json_and_sse():
    j = parse_mcp_response("application/json", '{"jsonrpc":"2.0","id":1,"result":{"ok":true}}')
    assert j["result"]["ok"] is True

    sse = "event: message\ndata: {\"jsonrpc\":\"2.0\",\"id\":2,\"result\":{\"tools\":[]}}\n\n"
    s = parse_mcp_response("text/event-stream", sse)
    assert s["result"]["tools"] == []


def test_circuit_breaker_and_token_redaction():
    client = VSCodeOperatorClient(
        endpoint="http://127.0.0.1:19191/mcp",
        auth_token="secret-bearer-xyz",
        failure_threshold=2,
        cooldown_seconds=30.0,
    )
    with patch("httpx.Client") as mock_http:
        inst = mock_http.return_value.__enter__.return_value
        inst.post.side_effect = httpx.ConnectError("connection refused secret-bearer-xyz")

        with pytest.raises(VSCodeOperatorUnreachable) as exc1:
            client.initialize()
        assert "secret-bearer-xyz" not in str(exc1.value)

        with pytest.raises(VSCodeOperatorUnreachable):
            client.initialize()

        # 3rd call should fail fast without calling httpx.Client
        inst.post.reset_mock()
        with pytest.raises(VSCodeOperatorUnreachable) as exc3:
            client.initialize()
        assert "circuit open" in str(exc3.value).lower()
        inst.post.assert_not_called()


def test_risk_tiers_vscode_operator():
    assert get_action_tier("vscode_operator", {"action": "status"}) == RiskTier.LOW
    assert get_action_tier("vscode_operator", {"action": "open"}) == RiskTier.LOW
    assert get_action_tier("vscode_operator", {"action": "diagnostics"}) == RiskTier.LOW
    assert get_action_tier("vscode_operator", {"action": "edit"}) == RiskTier.MEDIUM
    assert get_action_tier("vscode_operator", {"action": "debug", "debug_action": "inspect"}) == RiskTier.LOW
    assert get_action_tier("vscode_operator", {"action": "debug", "debug_action": "start"}) == RiskTier.MEDIUM
    assert get_action_tier(
        "vscode_operator",
        {"action": "command", "command_id": "workbench.action.files.save"},
    ) == RiskTier.LOW
    assert get_action_tier(
        "vscode_operator",
        {"action": "command", "command_id": "workbench.action.files.revert"},
    ) == RiskTier.HIGH


def test_disabled_plugin_returns_unsupported():
    import plugins.vscode_operator as vo

    with patch.object(vo, "get_plugin_enabled", return_value=False):
        res = vo.run({"action": "status"})
    assert "status=blocked" in res


def test_edit_pushes_undo_and_verifies(tmp_path: Path):
    import plugins.vscode_operator as vo
    from core.undo import undo_last

    target = tmp_path / "demo.py"
    target.write_text("x = 1\n", encoding="utf-8")

    fake_client = MagicMock()
    fake_client.list_tools.return_value = [{"name": "vscodeOperator_editFile"}]

    def fake_call(name, args, **kw):
        Path(args["filePath"]).write_text(args["content"], encoding="utf-8")
        return {"content": [{"text": "ok"}]}

    fake_client.call_tool.side_effect = fake_call

    with patch.object(vo, "get_plugin_enabled", return_value=True), \
         patch.object(vo, "_get_client", return_value=fake_client):
        res = vo.run({"action": "edit", "file_path": str(target), "content": "x = 2\n"})

    assert "status=done" in res
    assert target.read_text(encoding="utf-8") == "x = 2\n"

    undo_last()
    assert target.read_text(encoding="utf-8") == "x = 1\n"
