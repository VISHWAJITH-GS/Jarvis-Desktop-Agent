"""Phase 6 synchronous confirmation gate with timeout and default-deny."""

from __future__ import annotations

import threading
from typing import Callable, Optional


class SyncConfirmGate:
    """Synchronous confirmation gate (never best-effort pub/sub)."""

    def __init__(self, timeout_s: float = 15.0) -> None:
        self.timeout_s = timeout_s

    def request_confirm(
        self,
        prompt: str,
        responder: Optional[Callable[[str], bool]] = None,
    ) -> bool:
        if responder is None:
            return False  # default-deny
        result: list[bool] = [False]
        done = threading.Event()

        def _run() -> None:
            try:
                result[0] = bool(responder(prompt))
            except Exception:
                result[0] = False
            finally:
                done.set()

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        if not done.wait(timeout=self.timeout_s):
            return False
        return result[0]
