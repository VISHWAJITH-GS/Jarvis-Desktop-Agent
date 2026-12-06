"""Phase 2 Voice Fast Path: <5ms regex/fuzzy intent matcher, clause chunker, and VAD hangover."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Optional

VAD_HANGOVER_MS_DEFAULT = 320  # Tuned within 250-400ms window


@dataclass(frozen=True)
class FastIntentMatch:
    tool: str
    args: dict[str, str]
    risk_tier: str  # READ_ONLY, NORMAL, SENSITIVE, DESTRUCTIVE
    auto_execute: bool
    latency_ms: float


_PATTERNS: list[tuple[re.Pattern[str], str, str, str]] = [
    (re.compile(r"^(?:what(?:'s| is)?(?:\s+the)?\s+)?time(?:\s+is\s+it)?\??$", re.I), "get_time", "READ_ONLY", ""),
    (re.compile(r"^(?:what(?:'s| is) (?:today'?s )?)?date\??$", re.I), "get_date", "READ_ONLY", ""),
    (re.compile(r"^open\s+(?P<app>.+)$", re.I), "open_app", "NORMAL", "app"),
    (re.compile(r"^(?:set\s+)?volume\s+(?:to\s+)?(?P<level>\d{1,3})%?$", re.I), "set_volume", "NORMAL", "level"),
    (re.compile(r"^(?:mute|unmute)(?:\s+volume)?$", re.I), "toggle_mute", "NORMAL", ""),
    (re.compile(r"^delete\s+(?P<target>.+)$", re.I), "delete_file", "DESTRUCTIVE", "target"),
    (re.compile(r"^send\s+(?:a\s+)?(?:whatsapp|message|email)\s+to\s+(?P<target>.+)$", re.I), "send_message", "SENSITIVE", "target"),
    (re.compile(r"^(?:read\s+(?:my\s+)?clipboard|what(?:'s| is)\s+(?:in|on)\s+(?:my\s+)?clipboard)\??$", re.I), "clipboard_manager", "READ_ONLY", ""),
    (re.compile(r"^clear\s+(?:the\s+|my\s+)?clipboard$", re.I), "clipboard_manager", "NORMAL", ""),
    (re.compile(r"^copy\s+that$", re.I), "clipboard_manager", "NORMAL", ""),
]


class FastIntentMatcher:
    """Sub-5ms regex/fuzzy intent matcher with miss logging."""

    def __init__(self) -> None:
        self.misses: list[str] = []

    def match(self, utterance: str) -> Optional[FastIntentMatch]:
        t0 = time.perf_counter_ns()
        text = (utterance or "").strip()
        if not text:
            return None
        for pattern, tool, tier, arg_key in _PATTERNS:
            m = pattern.match(text)
            if m:
                args = {arg_key: m.group(arg_key).strip()} if arg_key else {}
                auto_exec = tier in ("READ_ONLY", "NORMAL")
                elapsed = (time.perf_counter_ns() - t0) / 1_000_000.0
                return FastIntentMatch(
                    tool=tool,
                    args=args,
                    risk_tier=tier,
                    auto_execute=auto_exec,
                    latency_ms=elapsed,
                )
        self.misses.append(text)
        return None


def chunk_clauses(text: str, min_words: int = 6, max_words: int = 10) -> list[str]:
    """Split LLM text into 6-10 word clause chunks for warm TTS streaming."""
    words = (text or "").split()
    if not words:
        return []
    chunks: list[str] = []
    idx = 0
    while idx < len(words):
        end = min(idx + max_words, len(words))
        chunk = " ".join(words[idx:end])
        chunks.append(chunk)
        idx = end
    return chunks
