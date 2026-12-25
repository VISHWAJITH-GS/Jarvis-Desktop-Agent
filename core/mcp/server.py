"""Generic MCP Server — exposes JARVIS or custom tools over JSON-RPC 2.0."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from core.capability_policy import CapabilityPolicy, get_default_capability_policy, required_capabilities_for_tool
from core.mcp.protocol import INTERNAL_ERROR, INVALID_PARAMS, METHOD_NOT_FOUND, MCPRequest, MCPResponse
from core.safety_redact import redact

logger = logging.getLogger(__name__)


@dataclass
class MCPExposedTool:
    name: str
    description: str
    parameters: Dict[str, Any]
    handler: Callable[[Dict[str, Any]], Any]


class MCPServer:
    """In-process or stdio-adaptable MCP server enforcing CapabilityPolicy & redact()."""

    SERVER_NAME = "jarvis-combined"
    SERVER_VERSION = "1.0.0"
    PROTOCOL_VERSION = "2025-11-25"

    def __init__(
        self,
        tools: Optional[List[MCPExposedTool]] = None,
        *,
        capability_policy: Optional[CapabilityPolicy] = None,
        agent_id: str = "mcp",
    ) -> None:
        self._tools: Dict[str, MCPExposedTool] = {t.name: t for t in (tools or [])}
        self._policy = capability_policy or get_default_capability_policy()
        self._agent_id = agent_id or "mcp"

    def register_tool(self, tool: MCPExposedTool) -> None:
        self._tools[tool.name] = tool

    def get_tools(self) -> List[MCPExposedTool]:
        return list(self._tools.values())

    def handle(self, request: MCPRequest) -> MCPResponse:
        if request.method == "initialize":
            return MCPResponse(
                result={
                    "protocolVersion": self.PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": True}},
                    "serverInfo": {
                        "name": self.SERVER_NAME,
                        "version": self.SERVER_VERSION,
                    },
                },
                id=request.id,
            )
        if request.method == "tools/list":
            return MCPResponse(
                result={
                    "tools": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "inputSchema": t.parameters,
                        }
                        for t in self._tools.values()
                    ]
                },
                id=request.id,
            )
        if request.method == "tools/call":
            return self._handle_tools_call(request)
        return MCPResponse.error_response(request.id, METHOD_NOT_FOUND, f"Unknown method: {request.method}")

    def _handle_tools_call(self, req: MCPRequest) -> MCPResponse:
        tool_name = req.params.get("name")
        arguments = req.params.get("arguments", {})
        if not tool_name:
            return MCPResponse.error_response(req.id, INVALID_PARAMS, "Missing required parameter: name")
        tool = self._tools.get(tool_name)
        if tool is None:
            return MCPResponse.error_response(req.id, INVALID_PARAMS, f"Unknown tool: {tool_name}")

        for cap in required_capabilities_for_tool(tool_name):
            cap_str = cap.value if hasattr(cap, "value") else str(cap)
            if not self._policy.check(self._agent_id, cap_str, tool_name):
                return MCPResponse(
                    result={
                        "content": [{"type": "text", "text": f"Denied: missing capability '{cap_str}'"}],
                        "isError": True,
                    },
                    id=req.id,
                )
        try:
            raw = tool.handler(arguments or {})
            text = redact(str(raw if raw is not None else ""))
            return MCPResponse(
                result={"content": [{"type": "text", "text": text}], "isError": False},
                id=req.id,
            )
        except Exception as exc:
            return MCPResponse.error_response(req.id, INTERNAL_ERROR, f"Tool execution error: {exc}")


__all__ = ["MCPExposedTool", "MCPServer"]
