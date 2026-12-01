"""Phase 5 GeminiLiveEngine & GeminiTextEngine wrappers implementing core.domain.engine.Engine."""

from __future__ import annotations

from typing import Any, AsyncIterator

from core.domain.engine import Capabilities


class GeminiLiveEngine:
    """Engine wrapper for Gemini Live."""

    caps = Capabilities(
        vision=True,
        tools=True,
        tool_format="gemini",
        max_tools=None,
        audio_out=True,
        barge_in=True,
        non_blocking=True,
        resumption=True,
    )

    def __init__(self, model: str = "gemini-2.5-flash-native-audio-preview-12-2025") -> None:
        self.model = model
        self._connected = False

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


class GeminiTextEngine:
    """Engine wrapper for Gemini text/structured generation."""

    caps = Capabilities(
        vision=True,
        tools=True,
        tool_format="gemini",
        max_tools=None,
        audio_out=False,
        barge_in=False,
        non_blocking=True,
        resumption=False,
    )

    def __init__(self, model: str = "gemini-2.5-flash") -> None:
        self.model = model
        self._connected = False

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
