"""Generic MCP transports: InProcess, Stdio, and Streamable HTTP / SSE."""

from __future__ import annotations

import json
import logging
import queue
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, List, Optional
from urllib.parse import urlparse

from core.mcp.protocol import MCPRequest, MCPResponse

if TYPE_CHECKING:
    from core.mcp.server import MCPServer

logger = logging.getLogger(__name__)


class MCPTransport(ABC):
    """Abstract transport layer for MCP communication."""

    @abstractmethod
    def send(self, request: MCPRequest) -> MCPResponse:
        """Send a request and return the response."""

    def send_notification(self, request: MCPRequest) -> None:
        self.send(request)

    @abstractmethod
    def close(self) -> None:
        """Release transport resources."""


class InProcessTransport(MCPTransport):
    """Direct in-process transport for local servers and testing."""

    def __init__(self, server: MCPServer) -> None:
        self._server = server

    def send(self, request: MCPRequest) -> MCPResponse:
        return self._server.handle(request)

    def close(self) -> None:
        pass


class StdioTransport(MCPTransport):
    """JSON-RPC over stdin/stdout subprocess transport."""

    _STDOUT_QUEUE_SIZE = 1024
    _STDOUT_EOF = object()

    def __init__(
        self,
        command: List[str],
        *,
        env: Optional[dict[str, str]] = None,
        cwd: Optional[str] = None,
        response_timeout: float = 120.0,
    ) -> None:
        if response_timeout <= 0:
            raise ValueError("response_timeout must be positive")
        self._command = command
        self._env = env
        self._cwd = cwd
        self._response_timeout = response_timeout
        self._process: Optional[subprocess.Popen[str]] = None
        self._stdout_queue: queue.Queue[Any] = queue.Queue(maxsize=self._STDOUT_QUEUE_SIZE)
        self._reader_stop = threading.Event()
        self._reader_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._request_lock = threading.Lock()
        self._start()

    def _start(self) -> None:
        self._process = subprocess.Popen(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=self._env,
            cwd=self._cwd,
        )
        self._reader_thread = threading.Thread(target=self._read_stdout, name="jarvis-mcp-stdout", daemon=True)
        self._reader_thread.start()
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            args=(self._process,),
            name="jarvis-mcp-stderr",
            daemon=True,
        )
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        proc = self._process
        stdout = proc.stdout if proc is not None else None
        if stdout is None:
            return
        try:
            while not self._reader_stop.is_set():
                line = stdout.readline()
                if not line:
                    break
                while not self._reader_stop.is_set():
                    try:
                        self._stdout_queue.put(line, timeout=0.1)
                        break
                    except queue.Full:
                        continue
        finally:
            while not self._reader_stop.is_set():
                try:
                    self._stdout_queue.put(self._STDOUT_EOF, timeout=0.1)
                    break
                except queue.Full:
                    continue

    def _next_stdout_line(self, deadline: float, request_id: Any) -> str:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"Timed out waiting for MCP response id {request_id!r}")
        try:
            item = self._stdout_queue.get(timeout=remaining)
        except queue.Empty as exc:
            raise RuntimeError(f"Timed out waiting for MCP response id {request_id!r}") from exc
        if item is self._STDOUT_EOF:
            raise RuntimeError("No response from MCP subprocess")
        return item

    def _drain_stderr(self, proc: subprocess.Popen[str]) -> None:
        if proc.stderr is None:
            return
        for line in proc.stderr:
            line = line.rstrip("\n")
            if line:
                logger.debug("[%s stderr] %s", self._command[0], line)

    def send(self, request: MCPRequest) -> MCPResponse:
        with self._request_lock:
            proc = self._process
            if proc is None or proc.stdin is None or proc.stdout is None:
                raise RuntimeError("MCP transport process is not running")
            proc.stdin.write(request.to_json() + "\n")
            proc.stdin.flush()

            deadline = time.monotonic() + self._response_timeout
            while True:
                response_line = self._next_stdout_line(deadline, request.id).strip()
                if not response_line:
                    continue
                try:
                    parsed = json.loads(response_line)
                except (json.JSONDecodeError, ValueError):
                    parsed = None
                if (
                    isinstance(parsed, dict)
                    and "id" in parsed
                    and ("result" in parsed or "error" in parsed)
                    and parsed["id"] == request.id
                ):
                    return MCPResponse.from_json(response_line)

    def send_notification(self, request: MCPRequest) -> None:
        with self._request_lock:
            proc = self._process
            if proc is None or proc.stdin is None:
                raise RuntimeError("MCP transport process is not running")
            proc.stdin.write(request.to_json() + "\n")
            proc.stdin.flush()

    def close(self) -> None:
        if self._process is not None:
            self._reader_stop.set()
            try:
                self._stdout_queue.put_nowait(self._STDOUT_EOF)
            except queue.Full:
                pass
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=5)
            if self._reader_thread is not None:
                self._reader_thread.join(timeout=1)
                self._reader_thread = None
            self._process = None
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=5)
            self._stderr_thread = None


class StreamableHTTPTransport(MCPTransport):
    """MCP Streamable HTTP / SSE transport (JSON-RPC over HTTP)."""

    def __init__(
        self,
        url: str,
        *,
        token: Optional[str] = None,
        connect_timeout: float = 10.0,
        request_timeout: float = 60.0,
    ) -> None:
        import httpx

        self._url = url
        self._token = token
        self._session_id: Optional[str] = None
        self._client = httpx.Client(
            timeout=httpx.Timeout(
                connect=connect_timeout,
                read=request_timeout,
                write=request_timeout,
                pool=connect_timeout,
            ),
        )

    def _safe_url(self) -> str:
        parsed = urlparse(self._url)
        return f"{parsed.scheme}://{parsed.netloc}"

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._session_id is not None:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _post(self, request: MCPRequest) -> Any:
        import httpx

        try:
            response = self._client.post(self._url, json=request.to_dict(), headers=self._build_headers())
            response.raise_for_status()
        except httpx.ConnectError as exc:
            raise RuntimeError(f"Failed to connect to MCP server at {self._safe_url()}: {exc}") from exc
        except httpx.TimeoutException as exc:
            raise RuntimeError(f"Timeout communicating with MCP server at {self._safe_url()}: {exc}") from exc
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f"MCP server at {self._safe_url()} returned HTTP {exc.response.status_code}") from exc

        new_session_id = response.headers.get("mcp-session-id")
        if new_session_id is not None:
            self._session_id = new_session_id
        return response

    @staticmethod
    def _extract_json_from_sse(text: str) -> str:
        last_data = ""
        for line in text.splitlines():
            if line.startswith("data:"):
                last_data = line[len("data:") :].strip()
        if not last_data:
            raise RuntimeError("SSE response contained no 'data:' lines")
        return last_data

    def send(self, request: MCPRequest) -> MCPResponse:
        response = self._post(request)
        content_type = response.headers.get("content-type", "")
        body = response.text
        if "text/event-stream" in content_type or body.lstrip().startswith("event:"):
            body = self._extract_json_from_sse(body)
        return MCPResponse.from_json(body)

    def send_notification(self, request: MCPRequest) -> None:
        self._post(request)

    def close(self) -> None:
        self._client.close()


SSETransport = StreamableHTTPTransport

__all__ = [
    "InProcessTransport",
    "MCPTransport",
    "SSETransport",
    "StdioTransport",
    "StreamableHTTPTransport",
]
