"""
services/whatsapp_mcp/client.py — Stdio JSON-RPC MCP client for whatsapp-mcp-server.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("whatsapp_mcp.client")

PROTOCOL_VERSION = "2024-11-05"


class WhatsAppMCPError(RuntimeError):
    """Raised on stdio MCP transport or protocol errors."""


class WhatsAppMCPClient:
    """Thread-safe stdio JSON-RPC client for whatsapp-mcp-server."""

    def __init__(
        self,
        server_dir: str = "",
        command: Optional[list[str]] = None,
        bridge_token: str = "",
        call_timeout: float = 15.0,
        tools_ttl: float = 60.0,
    ) -> None:
        self.server_dir = server_dir
        self.command = list(command) if command else ["uv", "run", "main.py"]
        self.bridge_token = bridge_token or ""
        self.call_timeout = float(call_timeout)
        self.tools_ttl = float(tools_ttl)

        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._pending: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
        self._req_id = 0
        self._initialized = False

        self._tools_cache: list[dict[str, Any]] = []
        self._tools_cached_at: float = 0.0

    def _next_id(self) -> int:
        with self._lock:
            self._req_id += 1
            return self._req_id

    def _spawn(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        env = os.environ.copy()
        env["WHATSAPP_BRIDGE_TOKEN"] = self.bridge_token
        kw: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
            "env": env,
        }
        if self.server_dir:
            kw["cwd"] = str(Path(self.server_dir))
        if sys.platform == "win32":
            kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        self._proc = subprocess.Popen(self.command, **kw)
        self._initialized = False
        self._reader_thread = threading.Thread(target=self._reader_loop, daemon=True, name="wa-mcp-reader")
        self._reader_thread.start()
        self._stderr_thread = threading.Thread(target=self._stderr_loop, daemon=True, name="wa-mcp-stderr")
        self._stderr_thread.start()

    def _stderr_loop(self) -> None:
        """Drain stderr continuously so the child process never blocks on a full OS pipe buffer."""
        proc = self._proc
        if not proc or not proc.stderr:
            return
        try:
            for line in proc.stderr:
                clean = line.strip()
                if clean:
                    logger.debug("[wa-mcp stderr] %s", clean[:300])
        except Exception:
            pass

    def _fail_all_pending(self, reason: str) -> None:
        with self._lock:
            pending = list(self._pending.items())
            self._pending.clear()
        for _req_id, (ev, box) in pending:
            box.setdefault("msg", {"error": reason})
            ev.set()

    def _reader_loop(self) -> None:
        proc = self._proc
        if not proc or not proc.stdout:
            return
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                req_id = msg.get("id")
                if req_id is not None:
                    with self._lock:
                        entry = self._pending.get(req_id)
                        if entry is not None:
                            ev, box = entry
                            box["msg"] = msg
                            ev.set()
        except Exception:
            pass
        finally:
            # Wake waiting callers immediately instead of letting them stall until call_timeout
            self._fail_all_pending("MCP server stdout closed")

    def _send_rpc(self, method: str, params: dict[str, Any], timeout: Optional[float] = None) -> dict[str, Any]:
        req_id = self._next_id()
        ev = threading.Event()
        box: dict[str, Any] = {}
        with self._lock:
            self._spawn()
            assert self._proc is not None and self._proc.stdin is not None
            self._pending[req_id] = (ev, box)
            payload = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            try:
                self._proc.stdin.write(payload + "\n")
                self._proc.stdin.flush()
            except Exception as exc:
                self._pending.pop(req_id, None)
                raise WhatsAppMCPError(f"Failed writing to MCP server: {exc}") from exc

        t_out = timeout or self.call_timeout
        if not ev.wait(timeout=t_out):
            with self._lock:
                self._pending.pop(req_id, None)
            raise WhatsAppMCPError(f"MCP call '{method}' timed out after {t_out}s.")

        with self._lock:
            self._pending.pop(req_id, None)
        msg = box.get("msg", {})
        if "error" in msg:
            raise WhatsAppMCPError(f"MCP error in '{method}': {msg['error']}")
        return msg.get("result", {})

    def initialize(self) -> dict[str, Any]:
        with self._lock:
            if self._initialized and self._proc is not None and self._proc.poll() is None:
                return {"status": "already_initialized"}
            res = self._send_rpc(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "JARVIS", "version": "1.0.0"},
                },
            )
            if self._proc and self._proc.stdin:
                notif = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
                self._proc.stdin.write(notif + "\n")
                self._proc.stdin.flush()
            self._initialized = True
            return res

    def list_tools(self, refresh: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            now = time.monotonic()
            if not refresh and self._tools_cache and (now - self._tools_cached_at < self.tools_ttl):
                return list(self._tools_cache)
        self.initialize()
        res = self._send_rpc("tools/list", {})
        tools = res.get("tools", []) if isinstance(res, dict) else []
        with self._lock:
            self._tools_cache = list(tools)
            self._tools_cached_at = time.monotonic()
        return list(tools)

    def call_tool(self, name: str, arguments: Optional[dict[str, Any]] = None, timeout: Optional[float] = None) -> dict[str, Any]:
        try:
            self.initialize()
            return self._send_rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
        except WhatsAppMCPError:
            # Restart once if subprocess died
            if self._proc is None or self._proc.poll() is not None:
                self.close()
                self.initialize()
                return self._send_rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout)
            raise

    def close(self) -> None:
        self._fail_all_pending("MCP client closed")
        with self._lock:
            if self._proc is not None:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=2)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
            self._proc = None
            self._initialized = False
            self._tools_cache.clear()
            self._tools_cached_at = 0.0
