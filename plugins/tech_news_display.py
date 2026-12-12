"""
plugins/tech_news_display.py — Displays the full extracted startup tech, engineering, and AI news.
"""

from __future__ import annotations

_LATEST_TECH_NEWS: str = ""


def set_latest_tech_news(text: str) -> None:
    """Store the latest extracted tech news for on-demand display."""
    global _LATEST_TECH_NEWS
    _LATEST_TECH_NEWS = text or ""


def get_latest_tech_news() -> str:
    """Return the latest extracted tech news."""
    return _LATEST_TECH_NEWS


PLUGIN = {
    "name": "show_tech_news_display",
    "description": (
        "Opens the Jarvis display panel to show the full, detailed extracted "
        "tech, engineering, and AI news from startup. Call this when the user "
        "says yes to seeing the elaborate tech news."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {},
    },
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        news = _LATEST_TECH_NEWS.strip()
        if not news:
            return "No startup tech news is currently cached to display."
        if player is not None and hasattr(player, "show_content"):
            player.show_content("Tech, Engineering & AI News", news)
            return "I've opened the display with all the extracted tech, engineering, and AI news."
        return news
    except Exception as e:
        return f"Could not open the tech news display: {e}"
