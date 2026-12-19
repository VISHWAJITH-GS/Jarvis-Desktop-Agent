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


def _rank_tools(utterance: str, available_tools: Sequence[str]) -> tuple[str, ...]:
    """Order available tools by lexical overlap with utterance, preserving order on ties."""
    words = {w for w in utterance.lower().replace("_", " ").split() if len(w) > 2}
    if not words or not available_tools:
        return tuple(available_tools)

    def _score(idx_name: tuple[int, str]) -> tuple[int, int]:
        idx, name = idx_name
        parts = set(name.lower().replace("_", " ").split())
        hits = len(words & parts)
        if hits == 0:
            hits = sum(1 for w in words if w in name.lower())
        return (-hits, idx)

    return tuple(name for _idx, name in sorted(enumerate(available_tools), key=_score))


def route_utterance(
    utterance: str,
    available_tools: Sequence[str] = (),
    min_tools: int = 5,
    max_tools: int = 12,
) -> RouteDecision:
    text = (utterance or "").strip().lower()
    ranked = _rank_tools(text, available_tools)
    shortlist = tuple(ranked[:max_tools])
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
