"""On-demand local HTTP server & process manager for the n8n-style Workflow Designer.

Starts ONLY when requested and automatically shuts down and exits its process
when the browser designer page is closed (via SSE disconnect + pagehide beacon).
"""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import secrets
import select
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional

from core.workflows.models import WorkflowDefinition
from core.workflows.storage import WorkflowStorage
from core.workflows.validator import validate_workflow

logger = logging.getLogger(__name__)

_UI_PATH = Path(__file__).with_name("designer_ui.html")


def _load_tools_catalog() -> list[dict[str, str]]:
    """Collect tool metadata safely via AST without importing heavy action modules."""
    from core import action_loader

    actions_dir = Path(__file__).resolve().parent.parent.parent / "actions"
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    if actions_dir.is_dir():
        for py in sorted(actions_dir.glob("*.py")):
            if py.name.startswith("_"):
                continue
            decls = action_loader._extract_tools_ast(py) or []
            for d in decls:
                name = str(d.get("name") or "").strip()
                if not name or name in seen:
                    continue
                seen.add(name)
                items.append(
                    {
                        "name": name,
                        "brief": str(d.get("brief") or "")[:120],
                        "description": str(d.get("description") or "")[:200],
                    }
                )
    return items


class DesignerServerApp:
    """Thread-safe state and lifecycle controller for one on-demand designer process."""

    def __init__(
        self,
        *,
        token: str,
        db_path: Optional[Path] = None,
        close_grace_s: float = 1.5,
        disconnect_grace_s: float = 3.0,
        orphan_timeout_s: float = 30.0,
    ) -> None:
        self.token = token
        self.storage = WorkflowStorage(db_path=db_path)
        self.close_grace_s = float(close_grace_s)
        self.disconnect_grace_s = float(disconnect_grace_s)
        self.orphan_timeout_s = float(orphan_timeout_s)

        self._lock = threading.RLock()
        self._clients: set[str] = set()
        self._beacon_closed: set[str] = set()
        self._had_client = False
        self._shutdown_timer: Optional[threading.Timer] = None
        self._orphan_timer: Optional[threading.Timer] = None
        self._shutdown_event = threading.Event()
        self._engine = None
        self.httpd: Optional[ThreadingHTTPServer] = None

    def arm_orphan_timer(self) -> None:
        if self.orphan_timeout_s <= 0:
            return
        with self._lock:
            self._cancel_orphan_timer()
            t = threading.Timer(self.orphan_timeout_s, self._on_orphan_timeout)
            t.daemon = True
            t.start()
            self._orphan_timer = t

    def _cancel_orphan_timer(self) -> None:
        if self._orphan_timer is not None:
            self._orphan_timer.cancel()
            self._orphan_timer = None

    def _on_orphan_timeout(self) -> None:
        with self._lock:
            if not self._had_client and not self._clients:
                self.request_shutdown()

    def register_client(self, client_id: str) -> None:
        with self._lock:
            self._had_client = True
            self._cancel_orphan_timer()
            if self._shutdown_timer is not None:
                self._shutdown_timer.cancel()
                self._shutdown_timer = None
            self._clients.add(client_id)
            self._beacon_closed.discard(client_id)

    def unregister_client(self, client_id: str) -> None:
        with self._lock:
            self._clients.discard(client_id)
            if not self._clients:
                delay = self.close_grace_s if client_id in self._beacon_closed else self.disconnect_grace_s
                self._schedule_shutdown(delay)

    def mark_client_closed(self, client_id: str) -> None:
        with self._lock:
            if client_id:
                self._beacon_closed.add(client_id)
                self._clients.discard(client_id)
            if not self._clients:
                self._schedule_shutdown(self.close_grace_s)

    def _schedule_shutdown(self, delay_s: float) -> None:
        if self._shutdown_timer is not None:
            self._shutdown_timer.cancel()
        if delay_s <= 0:
            self.request_shutdown()
            return
        t = threading.Timer(delay_s, self._shutdown_if_idle)
        t.daemon = True
        t.start()
        self._shutdown_timer = t

    def _shutdown_if_idle(self) -> None:
        with self._lock:
            if self._clients:
                return
        self.request_shutdown()

    def request_shutdown(self) -> None:
        if self._shutdown_event.is_set():
            return
        self._shutdown_event.set()
        with self._lock:
            self._cancel_orphan_timer()
            if self._shutdown_timer is not None:
                self._shutdown_timer.cancel()
                self._shutdown_timer = None
            eng = self._engine
            self._engine = None
        if eng is not None:
            try:
                eng.stop()
            except Exception:
                pass
        if self.httpd is not None:
            threading.Thread(target=self.httpd.shutdown, daemon=True, name="designer-httpd-stop").start()

    def get_engine(self):
        with self._lock:
            if self._engine is None:
                from core.workflows.engine import WorkflowEngine

                self._engine = WorkflowEngine(storage=self.storage)
                self._engine.start()
            return self._engine


