"""Registry for configured external MCP servers (config/mcp_servers.json)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.mcp.client import MCPClient
from core.mcp.protocol import MCPToolSpec
from core.mcp.transport import MCPTransport, StdioTransport, StreamableHTTPTransport


class MCPServerRegistry:
    """Manages connections to configured external MCP servers."""

    def __init__(self, config_path: Optional[Path] = None) -> None:
        self._config_path = config_path or (
            Path(__file__).resolve().parent.parent.parent / "config" / "mcp_servers.json"
        )
        self._clients: Dict[str, MCPClient] = {}

    def load_config(self) -> Dict[str, Dict[str, Any]]:
        if not self._config_path.exists():
            return {}
        data = json.loads(self._config_path.read_text(encoding="utf-8"))
        servers = data.get("mcpServers", data.get("servers", {}))
        return servers if isinstance(servers, dict) else {}

    def connect_all(self) -> Dict[str, List[MCPToolSpec]]:
        discovered: Dict[str, List[MCPToolSpec]] = {}
        for name, cfg in self.load_config().items():
            if not isinstance(cfg, dict) or cfg.get("enabled", True) is False:
                continue
            client = self._connect_one(name, cfg)
            if client is not None:
                self._clients[name] = client
                discovered[name] = client.list_tools()
        return discovered

    def _connect_one(self, name: str, cfg: Dict[str, Any]) -> Optional[MCPClient]:
        transport_type = str(cfg.get("transport", "stdio")).lower()
        transport: MCPTransport
        if transport_type in ("http", "sse", "streamable_http"):
            url = str(cfg.get("url", "")).strip()
            if not url:
                return None
            token = cfg.get("token")
            if isinstance(token, str) and token.startswith("$"):
                token = os.environ.get(token[1:], "")
            transport = StreamableHTTPTransport(url, token=token or None)
        else:
            cmd = cfg.get("command")
            if not cmd:
                return None
            command = [str(cmd), *[str(a) for a in cfg.get("args", [])]] if isinstance(cmd, str) else list(cmd)
            env = {**os.environ, **{str(k): str(v) for k, v in (cfg.get("env") or {}).items()}}
            transport = StdioTransport(command, env=env, cwd=cfg.get("cwd"))
        client = MCPClient(transport)
        client.initialize()
        return client

    def call_tool(self, server_name: str, tool_name: str, arguments: Dict[str, Any] | None = None) -> Dict[str, Any]:
        client = self._clients.get(server_name)
        if client is None:
            raise KeyError(f"MCP server '{server_name}' is not connected")
        return client.call_tool(tool_name, arguments)

    def close_all(self) -> None:
        for client in self._clients.values():
            try:
                client.close()
            except Exception:
                pass
        self._clients.clear()


__all__ = ["MCPServerRegistry"]
