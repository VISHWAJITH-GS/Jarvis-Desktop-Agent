"""
actions/display_window.py — Named floating media & text displays (images, videos, and texts).

Allows JARVIS to:
1. Open images, videos, and texts/documents in new named floating display windows (e.g. Display 1, Display 2).
2. Focus any display window to the center of the screen ("focus display 2").
3. List currently active displays.
4. Close a specific display or all displays.
"""

from __future__ import annotations

import logging
import os
import re
import urllib.request
from pathlib import Path

logger = logging.getLogger(__name__)


def _resolve_image_source(source: str, title: str) -> str:
    """Resolve image source: cleans Wikimedia URLs, verifies reachability,
    or falls back to web image search if the URL returns 400/404 or is just a query."""
    if not source:
        return ""
    if os.path.exists(source):
        return source

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
    }

    # If it is a URL, test if valid
    if source.startswith(("http://", "https://")):
        test_url = source
        # Fix Wikipedia thumbnail restrictions: convert thumb url to direct commons image url
        if "upload.wikimedia.org" in test_url and "/thumb/" in test_url:
            m = re.match(r"(https?://upload\.wikimedia\.org/wikipedia/[^/]+)/thumb/([^/]+/[^/]+/[^/]+)/.*", test_url)
            if m:
                test_url = f"{m.group(1)}/{m.group(2)}"
        try:
            req = urllib.request.Request(test_url, headers=headers)
            with urllib.request.urlopen(req, timeout=3) as resp:
                if resp.status == 200:
                    return test_url
        except Exception:
            pass

    # If not reachable or source was a search query, search DDGS for images
    query = title or source
    if query.startswith(("http://", "https://")):
        query = title or Path(query.split("?")[0]).stem.replace("_", " ")

    if query:
        try:
            from actions.web_search import _get_ddgs

            DDGS = _get_ddgs()
            with DDGS() as ddgs:
                for r in ddgs.images(query, max_results=3):
                    img = r.get("image")
                    if img:
                        try:
                            req = urllib.request.Request(img, headers=headers)
                            with urllib.request.urlopen(req, timeout=3) as resp:
                                if resp.status == 200:
                                    return img
                        except Exception:
                            continue
        except Exception as e:
            logger.debug(f"[display_window] DDG image search fallback error: {e}")

    return source