def _make_handler(app: DesignerServerApp):
    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _parsed(self):
            return urllib.parse.urlparse(self.path)

        def _query(self, parsed) -> dict[str, str]:
            q = urllib.parse.parse_qs(parsed.query)
            return {k: v[0] for k, v in q.items() if v}

        def _authorized(self, query: dict[str, str]) -> bool:
            tok = self.headers.get("X-Designer-Token") or query.get("token") or ""
            return bool(tok) and hmac.compare_digest(tok, app.token)

        def _read_json(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 2_000_000:
                return {}
            raw = self.rfile.read(length)
            try:
                obj = json.loads(raw.decode("utf-8", errors="replace"))
                return obj if isinstance(obj, dict) else {}
            except ValueError:
                return {}

        def _send_json(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, code: int, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = self._parsed()
            query = self._query(parsed)
            path = parsed.path

            if not self._authorized(query):
                self._send_json(401, {"error": "Unauthorized"})
                return

            if path == "/" or path == "/index.html":
                html = _UI_PATH.read_text(encoding="utf-8")
                self._send_html(200, html)
                return

            if path == "/api/events":
                client_id = query.get("client_id") or f"c_{time.monotonic_ns()}"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                app.register_client(client_id)
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    last_ping = time.monotonic()
                    sock = self.connection
                    while not app._shutdown_event.is_set():
                        try:
                            readable, _, _ = select.select([sock], [], [], 0.2)
                        except (ValueError, OSError):
                            break
                        if readable:
                            try:
                                peek = sock.recv(1, socket.MSG_PEEK)
                                if not peek:
                                    break
                            except (ConnectionError, OSError):
                                break
                        now = time.monotonic()
                        if now - last_ping >= 5.0:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            last_ping = now
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    app.unregister_client(client_id)
                return

            if path == "/api/tools":
                self._send_json(200, {"ok": True, "tools": _load_tools_catalog()})
                return

            if path == "/api/workflows":
                wfs = [w.to_dict() for w in app.storage.list_workflows()]
                tpls = [t.to_dict() for t in app.storage.list_templates()]
                self._send_json(200, {"ok": True, "workflows": wfs, "templates": tpls})
                return

            if path == "/api/runs":
                runs = [r.to_dict() for r in app.storage.list_runs(limit=30)]
                self._send_json(200, {"ok": True, "runs": runs})
                return

            if path.startswith("/api/runs/"):
                run_id = urllib.parse.unquote(path.removeprefix("/api/runs/")).strip()
                run = app.storage.get_run(run_id)
                if not run:
                    self._send_json(404, {"error": "Run not found"})
                    return
                self._send_json(200, {"ok": True, "run": run.to_dict()})
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = self._parsed()
            query = self._query(parsed)
            path = parsed.path
            data = self._read_json()

            tok = self.headers.get("X-Designer-Token") or query.get("token") or str(data.get("token") or "")
            if not tok or not hmac.compare_digest(tok, app.token):
                self._send_json(401, {"error": "Unauthorized"})
                return

            if path == "/api/client/close":
                cid = str(data.get("client_id") or query.get("client_id") or "")
                app.mark_client_closed(cid)
                self._send_json(200, {"ok": True})
                return

            if path == "/api/shutdown":
                self._send_json(200, {"ok": True, "shutting_down": True})
                app.request_shutdown()
                return

            if path == "/api/validate":
                try:
                    wf = WorkflowDefinition.from_dict(data)
                    ok, err = validate_workflow(wf)
                    self._send_json(200, {"ok": ok, "error": "" if ok else err})
                except Exception as exc:
                    self._send_json(200, {"ok": False, "error": str(exc)})
                return

            if path == "/api/generate":
                instr = str(data.get("instruction") or "").strip()
                if not instr:
                    self._send_json(400, {"error": "instruction is required"})
                    return
                try:
                    from core.workflows.engine import generate_workflow_from_prompt

                    wf = generate_workflow_from_prompt(instr)
                    self._send_json(200, {"ok": True, "workflow": wf.to_dict()})
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if path == "/api/workflows":
                try:
                    wf = WorkflowDefinition.from_dict(data)
                    ok, err = validate_workflow(wf)
                    if not ok:
                        self._send_json(400, {"error": err})
                        return
                    saved = app.storage.save_workflow(wf)
                    self._send_json(200, {"ok": True, "workflow": saved.to_dict()})
                except Exception as exc:
                    self._send_json(400, {"error": str(exc)})
                return

            if path.startswith("/api/workflows/") and path.endswith("/run"):
                wf_id = urllib.parse.unquote(path.removeprefix("/api/workflows/").removesuffix("/run")).strip()
                wf = app.storage.get_workflow(wf_id)
                if not wf:
                    self._send_json(404, {"error": "Workflow not found"})
                    return
                eng = app.get_engine()
                run_id = eng.enqueue(wf, trigger_type="manual", unattended=False)
                self._send_json(200, {"ok": True, "run_id": run_id})
                return

            self._send_json(404, {"error": "Not found"})

        def do_DELETE(self) -> None:
            parsed = self._parsed()
            query = self._query(parsed)
            path = parsed.path

            if not self._authorized(query):
                self._send_json(401, {"error": "Unauthorized"})
                return

            if path.startswith("/api/workflows/"):
                wf_id = urllib.parse.unquote(path.removeprefix("/api/workflows/")).strip()
                deleted = app.storage.delete_workflow(wf_id)
                self._send_json(200 if deleted else 404, {"ok": deleted})
                return

            self._send_json(404, {"error": "Not found"})

    return _Handler


def create_designer_server(
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    token: Optional[str] = None,
    db_path: Optional[Path] = None,
    close_grace_s: float = 1.5,
    disconnect_grace_s: float = 3.0,
    orphan_timeout_s: float = 30.0,
) -> tuple[ThreadingHTTPServer, DesignerServerApp]:
    """Create a bound designer HTTP server without starting external processes."""
    tok = token or secrets.token_hex(24)
    app = DesignerServerApp(
        token=tok,
        db_path=db_path,
        close_grace_s=close_grace_s,
        disconnect_grace_s=disconnect_grace_s,
        orphan_timeout_s=orphan_timeout_s,
    )
    httpd = ThreadingHTTPServer((host, int(port)), _make_handler(app))
    httpd.daemon_threads = True
    app.httpd = httpd
    return httpd, app


def _open_url_in_local_browser(url: str) -> bool:
    """Open the designer URL in local browser (honoring JARVIS Ego/Chrome preference, never Edge)."""
    try:
        from memory import config_manager

        explicit = config_manager.get_explicit_allowed_browser()
        preferred = explicit or config_manager.get_allowed_browser()
    except Exception:
        explicit = None
        preferred = "auto"

    if preferred == "ego" or explicit == "ego":
        try:
            from actions.browser.ego_provider import locate_ego_gui_executable

            ego_exe = locate_ego_gui_executable()
            if ego_exe and os.path.exists(ego_exe):
                subprocess.Popen([ego_exe, url])
                return True
        except Exception as exc:
            logger.debug("[WorkflowDesigner] Failed launching Ego browser: %s", exc)

    try:
        from actions.browser_session import locate_browser_executable

        chrome_exe = locate_browser_executable("chrome")
        if chrome_exe and "msedge" not in chrome_exe.lower() and os.path.exists(chrome_exe):
            subprocess.Popen([chrome_exe, f"--app={url}"])
            return True
    except Exception as exc:
        logger.debug("[WorkflowDesigner] Failed launching Chrome browser: %s", exc)

    try:
        import webbrowser

        return bool(webbrowser.open(url, new=1, autoraise=True))
    except Exception:
        return False


class DesignerProcessManager:
    """Manages at most one on-demand workflow designer subprocess."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._port: int = 0
        self._token: str = ""

    def is_running(self) -> bool:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                return True
            self._proc = None
            self._port = 0
            self._token = ""
            return False

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = self.is_running()
            return {
                "running": running,
                "pid": self._proc.pid if (running and self._proc) else None,
                "port": self._port if running else None,
                "url": f"http://127.0.0.1:{self._port}/?token={self._token}" if running else None,
            }

    def open_designer(
        self,
        *,
        workflow_id: Optional[str] = None,
        db_path: Optional[Path] = None,
        launch_browser: bool = True,
    ) -> dict[str, Any]:
        with self._lock:
            if not self.is_running():
                token = secrets.token_hex(24)
                cmd = [
                    sys.executable,
                    "-m",
                    "core.workflows.designer_server",
                    "--port=0",
                    f"--token={token}",
                ]
                if db_path is not None:
                    cmd.append(f"--db={db_path}")
                popen_kw: dict[str, Any] = {
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.PIPE,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                }
                if sys.platform == "win32":
                    popen_kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

                proc = subprocess.Popen(cmd, **popen_kw)
                ready_line = ""
                if proc.stdout is not None:
                    ready_line = proc.stdout.readline().strip()
                if not ready_line.startswith("READY "):
                    err = ""
                    if proc.stderr is not None:
                        try:
                            err = proc.stderr.read(500)
                        except Exception:
                            pass
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    raise RuntimeError(f"Workflow designer server failed to start: {err or ready_line}")

                info = json.loads(ready_line.removeprefix("READY "))

                def _drain(pipe, label: str) -> None:
                    if pipe is None:
                        return
                    try:
                        for line in pipe:
                            line_s = line.strip()
                            if line_s:
                                logger.debug("[WorkflowDesigner:%s] %s", label, line_s)
                    except Exception:
                        pass
                    finally:
                        try:
                            pipe.close()
                        except Exception:
                            pass

                threading.Thread(target=_drain, args=(proc.stdout, "out"), daemon=True).start()
                threading.Thread(target=_drain, args=(proc.stderr, "err"), daemon=True).start()
                self._proc = proc
                self._port = int(info["port"])
                self._token = token

            url = f"http://127.0.0.1:{self._port}/?token={self._token}"
            if workflow_id:
                url += f"#wf={urllib.parse.quote(workflow_id)}"

        if launch_browser:
            _open_url_in_local_browser(url)

        return {"url": url, "port": self._port, "pid": self._proc.pid if self._proc else None}

    def close_designer(self) -> bool:
        with self._lock:
            if not self.is_running():
                return False
            proc = self._proc
            port = self._port
            token = self._token
            self._proc = None
            self._port = 0
            self._token = ""

        if port and token:
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/shutdown?token={urllib.parse.quote(token)}",
                    data=b"{}",
                    headers={"Content-Type": "application/json", "X-Designer-Token": token},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=1.5):
                    pass
            except Exception:
                pass

        if proc is not None:
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        return True


_DEFAULT_DESIGNER_MANAGER = DesignerProcessManager()


def get_designer_manager() -> DesignerProcessManager:
    return _DEFAULT_DESIGNER_MANAGER


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="On-demand JARVIS Workflow Designer HTTP server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--token", default="")
    parser.add_argument("--db", default="")
    parser.add_argument("--orphan-timeout", type=float, default=30.0)
    args = parser.parse_args(argv)

    db_path = Path(args.db) if args.db else None
    httpd, app = create_designer_server(
        host=args.host,
        port=args.port,
        token=args.token or None,
        db_path=db_path,
        orphan_timeout_s=args.orphan_timeout,
    )
    bound_port = int(httpd.server_address[1])
    app.arm_orphan_timer()
    print(f"READY {json.dumps({'port': bound_port, 'pid': os.getpid()})}", flush=True)
    try:
        httpd.serve_forever(poll_interval=0.25)
    finally:
        app.request_shutdown()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
