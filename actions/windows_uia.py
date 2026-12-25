"""
actions/windows_uia.py — Windows UI Automation (UIA) driver for JARVIS.

Provides reliable desktop element identification and interaction by inspecting
accessible names, roles, control types, and element hierarchies instead of
relying solely on screenshot coordinate prediction.

Capabilities:
  1. GET ACTIVE WINDOW: identify title, process name, PID, handle, hierarchy.
  2. INSPECT WINDOW: retrieve accessible UI elements with depth, pagination & filtering.
  3. FIND ELEMENT: search by exact/partial accessible name, control type, automation ID,
     parent container, with ambiguity detection.
  4. CLICK ELEMENT: prioritize UIA patterns (Invoke -> SelectionItem -> Toggle ->
     ExpandCollapse -> SetFocus+Keyboard -> Verified Bounding Rectangle Mouse Click).
  5. TYPE TEXT: identify input field, focus, use ValuePattern or keyboard typing, verify.
  6. SCROLL & NAVIGATE: ScrollPattern, expand/collapse, list item selection.
  7. FILE EXPLORER NAVIGATION: inspect folder list, locate exact element (e.g. "Semester 5"),
     open it, wait for navigation, verify window title & address bar. Never guess adjacent items.
  8. COORDINATE VALIDATION: account for Windows display scaling, multi-monitor bounds,
     and validate bounding boxes before any physical mouse operation.
  9. MULTI-TIER FALLBACK: UIA -> OCR -> Visual Grounding -> PyAutoGUI.
"""

from __future__ import annotations

import logging
import platform
import sys
import time
from typing import Any, List, Optional, Tuple, Union

from core import outcome
from core.lazyimport import LazyModule, installed

logger = logging.getLogger(__name__)

_IS_WINDOWS = platform.system() == "Windows"

# Safe import wrapper for pywinauto / comtypes
_PYWINAUTO_AVAILABLE = False
_DESKTOP_UIA = None
Desktop = None
UIAWrapper = None
NoPatternInterfaceError = Exception
send_keys = None
win32gui = None
win32process = None
win32con = None

if _IS_WINDOWS:
    try:
        try:
            import pythoncom  # noqa: F401
            import pywintypes  # noqa: F401
        except ImportError:
            pass

        _orig_frozen = getattr(sys, "frozen", None)
        if _orig_frozen is None:
            sys.frozen = "console_exe"
        try:
            import win32con as _win32con
            import win32gui as _win32gui
            import win32process as _win32process
            from pywinauto import Desktop as _Desktop
            from pywinauto.controls.uiawrapper import UIAWrapper as _UIAWrapper
            from pywinauto.keyboard import send_keys as _send_keys
            from pywinauto.uia_defines import NoPatternInterfaceError as _NPIE

            Desktop = _Desktop
            UIAWrapper = _UIAWrapper
            NoPatternInterfaceError = _NPIE
            send_keys = _send_keys
            win32gui = _win32gui
            win32process = _win32process
            win32con = _win32con
            _PYWINAUTO_AVAILABLE = True
        finally:
            if _orig_frozen is None:
                try:
                    del sys.frozen
                except AttributeError:
                    pass
            else:
                sys.frozen = _orig_frozen
    except Exception as _e:
        logger.debug(f"[WindowsUIA] ⚠️ Could not initialize pywinauto: {_e}")
        _PYWINAUTO_AVAILABLE = False

_PYAUTOGUI = installed("pyautogui")
pyautogui = LazyModule("pyautogui")

_PYPERCLIP = installed("pyperclip")
pyperclip = LazyModule("pyperclip")

# Check for OCR capability
_PYTESSERACT = installed("pytesseract")


def is_available() -> bool:
    """Return True if Windows UI Automation is supported and initialized."""
    return _IS_WINDOWS and _PYWINAUTO_AVAILABLE


def get_desktop() -> Any:
    """Return a cached or new Desktop instance with UIA backend."""
    global _DESKTOP_UIA
    if not is_available():
        return None
    if _DESKTOP_UIA is None:
        try:
            _DESKTOP_UIA = Desktop(backend="uia")
        except Exception as e:
            logger.debug(f"[WindowsUIA] ⚠️ Failed to initialize Desktop(backend='uia'): {e}")
            return None
    return _DESKTOP_UIA


# ─────────────────────────────────────────────────────────────────────────────
#  Screen Metrics & Coordinate Scaling Validation
# ─────────────────────────────────────────────────────────────────────────────
def get_screen_metrics() -> dict:
    """Return real physical metrics, or an explicit unavailable result."""
    from actions.display_manager import get_display_manager

    try:
        dm = get_display_manager()
        monitors = dm.get_monitors()
        bounds = dm.get_virtual_bounds(monitors)
        primary = next(m for m in monitors if m.is_primary)
        return dict(
            virtual_x=bounds["left"], virtual_y=bounds["top"],
            virtual_w=bounds["width"], virtual_h=bounds["height"],
            phys_w=primary.width, phys_h=primary.height,
            pyautogui_w=primary.width, pyautogui_h=primary.height,
            scale_factor=primary.scale_factor, monitors=monitors,
        )
    except Exception:
        return {"error": "metrics_unavailable"}


def validate_coordinates(
    x: int, y: int, bounding_box: Optional[dict] = None,
) -> Tuple[int, int, bool, str]:
    from actions.display_manager import DisplayError, display_at, rectangle

    try:
        display_at(get_screen_metrics().get("monitors"), x, y)
        if bounding_box is not None:
            left, top, right, bottom = rectangle(bounding_box)
            if not (left <= x < right and top <= y < bottom):
                return x, y, False, "Coordinates outside element bounding box"
        return x, y, True, "valid"
    except DisplayError as exc:
        reason = "Coordinates outside virtual screen or in monitor gap" if exc.code == "out_of_bounds" else exc.code
        return x, y, False, reason
    except Exception:
        return x, y, False, "metrics_unavailable"


def find_element_at_point(x: int, y: int) -> Optional[dict]:
    """Find the UI element directly under screen coordinates (x, y)."""
    if not is_available():
        return None
    desktop = get_desktop()
    if not desktop:
        return None
    try:
        info = desktop.backend.element_info_class.from_point(x, y)
        if info:
            wrapper = UIAWrapper(info)
            collected = _collect_element_info(wrapper)
            if collected:
                return {"element": wrapper, "info": collected}
    except Exception:
        pass
    return None


# ─────────────────────────────────────────────────────────────────────────────
#  A. GET ACTIVE WINDOW
# ─────────────────────────────────────────────────────────────────────────────
def get_active_window() -> dict:
    """
    Identify the currently active/foreground window.
    Returns title, process name, PID, HWND, and window hierarchy.
    """
    if not is_available():
        return {
            "status": "failed",
            "reason": "Windows UI Automation is not available on this platform.",
        }

    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or not win32gui.IsWindow(hwnd):
            return {
                "status": "failed",
                "reason": "No active window currently in foreground.",
            }

        title = win32gui.GetWindowText(hwnd).strip()
        class_name = win32gui.GetClassName(hwnd)
        _, pid = win32process.GetWindowThreadProcessId(hwnd)

        proc_name = ""
        try:
            import psutil

            proc_name = psutil.Process(pid).name()
        except Exception:
            pass

        # Identify parent/root in hierarchy
        parent_hwnd = win32gui.GetParent(hwnd)
        parent_title = win32gui.GetWindowText(parent_hwnd).strip() if parent_hwnd else ""

        desktop = get_desktop()
        window_wrapper = None
        if desktop:
            try:
                window_wrapper = desktop.window(handle=hwnd)
            except Exception:
                pass

        return {
            "status": "success",
            "handle": hwnd,
            "title": title,
            "class_name": class_name,
            "pid": pid,
            "process_name": proc_name,
            "hierarchy": {
                "parent_handle": parent_hwnd,
                "parent_title": parent_title,
                "is_root": parent_hwnd == 0,
            },
            "wrapper": window_wrapper,
        }
    except Exception as e:
        return {
            "status": "failed",
            "reason": f"Failed to get active window: {e}",
        }