def display_window(parameters: dict = None, player=None, session_memory=None) -> str:
    params = parameters or {}
    action = (params.get("action") or "show_image").strip().lower()
    raw_source = (
        params.get("path_or_url")
        if params.get("path_or_url") is not None
        else (params.get("source") if params.get("source") is not None else (params.get("text") if params.get("text") is not None else params.get("content")))
    )
    is_dict_source = isinstance(raw_source, dict)
    source = raw_source if is_dict_source else str(raw_source or "").strip()
    raw_display_id = params.get("display_id")
    title = (params.get("title") or "").strip()

    if player is None:
        return "Sir, no desktop display manager is currently available."

    # Parse display_id and check for "all" / "every" keyword
    all_requested = False
    display_id = None
    if isinstance(raw_display_id, str):
        if re.search(r"\b(?:all|every|both)\b", raw_display_id, re.I):
            all_requested = True
        else:
            m = re.search(r"\b(\d+)\b", raw_display_id)
            if m:
                display_id = int(m.group(1))
    elif isinstance(raw_display_id, (int, float)):
        if int(raw_display_id) == 0:
            all_requested = True
        else:
            display_id = int(raw_display_id)

    if not all_requested and display_id is None:
        for text in (source, title, action):
            if re.search(r"\b(?:all|every)\s*(?:displays?|windows?)\b", str(text), re.I):
                all_requested = True
                break
            m = re.search(r"\b(?:display\s*)(\d+)\b", str(text), re.I)
            if m:
                display_id = int(m.group(1))
                break

    target_id = 0 if all_requested else (int(display_id) if display_id is not None else 0)

    from gui import display_registry

    # ── Focus display ────────────────────────────────────────────────────────
    if action in ("focus", "focus_display", "center", "bring_to_front", "restore"):
        open_displays = player.get_open_displays() if (player and hasattr(player, "get_open_displays")) else []
        if isinstance(open_displays, list) and not open_displays and hasattr(display_registry, "list_displays"):
            open_displays = display_registry.list_displays()
        if isinstance(open_displays, list) and not open_displays:
            return "Sir, there are no active display windows to focus."
        if display_id is None and not all_requested:
            if isinstance(open_displays, list) and open_displays:
                try:
                    target_id = max(int(d.get("display_id", d.get("id", 0))) for d in open_displays)
                except Exception:
                    target_id = 0
            else:
                target_id = 0
        ok = False
        if player and hasattr(player, "focus_display"):
            ok = player.focus_display(target_id)
        elif player and hasattr(player, "_win") and hasattr(player._win, "_focus_display_sig"):
            player._win._focus_display_sig.emit(target_id)
            ok = True
        if ok:
            return f"Display {target_id} is now front and center, sir." if target_id else "Displays have been brought to focus, sir."
        return f"Sir, I could not find Display {target_id}."

    # ── Maximize display ─────────────────────────────────────────────────────
    if action in ("maximize", "maximize_display", "maximize_displays", "fullscreen", "expand"):
        open_displays = player.get_open_displays() if (player and hasattr(player, "get_open_displays")) else []
        if isinstance(open_displays, list) and not open_displays and hasattr(display_registry, "list_displays"):
            open_displays = display_registry.list_displays()
        if isinstance(open_displays, list) and not open_displays:
            return "Sir, there are no active display windows to maximize."
        if display_id is None and not all_requested:
            if isinstance(open_displays, list) and open_displays:
                try:
                    target_id = open_displays[-1].get("display_id", open_displays[-1].get("id", 0)) if len(open_displays) == 1 else 0
                except Exception:
                    target_id = 0
            else:
                target_id = 0
        if player and hasattr(player, "maximize_display_window"):
            player.maximize_display_window(target_id)
        elif player and hasattr(player, "_win") and hasattr(player._win, "_maximize_display_sig"):
            player._win._maximize_display_sig.emit(target_id)
        if target_id == 0:
            return "Maximized all display windows, sir."
        return f"Maximized Display {target_id}, sir."

    # ── Minimize display ─────────────────────────────────────────────────────
    if action in ("minimize", "minimize_display", "minimize_displays", "dock", "collapse"):
        open_displays = player.get_open_displays() if (player and hasattr(player, "get_open_displays")) else []
        if isinstance(open_displays, list) and not open_displays and hasattr(display_registry, "list_displays"):
            open_displays = display_registry.list_displays()
        if isinstance(open_displays, list) and not open_displays:
            return "Sir, there are no active display windows to minimize."
        if display_id is None and not all_requested:
            if isinstance(open_displays, list) and open_displays:
                try:
                    target_id = open_displays[-1].get("display_id", open_displays[-1].get("id", 0)) if len(open_displays) == 1 else 0
                except Exception:
                    target_id = 0
            else:
                target_id = 0
        if player and hasattr(player, "minimize_display_window"):
            player.minimize_display_window(target_id)
        elif player and hasattr(player, "_win") and hasattr(player._win, "_minimize_display_sig"):
            player._win._minimize_display_sig.emit(target_id)
        if target_id == 0:
            return "Minimized all display windows to the left dock, sir."
        return f"Minimized Display {target_id} to the left dock, sir."

    # ── Close display ────────────────────────────────────────────────────────
    if action in ("close", "close_display", "close_displays", "hide", "dismiss"):
        open_displays = player.get_open_displays() if (player and hasattr(player, "get_open_displays")) else []
        if isinstance(open_displays, list) and not open_displays and hasattr(display_registry, "list_displays"):
            open_displays = display_registry.list_displays()
        if isinstance(open_displays, list) and not open_displays:
            return "Sir, there are no active display windows to close."
        if display_id is None and not all_requested:
            if isinstance(open_displays, list) and open_displays:
                try:
                    target_id = open_displays[-1].get("display_id", open_displays[-1].get("id", 0)) if len(open_displays) == 1 else 0
                except Exception:
                    target_id = 0
            else:
                target_id = 0
        if player and hasattr(player, "close_display_window"):
            player.close_display_window(target_id)
        elif player and hasattr(player, "_win") and hasattr(player._win, "_close_display_sig"):
            player._win._close_display_sig.emit(target_id)
        if target_id == 0:
            return "Closed all extra display windows, sir."
        return f"Closed Display {target_id}, sir."

    # ── List displays ────────────────────────────────────────────────────────
    if action in ("list", "list_displays"):
        displays = display_registry.list_displays()
        if not displays and player:
            displays = player.get_open_displays()
        if not displays:
            return "There are no extra media displays open right now, sir."
        summary = ", ".join(f"Display {d.get('id', d.get('display_id'))} ('{d.get('title', d.get('name'))}')" for d in displays)
        return f"Open displays: {summary}."

    # ── Show image, video, text, or task plan/progress ───────────────────────
    if action in ("show_task", "task", "show_progress", "progress", "show_plan", "plan"):
        parsed_task_dict = source if isinstance(source, dict) else None
        if parsed_task_dict is None and isinstance(source, str) and source.strip().startswith("{"):
            try:
                import json

                obj = json.loads(source)
                if isinstance(obj, dict):
                    parsed_task_dict = obj
            except Exception:
                pass

        text_body = (
            str(params.get("text") or params.get("content") or (source if isinstance(source, str) else "")).strip()
        )
        # Conceptual roadmaps, study guides, outlines, and formatted markdown belong in show_text,
        # NOT in the live dev-agent progress console (which shows OPEN FOLDER / RUN PROJECT / STOP TASK).
        looks_like_doc = False
        if parsed_task_dict is None:
            t_low = (title or "").lower()
            s_low = text_body.lower()
            if (
                params.get("code")
                or params.get("content_type") in ("prose", "list", "steps", "table", "code")
                or "\n" in text_body
                or any(tok in text_body for tok in ("# ", "## ", "- ", "* ", "• ", "1. ", "**"))
                or any(w in t_low or w in s_low for w in ("roadmap", "curriculum", "syllabus", "guide", "outline", "concept", "study"))
            ):
                looks_like_doc = True

        if looks_like_doc:
            if not text_body:
                return "Please provide the full formatted Markdown content in 'text' to display."
            content_type = "text"
            source = text_body
        else:
            if action in ("show_plan", "plan") and parsed_task_dict is None and not text_body:
                return "Please provide the roadmap or document content in 'text' using action='show_text'."
            content_type = "task"
            if parsed_task_dict is not None:
                source = parsed_task_dict
            else:
                source = {
                    "folder": title or "TASK_PLAN",
                    "request": text_body or "Task execution plan and progress",
                    "status": "planning",
                    "phases": ["planning", "writing", "executing", "verifying", "done"],
                    "steps": [(0.0, text_body or "Initiating task plan and environment...")],
                    "files": {},
                }
            if not title:
                title = f"Task: {source.get('folder', 'Progress')}"
    elif action in ("show_text", "text", "display_text") or (
        (params.get("text") or params.get("content") or params.get("code")) and action not in ("show_image", "show_video")
    ):
        content_type = "text"
        if params.get("code") and not source:
            lang = (params.get("language") or "").strip()
            source = f"```{lang}\n{params['code']}\n```"
    elif action == "show_video" or (
        isinstance(source, str) and source.lower().endswith((".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv"))
    ):
        content_type = "video"
    else:
        content_type = "image"

    if not source and content_type != "task":
        curr_file = getattr(player, "current_file", None)
        if curr_file and os.path.exists(curr_file):
            source = curr_file
        else:
            return f"Sir, please provide the content or path for the {content_type} display."

    if not title:
        if content_type == "text":
            title = Path(source).name if (isinstance(source, str) and os.path.exists(source)) else "Document"
        else:
            title = (
                Path(source).name
                if (isinstance(source, str) and os.path.exists(source))
                else f"{content_type.capitalize()} Media"
            )

    # For images, pre-resolve source if URL is broken or needs search
    if content_type == "image" and isinstance(source, str):
        source = _resolve_image_source(source, title)

    disp_id = player.open_display(content_type, source, title)
    return f"Opened {title} in Display {disp_id}, sir."


