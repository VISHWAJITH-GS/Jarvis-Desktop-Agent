"""
actions/computer_use_engine.py — Unified Computer Use Engine for Windows Desktop Automation.

Provides the complete suite of desktop perception and deterministic execution tools:
  - capture_desktop: Captures full native resolution screenshot across all monitors.
  - inspect_screen: Returns structured screen observation and vision summary.
  - inspect_active_window: Retrieves active window title, bounds, PID, and hierarchy.
  - inspect_ui_tree: Traverses accessible UIA control tree with pagination & filtering.
  - find_ui_element: Resolves target control using semantic UIA and visual grounding.
  - click_element: Visible motion to a validated UIA or visual match.
  - click_coordinates: Direct coordinate click with multi-monitor bounds validation.
  - click_cursor_position: 'Click here' — clicks exact position of the mouse cursor.
  - double_click_element: Double-clicks an element or coordinate.
  - type_text: Types text into focused or targeted input field with verification.
  - press_key: Presses individual or combined keyboard shortcut (Enter, Ctrl+C, Alt+Tab, etc.).
  - scroll: Scrolls up/down/horizontal with direction and amount.
  - drag_and_drop: Performs smooth mouse drag from start coordinate to end coordinate.
  - switch_window: Brings requested window or title to the foreground.
  - minimize_window: Minimizes the active or specified window.
  - maximize_window: Maximizes the active or specified window.
  - close_window: Closes the active or specified window with verification.
  - open_application: Launches native Windows application with verified process/window check.

All methods return standard ActionResult objects satisfying the Result Contract.
"""

from __future__ import annotations

import json
import logging
import platform
import time
from typing import List, Optional

from actions import windows_uia
from actions._pointer import POINTER_ACTIONS, pointer
from actions.action_verifier import get_action_verifier
from actions.display_manager import get_display_manager
from actions.screen_observer import get_screen_observer
from actions.target_resolver import get_target_resolver
from actions.ui_tree_manager import get_ui_tree_manager
from core import outcome

logger = logging.getLogger(__name__)
_IS_WINDOWS = platform.system() == "Windows"


def _resolve_target_name(
    name: Optional[str] = None,
    element_name: Optional[str] = None,
    description: Optional[str] = None,
) -> tuple[Optional[str], Optional[str]]:
    """Normalize target aliases into one name, rejecting empty or conflicting values."""
    provided = [
        (key, val)
        for key, val in (("name", name), ("element_name", element_name), ("description", description))
        if val is not None
    ]
    if not provided:
        return None, None
    cleaned: list[str] = []
    for key, val in provided:
        if not isinstance(val, str) or not val.strip():
            return None, f"Target '{key}' cannot be empty."
        cleaned.append(val.strip())
    if len({v.casefold() for v in cleaned}) > 1:
        return None, "Conflicting target names provided (name, element_name, description)."
    return cleaned[0], None