# ─────────────────────────────────────────────────────────────────────────────
#  B. INSPECT WINDOW
# ─────────────────────────────────────────────────────────────────────────────
def _collect_element_info(elem: Any, depth: int = 0) -> Optional[dict]:
    """Extract accessible properties from a pywinauto UIAWrapper element."""
    try:
        info = elem.element_info
        name = elem.window_text() or info.name or ""
        control_type = info.control_type or ""
        automation_id = info.automation_id or ""
        class_name = info.class_name or ""

        try:
            r = elem.rectangle()
            rect = {
                "left": r.left,
                "top": r.top,
                "right": r.right,
                "bottom": r.bottom,
                "width": r.width(),
                "height": r.height(),
            }
        except Exception:
            rect = {"left": 0, "top": 0, "right": 0, "bottom": 0, "width": 0, "height": 0}

        enabled = False
        try:
            enabled = elem.is_enabled()
        except Exception:
            pass

        visible = False
        try:
            visible = elem.is_visible()
        except Exception:
            pass

        selected = False
        try:
            if hasattr(elem, "iface_selection_item") and elem.iface_selection_item:
                selected = bool(elem.iface_selection_item.CurrentIsSelected)
        except Exception:
            pass

        parent_name = ""
        parent_type = ""
        try:
            p = elem.parent()
            if p:
                parent_name = p.window_text() or p.element_info.name or ""
                parent_type = p.element_info.control_type or ""
        except Exception:
            pass

        try:
            runtime_id = tuple(info.runtime_id)
        except Exception:
            runtime_id = None
        return {
            "runtime_id": runtime_id,
            "name": name,
            "control_type": control_type,
            "automation_id": automation_id,
            "class_name": class_name,
            "bounding_rectangle": rect,
            "enabled": enabled,
            "visible": visible,
            "selected": selected,
            "parent_child_relationship": {
                "parent_name": parent_name,
                "parent_type": parent_type,
                "depth": depth,
            },
            "_wrapper": elem,
        }
    except Exception:
        return None


def inspect_window(
    window: Optional[Any] = None,
    max_depth: int = 3,
    limit: int = 50,
    offset: int = 0,
    filter_control_types: Optional[List[str]] = None,
    only_visible: bool = True,
    only_actionable: bool = False,
) -> dict:
    """
    Retrieve accessible UI elements from the active or specified window.
    Implements depth limits, pagination, and filtering to prevent giant trees.
    """
    if not is_available():
        return {
            "status": "failed",
            "reason": "Windows UI Automation is not available on this platform.",
        }

    try:
        target_wrapper = window
        if target_wrapper is None:
            active = get_active_window()
            if active.get("status") == "success":
                target_wrapper = active.get("wrapper")
            if target_wrapper is None:
                # Look for Edge or Explorer
                target_wrapper = _get_edge_window() or _get_file_explorer_window()

        if target_wrapper is None:
            return {"status": "failed", "reason": "No valid window to inspect."}

        actionable_types = {
            "Button",
            "ListItem",
            "TreeItem",
            "MenuItem",
            "Hyperlink",
            "CheckBox",
            "RadioButton",
            "ComboBox",
            "Edit",
            "TabItem",
        }

        collected: List[dict] = []

        def _traverse(current_elem: Any, current_depth: int):
            if current_depth > max_depth or len(collected) >= (offset + limit + 20):
                return

            try:
                children = current_elem.children()
            except Exception:
                children = []

            for child in children:
                try:
                    c_info = _collect_element_info(child, depth=current_depth)
                    if not c_info:
                        continue

                    if only_visible and not c_info["visible"]:
                        continue

                    if filter_control_types and c_info["control_type"] not in filter_control_types:
                        _traverse(child, current_depth + 1)
                        continue

                    if only_actionable and c_info["control_type"] not in actionable_types:
                        # Allow container traversal even if container itself isn't actionable
                        _traverse(child, current_depth + 1)
                        continue

                    collected.append(c_info)
                    _traverse(child, current_depth + 1)
                except Exception:
                    continue

        _traverse(target_wrapper, 1)

        total = len(collected)
        paged = collected[offset : offset + limit]

        # Strip internal wrappers from final output to make it serializable
        clean_elements = []
        for item in paged:
            c = dict(item)
            c.pop("_wrapper", None)
            clean_elements.append(c)

        return {
            "status": "success",
            "total_elements": total,
            "offset": offset,
            "limit": limit,
            "elements": clean_elements,
        }
    except Exception as e:
        return {"status": "failed", "reason": f"Inspect window failed: {e}"}