TOOL = {
    "name": "display_window",
    "description": (
        "Controls multi-display floating windows for images, videos, structured text/roadmaps/code, and live coding task trackers. "
        "Use action='show_text' (with full Markdown in 'text') for articles, learning roadmaps, outlines, guides, bullet lists, tables, or prose. "
        "Use action='show_task' ONLY when tracking a live background coding project progress dict. "
        "Also supports focusing, maximizing, minimizing, closing ('close' display_id=0 for all), and listing active displays."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "Display action: 'show_text' (articles, roadmaps, bullet lists, guides, code), 'show_image', 'show_video', "
                    "'show_task'/'show_plan' (live coding execution tracker dict only), 'focus', 'maximize', 'minimize', 'close', or 'list'"
                ),
                "enum": [
                    "show_image",
                    "show_video",
                    "show_text",
                    "show_task",
                    "show_plan",
                    "focus",
                    "maximize",
                    "minimize",
                    "close",
                    "list",
                ],
            },
            "path_or_url": {
                "type": "STRING",
                "description": "Path or URL of the image or video to display, or file path for text",
            },
            "text": {
                "type": "STRING",
                "description": "Prose, article, or mixed markdown content (use headings, short paragraphs, bullet lists, and fenced ```lang code blocks).",
            },
            "code": {
                "type": "STRING",
                "description": "Raw code to display (never JSON-escape quotes or newlines; preserve real newlines).",
            },
            "content_type": {
                "type": "STRING",
                "description": "Optional hint: 'code', 'prose', 'list', 'steps', or 'table'",
                "enum": ["code", "prose", "list", "steps", "table"],
            },
            "language": {
                "type": "STRING",
                "description": "Optional programming language for code (e.g. 'java', 'python', 'javascript')",
            },
            "display_id": {
                "type": "INTEGER",
                "description": "The display number to focus, maximize, minimize, or close (e.g. 2 for Display 2; 0 or omit for all displays)",
            },
            "title": {"type": "STRING", "description": "Optional title for the display header"},
        },
        "required": ["action"],
    },
    "handler": display_window,
}
