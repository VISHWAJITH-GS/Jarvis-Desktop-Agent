"""Phase 3 deterministic rule router (fast/default/smart) & KV-cache prompt layout."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class RouteDecision:
    tier: str  # "fast" | "default" | "smart"
    reason: str
    tool_shortlist: tuple[str, ...]


_COMPLEX_HINTS = ("analyze", "refactor", "compare", "debug", "explain", "architecture", "plan")
_FAST_HINTS = ("time", "date", "volume", "mute", "open ", "close ", "pause", "play")


def route_utterance(
    utterance: str,
    available_tools: Sequence[str] = (),
    min_tools: int = 5,
    max_tools: int = 12,
) -> RouteDecision:
    text = (utterance or "").strip().lower()
    shortlist = tuple(available_tools[:max_tools])
    if any(h in text for h in _COMPLEX_HINTS) or len(text.split()) > 20:
        return RouteDecision(tier="smart", reason="complex_or_long", tool_shortlist=shortlist)
    if any(text.startswith(h) or h in text for h in _FAST_HINTS) and len(text.split()) <= 8:
        return RouteDecision(tier="fast", reason="simple_command", tool_shortlist=shortlist[: max(min_tools, min(len(shortlist), 6))])
    return RouteDecision(tier="default", reason="standard_query", tool_shortlist=shortlist)


def build_kv_cache_prompt(static_prefix: str, reference_data: str, user_query: str) -> str:
    """Static-prefix-first layout to maximize KV-cache hit rate."""
    parts = [static_prefix.strip()]
    if reference_data.strip():
        parts.append(f"<reference_data>\n{reference_data.strip()}\n</reference_data>")
    parts.append(f"User: {user_query.strip()}")
    return "\n\n".join(parts)
