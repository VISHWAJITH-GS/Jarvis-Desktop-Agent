"""
actions/action_executor.py — Trusted CDP Action Execution & DOM Stabilization Engine.

Executes structured tool calls using hardware-level Chrome DevTools Protocol input events
(bypassing React/Angular event.isTrusted === false synthetic event blocks):
  - click_element: Scrolls into view, computes box model center, dispatches mouseMoved -> mousePressed -> mouseReleased
  - input_text: Focuses element, clears text, dispatches Input.insertText / Enter
  - scroll_page & scroll_element: Dispatches hardware mouseWheel events
  - press_key: Dispatches hardware key events
  - navigate_to, switch_tab, go_back, wait_page
  - observe_page: Extracts AXTree + DOM Snapshot and returns indexed element map

After every action:
  - Waits for network and DOM quiescence (~300-500ms settle debounce)
  - Strictly invalidates ephemeral index lookup table
  - Runs a fresh Perception extraction pass so the LLM always has current state.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Literal, Optional, Tuple

from actions.browser_session import get_browser_session_manager, BrowserSessionManager, CDPConnectionError
from actions.dom_distiller import get_dom_distiller, DOMDistiller
from core import outcome

logger = logging.getLogger("action_executor")


# Mapping common key names to CDP Windows Virtual Key Codes and key names
KEY_MAP = {
    "Enter": {"windowsVirtualKeyCode": 13, "code": "Enter", "key": "Enter", "text": "\r"},
    "Return": {"windowsVirtualKeyCode": 13, "code": "Enter", "key": "Enter", "text": "\r"},
    "Escape": {"windowsVirtualKeyCode": 27, "code": "Escape", "key": "Escape"},
    "Esc": {"windowsVirtualKeyCode": 27, "code": "Escape", "key": "Escape"},
    "Tab": {"windowsVirtualKeyCode": 9, "code": "Tab", "key": "Tab"},
    "Backspace": {"windowsVirtualKeyCode": 8, "code": "Backspace", "key": "Backspace"},
    "Space": {"windowsVirtualKeyCode": 32, "code": "Space", "key": " ", "text": " "},
    "ArrowDown": {"windowsVirtualKeyCode": 40, "code": "ArrowDown", "key": "ArrowDown"},
    "Down": {"windowsVirtualKeyCode": 40, "code": "ArrowDown", "key": "ArrowDown"},
    "ArrowUp": {"windowsVirtualKeyCode": 38, "code": "ArrowUp", "key": "ArrowUp"},
    "Up": {"windowsVirtualKeyCode": 38, "code": "ArrowUp", "key": "ArrowUp"},
    "ArrowLeft": {"windowsVirtualKeyCode": 37, "code": "ArrowLeft", "key": "ArrowLeft"},
    "Left": {"windowsVirtualKeyCode": 37, "code": "ArrowLeft", "key": "ArrowLeft"},
    "ArrowRight": {"windowsVirtualKeyCode": 39, "code": "ArrowRight", "key": "ArrowRight"},
    "Right": {"windowsVirtualKeyCode": 39, "code": "ArrowRight", "key": "ArrowRight"},
    "PageDown": {"windowsVirtualKeyCode": 34, "code": "PageDown", "key": "PageDown"},
    "PageUp": {"windowsVirtualKeyCode": 33, "code": "PageUp", "key": "PageUp"},
    "Delete": {"windowsVirtualKeyCode": 46, "code": "Delete", "key": "Delete"},
    "Home": {"windowsVirtualKeyCode": 36, "code": "Home", "key": "Home"},
    "End": {"windowsVirtualKeyCode": 35, "code": "End", "key": "End"},
}


class ActionExecutor:
    """
    Executes trusted browser actions via CDP and stabilizes the DOM.
    """

    def __init__(
        self, session_manager: Optional[BrowserSessionManager] = None, distiller: Optional[DOMDistiller] = None
    ):
        self.session_mgr = session_manager or get_browser_session_manager()
        self.distiller = distiller or get_dom_distiller()

    async def _stabilize_dom(self, page: Any, cdp_session: Any, delay: float = 0.4):
        """Wait for DOM and network quiescence."""
        await asyncio.sleep(delay)
        if page and not page.is_closed():
            try:
                # Allow any microtasks / pending DOM mutations to settle
                await page.evaluate(
                    "() => new Promise(resolve => requestAnimationFrame(() => setTimeout(resolve, 50)))"
                )
            except Exception:
                pass

    async def _post_action_refresh(self, page: Any, cdp_session: Any, delay: float = 0.0) -> Tuple[str, str]:
        """
        Stabilizes the DOM, invalidates the old index map, and generates fresh observation.
        Returns (summary_header, fresh_observation_text).
        """
        if delay > 0:
            await asyncio.sleep(delay)
        await self._stabilize_dom(page, cdp_session)
        self.distiller.invalidate_cache()
        title = await page.title() if (page and not page.is_closed()) else "(closed)"
        url = page.url if (page and not page.is_closed()) else ""
        header = f"Page: '{title}' ({url})"
        obs_text, _ = await self.distiller.distill_page(page, cdp_session)
        wrapped_obs = outcome.untrusted(url or "browser_page", obs_text)
        return header, wrapped_obs

    # ── Core Action Implementations ───────────────────────────────────────────

    async def click_element(self, index: int) -> str:
        """
        Clicks element by integer index using trusted CDP Input events.
        """
        elem = self.distiller.get_element_by_index(index)
        if not elem:
            return f"[Error] Element index [{index}] not found in latest observation. Call observe_page to refresh."

        page = self.session_mgr.active_page
        cdp = await self.session_mgr._get_cdp_session()
        await self.distiller.remove_som_overlay(page)

        # Resolve coordinates: try CDP BoxModel first, fallback to bounding box center
        x, y = elem.bounding_box.center
        if elem.backend_node_id and cdp:
            try:
                await cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": elem.backend_node_id})
                box_res = await cdp.send("DOM.getBoxModel", {"backendNodeId": elem.backend_node_id})
                border = box_res.get("model", {}).get("border")
                if border and len(border) >= 8:
                    x = (border[0] + border[2] + border[4] + border[6]) / 4.0
                    y = (border[1] + border[3] + border[5] + border[7]) / 4.0
            except Exception as e:
                logger.debug(f"CDP box model resolution fallback: {e}")

        # Dispatch real trusted hardware mouse events
        await cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        await cdp.send(
            "Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1}
        )
        await asyncio.sleep(0.05)
        await cdp.send(
            "Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1}
        )

        header, obs = await self._post_action_refresh(page, cdp)
        return f"Clicked [{index}] <{elem.role or elem.tag}> '{elem.aria_label or elem.text or elem.name}'.\n{header}\nUpdated Elements:\n{obs}"

    async def input_text(self, index: int, text: str, press_enter: bool = False) -> str:
        """
        Clicks/focuses element, clears existing text, and inserts new text via CDP Input.
        """
        elem = self.distiller.get_element_by_index(index)
        if not elem:
            return f"[Error] Element index [{index}] not found in latest observation. Call observe_page to refresh."

        page = self.session_mgr.active_page
        cdp = await self.session_mgr._get_cdp_session()
        await self.distiller.remove_som_overlay(page)

        x, y = elem.bounding_box.center
        if elem.backend_node_id and cdp:
            try:
                await cdp.send("DOM.scrollIntoViewIfNeeded", {"backendNodeId": elem.backend_node_id})
                box_res = await cdp.send("DOM.getBoxModel", {"backendNodeId": elem.backend_node_id})
                border = box_res.get("model", {}).get("border")
                if border and len(border) >= 8:
                    x = (border[0] + border[2] + border[4] + border[6]) / 4.0
                    y = (border[1] + border[3] + border[5] + border[7]) / 4.0
            except Exception:
                pass

        # 1. Click to focus (+ CDP DOM.focus fallback for contenteditable/SPA inputs)
        await cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        await cdp.send(
            "Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1}
        )
        await cdp.send(
            "Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1}
        )
        if elem.backend_node_id and cdp:
            try:
                await cdp.send("DOM.focus", {"backendNodeId": elem.backend_node_id})
            except Exception:
                pass
        await asyncio.sleep(0.05)

        # 2. Clear existing text (Ctrl+A -> Backspace)
        await cdp.send(
            "Input.dispatchKeyEvent",
            {
                "type": "rawKeyDown",
                "windowsVirtualKeyCode": 17,
                "code": "ControlLeft",
                "key": "Control",
                "modifiers": 2,
            },
        )
        await cdp.send(
            "Input.dispatchKeyEvent",
            {"type": "rawKeyDown", "windowsVirtualKeyCode": 65, "code": "KeyA", "key": "a", "modifiers": 2},
        )
        await cdp.send(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "windowsVirtualKeyCode": 65, "code": "KeyA", "key": "a", "modifiers": 0},
        )
        await cdp.send(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "windowsVirtualKeyCode": 17, "code": "ControlLeft", "key": "Control", "modifiers": 0},
        )
        await cdp.send(
            "Input.dispatchKeyEvent",
            {"type": "rawKeyDown", "windowsVirtualKeyCode": 8, "code": "Backspace", "key": "Backspace"},
        )
        await cdp.send(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "windowsVirtualKeyCode": 8, "code": "Backspace", "key": "Backspace"},
        )
        await asyncio.sleep(0.05)

        # 3. Insert text: for multiline/code use atomic clipboard paste (prevents editor auto-indent staircase)
        from actions._text_utils import is_code_or_multiline, normalize_code_text

        insert_val = normalize_code_text(text) if ("\n" in text or "\r" in text or "```" in text) else text
        pasted = False
        if is_code_or_multiline(text):
            try:
                import pyperclip

                prev_clip = None
                try:
                    prev_clip = pyperclip.paste()
                except Exception:
                    prev_clip = None
                pyperclip.copy(insert_val)
                await asyncio.sleep(0.05)
                await cdp.send(
                    "Input.dispatchKeyEvent",
                    {"type": "rawKeyDown", "windowsVirtualKeyCode": 17, "code": "ControlLeft", "key": "Control", "modifiers": 2},
                )
                await cdp.send(
                    "Input.dispatchKeyEvent",
                    {"type": "rawKeyDown", "windowsVirtualKeyCode": 86, "code": "KeyV", "key": "v", "modifiers": 2},
                )
                await cdp.send(
                    "Input.dispatchKeyEvent",
                    {"type": "keyUp", "windowsVirtualKeyCode": 86, "code": "KeyV", "key": "v", "modifiers": 0},
                )
                await cdp.send(
                    "Input.dispatchKeyEvent",
                    {"type": "keyUp", "windowsVirtualKeyCode": 17, "code": "ControlLeft", "key": "Control", "modifiers": 0},
                )
                await asyncio.sleep(0.08)
                if prev_clip is not None:
                    try:
                        pyperclip.copy(prev_clip)
                    except Exception:
                        pass
                pasted = True
            except Exception:
                pasted = False

        if not pasted:
            await cdp.send("Input.insertText", {"text": insert_val})

        # 4. Optional Enter key press
        if press_enter:
            await asyncio.sleep(0.05)
            await cdp.send(
                "Input.dispatchKeyEvent",
                {
                    "type": "rawKeyDown",
                    "windowsVirtualKeyCode": 13,
                    "code": "Enter",
                    "key": "Enter",
                    "text": "\r",
                    "unmodifiedText": "\r",
                },
            )
            await cdp.send(
                "Input.dispatchKeyEvent",
                {"type": "keyUp", "windowsVirtualKeyCode": 13, "code": "Enter", "key": "Enter"},
            )

        header, obs = await self._post_action_refresh(page, cdp)
        enter_str = " (pressed Enter)" if press_enter else ""
        return (
            f"Typed '{text}'{enter_str} into [{index}] <{elem.role or elem.tag}>.\n{header}\nUpdated Elements:\n{obs}"
        )

    async def scroll_page(self, direction: Literal["up", "down"] = "down", amount: int = 500) -> str:
        """
        Scrolls the active page up or down using hardware mouseWheel events.
        """
        cdp = await self.session_mgr._get_cdp_session()
        page = self.session_mgr.active_page
        await self.distiller.remove_som_overlay(page)

        cx, cy = 600.0, 400.0
        delta_y = float(amount if str(direction).lower() == "down" else -amount)

        await cdp.send(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel",
                "x": cx,
                "y": cy,
                "deltaX": 0.0,
                "deltaY": delta_y,
            },
        )

        header, obs = await self._post_action_refresh(page, cdp, delay=0.3)
        return f"Scrolled {direction} by {amount}px.\n{header}\nUpdated Elements:\n{obs}"

    async def scroll_element(self, index: int, direction: Literal["up", "down"] = "down") -> str:
        """
        Scrolls a specific container element (e.g. chat list in WhatsApp/Gmail) up or down.
        """
        elem = self.distiller.get_element_by_index(index)
        if not elem:
            return f"[Error] Element index [{index}] not found in latest observation."

        cdp = await self.session_mgr._get_cdp_session()
        page = self.session_mgr.active_page
        await self.distiller.remove_som_overlay(page)

        x, y = elem.bounding_box.center
        delta_y = 350.0 if str(direction).lower() == "down" else -350.0

        await cdp.send(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel",
                "x": x,
                "y": y,
                "deltaX": 0.0,
                "deltaY": delta_y,
            },
        )

        header, obs = await self._post_action_refresh(page, cdp, delay=0.3)
        return f"Scrolled element [{index}] {direction}.\n{header}\nUpdated Elements:\n{obs}"

    async def press_key(self, key: str) -> str:
        """
        Dispatches hardware key down and up events (e.g. Escape, Enter, Tab).
        """
        cdp = await self.session_mgr._get_cdp_session()
        page = self.session_mgr.active_page
        await self.distiller.remove_som_overlay(page)

        key_info = KEY_MAP.get(
            key,
            {
                "windowsVirtualKeyCode": 0,
                "code": key,
                "key": key,
            },
        )

        payload_down: Dict[str, Any] = {"type": "rawKeyDown", "key": key_info["key"]}
        if key_info.get("windowsVirtualKeyCode"):
            payload_down["windowsVirtualKeyCode"] = key_info["windowsVirtualKeyCode"]
        if key_info.get("code"):
            payload_down["code"] = key_info["code"]
        if key_info.get("text"):
            payload_down["text"] = key_info["text"]

        payload_up: Dict[str, Any] = {"type": "keyUp", "key": key_info["key"]}
        if key_info.get("windowsVirtualKeyCode"):
            payload_up["windowsVirtualKeyCode"] = key_info["windowsVirtualKeyCode"]
        if key_info.get("code"):
            payload_up["code"] = key_info["code"]

        await cdp.send("Input.dispatchKeyEvent", payload_down)
        await asyncio.sleep(0.05)
        await cdp.send("Input.dispatchKeyEvent", payload_up)

        header, obs = await self._post_action_refresh(page, cdp)
        return f"Pressed '{key}'.\n{header}\nUpdated Elements:\n{obs}"

    async def navigate_to(self, url: str) -> str:
        """
        Navigates active tab to a URL.
        """
        cdp = await self.session_mgr._get_cdp_session()
        page = self.session_mgr.active_page
        if not page or page.is_closed():
            page = await self.session_mgr._context.new_page()
            self.session_mgr._active_page = page
            cdp = await self.session_mgr._get_cdp_session()

        await self.distiller.remove_som_overlay(page)

        clean_url = url.strip()
        if "://" not in clean_url:
            clean_url = "https://" + clean_url

        await page.goto(clean_url, wait_until="domcontentloaded", timeout=30000)
        header, obs = await self._post_action_refresh(page, cdp, delay=0.6)
        return f"Navigated to {clean_url}.\n{header}\nUpdated Elements:\n{obs}"

    async def open_link_in_new_tab(self, index: int) -> str:
        """
        Resolves href from element (or its closest anchor) and opens it in a new tab.
        Reuses an existing tab if that origin/path is already open.
        """
        elem = self.distiller.get_element_by_index(index)
        if not elem:
            return f"[Error] Element index [{index}] not found in latest observation. Call observe_page to refresh."

        page = self.session_mgr.active_page
        href = getattr(elem, "href", "") or ""

        if not href and page:
            try:
                x, y = elem.bounding_box.center
                href = await page.evaluate(
                    """([x, y]) => {
                        const el = document.elementFromPoint(x, y);
                        if (!el) return '';
                        const a = el.closest('a') || el.querySelector('a');
                        return a ? (a.getAttribute('href') || a.href || '') : '';
                    }""",
                    [x, y],
                )
            except Exception as e:
                logger.debug(f"Failed to query href via DOM: {e}")

        if not href:
            return f"[Error] Element [{index}] <{elem.tag}> does not have an href attribute to open in a new tab."

        import urllib.parse
        base_url = page.url if page else ""
        target_url = urllib.parse.urljoin(base_url, href)

        tab_info = self.session_mgr.open_tab(target_url)
        return f"Opened link in tab [{tab_info.index}] '{tab_info.title}' ({tab_info.url})."

    async def switch_tab(self, tab_index: int) -> str:
        """
        Switches focus to an open Edge tab by index.
        """
        tab_info = await self.session_mgr._switch_tab(tab_index)
        page = self.session_mgr.active_page
        cdp = await self.session_mgr._get_cdp_session()
        header, obs = await self._post_action_refresh(page, cdp)
        return f"Switched to tab [{tab_index}] '{tab_info.title}' ({tab_info.url}).\n{header}\nUpdated Elements:\n{obs}"

    async def go_back(self) -> str:
        """
        Navigates back in browser history.
        """
        cdp = await self.session_mgr._get_cdp_session()
        page = self.session_mgr.active_page
        await self.distiller.remove_som_overlay(page)
        await page.go_back(wait_until="domcontentloaded", timeout=15000)
        header, obs = await self._post_action_refresh(page, cdp, delay=0.5)
        return f"Navigated back.\n{header}\nUpdated Elements:\n{obs}"

    async def wait_page(self, seconds: float = 2.0) -> str:
        """
        Waits for a given duration then updates the page observation.
        """
        cdp = await self.session_mgr._get_cdp_session()
        page = self.session_mgr.active_page
        await asyncio.sleep(min(seconds, 30.0))
        header, obs = await self._post_action_refresh(page, cdp, delay=0.1)
        return f"Waited {seconds}s.\n{header}\nUpdated Elements:\n{obs}"

    async def observe_page(self, enable_som: bool = False) -> str:
        """
        Extracts open tabs and visible indexed elements for the active page.
        """
        await self.session_mgr._ensure_attached()
        page = self.session_mgr.active_page
        cdp = await self.session_mgr._get_cdp_session()
        tabs = await self.session_mgr._list_tabs()
        tab_lines = [f"  [{t.index}] {t.title} ({t.url})" + (" [ACTIVE]" if t.is_active else "") for t in tabs]
        tabs_text = "Open Tabs:\n" + ("\n".join(tab_lines) if tab_lines else "  (No tabs open)")

        title = await page.title()
        url = page.url
        header = f"Active Tab: '{title}' ({url})"
        obs_text, _ = await self.distiller.distill_page(page, cdp, enable_som_overlay=enable_som)
        from core import outcome
        from core.permissions import set_untrusted_context

        set_untrusted_context(True)
        return outcome.untrusted("web", f"{tabs_text}\n\n{header}\nInteractive Elements in Viewport:\n{obs_text}")


_global_executor: Optional[ActionExecutor] = None


def get_action_executor() -> ActionExecutor:
    global _global_executor
    if _global_executor is None:
        _global_executor = ActionExecutor()
    return _global_executor


# ── Synchronous Tool Handlers for Tool Registry / Planner Loop ────────────────


def _get_ego_if_active(executor: Any = None):
    """Return EgoLiteProvider when Ego is the active browser engine (unless CDP is mocked in tests)."""
    try:
        import unittest.mock
        if executor is not None and (
            isinstance(executor, unittest.mock.Mock)
            or isinstance(getattr(executor, "session_mgr", None), unittest.mock.Mock)
            or isinstance(getattr(executor, "click_element", None), unittest.mock.Mock)
        ):
            return None

        from actions.browser import get_browser_provider_manager
        from memory import config_manager

        explicit_allowed = config_manager.get_explicit_allowed_browser()
        prov_mgr = get_browser_provider_manager()
        prov = prov_mgr.get_provider("ego") if explicit_allowed == "ego" else prov_mgr.get_active_provider()
        if getattr(prov, "name", "") == "ego":
            ok, _ = prov.check_health(timeout=1.5)
            if ok:
                return prov
    except Exception:
        pass
    return None


def tool_click_element(parameters: dict, **kwargs) -> str:
    executor = get_action_executor()
    idx_raw = parameters.get("index")
    idx = int(idx_raw) if idx_raw is not None else None
    text_arg = str(parameters.get("text", "") or parameters.get("description", "")).strip() or None
    is_auth = bool(parameters.get("_execution_authorized") or parameters.get("confirmed"))

    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        ego_url = (ego_prov.active_page_url or "").lower()
        if "web.whatsapp.com" in ego_url and not is_auth:
            from actions.whatsapp_gate import is_whatsapp_send_action
            if is_whatsapp_send_action("click_element", parameters):
                return "Use the dedicated whatsapp_send tool for WhatsApp Web instead of click_element."
        return ego_prov.click(index=idx, text=text_arg)

    if idx is None:
        idx = 0
    try:
        active_p = executor.session_mgr.active_page
        if active_p and not active_p.is_closed() and "web.whatsapp.com" in (active_p.url or "").lower() and not is_auth:
            from actions.whatsapp_gate import is_whatsapp_send_action, get_active_chat_contact, get_active_composer_text, format_confirmation_prompt
            if is_whatsapp_send_action("click_element", parameters, page_state=active_p):
                from core import confirm
                contact = get_active_chat_contact(active_p)
                txt = get_active_composer_text(active_p)
                prompt = format_confirmation_prompt(contact, txt)
                def _do_click():
                    return executor.session_mgr.run_coroutine(executor.click_element(idx))
                return confirm.request_action("click_element", parameters, "confirmation", f"Send message to {contact or 'chat'}", prompt, _do_click)

        return executor.session_mgr.run_coroutine(executor.click_element(idx))
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"click_element failed: {e}"


def tool_input_text(parameters: dict, **kwargs) -> str:
    executor = get_action_executor()
    idx_raw = parameters.get("index")
    idx = int(idx_raw) if idx_raw is not None else None
    text = str(parameters.get("text", ""))
    press_enter = bool(parameters.get("press_enter", False))
    selector = parameters.get("selector") or parameters.get("description")
    is_auth = bool(parameters.get("_execution_authorized") or parameters.get("confirmed"))

    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        ego_url = (ego_prov.active_page_url or "").lower()
        if "web.whatsapp.com" in ego_url and not is_auth:
            from actions.whatsapp_gate import is_whatsapp_send_action
            if is_whatsapp_send_action("input_text", parameters):
                return "Use the dedicated whatsapp_send tool for WhatsApp Web instead of input_text."
        return ego_prov.type_text(text=text, index=idx, selector=selector, press_enter=press_enter)

    if idx is None:
        idx = 0
    try:
        active_p = executor.session_mgr.active_page
        if active_p and not active_p.is_closed() and "web.whatsapp.com" in (active_p.url or "").lower() and not is_auth:
            from actions.whatsapp_gate import is_whatsapp_send_action, get_active_chat_contact, get_active_composer_text, format_confirmation_prompt
            if is_whatsapp_send_action("input_text", parameters, page_state=active_p):
                from core import confirm
                contact = get_active_chat_contact(active_p)
                txt = get_active_composer_text(active_p) or text
                prompt = format_confirmation_prompt(contact, txt)
                def _do_input():
                    return executor.session_mgr.run_coroutine(executor.input_text(idx, text, press_enter=press_enter))
                return confirm.request_action("input_text", parameters, "confirmation", f"Send message to {contact or 'chat'}", prompt, _do_input)

        return executor.session_mgr.run_coroutine(executor.input_text(idx, text, press_enter=press_enter))
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"input_text failed: {e}"


def tool_scroll_page(parameters: dict, **kwargs) -> str:
    executor = get_action_executor()
    direction = parameters.get("direction", "down")
    amount = int(parameters.get("amount", 500))
    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        return ego_prov.scroll(direction=direction, amount=amount)
    try:
        return executor.session_mgr.run_coroutine(executor.scroll_page(direction, amount=amount))
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"scroll_page failed: {e}"


def tool_scroll_element(parameters: dict, **kwargs) -> str:
    executor = get_action_executor()
    idx = int(parameters.get("index", 0))
    direction = parameters.get("direction", "down")
    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        return ego_prov.scroll(direction=direction, index=idx)
    try:
        return executor.session_mgr.run_coroutine(executor.scroll_element(idx, direction))
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"scroll_element failed: {e}"


def tool_press_key(parameters: dict, **kwargs) -> str:
    executor = get_action_executor()
    key = str(parameters.get("key", "Enter"))
    is_auth = bool(parameters.get("_execution_authorized") or parameters.get("confirmed"))

    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        ego_url = (ego_prov.active_page_url or "").lower()
        if "web.whatsapp.com" in ego_url and not is_auth:
            from actions.whatsapp_gate import is_whatsapp_send_action
            if is_whatsapp_send_action("press_key", parameters):
                return "Use the dedicated whatsapp_send tool for WhatsApp Web instead of press_key."
        return ego_prov.press_key(key)

    try:
        active_p = executor.session_mgr.active_page
        if active_p and not active_p.is_closed() and "web.whatsapp.com" in (active_p.url or "").lower() and not is_auth:
            from actions.whatsapp_gate import is_whatsapp_send_action, get_active_chat_contact, get_active_composer_text, format_confirmation_prompt
            if is_whatsapp_send_action("press_key", parameters, page_state=active_p):
                from core import confirm
                contact = get_active_chat_contact(active_p)
                txt = get_active_composer_text(active_p)
                prompt = format_confirmation_prompt(contact, txt)
                def _do_press():
                    return executor.session_mgr.run_coroutine(executor.press_key(key))
                return confirm.request_action("press_key", parameters, "confirmation", f"Send message to {contact or 'chat'}", prompt, _do_press)

        return executor.session_mgr.run_coroutine(executor.press_key(key))
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"press_key failed: {e}"


def tool_navigate_to(parameters: dict, **kwargs) -> str:
    executor = get_action_executor()
    url = str(parameters.get("url", ""))
    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        return ego_prov.navigate(url)
    try:
        return executor.session_mgr.run_coroutine(executor.navigate_to(url))
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"navigate_to failed: {e}"


def tool_switch_tab(parameters: dict, **kwargs) -> str:
    executor = get_action_executor()
    idx = int(parameters.get("tab_index", 0))
    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        return ego_prov.switch_tab(idx)
    try:
        return executor.session_mgr.run_coroutine(executor.switch_tab(idx))
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"switch_tab failed: {e}"


def tool_open_link_in_new_tab(parameters: dict, **kwargs) -> str:
    executor = get_action_executor()
    idx = int((parameters or {}).get("index", 0))
    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        res = ego_prov.new_tab(url="", index=idx)
        return res if isinstance(res, str) else f"Opened link in new tab [{res.index}] '{res.title}' ({res.url})."
    try:
        return executor.session_mgr.run_coroutine(executor.open_link_in_new_tab(idx))
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"open_link_in_new_tab failed: {e}"


def tool_go_back(parameters: dict = None, **kwargs) -> str:
    executor = get_action_executor()
    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        return ego_prov.go_back()
    try:
        return executor.session_mgr.run_coroutine(executor.go_back())
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"go_back failed: {e}"


def tool_wait(parameters: dict = None, **kwargs) -> str:
    executor = get_action_executor()
    sec = float((parameters or {}).get("seconds", 2.0))
    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        return ego_prov.wait_page(sec)
    try:
        return executor.session_mgr.run_coroutine(executor.wait_page(sec))
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"wait failed: {e}"


def tool_observe_page(parameters: dict = None, **kwargs) -> str:
    executor = get_action_executor()
    enable_som = bool((parameters or {}).get("enable_som", False))
    ego_prov = _get_ego_if_active(executor)
    if ego_prov is not None:
        return ego_prov.observe(enable_som=enable_som)
    try:
        return executor.session_mgr.run_coroutine(executor.observe_page(enable_som=enable_som))
    except CDPConnectionError as ce:
        return str(ce)
    except Exception as e:
        return f"observe_page failed: {e}"


# ── Atomic Tool Declarations for ActionRegistry ──────────────────────────────

TOOLS = [
    {
        "name": "observe_page",
        "description": "Perception tool: Inspects the active browser session (Ego or Chrome). Returns open tabs and indexed interactive elements ([1], [2], [3]...) currently visible in the active tab viewport.",
        "permission": "read_only",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "enable_som": {
                    "type": "BOOLEAN",
                    "description": "Whether to inject Set-of-Mark numbered visual overlays on interactive elements.",
                }
            },
            "required": [],
        },
        "handler": tool_observe_page,
    },
    {
        "name": "click_element",
        "description": "Clicks an interactive element by its integer index [1..N] in the active browser (Ego or Chrome).",
        "permission": "normal",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "index": {
                    "type": "INTEGER",
                    "description": "The [index] number of the element from the latest observation (e.g. 1, 2, 3).",
                }
            },
            "required": ["index"],
        },
        "handler": tool_click_element,
    },
    {
        "name": "input_text",
        "description": "Focuses an input field or contenteditable element by index, clears existing text, and types text in the active browser (Ego or Chrome).",
        "permission": "normal",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "index": {
                    "type": "INTEGER",
                    "description": "The [index] number of the input/textbox element to type into.",
                },
                "text": {"type": "STRING", "description": "The text to insert into the element."},
                "press_enter": {"type": "BOOLEAN", "description": "Whether to press Enter immediately after typing."},
            },
            "required": ["index", "text"],
        },
        "handler": tool_input_text,
    },
    {
        "name": "scroll_page",
        "description": "Scrolls the active webpage up or down by a given amount of pixels using hardware mouse wheel events.",
        "permission": "normal",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "direction": {"type": "STRING", "description": "Scroll direction: 'up' or 'down' (default: down)."},
                "amount": {"type": "INTEGER", "description": "Scroll distance in pixels (default: 500)."},
            },
            "required": ["direction"],
        },
        "handler": tool_scroll_page,
    },
    {
        "name": "scroll_element",
        "description": "Scrolls an inner scrollable container (e.g. chat list or conversation panel in WhatsApp, Gmail, or ChatGPT) by element index.",
        "permission": "normal",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "index": {"type": "INTEGER", "description": "The [index] number of the scrollable container element."},
                "direction": {"type": "STRING", "description": "Scroll direction: 'up' or 'down' (default: down)."},
            },
            "required": ["index"],
        },
        "handler": tool_scroll_element,
    },
    {
        "name": "press_key",
        "description": "Sends a hardware key press (e.g. 'Escape', 'Enter', 'Tab', 'ArrowDown', 'Backspace') to the active browser window.",
        "permission": "normal",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "key": {
                    "type": "STRING",
                    "description": "Key name: 'Enter', 'Escape', 'Tab', 'ArrowDown', 'ArrowUp', 'Backspace', 'Space'.",
                }
            },
            "required": ["key"],
        },
        "handler": tool_press_key,
    },
    {
        "name": "navigate_to",
        "description": "Navigates the active browser tab (Ego JARVIS Workspace or Chrome) to a new URL.",
        "permission": "normal",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "url": {
                    "type": "STRING",
                    "description": "The destination URL (e.g. 'https://mail.google.com', 'https://web.whatsapp.com').",
                }
            },
            "required": ["url"],
        },
        "handler": tool_navigate_to,
    },
    {
        "name": "switch_tab",
        "description": "Switches the active tab in the active browser (Ego or Chrome) to the given tab index [0..N].",
        "permission": "normal",
        "parameters": {
            "type": "OBJECT",
            "properties": {"tab_index": {"type": "INTEGER", "description": "Tab index from the open tabs list."}},
            "required": ["tab_index"],
        },
        "handler": tool_switch_tab,
    },
    {
        "name": "go_back",
        "description": "Navigates back to the previous page in history in the active tab.",
        "permission": "normal",
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
        "handler": tool_go_back,
    },
    {
        "name": "wait_page",
        "description": "Pauses execution for a specified number of seconds then returns a fresh page observation.",
        "permission": "normal",
        "parameters": {
            "type": "OBJECT",
            "properties": {"seconds": {"type": "NUMBER", "description": "Duration to wait in seconds (default: 2.0)."}},
            "required": [],
        },
        "handler": tool_wait,
    },
]
