"""Phase 3 LocalLLMEngine: resident Ollama (keep_alive=-1, num_ctx=4096) with circuit breaker."""

from __future__ import annotations

import time
from typing import Any, AsyncIterator, Optional

from core.domain.engine import Capabilities


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 3, recovery_s: float = 30.0):
        self.failure_threshold = failure_threshold
        self.recovery_s = recovery_s
        self.failures = 0
        self.opened_at: Optional[float] = None

    def is_open(self) -> bool:
        if self.opened_at is None:
            return False
        if (time.monotonic() - self.opened_at) >= self.recovery_s:
            self.opened_at = None
            self.failures = 0
            return False
        return True

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self.opened_at = time.monotonic()


class LocalLLMEngine:
    """Resident local LLM engine implementing core.domain.engine.Engine."""

    caps = Capabilities(
        vision=False,
        tools=True,
        tool_format="json",
        max_tools=12,
        audio_out=False,
        barge_in=True,
        non_blocking=True,
        resumption=False,
    )

    def __init__(
        self,
        model: str = "qwen2.5:7b",
        base_url: str = "http://127.0.0.1:11434",
        num_ctx: int = 4096,
        keep_alive: int = -1,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        self.circuit = CircuitBreaker()
        self._healthy: bool = True
        self._last_health_check: float = 0.0
        self._connected: bool = False

    def cached_healthy(self) -> bool:
        return self._healthy and not self.circuit.is_open()

    def build_ollama_payload(self, prompt: str, tools: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "stream": True,
            "keep_alive": self.keep_alive,
            "options": {"num_ctx": self.num_ctx},
        }
        if tools:
            payload["tools"] = tools[:12]
            payload["format"] = "json"
        return payload

    async def connect(self) -> None:
        self._connected = True

    async def send_realtime_input(self, **kwargs: Any) -> None:
        _ = kwargs

    async def send_tool_response(self, **kwargs: Any) -> None:
        _ = kwargs

    async def receive(self) -> AsyncIterator[Any]:
        if False:
            yield None

    async def close(self) -> None:
        self._connected = False
