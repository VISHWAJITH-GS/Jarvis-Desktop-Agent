"""
services/whatsapp_mcp/supervisor.py — Process supervisor for verygoodplugins/whatsapp-mcp Go bridge.
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

import httpx

logger = logging.getLogger("whatsapp_mcp.supervisor")

_PHONE_RE = re.compile(r"(\+?\d[\d\-\s]{6,}\d)")


class WhatsAppBridgeError(RuntimeError):
    """Raised when the WhatsApp Go bridge is unavailable or misconfigured."""


def redact_phone_and_token(text: str, token: str = "") -> str:
    """Mask bearer/bridge tokens and phone numbers in logs and audit records."""
    out = str(text or "")
    if token:
        out = out.replace(token, "***REDACTED***")
    out = _PHONE_RE.sub(lambda m: m.group(1)[:3] + "***" + m.group(1)[-2:], out)
    return out


class WhatsAppBridgeSupervisor:
    """Manages the Go WhatsApp bridge lifecycle, health checks, and circuit breaker."""

    def __init__(
        self,
        install_dir: str = "",
        bridge_port: int = 8080,
        bridge_token: str = "",
        failure_threshold: int = 3,
        cooldown_seconds: float = 30.0,
    ) -> None:
        self.install_dir = install_dir
        self.bridge_port = int(bridge_port)
        self.bridge_token = bridge_token or ""
        self.failure_threshold = int(failure_threshold)
        self.cooldown_seconds = float(cooldown_seconds)

        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        atexit.register(self.stop)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.bridge_port}"

    def ensure_token(self) -> str:
        if self.bridge_token:
            return self.bridge_token
        try:
            from memory.config_manager import get_plugin_setting, set_plugin_setting

            tok = str(get_plugin_setting("whatsapp_mcp", "bridge_token", "") or "")
            if not tok:
                tok = secrets.token_urlsafe(24)
                set_plugin_setting("whatsapp_mcp", "bridge_token", tok)
            self.bridge_token = tok
            return tok
        except Exception:
            self.bridge_token = secrets.token_urlsafe(24)
            return self.bridge_token

    def _pid_file(self) -> Optional[Path]:
        if not self.install_dir:
            return None
        return Path(self.install_dir) / ".whatsapp_bridge.pid"

    def _cleanup_stale_pid(self) -> None:
        pf = self._pid_file()
        if not pf or not pf.exists():
            return
        try:
            pid = int(pf.read_text(encoding="utf-8").strip())
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=5)
            else:
                os.kill(pid, 15)
        except Exception:
            pass
        try:
            pf.unlink(missing_ok=True)
        except Exception:
            pass

    def start(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return
            if not self.install_dir:
                raise WhatsAppBridgeError("whatsapp_mcp.install_dir is not configured.")
            bridge_dir = Path(self.install_dir) / "whatsapp-bridge"
            if not bridge_dir.exists():
                local_fallback = Path(__file__).resolve().parent.parent.parent / "tools" / "whatsapp-mcp"
                if (local_fallback / "whatsapp-bridge").exists():
                    self.install_dir = str(local_fallback)
                    bridge_dir = local_fallback / "whatsapp-bridge"
                else:
                    raise WhatsAppBridgeError(f"Bridge directory not found: {bridge_dir}")

            self._cleanup_stale_pid()
            tok = self.ensure_token()
            env = os.environ.copy()
            env["WHATSAPP_BRIDGE_TOKEN"] = tok
            exe = bridge_dir / ("whatsapp-bridge.exe" if sys.platform == "win32" else "whatsapp-bridge")
            cmd = [str(exe)] if exe.exists() else ["go", "run", "main.go"]

            kw: dict[str, Any] = {
                "cwd": str(bridge_dir),
                "env": env,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if sys.platform == "win32":
                kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

            self._proc = subprocess.Popen(cmd, **kw)
            pf = self._pid_file()
            if pf:
                try:
                    pf.write_text(str(self._proc.pid), encoding="utf-8")
                except Exception:
                    pass

    def stop(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=3)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
            self._proc = None
            pf = self._pid_file()
            if pf:
                try:
                    pf.unlink(missing_ok=True)
                except Exception:
                    pass

    def health_check(self) -> dict[str, Any]:
        now = time.monotonic()
        if now < self._circuit_open_until:
            return {"state": "circuit_open", "ready": False}
        try:
            tok = self.ensure_token()
            headers = {"Authorization": f"Bearer {tok}"} if tok else {}
            with httpx.Client(trust_env=False, timeout=2.0) as client:
                resp = client.get(f"{self.base_url}/api/health", headers=headers)
                if resp.status_code in (200, 503):
                    data = resp.json() if resp.text.strip() else {}
                    self._consecutive_failures = 0
                    if resp.status_code == 200 and data.get("connected", True):
                        return {"state": "ready", "ready": True, "data": data}
                    if data.get("needs_qr"):
                        return {"state": "needs_qr", "ready": False, "qr": data.get("qr", "")}
                    if data.get("logged_out"):
                        return {"state": "logged_out", "ready": False}
                    return {
                        "state": data.get("state", "reconnecting"),
                        "ready": False,
                        "paired": bool(data.get("paired")),
                        "message": data.get("message", ""),
                    }
        except Exception:
            pass

        self._consecutive_failures += 1
        if self._consecutive_failures >= self.failure_threshold:
            self._circuit_open_until = time.monotonic() + self.cooldown_seconds
        return {"state": "offline", "ready": False}
