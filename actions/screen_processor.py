"""
Screen capture for JARVIS vision.

Provides `_capture_screen()` and its helpers (compression, screen-edge glow
notification). main.py grabs a display frame on demand and injects it into the
main Gemini Live session. All webcam/camera access has been removed.
"""

from __future__ import annotations

import json

from actions.display_manager import get_display_manager



_glow_notifier = None


def set_screen_glow_callback(fn) -> None:
    """Register a callable(duration_ms) that displays a red glowing border around the screen edge."""
    global _glow_notifier
    _glow_notifier = fn


def trigger_screen_glow(duration_ms: int = 2500) -> None:
    """Trigger red glowing border along screen edges indicating JARVIS is seeing the display."""
    if _glow_notifier:
        try:
            _glow_notifier(duration_ms)
        except Exception as e:
            print(f"[Vision] ⚠️ Screen glow notify error: {e}")


def _capture_screen_frame():
    """Keep the exact preview ID with the bytes going to the live session."""
    trigger_screen_glow(2500)
    dm = get_display_manager()
    primary = next(m.index for m in dm.get_monitors() if m.is_primary)
    preview = dm.generate_preview(dm.capture_screenshot(primary))
    return preview.image_bytes, "image/jpeg", preview.metadata()


def _capture_screen() -> tuple[bytes, str]:
    return _capture_screen_frame()[:2]


def screen_process(parameters: dict, player=None) -> str:
    """Action handler for screen_process: captures display and triggers glow."""
    text = (parameters or {}).get("text", "What do you see on my screen?")
    try:
        img_bytes, mime_type, frame = _capture_screen_frame()
        return (
            f"[VISION_ACTIVE] Captured screen ({len(img_bytes)} bytes, {mime_type}) for query: '{text}'. "
            f"Visual observation attached. Frame {json.dumps(frame)}"
        )
    except Exception as e:
        return f"Failed to capture screen: {e}"


TOOL = {
    "name": "screen_process",
    "description": (
        "Captures the computer screen image and lets you describe or analyze it visually. "
        "MUST be called when the user explicitly asks what is on screen, analyze my screen, "
        "or describe what is visible on screen. "
        "Webcam/camera capture is disabled and unavailable."
    ),
    "brief": "Capture and visually analyze the active computer screen.",
    "tier": "core",
    "permission": "read_only",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "text": {
                "type": "STRING",
                "description": "The question or instruction about the captured screen image.",
            }
        },
        "required": ["text"],
    },
    "handler": screen_process,
}