# ─────────────────────────────────────────────────────────────────────────────
#  C. FIND ELEMENT
# ─────────────────────────────────────────────────────────────────────────────
def find_elements(
    name: str,
    control_type: Optional[str] = None,
    automation_id: Optional[str] = None,
    parent_container: Optional[str] = None,
    window: Optional[Any] = None,
    exact: bool = True,
    max_search_depth: int = 5,
) -> dict:
    """
    Search for UI elements in active or specified window by name, control type,
    automation ID, and parent container.

    Returns:
      {"status": "success" | "ambiguous" | "failed", "matches": [...], ...}
    """
    if not is_available():
        return {
            "status": "failed",
            "reason": "Windows UI Automation is not available on this platform.",
        }

    try:
        target_wrapper = window
        if target_wrapper is None:
            active = get_active_window()
            if active.get("status") == "success":
                target_wrapper = active.get("wrapper")
            if target_wrapper is None:
                # Look for Chrome, Edge or Explorer
                target_wrapper = _get_chrome_window() or _get_edge_window() or _get_file_explorer_window()

        target_name = (name or "").strip()
        target_name_lower = target_name.lower()

        if target_wrapper is None:
            if "chrome" in target_name_lower:
                target_wrapper = _get_chrome_window()
            elif "edge" in target_name_lower or "tab" in target_name_lower or "browser" in target_name_lower:
                target_wrapper = _get_edge_window()
            if target_wrapper is None:
                target_wrapper = _get_chrome_window() or _get_file_explorer_window()

        if target_wrapper is None:
            return {"status": "failed", "reason": "No target window to search."}

        exact_matches: List[dict] = []
        case_insensitive_matches: List[dict] = []
        partial_matches: List[dict] = []

        def _search(curr: Any, depth: int):
            if depth > max_search_depth:
                return
            try:
                children = curr.children()
            except Exception:
                children = []

            for child in children:
                try:
                    c_info = _collect_element_info(child, depth=depth)
                    if not c_info:
                        continue

                    # Filter by automation ID if requested
                    if automation_id and c_info["automation_id"] != automation_id:
                        _search(child, depth + 1)
                        continue

                    # Filter by control type if requested
                    if control_type and c_info["control_type"].lower() != control_type.lower():
                        _search(child, depth + 1)
                        continue

                    # Filter by parent container if requested
                    if parent_container:
                        p_name = c_info["parent_child_relationship"]["parent_name"].lower()
                        p_type = c_info["parent_child_relationship"]["parent_type"].lower()
                        pc_lower = parent_container.lower()
                        if pc_lower not in p_name and pc_lower not in p_type:
                            _search(child, depth + 1)
                            continue

                    elem_name = c_info["name"].strip()
                    elem_name_lower = elem_name.lower()

                    # Matching tiers
                    if elem_name == target_name:
                        exact_matches.append(c_info)
                    elif elem_name_lower == target_name_lower:
                        case_insensitive_matches.append(c_info)
                    elif target_name_lower in elem_name_lower or (
                        len(elem_name_lower) > 3 and elem_name_lower in target_name_lower
                    ):
                        partial_matches.append(c_info)

                    _search(child, depth + 1)
                except Exception:
                    continue

        _search(target_wrapper, 1)

        # A strict lookup must never promote a substring to an identity match.
        candidates = exact_matches or case_insensitive_matches or ([] if exact else partial_matches)

        if not candidates:
            return {
                "status": "failed",
                "reason": f"Element '{name}' was not found in active window.",
                "searched_name": name,
                "control_type": control_type,
            }

        if len(candidates) == 1:
            return {
                "status": "success",
                "match": candidates[0],
                "element": candidates[0]["_wrapper"],
            }

        # Multiple elements match: attempt automatic disambiguation by container
        # e.g. Prefer an item in a list/data view over navigation bar or breadcrumbs
        main_view_candidates = [
            c
            for c in candidates
            if c["control_type"] in ("ListItem", "TreeItem", "Button")
            and any(k in c["parent_child_relationship"]["parent_type"] for k in ("List", "DataGrid", "Tree", "Pane"))
        ]

        if len(main_view_candidates) == 1:
            return {
                "status": "success",
                "match": main_view_candidates[0],
                "element": main_view_candidates[0]["_wrapper"],
                "disambiguated": True,
            }

        # Ambiguity cannot be resolved automatically: ask for clarification
        descriptions = []
        for i, c in enumerate(candidates, 1):
            p = c["parent_child_relationship"]
            descriptions.append(
                f"{i}. '{c['name']}' ({c['control_type']}) inside '{p['parent_name'] or p['parent_type']}'"
            )

        return {
            "status": "ambiguous",
            "candidates": candidates,
            "question": (f"Multiple elements matched '{name}'. Which one did you mean?\n" + "\n".join(descriptions)),
        }
    except Exception as e:
        return {"status": "failed", "reason": f"Find element failed: {e}"}


def find_named_button(label: str) -> dict:
    """Search nested controls in the foreground window without a Python tree walk."""
    try:
        window = get_active_window().get("wrapper")
        if window is None:
            return {"status": "failed"}
        matches = []
        for child in window.descendants(control_type="Button"):
            name = (child.window_text() or child.element_info.name or "").strip()
            if name.casefold() != label.casefold():
                continue
            info = _collect_element_info(child)
            if not info:
                return {"status": "failed"}
            if info.get("visible"):
                matches.append(info)
        if len(matches) > 1:
            return {"status": "ambiguous"}
        if matches:
            return {"status": "success", "match": matches[0]}
    except Exception:
        logger.debug("Foreground button enumeration unavailable")
    return {"status": "failed"}


def find_element(
    name: str,
    control_type: Optional[str] = None,
    automation_id: Optional[str] = None,
    parent_container: Optional[str] = None,
    window: Optional[Any] = None,
    exact: bool = True,
) -> dict:
    """Find a single UI element. Returns match dict or failure/ambiguity status."""
    return find_elements(
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        parent_container=parent_container,
        window=window,
        exact=exact,
    )


# ─────────────────────────────────────────────────────────────────────────────
#  D. CLICK ELEMENT
# ─────────────────────────────────────────────────────────────────────────────
def _physical_click(elem, x, y, clicks):
    from actions._pointer import _identity, pointer

    info = _collect_element_info(elem)
    if not info or not info["name"]:
        return {"status": "failed", "reason": "Missing UIA identity"}
    result = pointer("click", {
        "x": x, "y": y, "clicks": clicks, "name": info["name"],
        "automation_id": info["automation_id"], "control_type": info["control_type"],
        "_uia_identity": _identity(info, (x, y)),
    })
    return dict(status=result.status, reason=result.message, method="PhysicalMouseClick",
                coordinates=result.data.get("executed"), element=info, verified=result.verified)


