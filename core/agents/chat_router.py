"""State-only sticky agent chat router with configurable idle auto-exit and per-agent history."""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Optional

from core.agents.state_store import AgentStateStore

DEFAULT_IDLE_TIMEOUT_S = 300.0  # 5 minutes

_EXIT_PHRASES_RE = re.compile(
    r"^(?:jarvis\s*,?\s*)?(?:back to jarvis|return to jarvis|exit agent(?: chat)?|leave agent(?: chat)?|stop talking to (?:the )?agent)\s*[.!?]?$",
    re.IGNORECASE,
)


class AgentChatRouter:
    """Tracks sticky active-agent chat state and idle timeout without touching live_session."""

    def __init__(
        self,
        state_store: Optional[AgentStateStore] = None,
        idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_S,
        clock_fn=None,
    ) -> None:
        self.state_store = state_store or AgentStateStore()
        self.idle_timeout_s = max(1.0, float(idle_timeout_s))
        self._clock = clock_fn or time.monotonic
        self._lock = threading.Lock()
        self._active_agent: Optional[str] = None
        self._last_activity: float = 0.0

    @staticmethod
    def is_exit_command(text: str) -> bool:
        return bool(_EXIT_PHRASES_RE.match(str(text or "").strip()))

    def enter(self, agent_name: str) -> str:
        clean = str(agent_name or "").strip()
        if not clean:
            raise ValueError("Agent name required to enter chat.")
        with self._lock:
            self._active_agent = clean
            self._last_activity = self._clock()
        return clean

    def exit(self) -> Optional[str]:
        with self._lock:
            prev = self._active_agent
            self._active_agent = None
            self._last_activity = 0.0
            return prev

    def touch(self) -> None:
        with self._lock:
            if self._active_agent is not None:
                self._last_activity = self._clock()

    @property
    def active_agent(self) -> Optional[str]:
        with self._lock:
            if self._active_agent is None:
                return None
            if (self._clock() - self._last_activity) > self.idle_timeout_s:
                self._active_agent = None
                self._last_activity = 0.0
                return None
            return self._active_agent

    def record_turn(self, agent_name: str, role: str, content: str) -> None:
        self.touch()
        self.state_store.append_chat(agent_name, role, content)

    def get_history(self, agent_name: str, limit: int = 20) -> list[dict[str, Any]]:
        return self.state_store.get_chat_history(agent_name, limit=limit)
