"""
actions/generate_ui.py — Tools for creating and updating native interactive GenUI panels.
Lazy-imports core.genui so startup cost is zero when unused.
"""

from __future__ import annotations

import json

from core import outcome


def execute(parameters: dict, player=None, session_memory=None):
    if player is None or not hasattr(player, "show_genui"):
        return outcome.failed("create_interactive_display", "Interactive display is unsupported in headless mode")

    req = str((parameters or {}).get("request", "") or "").strip()
    if not req:
        return outcome.failed("create_interactive_display", "request is required")

    from core.genui.generator import GenerationFailed, generate_spec

    try:
        spec = generate_spec(req)
        window_id = player.show_genui(spec)
        if not window_id:
            return outcome.failed("create_interactive_display", "Failed to create GenUI window")
        return outcome.done("create_interactive_display", window_id=window_id, title=spec.get("title", ""))
    except GenerationFailed as exc:
        if hasattr(player, "show_content"):
            player.show_content("Interactive Panel Fallback", req)
            return outcome.done("create_interactive_display", fallback="show_content", note=str(exc))
        return outcome.failed("create_interactive_display", str(exc))
    except Exception as exc:
        return outcome.failed("create_interactive_display", str(exc))


def update_interactive_display(parameters: dict, player=None, session_memory=None):
    if player is None or not hasattr(player, "update_genui"):
        return outcome.failed("update_interactive_display", "Interactive display is unsupported in headless mode")

    wid = str((parameters or {}).get("window_id", "") or "").strip()
    patch_raw = str((parameters or {}).get("patch_json", "{}") or "{}")
    if not wid:
        return outcome.failed("update_interactive_display", "window_id is required")
    try:
        patch = json.loads(patch_raw)
        if not isinstance(patch, dict):
            return outcome.failed("update_interactive_display", "patch_json must be a JSON object")
    except Exception as exc:
        return outcome.failed("update_interactive_display", f"Invalid patch_json: {exc}")

    player.update_genui(wid, patch)
    return outcome.done("update_interactive_display", window_id=wid)


TOOLS = [
    {
        "name": "create_interactive_display",
        "description": (
            "Build an interactive on-screen panel (quiz, form, checklist, calculator, or chart with filters). "
            "Do NOT use for plain text answers; use show_content for plain text."
        ),
        "brief": "Build an interactive panel on screen.",
        "tier": "core",
        "handler": execute,
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "request": {
                    "type": "STRING",
                    "description": "What interactive panel to build (e.g. '5-question Python quiz' or 'tip calculator').",
                }
            },
            "required": ["request"],
        },
    },
    {
        "name": "update_interactive_display",
        "description": "Update state on an open interactive GenUI panel.",
        "brief": "Update an open interactive panel.",
        "tier": "extra",
        "handler": update_interactive_display,
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "window_id": {"type": "STRING", "description": "Target GenUI window_id."},
                "patch_json": {"type": "STRING", "description": "JSON object of state keys to update."},
            },
            "required": ["window_id", "patch_json"],
        },
    },
]
