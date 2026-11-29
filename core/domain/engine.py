"""Pure Python Engine protocol, Capabilities, and Voice-Session State Machine (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, AsyncIterator, Optional, Protocol


@dataclass(frozen=True)
class Capabilities:
    vision: bool = False
    tools: bool = False
    tool_format: Optional[str] = None
    max_tools: Optional[int] = None
    audio_out: bool = False
    barge_in: bool = False
    non_blocking: bool = False
    resumption: bool = False


class Engine(Protocol):
    caps: Capabilities

    async def connect(self) -> None: ...
    async def send_realtime_input(self, **kwargs: Any) -> None: ...
    async def send_tool_response(self, **kwargs: Any) -> None: ...
    def receive(self) -> AsyncIterator[Any]: ...
    async def close(self) -> None: ...


class SessionState(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    ACTING = "acting"
    VERIFYING = "verifying"
    SPEAKING = "speaking"
    SLEEPING = "sleeping"
    ERROR = "error"


ALLOWED_TRANSITIONS: dict[SessionState, frozenset[SessionState]] = {
    SessionState.IDLE: frozenset({SessionState.LISTENING, SessionState.SLEEPING, SessionState.ERROR}),
    SessionState.LISTENING: frozenset({SessionState.THINKING, SessionState.IDLE, SessionState.SLEEPING, SessionState.ERROR}),
    SessionState.THINKING: frozenset({SessionState.ACTING, SessionState.SPEAKING, SessionState.IDLE, SessionState.ERROR}),
    SessionState.ACTING: frozenset({SessionState.VERIFYING, SessionState.SPEAKING, SessionState.ERROR}),
    SessionState.VERIFYING: frozenset({SessionState.SPEAKING, SessionState.THINKING, SessionState.ERROR}),
    SessionState.SPEAKING: frozenset({SessionState.LISTENING, SessionState.IDLE, SessionState.SLEEPING, SessionState.ERROR}),
    SessionState.SLEEPING: frozenset({SessionState.LISTENING, SessionState.IDLE, SessionState.ERROR}),
    SessionState.ERROR: frozenset({SessionState.IDLE, SessionState.SLEEPING}),
}


class IllegalTransitionError(ValueError):
    """Raised when an invalid voice-session state transition is attempted."""


def transition_state(current: SessionState, target: SessionState) -> SessionState:
    if target not in ALLOWED_TRANSITIONS.get(current, frozenset()):
        raise IllegalTransitionError(f"Illegal transition: {current.value} -> {target.value}")
    return target