class ComputerUseEngine:
    """Central orchestrator for all local computer perception and execution primitives."""

    def __init__(self):
        self.display_manager = get_display_manager()
        self.screen_observer = get_screen_observer()
        self.ui_tree_manager = get_ui_tree_manager()
        self.target_resolver = get_target_resolver()
        self.verifier = get_action_verifier()

    # 1. Perception primitives
    def capture_desktop(self, monitor_index: int = 0) -> outcome.ActionResult:
        t0 = time.monotonic()
        try:
            shot = self.display_manager.capture_screenshot(monitor_index=monitor_index)
            preview = self.display_manager.generate_preview(shot)
            return outcome.ActionResult(
                status=outcome.STATUS_DONE,
                action="capture_desktop",
                success=True,
                verified=True,
                message=f"Captured desktop ({shot.width}x{shot.height}) across {len(self.display_manager.get_monitors())} monitors.",
                data={
                    "frame": shot.metadata(),
                    "preview_frame": preview.metadata(),
                    "width": shot.width,
                    "height": shot.height,
                    "preview_width": preview.width,
                    "preview_height": preview.height,
                    "origin_x": shot.origin_x,
                    "origin_y": shot.origin_y,
                },
                duration_ms=(time.monotonic() - t0) * 1000,
            )
        except Exception as e:
            return outcome.ActionResult(
                status=outcome.STATUS_FAILED,
                action="capture_desktop",
                success=False,
                verified=False,
                message="Desktop capture failed.",
                error=getattr(e, "code", "capture_failed"),
                duration_ms=(time.monotonic() - t0) * 1000,
            )

    def inspect_screen(self, query: Optional[str] = None) -> outcome.ActionResult:
        t0 = time.monotonic()
        try:
            obs = self.screen_observer.capture_observation(trigger_reason="inspect_screen")
            text_summary = obs.format_for_gemini()
            return outcome.ActionResult(
                status=outcome.STATUS_DONE,
                action="inspect_screen",
                success=True,
                verified=True,
                message=text_summary,
                data=obs.to_dict(include_images=False),
                duration_ms=(time.monotonic() - t0) * 1000,
            )
        except Exception as e:
            return outcome.ActionResult(
                status=outcome.STATUS_FAILED,
                action="inspect_screen",
                success=False,
                verified=False,
                message=f"Screen inspection failed: {e}",
                error=str(e),
                duration_ms=(time.monotonic() - t0) * 1000,
            )

    def inspect_active_window(self) -> outcome.ActionResult:
        t0 = time.monotonic()
        win = self.display_manager.get_active_window_info()
        title = win.get("title", "")
        proc = win.get("process_name", "")
        return outcome.ActionResult(
            status=outcome.STATUS_DONE,
            action="inspect_active_window",
            success=bool(title or proc),
            verified=bool(title or proc),
            message=f"Active Window: '{title}' ({proc})",
            data=win,
            duration_ms=(time.monotonic() - t0) * 1000,
        )

    def inspect_ui_tree(
        self,
        max_depth: int = 4,
        limit: int = 50,
        offset: int = 0,
        filter_types: Optional[List[str]] = None,
    ) -> outcome.ActionResult:
        t0 = time.monotonic()
        res = self.ui_tree_manager.inspect_ui_tree(
            max_depth=max_depth,
            limit=limit,
            offset=offset,
            filter_types=filter_types,
            only_visible=True,
            only_actionable=True,
        )
        return outcome.ActionResult(
            status=outcome.STATUS_DONE if res.get("status") == "success" else outcome.STATUS_FAILED,
            action="inspect_ui_tree",
            success=res.get("status") == "success",
            verified=res.get("status") == "success",
            message=f"Retrieved {len(res.get('elements', []))} UI elements (total: {res.get('total_found', 0)}).",
            data=res,
            duration_ms=(time.monotonic() - t0) * 1000,
        )

    def find_ui_element(
        self,
        name: str,
        control_type: Optional[str] = None,
        automation_id: Optional[str] = None,
    ) -> outcome.ActionResult:
        t0 = time.monotonic()
        resolved, reason = self.target_resolver.resolve_target(
            query=name,
            control_type=control_type,
            automation_id=automation_id,
        )
        if resolved:
            return outcome.ActionResult(
                status=outcome.STATUS_DONE,
                action="find_ui_element",
                success=True,
                verified=True,
                message=f"Found '{resolved.target_name}' at ({resolved.desktop_x}, {resolved.desktop_y}) via {resolved.resolution_type}",
                data=resolved.to_dict(),
                duration_ms=(time.monotonic() - t0) * 1000,
            )
        return outcome.ActionResult(
            status=outcome.STATUS_FAILED,
            action="find_ui_element",
            success=False,
            verified=False,
            message=reason,
            error=reason,
            duration_ms=(time.monotonic() - t0) * 1000,
        )

    # 2. Action execution primitives
    def click_element(
        self,
        name: str,
        control_type: Optional[str] = None,
        x: Optional[int] = None,
        y: Optional[int] = None,
        **options,
    ) -> outcome.ActionResult:
        params = dict(name=name, control_type=control_type, **options)
        if x is not None or y is not None:
            params.update(x=x, y=y)
        return pointer("click_element", params)

    def move(self, x: int, y: int, duration: float = 0.3, **options) -> outcome.ActionResult:
        return pointer("move", dict(x=x, y=y, duration=duration, **options))

    def button_down(self, x: int, y: int, button: str = "left", **options) -> outcome.ActionResult:
        return pointer("button_down", dict(x=x, y=y, button=button, **options))

    def button_up(self, button: str = "left") -> outcome.ActionResult:
        return pointer("button_up", dict(button=button))

    def click_coordinates(self, x: int, y: int, clicks: int = 1, button: str = "left", **options) -> outcome.ActionResult:
        return pointer("click_coordinates", dict(x=x, y=y, clicks=clicks, button=button, **options))

    def click_cursor_position(self) -> outcome.ActionResult:
        return pointer("click_cursor_position", {})

    def double_click_element(
        self, name: Optional[str] = None, x: Optional[int] = None, y: Optional[int] = None
    ) -> outcome.ActionResult:
        params = {"name": name}
        if x is not None or y is not None:
            params.update(x=x, y=y)
        return pointer("double_click_element", params)

    def type_text(
        self,
        text: str,
        element_name: Optional[str] = None,
        press_enter: bool = False,
        name: Optional[str] = None,
        description: Optional[str] = None,
        control_type: Optional[str] = "Edit",
    ) -> outcome.ActionResult:
        from actions import desktop_input

        return desktop_input.dispatch(
            "type_text",
            {
                "text": text,
                "element_name": element_name,
                "name": name,
                "description": description,
                "press_enter": press_enter,
                "control_type": control_type,
            },
            source="computer_use",
            pointer_fn=pointer,
        )

    def press_key(self, key: str = "", modifiers: Optional[List[str]] = None) -> outcome.ActionResult:
        from actions import desktop_input

        return desktop_input.dispatch(
            "press_key",
            {"key": key, "modifiers": modifiers},
            source="computer_use",
        )

    def scroll(self, direction: str = "down", amount: int = 3, **options) -> outcome.ActionResult:
        return pointer("scroll", dict(direction=direction, amount=amount, **options))

    def drag_and_drop(
        self,
        start_x: Optional[int] = None,
        start_y: Optional[int] = None,
        end_x: Optional[int] = None,
        end_y: Optional[int] = None,
        **options,
    ) -> outcome.ActionResult:
        return pointer("drag_and_drop", dict(start_x=start_x, start_y=start_y, end_x=end_x, end_y=end_y, **options))

    def switch_window(self, title_or_app: str) -> outcome.ActionResult:
        t0 = time.monotonic()
        res = windows_uia.focus_window(title_or_app)
        ok = res.get("status") == "success"
        return outcome.ActionResult(
            status=outcome.STATUS_DONE if ok else outcome.STATUS_FAILED,
            action="switch_window",
            success=ok,
            verified=ok,
            message=f"Switched window to '{title_or_app}': {res.get('message', '')}",
            data=res,
            duration_ms=(time.monotonic() - t0) * 1000,
        )

    def minimize_window(self, title: Optional[str] = None) -> outcome.ActionResult:
        t0 = time.monotonic()
        res = windows_uia.minimize_window(title or "")
        ok = res.get("status") == "success"
        return outcome.ActionResult(
            status=outcome.STATUS_DONE if ok else outcome.STATUS_FAILED,
            action="minimize_window",
            success=ok,
            verified=ok,
            message=f"Minimized window: {res.get('message', '')}",
            duration_ms=(time.monotonic() - t0) * 1000,
        )

    def maximize_window(self, title: Optional[str] = None) -> outcome.ActionResult:
        t0 = time.monotonic()
        res = windows_uia.maximize_window(title or "")
        ok = res.get("status") == "success"
        return outcome.ActionResult(
            status=outcome.STATUS_DONE if ok else outcome.STATUS_FAILED,
            action="maximize_window",
            success=ok,
            verified=ok,
            message=f"Maximized window: {res.get('message', '')}",
            duration_ms=(time.monotonic() - t0) * 1000,
        )

    def close_window(self, title: Optional[str] = None) -> outcome.ActionResult:
        t0 = time.monotonic()
        res = windows_uia.close_window(title or "")
        ok = res.get("status") == "success"
        return outcome.ActionResult(
            status=outcome.STATUS_DONE if ok else outcome.STATUS_FAILED,
            action="close_window",
            success=ok,
            verified=ok,
            message=f"Closed window: {res.get('message', '')}",
            duration_ms=(time.monotonic() - t0) * 1000,
        )

    def open_application(self, app_name: str, arguments: Optional[str] = None) -> outcome.ActionResult:
        from actions import open_app

        raw_res = open_app.open_app({"app_name": app_name, "args": arguments} if arguments else {"app_name": app_name})
        norm = outcome.normalize_result(raw_res, action_name="open_application")
        # Check verification
        ver = self.verifier.verify_window_launch(app_name, timeout=2.5)
        if ver.status == "done" and ver.verified:
            norm.status = outcome.STATUS_DONE
            norm.verified = True
            norm.success = True
            norm.message = ver.message
        elif ver.status == "started":
            norm.status = outcome.STATUS_STARTED
            norm.verified = False
            norm.success = False
            norm.message = ver.message
        else:
            norm.status = outcome.STATUS_UNVERIFIED
            norm.verified = False
            norm.success = False
            norm.message = ver.message
        return norm

    def list_running_applications(self) -> outcome.ActionResult:
        t0 = time.monotonic()
        wins = windows_uia.list_open_windows()
        app_names = [w["title"] for w in wins if w.get("title")]
        return outcome.ActionResult(
            status=outcome.STATUS_DONE,
            action="list_running_applications",
            success=True,
            verified=True,
            message=f"Currently open applications ({len(app_names)}): {', '.join(app_names[:10])}"
            if app_names
            else "No active application windows detected.",
            data={"windows": wins, "count": len(wins)},
            duration_ms=(time.monotonic() - t0) * 1000,
        )


