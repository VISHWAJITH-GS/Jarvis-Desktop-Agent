"""
services/vscode_operator/client.py — Synchronous MCP-over-HTTP client for VSCode Operator.

Connects to the sumneko.vscode-operator proxy at http://127.0.0.1:19191/mcp
(never localhost, bypassing HTTP_PROXY/HTTPS_PROXY via trust_env=False).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Optional

import httpx

logger = logging.getLogger("vscode_operator.client")

DEFAULT_ENDPOINT = "http://127.0.0.1:19191/mcp"
PROTOCOL_VERSION = "2024-11-05"


class VSCodeOperatorError(RuntimeError):
    """Base error for VSCode Operator MCP calls."""


class VSCodeOperatorUnreachable(VSCodeOperatorError):
    """Raised when the VSCode Operator proxy is unreachable or circuit-broken."""


def _redact(text: str, token: str) -> str:
    if not token:
        return text
    return text.replace(token, "***REDACTED***")


def parse_mcp_response(content_type: str, body: str) -> dict[str, Any]:
    """Parse either application/json or text/event-stream (SSE) JSON-RPC response."""
    ct = (content_type or "").lower()
    raw = (body or "").strip()
    if not raw:
        return {}

    if "text/event-stream" in ct or raw.startswith("event:") or raw.startswith("data:"):
        last_json: dict[str, Any] = {}
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                data_str = line[5:].strip()
                if not data_str or data_str == "[DONE]":
                    continue
                try:
                    parsed = json.loads(data_str)
                    if isinstance(parsed, dict):
                        last_json = parsed
                except json.JSONDecodeError:
                    continue
        if last_json:
            return last_json
        raise VSCodeOperatorError("Empty or invalid SSE response from VSCode Operator.")

    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
        raise VSCodeOperatorError(f"Expected JSON object, got {type(parsed).__name__}")
    except json.JSONDecodeError as exc:
        raise VSCodeOperatorError(f"Invalid JSON response: {exc}") from exc


class VSCodeOperatorClient:
    """Thread-safe synchronous MCP client with circuit breaker and tool-list TTL cache."""

    def __init__(
        self,
        endpoint: str = DEFAULT_ENDPOINT,
        auth_token: str = "",
        connect_timeout: float = 2.0,
        call_timeout: float = 15.0,
        debug_timeout: float = 30.0,
        tools_ttl: float = 60.0,
        failure_threshold: int = 3,
        cooldown_seconds: float = 30.0,
        current_workspace: str = "",
    ) -> None:
        self.endpoint = (endpoint or DEFAULT_ENDPOINT).replace("localhost", "127.0.0.1")
        self.auth_token = auth_token or ""
        self.connect_timeout = float(connect_timeout)
        self.call_timeout = float(call_timeout)
        self.debug_timeout = float(debug_timeout)
        self.tools_ttl = float(tools_ttl)
        self.failure_threshold = int(failure_threshold)
        self.cooldown_seconds = float(cooldown_seconds)
        self.current_workspace = current_workspace or ""

        self._lock = threading.RLock()
        self._session_id: Optional[str] = None
        self._initialized: bool = False
        self._req_id: int = 0

        self._tools_cache: list[dict[str, Any]] = []
        self._tools_cached_at: float = 0.0

        self._consecutive_failures: int = 0
        self._circuit_open_until: float = 0.0

    def _next_id(self) -> int:
        with self._lock:
            self._req_id += 1
            return self._req_id

    def _headers(self) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.auth_token:
            h["Authorization"] = f"Bearer {self.auth_token}"
        if self._session_id:
            h["Mcp-Session-Id"] = self._session_id
        return h

    def _check_circuit(self) -> None:
        now = time.monotonic()
        if now < self._circuit_open_until:
            remaining = int(self._circuit_open_until - now) + 1
            raise VSCodeOperatorUnreachable(
                f"VS Code Operator not reachable (circuit open, retry in {remaining}s)."
            )

    def _record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._circuit_open_until = 0.0

    def _record_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.failure_threshold:
                self._circuit_open_until = time.monotonic() + self.cooldown_seconds

    def _post(self, payload: dict[str, Any], timeout: Optional[float] = None) -> dict[str, Any]:
        self._check_circuit()
        t_out = httpx.Timeout(timeout or self.call_timeout, connect=self.connect_timeout)
        try:
            with httpx.Client(trust_env=False, timeout=t_out) as client:
                resp = client.post(self.endpoint, json=payload, headers=self._headers())
                sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
                if sid:
                    with self._lock:
                        self._session_id = sid
                if resp.status_code == 404 or resp.status_code == 410:
                    raise VSCodeOperatorError(f"Session expired (HTTP {resp.status_code})")
                resp.raise_for_status()
                self._record_success()
                if not resp.text.strip():
                    return {}
                return parse_mcp_response(resp.headers.get("content-type", ""), resp.text)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as exc:
            self._record_failure()
            raise VSCodeOperatorUnreachable(
                f"VS Code Operator not reachable at {self.endpoint}: {_redact(str(exc), self.auth_token)}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            self._record_failure()
            raise VSCodeOperatorError(
                f"VS Code Operator HTTP {exc.response.status_code}: {_redact(exc.response.text[:200], self.auth_token)}"
            ) from exc

    def initialize(self, force: bool = False) -> dict[str, Any]:
        """Perform MCP initialize + notifications/initialized handshake."""
        with self._lock:
            if self._initialized and not force:
                return {"status": "already_initialized", "session_id": self._session_id}
            self._session_id = None
            self._initialized = False

            init_req = {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "JARVIS", "version": "1.0.0"},
                },
            }
            resp = self._post(init_req)
            if "error" in resp:
                raise VSCodeOperatorError(f"Initialize failed: {resp['error']}")

            notif = {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
            try:
                self._post(notif)
            except VSCodeOperatorError:
                pass  # Some servers return 202/204 or ignore notifications

            self._initialized = True
            return resp.get("result", {})

    def ping(self) -> bool:
        """Check if VS Code Operator is reachable."""
        try:
            self.initialize()
            resp = self._post({"jsonrpc": "2.0", "id": self._next_id(), "method": "ping", "params": {}})
            return "error" not in resp
        except Exception:
            return False

    def list_tools(self, refresh: bool = False) -> list[dict[str, Any]]:
        """Return cached MCP tools list, refreshing if TTL expired or refresh=True."""
        with self._lock:
            now = time.monotonic()
            if not refresh and self._tools_cache and (now - self._tools_cached_at < self.tools_ttl):
                return list(self._tools_cache)

        self.initialize()
        resp = self._post({"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/list", "params": {}})
        if "error" in resp:
            raise VSCodeOperatorError(f"tools/list failed: {resp['error']}")

        tools = resp.get("result", {}).get("tools", [])
        if not isinstance(tools, list):
            tools = []
        with self._lock:
            self._tools_cache = list(tools)
            self._tools_cached_at = time.monotonic()
        return list(tools)

    def _inject_workspace(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        args = dict(arguments or {})
        if "workspacePath" in args or not self.current_workspace:
            return args
        tools = self._tools_cache
        for t in tools:
            if t.get("name") == tool_name:
                props = (t.get("inputSchema") or {}).get("properties") or {}
                if "workspacePath" in props:
                    args["workspacePath"] = self.current_workspace
                break
        return args

    def call_tool(
        self,
        name: str,
        arguments: Optional[dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        """Call an MCP tool, retrying once on transient/session-expired errors."""
        self.initialize()
        args = self._inject_workspace(name, arguments or {})
        req = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        }
        try:
            resp = self._post(req, timeout=timeout)
        except VSCodeOperatorError as exc:
            if "Session expired" in str(exc):
                self.initialize(force=True)
                req["id"] = self._next_id()
                resp = self._post(req, timeout=timeout)
            else:
                raise

        if "error" in resp:
            raise VSCodeOperatorError(f"tools/call '{name}' failed: {resp['error']}")
        return resp.get("result", {})

    def list_workspaces(self) -> list[str]:
        """List open workspaces if the server exposes a workspace listing tool."""
        tools = self.list_tools()
        names = {t.get("name") for t in tools}
        for candidate in ("vscodeOperator_listWorkspaces", "list_workspaces"):
            if candidate in names:
                res = self.call_tool(candidate, {})
                content = res.get("content") or []
                if content and isinstance(content[0], dict):
                    text = content[0].get("text", "")
                    try:
                        data = json.loads(text)
                        if isinstance(data, list):
                            return [str(x) for x in data]
                    except Exception:
                        pass
        return [self.current_workspace] if self.current_workspace else []