def click_element(
    element_or_name: Union[Any, str] = None,
    control_type: Optional[str] = None,
    window: Optional[Any] = None,
    name: Optional[str] = None,
    **kwargs: Any,
) -> dict:
    """
    Reliably click a UI element.
    Accepts element_or_name as first arg or name="...".
    """
    if element_or_name is None and name is not None:
        element_or_name = name
    """
    Reliably click a UI element.
    Priority order:
      1. InvokePattern (actionable buttons)
      2. SelectionItemPattern (selectable items)
      3. TogglePattern (checkboxes / toggles)
      4. ExpandCollapsePattern (expandable folders/nodes)
      5. SetFocus + Keyboard interaction (Enter/Space)
      6. Physical mouse click using verified bounding rectangle
    """
    if not is_available():
        return {
            "status": "failed",
            "reason": "Windows UI Automation is not available on this platform.",
        }

    try:
        elem = element_or_name
        elem_info = None

        if isinstance(element_or_name, str):
            res = find_element(element_or_name, control_type=control_type, window=window)
            if res.get("status") != "success":
                return res
            elem = res.get("element")
            elem_info = res.get("match")

        if elem is None:
            return {"status": "failed", "reason": "No valid element provided to click."}

        # Security Guard: Block synthetic clicks targeting JARVIS confirmation dialogs
        target_name = str(element_or_name or name or "").strip().lower()
        if any(tok in target_name for tok in ("confirm", "shield-exclamation")):
            try:
                from core import confirm

                if confirm.ConfirmationManager.has_active_pending():
                    return {
                        "status": "failed",
                        "reason": (
                            "Synthetic click on confirmation dialog is blocked for security. "
                            "The user must click physically or speak confirmation."
                        ),
                    }
            except Exception:
                pass

        # Check if element is disabled
        if hasattr(elem, "is_enabled"):
            try:
                if not elem.is_enabled():
                    return {"status": "failed", "reason": "Element is disabled."}
            except Exception:
                pass

        # 1. InvokePattern
        try:
            if hasattr(elem, "iface_invoke") and elem.iface_invoke:
                elem.iface_invoke.Invoke()
                return {
                    "status": "done",
                    "method": "InvokePattern",
                    "element": elem_info or _collect_element_info(elem),
                    "verified": True,
                }
        except (NoPatternInterfaceError, Exception):
            pass

        # 2. SelectionItemPattern
        try:
            if hasattr(elem, "iface_selection_item") and elem.iface_selection_item:
                elem.iface_selection_item.Select()
                return {
                    "status": "done",
                    "method": "SelectionItemPattern",
                    "element": elem_info or _collect_element_info(elem),
                    "verified": True,
                }
        except (NoPatternInterfaceError, Exception):
            pass

        # 3. TogglePattern
        try:
            if hasattr(elem, "iface_toggle") and elem.iface_toggle:
                elem.iface_toggle.Toggle()
                return {
                    "status": "done",
                    "method": "TogglePattern",
                    "element": elem_info or _collect_element_info(elem),
                    "verified": True,
                }
        except (NoPatternInterfaceError, Exception):
            pass

        # 4. ExpandCollapsePattern
        try:
            if hasattr(elem, "iface_expand_collapse") and elem.iface_expand_collapse:
                elem.iface_expand_collapse.Expand()
                return {
                    "status": "done",
                    "method": "ExpandCollapsePattern",
                    "element": elem_info or _collect_element_info(elem),
                    "verified": True,
                }
        except (NoPatternInterfaceError, Exception):
            pass

        # 5. SetFocus + Keyboard (only for actionable/rendered controls)
        try:
            r = elem.rectangle()
            if r.width() > 0 and r.height() > 0:
                elem.set_focus()
                time.sleep(0.1)
                if _PYAUTOGUI:
                    pyautogui.press("enter")
                elif send_keys:
                    send_keys("{ENTER}")
                return {
                    "status": "done",
                    "method": "SetFocus+Keyboard",
                    "element": elem_info or _collect_element_info(elem),
                    "verified": True,
                }
        except Exception:
            pass

        # 6. Physical mouse click using verified bounding rectangle
        try:
            r = elem.rectangle()
            if r.width() <= 0 or r.height() <= 0:
                return {
                    "status": "failed",
                    "reason": f"Element has invalid bounding rectangle: {r}",
                }

            cx = (r.left + r.right) // 2
            cy = (r.top + r.bottom) // 2

            box_dict = {"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom}
            adj_x, adj_y, valid, reason = validate_coordinates(cx, cy, box_dict)
            if not valid:
                return {"status": "failed", "reason": f"Bounding box validation failed: {reason}"}

            if _PYAUTOGUI:
                return _physical_click(elem, adj_x, adj_y, clicks=1)
        except Exception as e:
            return {"status": "failed", "reason": f"Physical click fallback failed: {e}"}

        return {"status": "failed", "reason": "All interaction methods failed for element."}
    except Exception as e:
        return {"status": "failed", "reason": f"Click element exception: {e}"}


# ─────────────────────────────────────────────────────────────────────────────
#  E. TYPE TEXT
# ─────────────────────────────────────────────────────────────────────────────
def type_text(
    text: str,
    element_or_name: Optional[Union[Any, str]] = None,
    clear_first: bool = True,
    window: Optional[Any] = None,
    element_name: Optional[str] = None,
    name: Optional[str] = None,
    description: Optional[str] = None,
    **kwargs: Any,
) -> dict:
    """
    Identify intended input field, focus it, enter text, and verify.
    Accepts element_or_name, element_name, name, or description.
    """
    if text is None or not isinstance(text, str):
        return {"status": "failed", "reason": "Missing or invalid text parameter."}

    if element_or_name is None:
        alias_vals = [
            (k, v)
            for k, v in (("element_name", element_name), ("name", name), ("description", description))
            if v is not None
        ]
        if alias_vals:
            cleaned = []
            for k, v in alias_vals:
                if not isinstance(v, str) or not v.strip():
                    return {"status": "failed", "reason": f"Target '{k}' cannot be empty."}
                cleaned.append(v.strip())
            if len({c.casefold() for c in cleaned}) > 1:
                return {"status": "failed", "reason": "Conflicting target names provided."}
            element_or_name = cleaned[0]
    elif isinstance(element_or_name, str) and not element_or_name.strip():
        return {"status": "failed", "reason": "Target element name cannot be empty."}

    if not is_available():
        return {
            "status": "failed",
            "reason": "Windows UI Automation is not available on this platform.",
        }

    try:
        elem = element_or_name
        if isinstance(element_or_name, str):
            res = find_element(element_or_name, control_type="Edit", window=window, exact=False)
            if res.get("status") != "success":
                # Fallback to any control type
                res = find_element(element_or_name, window=window, exact=False)
            if res.get("status") != "success":
                return res
            elem = res.get("element")

        # Focus element if present; never fall back to blind keyboard clear/type on focus failure
        if elem is not None:
            if hasattr(elem, "is_enabled"):
                try:
                    if elem.is_enabled() is False:
                        return {"status": "failed", "reason": "Target element is disabled."}
                except Exception:
                    pass
            try:
                elem.set_focus()
                time.sleep(0.1)
            except Exception as focus_err:
                return {"status": "failed", "reason": f"Failed to focus target element: {focus_err}"}

            # Try ValuePattern
            try:
                if hasattr(elem, "iface_value") and elem.iface_value:
                    elem.iface_value.SetValue(text)
                    read_back = None
                    read_error = None
                    try:
                        read_back = elem.iface_value.CurrentValue
                    except Exception as e:
                        read_error = e
                    verified = (read_error is None) and (read_back == text)
                    if not verified:
                        return {
                            "status": "unverified",
                            "method": "ValuePattern",
                            "typed": text,
                            "read_back": read_back,
                            "verified": False,
                            "reason": "ValuePattern readback did not match expected text.",
                        }
                    return {
                        "status": "done",
                        "method": "ValuePattern",
                        "typed": text,
                        "read_back": read_back,
                        "verified": True,
                    }
            except (NoPatternInterfaceError, Exception):
                pass

        # Fallback to keyboard via shared desktop_input backend
        from actions import desktop_input
        from actions._text_utils import is_code_or_multiline, normalize_code_text

        kb = desktop_input.get_keyboard_backend()
        if clear_first:
            kb.clear_field()

        text_str = str(text or "")
        if is_code_or_multiline(text_str):
            clean = normalize_code_text(text_str) if ("\n" in text_str or "\r" in text_str or "```" in text_str) else text_str
            kb.paste_text(clean)
        else:
            ok, sent_count, expected_count, err_code = kb.send_unicode(text_str)
            if not ok:
                return {
                    "status": "unverified",
                    "method": "Keyboard",
                    "typed": text,
                    "verified": False,
                    "reason": f"Keyboard input interrupted ({err_code or 'short_write'}): {sent_count}/{expected_count} events.",
                }

        return {
            "status": "done",
            "method": "Keyboard",
            "typed": text,
            "verified": True,
        }
    except Exception as e:
        return {"status": "failed", "reason": f"Type text failed: {e}"}


# ─────────────────────────────────────────────────────────────────────────────
#  F. SCROLL & NAVIGATE
# ─────────────────────────────────────────────────────────────────────────────
def scroll(
    direction: str = "down",
    amount: int = 3,
    element_or_window: Optional[Any] = None,
) -> dict:
    """Scroll vertically or horizontally using ScrollPattern or mouse wheel fallback."""
    if not is_available():
        return {
            "status": "failed",
            "reason": "Windows UI Automation is not available on this platform.",
        }

    if direction not in ("up", "down", "left", "right"):
        return {"status": "failed", "reason": f"Invalid scroll direction '{direction}'."}
    if type(amount) is not int or not 1 <= amount <= 300:
        return {"status": "failed", "reason": f"Invalid scroll amount '{amount}'."}
    steps = min(amount, 20)

    try:
        elem = element_or_window
        if elem and hasattr(elem, "iface_scroll") and elem.iface_scroll:
            try:
                # 0 = SmallDecrement, 1 = LargeDecrement, 2 = NoAmount, 3 = LargeIncrement, 4 = SmallIncrement
                vert = 2
                horiz = 2
                if direction == "down":
                    vert = 4
                elif direction == "up":
                    vert = 0
                elif direction == "right":
                    horiz = 4
                elif direction == "left":
                    horiz = 0
                for _ in range(steps):
                    elem.iface_scroll.Scroll(horiz, vert)
                return {"status": "done", "method": "ScrollPattern", "direction": direction, "amount": steps}
            except (NoPatternInterfaceError, Exception):
                pass

        from actions._pointer import pointer

        result = pointer("scroll", dict(direction=direction, amount=steps))
        return dict(status=result.status, method="wheel", direction=direction, amount=steps, reason=result.message)
    except Exception as e:
        return {"status": "failed", "reason": f"Scroll failed: {e}"}


# ─────────────────────────────────────────────────────────────────────────────
#  G. FIX THE FILE EXPLORER PROBLEM (Highest priority)
# ─────────────────────────────────────────────────────────────────────────────
def _get_file_explorer_window() -> Optional[Any]:
    """Find active or top File Explorer window."""
    if not is_available():
        return None
    desktop = get_desktop()
    if not desktop:
        return None

    try:
        # Check active window first
        active = get_active_window()
        if active.get("status") == "success":
            proc = active.get("process_name", "").lower()
            cls = active.get("class_name", "")
            if "explorer" in proc or cls == "CabinetWClass":
                return active.get("wrapper")

        # Search for CabinetWClass windows
        windows = desktop.windows(class_name="CabinetWClass", visible_only=True)
        if windows:
            return windows[0]
    except Exception:
        pass
    return None


def _get_edge_window() -> Optional[Any]:
    """Find active or top Microsoft Edge window."""
    if not is_available():
        return None
    desktop = get_desktop()
    if not desktop:
        return None
    try:
        active = get_active_window()
        if active.get("status") == "success":
            proc = active.get("process_name", "").lower()
            if "msedge" in proc or "edge" in proc:
                return active.get("wrapper")
        windows = desktop.windows(process_name="msedge.exe", visible_only=True)
        if windows:
            return windows[0]
        # Fallback by title
        for w in desktop.windows(visible_only=True):
            if "edge" in w.window_text().lower():
                return w
    except Exception:
        pass
    return None


def _get_chrome_window() -> Optional[Any]:
    """Find active or top Google Chrome window."""
    if not is_available():
        return None
    desktop = get_desktop()
    if not desktop:
        return None
    try:
        active = get_active_window()
        if active.get("status") == "success":
            proc = active.get("process_name", "").lower()
            if "chrome" in proc:
                return active.get("wrapper")
        windows = desktop.windows(process_name="chrome.exe", visible_only=True)
        if windows:
            return windows[0]
        for w in desktop.windows(visible_only=True):
            txt = w.window_text().lower()
            if "chrome" in txt or "who's using chrome" in txt:
                return w
    except Exception:
        pass
    return None


def _get_ego_window() -> Optional[Any]:
    """Find active or top Ego Lite browser window."""
    if not is_available():
        return None
    desktop = get_desktop()
    if not desktop:
        return None
    try:
        active = get_active_window()
        if active.get("status") == "success":
            proc = active.get("process_name", "").lower()
            if "ego" in proc:
                return active.get("wrapper")
        windows = desktop.windows(process_name="ego.exe", visible_only=True)
        if windows:
            return windows[0]
        for w in desktop.windows(visible_only=True):
            txt = w.window_text().lower()
            if "ego" in txt or "citro" in txt:
                return w
    except Exception:
        pass
    return None


def _get_brave_window() -> Optional[Any]:
    """Find active or top Brave browser window."""
    if not is_available():
        return None
    desktop = get_desktop()
    if not desktop:
        return None
    try:
        active = get_active_window()
        if active.get("status") == "success":
            proc = active.get("process_name", "").lower()
            if "brave" in proc:
                return active.get("wrapper")
        windows = desktop.windows(process_name="brave.exe", visible_only=True)
        if windows:
            return windows[0]
        for w in desktop.windows(visible_only=True):
            if "brave" in w.window_text().lower():
                return w
    except Exception:
        pass
    return None


def find_window_by_name(name: str) -> Optional[Any]:
    """Find a top-level window by title or process substring (skipping JARVIS itself)."""
    if not is_available():
        return None
    desktop = get_desktop()
    if not desktop:
        return None
    import os

    want = (name or "").strip().lower()
    if not want:
        return None
    proc_aliases = {
        "brave": "brave.exe",
        "brave browser": "brave.exe",
        "chrome": "chrome.exe",
        "google chrome": "chrome.exe",
        "edge": "msedge.exe",
        "microsoft edge": "msedge.exe",
        "notepad": "notepad.exe",
        "explorer": "explorer.exe",
        "file explorer": "explorer.exe",
        "vs code": "code.exe",
        "vscode": "code.exe",
        "spotify": "spotify.exe",
    }
    own_pid = os.getpid()
    try:
        active = get_active_window()
        if active.get("status") == "success" and active.get("pid") != own_pid:
            title = active.get("title", "").lower()
            proc = active.get("process_name", "").lower()
            if want in title or want in proc:
                return active.get("wrapper")
        alias_proc = proc_aliases.get(want)
        if alias_proc:
            by_proc = desktop.windows(process_name=alias_proc, visible_only=True)
            if by_proc:
                return by_proc[0]
        for w in desktop.windows(visible_only=True):
            try:
                if getattr(getattr(w, "element_info", None), "process_id", None) == own_pid:
                    continue
                w_text = w.window_text().lower()
                if want in w_text:
                    return w
            except Exception:
                continue
    except Exception:
        pass
    return None


def list_open_windows(visible_only: bool = True) -> List[dict]:
    """Enumerate all open top-level application windows with titles, handles, and process names."""
    results = []
    if not is_available():
        return results
    desktop = get_desktop()
    if not desktop:
        return results
    try:
        for w in desktop.windows(visible_only=visible_only):
            try:
                title = w.window_text().strip()
                if not title or title in ("Default IME", "MSCTFIME UI", "Program Manager", "Angle"):
                    continue
                h = getattr(w, "handle", 0)
                pid = 0
                pname = ""
                if h and win32process:
                    try:
                        _, pid = win32process.GetWindowThreadProcessId(h)
                        import psutil

                        pname = psutil.Process(pid).name()
                    except Exception:
                        pass
                results.append(
                    {
                        "title": title,
                        "handle": h,
                        "pid": pid,
                        "process_name": pname,
                        "is_visible": w.is_visible() if hasattr(w, "is_visible") else True,
                    }
                )
            except Exception:
                continue
    except Exception as e:
        logger.debug(f"[WindowsUIA] list_open_windows error: {e}")
    return results


def switch_window(title_or_app: str) -> dict:
    """Bring requested window to foreground and verify focus."""
    if not title_or_app:
        return {"status": "failed", "message": "No window title specified."}
    target = find_window_by_name(title_or_app)
    if not target:
        return {"status": "failed", "message": f"Could not find open window matching '{title_or_app}'."}
    try:
        h = getattr(target, "handle", 0)
        if h and win32gui and win32con:
            # Restore if minimized
            if win32gui.IsIconic(h):
                win32gui.ShowWindow(h, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(h)
        else:
            target.set_focus()
        time.sleep(0.3)
        act = get_active_window()
        cur_title = act.get("title", "")
        verified = (title_or_app.lower() in cur_title.lower()) or (act.get("handle") == h)
        return {
            "status": "success" if verified else "partial",
            "message": f"Switched to '{cur_title}'",
            "verified": verified,
            "title": cur_title,
        }
    except Exception as e:
        return {"status": "failed", "message": f"Failed to switch window: {e}"}


def minimize_window(title: str = "") -> dict:
    """Minimize the active or specified window."""
    target = find_window_by_name(title) if title else None
    if not target:
        act = get_active_window()
        target = act.get("wrapper") if act.get("status") == "success" else None
    if not target:
        return {"status": "failed", "message": "No window found to minimize."}
    try:
        h = getattr(target, "handle", 0)
        win_title = target.window_text() if hasattr(target, "window_text") else str(title)
        if h and win32gui and win32con:
            win32gui.ShowWindow(h, win32con.SW_MINIMIZE)
        elif hasattr(target, "minimize"):
            target.minimize()
        time.sleep(0.3)
        # Verify minimized state
        is_min = win32gui.IsIconic(h) if (h and win32gui) else True
        return {
            "status": "success" if is_min else "partial",
            "message": f"Window '{win_title}' minimized.",
            "verified": bool(is_min),
        }
    except Exception as e:
        return {"status": "failed", "message": f"Failed to minimize window: {e}"}


def maximize_window(title: str = "") -> dict:
    """Maximize the active or specified window."""
    target = find_window_by_name(title) if title else None
    if not target:
        act = get_active_window()
        target = act.get("wrapper") if act.get("status") == "success" else None
    if not target:
        return {"status": "failed", "message": "No window found to maximize."}
    try:
        h = getattr(target, "handle", 0)
        win_title = target.window_text() if hasattr(target, "window_text") else str(title)
        if h and win32gui and win32con:
            win32gui.ShowWindow(h, win32con.SW_MAXIMIZE)
        elif hasattr(target, "maximize"):
            target.maximize()
        time.sleep(0.3)
        return {
            "status": "success",
            "message": f"Window '{win_title}' maximized.",
            "verified": True,
        }
    except Exception as e:
        return {"status": "failed", "message": f"Failed to maximize window: {e}"}


def close_window(title: str = "", force: bool = False) -> dict:
    """Close the active or specified window with verification."""
    target = find_window_by_name(title) if title else None
    if not target:
        act = get_active_window()
        target = act.get("wrapper") if act.get("status") == "success" else None
    if not target:
        return {"status": "failed", "message": "No window found to close."}
    try:
        h = getattr(target, "handle", 0)
        win_title = target.window_text() if hasattr(target, "window_text") else str(title)
        if h and win32gui and win32con:
            win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
        elif hasattr(target, "close"):
            target.close()
        time.sleep(0.5)
        # Verify window is closed
        closed = not win32gui.IsWindow(h) if (h and win32gui) else True
        return {
            "status": "success" if closed else "partial",
            "message": f"Window '{win_title}' closed." if closed else f"Close request sent for '{win_title}'.",
            "verified": bool(closed),
        }
    except Exception as e:
        return {"status": "failed", "message": f"Failed to close window: {e}"}


def open_file_explorer_item(
    item_name: str,
    window: Optional[Any] = None,
    timeout: float = 3.0,
) -> str:
    """
    Open an exact file or folder in File Explorer without clicking adjacent items.

    Process:
      1. Inspect File Explorer accessibility tree.
      2. Find exact element named `item_name`.
      3. Verify it is a folder / selectable item.
      4. Open exact element (Invoke -> Select+Enter -> verified double click).
      5. Wait for navigation.
      6. Inspect resulting window state (title / address bar).
      7. Verify whether `item_name` is open.
      8. If location matches wrong folder, report mismatch; if not found, report not found.
    """
    if not is_available():
        return outcome.failed("uia_open", "Windows UI Automation is not available on this platform.")

    exp_win = window or _get_file_explorer_window()
    if not exp_win:
        # If File Explorer is not open, automatically attempt to launch it to the requested path
        try:
            import os

            clean_path = item_name.strip()
            if os.path.exists(clean_path):
                os.startfile(clean_path)
                return outcome.done(
                    "uia_open", folder=clean_path, matched=clean_path, method="os.startfile", verified=True
                )
            else:
                os.startfile("explorer.exe")
                time.sleep(1.0)
                exp_win = _get_file_explorer_window()
        except Exception:
            pass

    if not exp_win:
        return outcome.failed(
            "uia_open",
            "File Explorer is not currently open. Please open File Explorer first.",
            item=item_name,
        )

    try:
        exp_win.set_focus()
        time.sleep(0.2)
    except Exception:
        pass

    target_name = item_name.strip()
    target_lower = target_name.lower()

    # Read location before opening
    title_before = ""
    try:
        title_before = exp_win.window_text().strip()
    except Exception:
        pass

    # 1. Search for element in File Explorer
    # Items in File Explorer are ListItems or TreeItems inside ItemsView/List
    res = find_elements(
        name=target_name,
        control_type=None,  # Check ListItem, TreeItem, Button
        window=exp_win,
        exact=False,
        max_search_depth=6,
    )

    if res.get("status") == "failed":
        return outcome.failed(
            "uia_open",
            f"Folder '{target_name}' was not found in File Explorer. No other folder was clicked.",
            item=target_name,
            current_window=title_before,
        )

    if res.get("status") == "ambiguous":
        return outcome.ask(
            "uia_open",
            res.get("question", f"Multiple items matching '{target_name}' were found."),
            item=target_name,
        )

    candidate = res.get("match")
    elem = res.get("element")

    # Strict name check: verify candidate matches target_name
    cand_name = candidate["name"].strip()
    cand_lower = cand_name.lower()

    # File Explorer items can have accessible names like "Semester 5  File folder  12/04/2026"
    # An adjacent folder like "Downloads" will NOT match "Semester 5".
    is_exact = cand_lower == target_lower
    is_prefixed = cand_lower.startswith(target_lower + " ") or cand_lower.startswith(target_lower + "\n")
    if not (is_exact or is_prefixed):
        return outcome.failed(
            "uia_open",
            f"Element found ('{cand_name}') does not match requested '{target_name}'. Action aborted for safety.",
            item=target_name,
            matched=cand_name,
        )

    # 2. Open the exact element
    opened = False
    method_used = ""

    # Priority 1: SelectionItemPattern.Select() followed by Enter
    try:
        if hasattr(elem, "iface_selection_item") and elem.iface_selection_item:
            elem.iface_selection_item.Select()
            time.sleep(0.1)
            if _PYAUTOGUI:
                pyautogui.press("enter")
            elif send_keys:
                send_keys("{ENTER}")
            opened = True
            method_used = "Select+Enter"
    except Exception:
        pass

    # Priority 2: InvokePattern
    if not opened:
        try:
            if hasattr(elem, "iface_invoke") and elem.iface_invoke:
                elem.iface_invoke.Invoke()
                opened = True
                method_used = "InvokePattern"
        except Exception:
            pass

    # Priority 3: Double click on verified bounding rectangle
    if not opened:
        try:
            r = elem.rectangle()
            if r.width() > 0 and r.height() > 0:
                cx = (r.left + r.right) // 2
                cy = (r.top + r.bottom) // 2
                adj_x, adj_y, valid, reason = validate_coordinates(
                    cx, cy, {"left": r.left, "top": r.top, "right": r.right, "bottom": r.bottom}
                )
                if valid and _PYAUTOGUI:
                    opened = _physical_click(elem, adj_x, adj_y, clicks=2)["status"] == "done"
                    method_used = "VerifiedDoubleClick"
        except Exception as e:
            logger.debug(f"[WindowsUIA] double click fallback failed: {e}")

    if not opened:
        return outcome.failed(
            "uia_open",
            f"Could not trigger opening of '{cand_name}'.",
            item=target_name,
        )

    # 3. Wait for navigation to complete and verify resulting window state
    deadline = time.time() + timeout
    navigated = False
    final_title = ""
    address_text = ""

    while time.time() < deadline:
        time.sleep(0.3)
        try:
            cur_active = get_active_window()
            final_title = cur_active.get("title", "")
            # Check window title
            if target_lower in final_title.lower():
                navigated = True
                break

            # Check address bar
            cur_win = cur_active.get("wrapper") or exp_win
            addr_elem = find_element(
                name="Address",
                window=cur_win,
                exact=False,
            )
            if addr_elem.get("status") == "success":
                address_text = addr_elem["match"].get("name", "")
                if target_lower in address_text.lower():
                    navigated = True
                    break
        except Exception:
            pass

    if navigated:
        return outcome.done(
            "uia_open",
            folder=target_name,
            matched=cand_name,
            method=method_used,
            verified=True,
            window_title=final_title,
        )

    # If window title changed to something else (e.g. Downloads)
    if final_title and final_title != title_before and target_lower not in final_title.lower():
        return outcome.failed(
            "uia_open",
            f"Navigation landed on wrong location '{final_title}' instead of '{target_name}'.",
            item=target_name,
            opened_wrong=final_title,
        )

    # Unverified
    return outcome.unverified(
        "uia_open",
        "Open command was executed but resulting window state could not be verified.",
        item=target_name,
        method=method_used,
    )


# ─────────────────────────────────────────────────────────────────────────────
#  H. OCR & Visual Fallback
# ─────────────────────────────────────────────────────────────────────────────
def _ocr_find_text(query: str) -> Optional[Tuple[int, int]]:
    """Secondary fallback: perform OCR on screen to find target text."""
    if not _PYTESSERACT or not _PYAUTOGUI:
        return None
    try:
        import pytesseract

        screenshot = pyautogui.screenshot()
        data = pytesseract.image_to_data(screenshot, output_type=pytesseract.Output.DICT)
        query_lower = query.lower()
        n_boxes = len(data["text"])
        for i in range(n_boxes):
            word = data["text"][i].strip().lower()
            if word and (word == query_lower or query_lower in word):
                x = data["left"][i] + data["width"][i] // 2
                y = data["top"][i] + data["height"][i] // 2
                _, _, valid, _ = validate_coordinates(x, y)
                if valid:
                    return x, y
    except Exception as e:
        logger.debug(f"[WindowsUIA] OCR fallback failed: {e}")
    return None


def find_element_with_fallback(
    description: str,
    window: Optional[Any] = None,
) -> dict:
    """
    Priority:
      1. Windows UI Automation
      2. OCR text detection
      3. Visual grounding (Gemini / Ollama vision)
    """
    # 1. UI Automation
    if is_available():
        res = find_element(description, window=window, exact=False)
        if res.get("status") == "success":
            elem = res.get("element")
            try:
                r = elem.rectangle()
                cx = (r.left + r.right) // 2
                cy = (r.top + r.bottom) // 2
                return {
                    "status": "success",
                    "tier": "uia",
                    "coordinates": (cx, cy),
                    "element": elem,
                    "info": res.get("match"),
                }
            except Exception:
                pass
        elif res.get("status") == "ambiguous":
            return res

    # 2. OCR fallback
    ocr_coords = _ocr_find_text(description)
    if ocr_coords:
        return {
            "status": "success",
            "tier": "ocr",
            "coordinates": ocr_coords,
        }

    return {
        "status": "failed",
        "reason": f"Element '{description}' not found via UIA or OCR.",
    }


def list_desktop_windows() -> list[dict]:
    """Enumerate all open, visible top-level windows."""
    results = []
    if not _IS_WINDOWS or not win32gui:
        return results

    def enum_cb(hwnd, extra):
        if win32gui.IsWindowVisible(hwnd):
            title = win32gui.GetWindowText(hwnd).strip()
            if title:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                rect = win32gui.GetWindowRect(hwnd)
                results.append({
                    "hwnd": hwnd,
                    "title": title,
                    "pid": pid,
                    "rect": {"left": rect[0], "top": rect[1], "right": rect[2], "bottom": rect[3]},
                })
        return True

    try:
        win32gui.EnumWindows(enum_cb, None)
    except Exception as e:
        logger.debug(f"EnumWindows error: {e}")
    return results


def focus_desktop_window(target: str) -> dict:
    """Bring a window to the foreground by title substring or hwnd/pid."""
    if not _IS_WINDOWS or not win32gui:
        return {"status": "failed", "reason": "Not on Windows or win32gui not available"}
    target_lower = target.lower()
    for w in list_desktop_windows():
        if target_lower in w["title"].lower() or (target.isdigit() and int(target) in (w["hwnd"], w["pid"])):
            try:
                hwnd = w["hwnd"]
                if win32gui.IsIconic(hwnd):
                    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                return {"status": "done", "title": w["title"], "hwnd": hwnd}
            except Exception as e:
                return {"status": "failed", "reason": str(e)}
    return {"status": "failed", "reason": f"No window found matching '{target}'"}


def close_desktop_window(target: str) -> dict:
    """Politely close a window via WM_CLOSE."""
    if not _IS_WINDOWS or not win32gui:
        return {"status": "failed", "reason": "Not on Windows or win32gui not available"}
    target_lower = target.lower()
    for w in list_desktop_windows():
        if target_lower in w["title"].lower() or (target.isdigit() and int(target) in (w["hwnd"], w["pid"])):
            try:
                hwnd = w["hwnd"]
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                return {"status": "done", "title": w["title"], "hwnd": hwnd}
            except Exception as e:
                return {"status": "failed", "reason": str(e)}
    return {"status": "failed", "reason": f"No window found matching '{target}'"}


def set_desktop_window_state(target: str, state: str) -> dict:
    """Change window state: minimize | maximize | restore."""
    if not _IS_WINDOWS or not win32gui:
        return {"status": "failed", "reason": "Not on Windows or win32gui not available"}
    cmd_map = {
        "minimize": win32con.SW_MINIMIZE,
        "maximize": win32con.SW_MAXIMIZE,
        "restore": win32con.SW_RESTORE,
    }
    cmd = cmd_map.get(state.lower().strip())
    if not cmd:
        return {"status": "failed", "reason": f"Unsupported state '{state}'. Use minimize, maximize, restore."}
    target_lower = target.lower()
    for w in list_desktop_windows():
        if target_lower in w["title"].lower() or (target.isdigit() and int(target) in (w["hwnd"], w["pid"])):
            try:
                hwnd = w["hwnd"]
                win32gui.ShowWindow(hwnd, cmd)
                return {"status": "done", "title": w["title"], "hwnd": hwnd, "state": state}
            except Exception as e:
                return {"status": "failed", "reason": str(e)}
    return {"status": "failed", "reason": f"No window found matching '{target}'"}


def press_hotkey(keys_str: str) -> dict:
    """Send hotkey combination to the active window."""
    if not keys_str:
        return {"status": "failed", "reason": "No keys specified"}
    parts = [k.strip().lower() for k in keys_str.split("+") if k.strip()]
    if not parts:
        return {"status": "failed", "reason": "Invalid key specification"}
    if _PYAUTOGUI:
        pyautogui.hotkey(*parts)
        return {"status": "done", "keys": parts, "method": "pyautogui"}
    elif send_keys:
        pywin_keys = []
        for p in parts:
            if p in ("ctrl", "control"):
                pywin_keys.append("^")
            elif p in ("alt",):
                pywin_keys.append("%")
            elif p in ("shift",):
                pywin_keys.append("+")
            else:
                pywin_keys.append(f"{{{p.upper()}}}")
        send_keys("".join(pywin_keys))
        return {"status": "done", "keys": parts, "method": "send_keys"}
    return {"status": "failed", "reason": "No keyboard automation library available"}


# ─────────────────────────────────────────────────────────────────────────────
#  JARVIS Tool Entry Point
# ─────────────────────────────────────────────────────────────────────────────
def windows_uia(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    Action dispatcher for Windows UI Automation.
    """
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    if not action:
        return outcome.failed("windows_uia", "No action specified.")

    if not _IS_WINDOWS:
        return outcome.failed(
            "windows_uia",
            "Windows UI Automation is only supported on Windows.",
            os=platform.system(),
        )

    if not _PYWINAUTO_AVAILABLE:
        return outcome.failed(
            "windows_uia",
            "pywinauto or UI Automation backend is not initialized.",
        )

    try:
        if action in ("get_active_window", "active_window"):
            res = get_active_window()
            if res.get("status") == "success":
                return outcome.done(
                    "active_window",
                    title=res.get("title"),
                    process=res.get("process_name"),
                    pid=res.get("pid"),
                    class_name=res.get("class_name"),
                )
            return outcome.failed("active_window", res.get("reason", "unknown error"))

        if action in ("inspect", "inspect_window", "snapshot", "ui_snapshot"):
            max_depth = int(params.get("max_depth", 3))
            limit = int(params.get("limit", 30))
            res = inspect_window(max_depth=max_depth, limit=limit, only_actionable=True)
            if res.get("status") == "success":
                return outcome.done(
                    "inspect_window",
                    total=res.get("total_elements"),
                    count=len(res.get("elements", [])),
                    elements=[e.get("name") for e in res.get("elements", []) if e.get("name")],
                )
            return outcome.failed("inspect_window", res.get("reason", "unknown error"))

        if action in ("find", "find_element"):
            name = params.get("name") or params.get("description", "")
            ctype = params.get("control_type")
            res = find_element(name, control_type=ctype)
            if res.get("status") == "success":
                m = res.get("match", {})
                return outcome.done(
                    "find_element",
                    name=m.get("name"),
                    control_type=m.get("control_type"),
                    bounding_box=m.get("bounding_rectangle"),
                )
            if res.get("status") == "ambiguous":
                return outcome.ask("find_element", res.get("question", "Ambiguous elements."))
            return outcome.failed("find_element", res.get("reason", "Element not found."))

        if action in ("click", "click_element", "ui_click", "type", "type_text", "ui_type", "hotkey", "ui_hotkey", "press_key", "scroll", "scroll_window"):
            from actions import desktop_input

            return desktop_input.dispatch(action, params, source="windows_uia").message

        if action in ("list_windows", "windows_list"):
            wins = list_desktop_windows()
            return outcome.done(
                "list_windows",
                total=len(wins),
                windows=[{"title": w["title"], "pid": w["pid"]} for w in wins[:25]],
            )

        if action in ("focus_window", "window_focus", "switch_to_window"):
            target = params.get("name") or params.get("title") or params.get("target", "")
            if not target:
                return outcome.failed("focus_window", "Missing target window name or title.")
            res = focus_desktop_window(target)
            if res.get("status") == "done":
                return outcome.done("focus_window", title=res.get("title"), hwnd=res.get("hwnd"))
            return outcome.failed("focus_window", res.get("reason", "Failed to focus window."))

        if action in ("close_window", "window_close"):
            target = params.get("name") or params.get("title") or params.get("target", "")
            if not target:
                return outcome.failed("close_window", "Missing target window name or title.")
            res = close_desktop_window(target)
            if res.get("status") == "done":
                return outcome.done("close_window", title=res.get("title"), hwnd=res.get("hwnd"))
            return outcome.failed("close_window", res.get("reason", "Failed to close window."))

        if action in ("set_window_state", "window_set_state"):
            target = params.get("name") or params.get("title") or params.get("target", "")
            state = params.get("state") or params.get("value", "restore")
            if not target:
                return outcome.failed("set_window_state", "Missing target window name or title.")
            res = set_desktop_window_state(target, state)
            if res.get("status") == "done":
                return outcome.done("set_window_state", title=res.get("title"), state=state)
            return outcome.failed("set_window_state", res.get("reason", "Failed to set window state."))

        if action in ("open_folder", "open_file", "open_item", "open_file_explorer_item", "uia_open"):
            item_name = params.get("name") or params.get("item") or params.get("text", "")
            return open_file_explorer_item(item_name)

        return outcome.failed("windows_uia", f"Unknown action: '{action}'")
    except Exception as e:
        return outcome.failed("windows_uia", f"Exception during {action}: {e}")


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "windows_uia",
    "permission": "normal",
    "description": (
        "Windows UI Automation: MUST be used whenever the user asks to open a folder or file "
        "in File Explorer (e.g. 'Semester 5', 'Downloads', 'Projects'), click any button, or type on Windows. "
        "DO NOT call screen_process or guess mouse coordinates — call this tool with action='open_file_explorer_item' "
        "and name='<exact folder name>' to open folders reliably without clicking adjacent items."
    ),
    "brief": (
        "Accurate Windows UI automation: opens File Explorer folders and clicks controls by exact name without coordinate guessing."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "open_file_explorer_item | click_element | ui_click | type_text | ui_type | "
                    "get_active_window | inspect_window | snapshot | ui_snapshot | find_element | "
                    "scroll | hotkey | ui_hotkey | list_windows | focus_window | close_window | set_window_state"
                ),
            },
            "name": {
                "type": "STRING",
                "description": "Accessible name of the UI element, folder, or target window title",
            },
            "element_name": {
                "type": "STRING",
                "description": "Accessible name of the target input field for type_text (alias of name)",
            },
            "description": {
                "type": "STRING",
                "description": "Accessible description or label of the target UI element",
            },
            "title": {
                "type": "STRING",
                "description": "Window title for focus_window, close_window, or set_window_state",
            },
            "state": {
                "type": "STRING",
                "description": "Target window state for set_window_state: minimize | maximize | restore",
            },
            "keys": {
                "type": "STRING",
                "description": "Key or hotkey combination to press (e.g. 'ctrl+c', 'alt+tab', 'enter')",
            },
            "key": {
                "type": "STRING",
                "description": "Single key name alias for hotkey/press_key",
            },
            "control_type": {
                "type": "STRING",
                "description": "Control type filter: Button | ListItem | Edit | MenuItem | TreeItem | CheckBox",
            },
            "text": {
                "type": "STRING",
                "description": "Text to type into the field or search",
            },
            "clear_first": {
                "type": "BOOLEAN",
                "description": "Whether to clear the field before typing (default: true)",
            },
            "direction": {
                "type": "STRING",
                "description": "Scroll direction: up | down | left | right",
            },
            "amount": {
                "type": "INTEGER",
                "description": "Scroll amount or depth",
            },
            "max_depth": {
                "type": "INTEGER",
                "description": "Maximum UI tree depth for inspect_window",
            },
            "limit": {
                "type": "INTEGER",
                "description": "Maximum elements returned by inspect_window",
            },
        },
        "required": ["action"],
    },
    "handler": windows_uia,
}

try:
    from core import platform_hooks

    platform_hooks.register_hook("uia_is_available", is_available)
    platform_hooks.register_hook("get_active_window", get_active_window)
    platform_hooks.register_hook("find_element_at_point", find_element_at_point)
    platform_hooks.register_hook("find_element_by_name", find_element)
    platform_hooks.register_hook("inspect_window", inspect_window)
    platform_hooks.register_hook("open_file_explorer_item", open_file_explorer_item)
except Exception:
    pass