_DEFAULT_ENGINE: Optional[ComputerUseEngine] = None


def get_computer_use_engine() -> ComputerUseEngine:
    global _DEFAULT_ENGINE
    if _DEFAULT_ENGINE is None:
        _DEFAULT_ENGINE = ComputerUseEngine()
    return _DEFAULT_ENGINE


# Tool Handler Dispatch for action_loader auto-discovery
def computer_use(
    parameters: dict, player=None, speak=None, cancel_event=None, structured_result=False, **kwargs
) -> str | outcome.ActionResult:
    """Unified handler for all computer use actions."""
    p = dict(parameters or {})
    p.update(kwargs)

    action = p.get("action", "").lower().strip()
    res: outcome.ActionResult

    if action in POINTER_ACTIONS or action in ("type_text", "press_key"):
        from actions import desktop_input

        result = desktop_input.dispatch(
            action,
            p,
            cancel_event=cancel_event,
            source="computer_use",
            pointer_fn=pointer,
        )
        return result if structured_result else result.message
    engine = get_computer_use_engine()
    if action == "capture_desktop":
        res = engine.capture_desktop(monitor_index=p.get("monitor_index", 0))
        if res.success:
            res.message += " " + json.dumps(res.data)
        else:
            res.message = outcome.failed(action, "capture_failed")
        return res if structured_result else res.message
    elif action == "inspect_screen":
        res = engine.inspect_screen(query=p.get("query"))
    elif action == "inspect_active_window":
        res = engine.inspect_active_window()
    elif action == "inspect_ui_tree":
        res = engine.inspect_ui_tree(
            max_depth=int(p.get("max_depth", 4)),
            limit=int(p.get("limit", 50)),
            offset=int(p.get("offset", 0)),
        )
    elif action == "find_ui_element":
        res = engine.find_ui_element(
            name=p.get("name", ""),
            control_type=p.get("control_type"),
            automation_id=p.get("automation_id"),
        )
    elif action == "type_text":
        res = engine.type_text(
            text=p.get("text"),
            element_name=p.get("element_name"),
            name=p.get("name"),
            description=p.get("description"),
            press_enter=bool(p.get("press_enter", False)),
            control_type=p.get("control_type", "Edit"),
        )
    elif action == "press_key":
        res = engine.press_key(
            key=p.get("key", ""),
            modifiers=p.get("modifiers"),
        )
    elif action == "switch_window":
        res = engine.switch_window(title_or_app=p.get("title") or p.get("app_name", ""))
    elif action == "minimize_window":
        res = engine.minimize_window(title=p.get("title"))
    elif action == "maximize_window":
        res = engine.maximize_window(title=p.get("title"))
    elif action in ("close_window", "close_application"):
        res = engine.close_window(title=p.get("title") or p.get("app_name"))
    elif action in ("open_application", "launch_application"):
        res = engine.open_application(app_name=p.get("app_name", ""), arguments=p.get("arguments"))
    elif action in ("list_running_applications", "list_applications", "open_applications", "running_applications"):
        res = engine.list_running_applications()
    elif action in ("get_active_window", "active_window", "foreground_window"):
        res = engine.inspect_active_window()
    else:
        res = outcome.ActionResult(
            status=outcome.STATUS_UNSUPPORTED,
            action=action or "computer_use",
            success=False,
            verified=False,
            message=f"Unsupported computer_use action '{action}'",
            error=f"Sub-action '{action}' not recognized",
        )

    if structured_result:
        return res
    return res.to_speech_text() if hasattr(res, "to_speech_text") else res.message


