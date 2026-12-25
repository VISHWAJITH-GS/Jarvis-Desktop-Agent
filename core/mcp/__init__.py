"""Generic Model Context Protocol (MCP) client, server, and registry."""

from core.mcp.client import MCPClient
from core.mcp.protocol import MCPError, MCPNotification, MCPRequest, MCPResponse, MCPToolSpec
from core.mcp.registry import MCPServerRegistry
from core.mcp.server import MCPExposedTool, MCPServer
from core.mcp.transport import InProcessTransport, MCPTransport, SSETransport, StdioTransport, StreamableHTTPTransport

__all__ = [
    "InProcessTransport",
    "MCPClient",
    "MCPError",
    "MCPExposedTool",
    "MCPNotification",
    "MCPRequest",
    "MCPResponse",
    "MCPServer",
    "MCPServerRegistry",
    "MCPToolSpec",
    "MCPTransport",
    "SSETransport",
    "StdioTransport",
    "StreamableHTTPTransport",
]
