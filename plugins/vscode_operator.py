"""
plugins/vscode_operator.py — VSCode Operator MCP integration plugin for JARVIS.

Operates a live Visual Studio Code instance via sumneko.vscode-operator
(http://127.0.0.1:19191/mcp). Use this for VS Code; use antigravity_* for
Antigravity IDE.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from core import outcome
from memory.config_manager import get_plugin_enabled, get_plugin_setting

logger = logging.getLogger("plugins.vscode_operator")

SAFE_COMMANDS = frozenset({
    "workbench.action.quickOpen",
    "editor.action.formatDocument",
    "workbench.action.files.save",
    "workbench.action.toggleSidebarVisibility",
    "workbench.action.showCommands",
    "workbench.action.problems.focus",
})

DESTRUCTIVE_COMMAND_PREFIXES = (
    "workbench.action.files.revert",
    "git.clean",
    "git.push",
    "git.reset",
    "workbench.action.reloadWindow",
)

PLUGIN_SETTINGS = [
    {"key": "enabled", "label": "Enable VSCode Operator", "type": "bool", "default": True},
    {"key": "endpoint", "label": "MCP Endpoint URL", "type": "str", "default": "http://127.0.0.1:19191/mcp"},
    {"key": "auth_token", "label": "Bearer Auth Token", "type": "secret", "default": ""},
    {"key": "workspace_path", "label": "Default Workspace Path", "type": "str", "default": ""},
    {"key": "call_timeout", "label": "Call Timeout (s)", "type": "float", "default": 15.0},
    {"key": "debug_timeout", "label": "Debugger Timeout (s)", "type": "float", "default": 30.0},
    {"key": "allow_raw_command", "label": "Allow Raw Command Execution", "type": "bool", "default": False},
    {"key": "allow_debugger_control", "label": "Allow Debugger Control", "type": "bool", "default": True},
]

PLUGIN = {
    "name": "vscode_operator",
    "description": (
        "Operate a live Visual Studio Code instance via VSCode Operator MCP "
        "(open files, diagnostics, hover/LSP info, edits, commands, debugger). "
        "Use this for VS Code; use antigravity_* tools for Antigravity IDE."
    ),
    "tier": "core",
    "brief": "Control live VS Code: open files, diagnostics, LSP, edits, commands, debug.",
    "permissions": {
        "status": "READ_ONLY",
        "open": "NORMAL",
        "diagnostics": "READ_ONLY",
        "code_info": "READ_ONLY",
        "edit": "SENSITIVE",
        "command": "DESTRUCTIVE",
        "debug": "SENSITIVE",
        "terminal": "SENSITIVE",
        "raw_tool": "SENSITIVE",
    },
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": [
                    "status",
                    "open",
                    "diagnostics",
                    "code_info",
                    "edit",
                    "command",
                    "debug",
                    "terminal",
                    "raw_tool",
                ],
                "description": "Operation to perform in VS Code.",
            },
            "file_path": {"type": "STRING", "description": "File path for open/edit/diagnostics/code_info."},
            "line": {"type": "INTEGER", "description": "1-based line number."},
            "character": {"type": "INTEGER", "description": "1-based column/character."},
            "content": {"type": "STRING", "description": "New content for edit."},
            "command_id": {"type": "STRING", "description": "VS Code command ID for action='command'."},
            "debug_action": {
                "type": "STRING",
                "enum": ["start", "stop", "step_over", "step_into", "step_out", "continue", "inspect", "breakpoints"],
                "description": "Debugger operation.",
            },
            "tool_name": {"type": "STRING", "description": "MCP tool name for action='raw_tool'."},
            "arguments": {"type": "OBJECT", "description": "Arguments for command/raw_tool/debug."},
            "workspace_path": {"type": "STRING", "description": "Optional workspacePath override."},
        },
        "required": ["action"],
    },
}

_CLIENT = None


def _get_client():
    global _CLIENT
    from services.vscode_operator.client import VSCodeOperatorClient

    endpoint = str(get_plugin_setting("vscode_operator", "endpoint", "http://127.0.0.1:19191/mcp") or "http://127.0.0.1:19191/mcp")
    token = str(get_plugin_setting("vscode_operator", "auth_token", "") or "")
    ws = str(get_plugin_setting("vscode_operator", "workspace_path", "") or "")
    call_to = float(get_plugin_setting("vscode_operator", "call_timeout", 15.0) or 15.0)
    dbg_to = float(get_plugin_setting("vscode_operator", "debug_timeout", 30.0) or 30.0)

    if _CLIENT is None or _CLIENT.endpoint != endpoint or _CLIENT.auth_token != token:
        _CLIENT = VSCodeOperatorClient(
            endpoint=endpoint,
            auth_token=token,
            call_timeout=call_to,
            debug_timeout=dbg_to,
            current_workspace=ws,
        )
    else:
        _CLIENT.current_workspace = ws
    return _CLIENT


def _find_tool(tools: list[dict[str, Any]], *candidates: str) -> Optional[str]:
    names = {t.get("name", ""): t for t in tools}
    for c in candidates:
        if c in names:
            return c
    for t in tools:
        n = (t.get("name") or "").lower()
        for c in candidates:
            if c.lower() in n:
                return t.get("name")
    return None


def _extract_text(res: dict[str, Any]) -> str:
    content = res.get("content") or []
    parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("text")]
    return "\n".join(parts).strip()


def run(parameters: dict, player=None, session_memory=None) -> str:
    if not get_plugin_enabled("vscode_operator"):
        return outcome.blocked("vscode_operator", "VSCode Operator plugin is disabled.")

    action = str((parameters or {}).get("action") or "status").strip().lower()
    ws_override = str((parameters or {}).get("workspace_path") or "").strip()

    try:
        from services.vscode_operator.client import VSCodeOperatorUnreachable

        client = _get_client()
        if ws_override:
            client.current_workspace = ws_override

        if action == "status":
            ok = client.ping()
            if not ok:
                return outcome.unsupported(
                    "vscode_operator",
                    "VS Code Operator not reachable on 127.0.0.1:19191. "
                    "Install 'sumneko.vscode-operator', open a workspace in VS Code, "
                    "and check that port 19191 is not blocked by a firewall.",
                )
            tools = client.list_tools()
            workspaces = client.list_workspaces()
            return outcome.done(
                "vscode_operator",
                reachable=True,
                tool_count=len(tools),
                workspaces=workspaces,
                message=f"VS Code Operator connected ({len(tools)} tools).",
            )

        tools = client.list_tools()

        if action == "open":
            fp = str(parameters.get("file_path") or "").strip()
            if not fp:
                return outcome.failed("vscode_operator", "Missing file_path for open.")
            tname = _find_tool(tools, "vscodeOperator_openFile", "openFile", "vscodeOperator_executeCommand")
            if not tname:
                return outcome.unsupported("vscode_operator", "No open file tool exposed by VS Code Operator.")
            args: dict[str, Any] = {"filePath": fp, "path": fp}
            if parameters.get("line"):
                args["line"] = int(parameters["line"])
            if tname == "vscodeOperator_executeCommand":
                args = {"command": "vscode.open", "arguments": [fp]}
            res = client.call_tool(tname, args)
            return outcome.done("vscode_operator", tool=tname, output=_extract_text(res) or f"Opened {fp}")

        if action == "diagnostics":
            tname = _find_tool(tools, "vscodeOperator_getDiagnostics", "diagnostics")
            if not tname:
                return outcome.unsupported("vscode_operator", "No diagnostics tool exposed by VS Code Operator.")
            args = {}
            if parameters.get("file_path"):
                args["filePath"] = str(parameters["file_path"])
            res = client.call_tool(tname, args)
            return outcome.done("vscode_operator", tool=tname, diagnostics=_extract_text(res))

        if action == "code_info":
            tname = _find_tool(tools, "vscodeOperator_hover", "vscodeOperator_definition", "hover", "lsp")
            if not tname:
                return outcome.unsupported("vscode_operator", "No LSP/code_info tool exposed by VS Code Operator.")
            args = {
                "filePath": str(parameters.get("file_path") or ""),
                "line": int(parameters.get("line") or 1),
                "character": int(parameters.get("character") or 1),
            }
            res = client.call_tool(tname, args)
            return outcome.done("vscode_operator", tool=tname, info=_extract_text(res))

        if action == "edit":
            fp = str(parameters.get("file_path") or "").strip()
            content = parameters.get("content")
            if not fp or content is None:
                return outcome.failed("vscode_operator", "Missing file_path or content for edit.")
            p = Path(fp)
            before = p.read_text(encoding="utf-8", errors="replace") if p.exists() else None
            try:
                from core.undo import push_undo

                def _undo():
                    if before is None:
                        if p.exists():
                            p.unlink()
                    else:
                        p.write_text(before, encoding="utf-8")

                push_undo(f"VS Code edit {p.name}", _undo)
            except Exception:
                pass

            tname = _find_tool(tools, "vscodeOperator_editFile", "editFile", "writeFile")
            if tname:
                client.call_tool(tname, {"filePath": fp, "content": str(content)})
            else:
                p.write_text(str(content), encoding="utf-8")

            if p.exists() and p.read_text(encoding="utf-8", errors="replace") == str(content):
                return outcome.done("vscode_operator", file_path=fp, verified=True)
            return outcome.unverified("vscode_operator", "Edit applied but file content could not be verified.", file_path=fp)

        if action == "command":
            cmd_id = str(parameters.get("command_id") or "").strip()
            if not cmd_id:
                return outcome.failed("vscode_operator", "Missing command_id.")
            if cmd_id not in SAFE_COMMANDS and not get_plugin_setting("vscode_operator", "allow_raw_command", False):
                return outcome.blocked("vscode_operator", f"Raw command '{cmd_id}' is disabled in settings.")
            tname = _find_tool(tools, "vscodeOperator_executeCommand", "executeCommand")
            if not tname:
                return outcome.unsupported("vscode_operator", "executeCommand tool not available.")
            res = client.call_tool(tname, {"command": cmd_id, "arguments": parameters.get("arguments") or []})
            return outcome.unverified("vscode_operator", f"Executed command '{cmd_id}'.", output=_extract_text(res))

        if action == "debug":
            dbg_action = str(parameters.get("debug_action") or "inspect").strip().lower()
            tname = _find_tool(tools, f"vscodeOperator_debug_{dbg_action}", "vscodeOperator_debug", "debug")
            if not tname:
                return outcome.unsupported("vscode_operator", f"No debugger tool available for '{dbg_action}'.")
            res = client.call_tool(tname, {"action": dbg_action, **(parameters.get("arguments") or {})}, timeout=client.debug_timeout)
            return outcome.done("vscode_operator", tool=tname, output=_extract_text(res))

        if action == "terminal":
            tname = _find_tool(tools, "vscodeOperator_terminal", "terminal")
            if not tname:
                return outcome.unsupported("vscode_operator", "No terminal tool exposed by VS Code Operator.")
            res = client.call_tool(tname, parameters.get("arguments") or {})
            return outcome.unverified("vscode_operator", "Terminal command sent.", output=_extract_text(res))

        if action == "raw_tool":
            tname = str(parameters.get("tool_name") or "").strip()
            if not tname:
                return outcome.failed("vscode_operator", "Missing tool_name for raw_tool.")
            res = client.call_tool(tname, parameters.get("arguments") or {})
            return outcome.unverified("vscode_operator", f"Called '{tname}'.", output=_extract_text(res))

        return outcome.failed("vscode_operator", f"Unknown action '{action}'.")

    except VSCodeOperatorUnreachable as exc:
        return outcome.blocked("vscode_operator", str(exc))
    except Exception as exc:
        logger.exception("vscode_operator failed: %s", exc)
        return outcome.failed("vscode_operator", str(exc))