TOOL = {
    "name": "computer_use",
    "description": (
        "COMPLETE WINDOWS COMPUTER USE ENGINE: Provides full desktop perception and control. "
        "Capabilities: capture_desktop, inspect_screen, inspect_active_window, inspect_ui_tree, "
        "find_ui_element, click_element (by accessible name or description), click_coordinates, "
        "click_cursor_position ('Click here' command), double_click_element, type_text, press_key, "
        "move (hover only, use description alone for fresh visual lookup), button_down, button_up, scroll, drag_and_drop, switch_window, minimize_window, maximize_window, close_window, "
        "and open_application. Automatically uses Windows UI Automation first and falls back to visual grounding."
    ),
    "brief": "Full Windows desktop perception, mouse, keyboard, and application control.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "The action to execute: 'capture_desktop', 'inspect_screen', 'inspect_active_window', "
                    "'inspect_ui_tree', 'find_ui_element', 'click_element', 'click_coordinates', "
                    "'click_cursor_position', 'double_click_element', 'type_text', 'press_key', "
                    "'move', 'button_down', 'button_up', 'cancel_pointer', 'scroll', 'drag', 'drag_and_drop', 'click', 'screen_click', 'double_click', 'right_click', 'switch_window', 'minimize_window', 'maximize_window', "
                    "'close_window', 'open_application'."
                ),
            },
            "name": {
                "type": "STRING",
                "description": "Name or visual label of the UI control to find, click, or type into.",
            },
            "element_name": {
                "type": "STRING",
                "description": "Accessible name of the target input control for type_text (alias of name).",
            },
            "description": {"type": "STRING", "description": "For move, describe the target without x, y or frame_id to locate it afresh."},
            "query": {"type": "STRING", "description": "Optional perception query for inspect_screen."},
            "max_depth": {"type": "INTEGER", "description": "Maximum UI tree depth for inspect_ui_tree."},
            "limit": {"type": "INTEGER", "description": "Maximum elements returned by inspect_ui_tree."},
            "offset": {"type": "INTEGER", "description": "Pagination offset for inspect_ui_tree."},
            "text": {
                "type": "STRING",
                "description": "Text to type into focused or targeted control.",
            },
            "press_enter": {
                "type": "BOOLEAN",
                "description": "Whether to press Enter after typing (default: false).",
            },
            "clear_first": {
                "type": "BOOLEAN",
                "description": "Whether to clear an existing field before typing (default: false).",
            },
            "coordinate_space": {"type": "STRING", "description": "desktop (physical pixels) or image (requires frame_id)."},
            "uia_only": {"type": "BOOLEAN", "description": "Require UI Automation for a named target, disabling visual fallback."},
            "frame_id": {"type": "STRING", "description": "Exact screenshot or preview ID for image pixels. Never reuse after a new capture."},
            "display_id": {"type": "INTEGER", "description": "Optional frame display check, 0 for virtual desktop."},
            "duration": {"type": "NUMBER", "description": "Motion seconds 0.05 to 5, default 0.3 or 0.5 for drag."},
            "exact": {"type": "BOOLEAN", "description": "Keep exact x,y even with a label. Use for canvases and fine selection."},
            "button": {"type": "STRING", "description": "left, right or middle"},
            "clicks": {"type": "INTEGER", "description": "1 or 2"},
            "x1": {"type": "INTEGER", "description": "Drag start X"},
            "y1": {"type": "INTEGER", "description": "Drag start Y"},
            "x2": {"type": "INTEGER", "description": "Drag end X"},
            "y2": {"type": "INTEGER", "description": "Drag end Y"},
            "control_type": {"type": "STRING", "description": "UIA control type"},
            "automation_id": {"type": "STRING", "description": "Exact UIA ID with name"},
            "monitor_index": {"type": "INTEGER", "description": "Display to capture, 0 for all monitors."},
            "start_x": {"type":"INTEGER", "description":"Alias for x1"},
            "start_y": {"type":"INTEGER", "description":"Alias for y1"},
            "end_x": {"type":"INTEGER", "description":"Alias for x2"},
            "end_y": {"type":"INTEGER", "description":"Alias for y2"},
            "amount": {"type":"INTEGER", "description":"Wheel notches, default 3"},
            "x": {
                "type": "INTEGER",
                "description": "Desktop physical X or image pixel with frame_id.",
            },
            "y": {
                "type": "INTEGER",
                "description": "Desktop physical Y or image pixel with frame_id.",
            },
            "key": {
                "type": "STRING",
                "description": "Key name to press (e.g. 'enter', 'tab', 'escape', 'f5').",
            },
            "modifiers": {
                "type": "ARRAY",
                "items": {"type": "STRING"},
                "description": "Modifier keys (e.g. ['ctrl'], ['alt', 'shift']).",
            },
            "direction": {
                "type": "STRING",
                "description": "Scroll direction: 'up', 'down', 'left', 'right'.",
            },
            "title": {
                "type": "STRING",
                "description": "Window title to switch, minimize, maximize, or close.",
            },
            "app_name": {
                "type": "STRING",
                "description": "Application name to launch or window to switch to.",
            },
            "arguments": {
                "type": "STRING",
                "description": "Optional command-line arguments when launching an application.",
            },
        },
        "required": ["action"],
    },
    "handler": computer_use,
}


def _visual_grounding_click(target: str):
    result = pointer("screen_click", {"name": target})
    return result.data.get("executed") if result.is_success() else None


try:
    from core import platform_hooks

    platform_hooks.register_hook("click_element", lambda **kw: get_computer_use_engine().click_element(**kw))
    platform_hooks.register_hook("click_cursor_position", lambda: get_computer_use_engine().click_cursor_position())
    platform_hooks.register_hook(
        "type_text",
        lambda text="", element_name=None, name=None, description=None, press_enter=False: get_computer_use_engine().type_text(
            text=text,
            element_name=element_name,
            name=name,
            description=description,
            press_enter=press_enter,
        ),
    )
    platform_hooks.register_hook("visual_grounding_click", _visual_grounding_click)
except Exception:
    pass
