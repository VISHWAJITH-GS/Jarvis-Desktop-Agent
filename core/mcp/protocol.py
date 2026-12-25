"""MCP JSON-RPC 2.0 protocol types and errors (adapted from OpenUltron)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class MCPError(RuntimeError):
    """Raised when an MCP server returns a JSON-RPC error payload."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        self.code = code
        self.message = message
        self.data = data
        super().__init__(f"MCP error {code}: {message}")


@dataclass(slots=True)
class MCPToolSpec:
    """Normalized specification of an MCP-discovered tool."""

    name: str
    description: str = ""
    parameters: Dict[str, Any] = field(default_factory=dict)
    timeout_seconds: float = 600.0


@dataclass
class MCPRequest:
    """JSON-RPC 2.0 request or notification (when *id* is None)."""

    method: str
    params: Dict[str, Any] = field(default_factory=dict)
    id: Optional[int | str] = 0
    jsonrpc: str = "2.0"

    def to_dict(self) -> Dict[str, Any]:
        obj: Dict[str, Any] = {
            "jsonrpc": self.jsonrpc,
            "method": self.method,
            "params": self.params,
        }
        if self.id is not None:
            obj["id"] = self.id
        return obj

    def to_json(self) -> str:
        return json.dumps(self.to_dict())

    @classmethod
    def from_json(cls, data: str) -> MCPRequest:
        parsed = json.loads(data)
        return cls(
            method=parsed["method"],
            params=parsed.get("params", {}),
            id=parsed.get("id", 0),
            jsonrpc=parsed.get("jsonrpc", "2.0"),
        )


@dataclass
class MCPResponse:
    """JSON-RPC 2.0 response message."""

    result: Any = None
    error: Optional[Dict[str, Any]] = None
    id: Optional[int | str] = 0
    jsonrpc: str = "2.0"

    def to_json(self) -> str:
        obj: Dict[str, Any] = {"jsonrpc": self.jsonrpc, "id": self.id}
        if self.error is not None:
            obj["error"] = self.error
        else:
            obj["result"] = self.result
        return json.dumps(obj)

    @classmethod
    def from_json(cls, data: str) -> MCPResponse:
        parsed = json.loads(data)
        return cls(
            result=parsed.get("result"),
            error=parsed.get("error"),
            id=parsed.get("id", 0),
            jsonrpc=parsed.get("jsonrpc", "2.0"),
        )

    @classmethod
    def error_response(
        cls,
        id: Optional[int | str],
        code: int,
        message: str,
        data: Any = None,
    ) -> MCPResponse:
        error: Dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        return cls(error=error, id=id)


@dataclass
class MCPNotification:
    """JSON-RPC 2.0 notification."""

    method: str
    params: Dict[str, Any] = field(default_factory=dict)
    jsonrpc: str = "2.0"

    def to_json(self) -> str:
        return json.dumps(
            {
                "jsonrpc": self.jsonrpc,
                "method": self.method,
                "params": self.params,
            }
        )


__all__ = [
    "INTERNAL_ERROR",
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "MCPError",
    "MCPNotification",
    "MCPRequest",
    "MCPResponse",
    "MCPToolSpec",
    "METHOD_NOT_FOUND",
    "PARSE_ERROR",
]
