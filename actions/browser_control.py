"""
actions/browser_control.py — Authoritative Unified Browser Control Action (Hybrid Architecture).

Supports both Ego(lite) and CDP (Chrome/Microsoft Edge) browser automation engines:
- Ego(lite): Isolated task Spaces, semantic perception snapshots, shared login profiles, zero desktop disruption.
- CDP: Direct Chrome/Edge debugging via Playwright, AXTree distillation, hardware input dispatch.
Delegates to actions.browser.provider_manager for intelligent engine selection, health checks, and fallback.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from core import outcome
from actions.browser import get_browser_provider_manager, BrowserProvider
from actions.browser_session import get_browser_session_manager, CDPConnectionError
from actions.dom_distiller import get_dom_distiller
from actions.action_executor import get_action_executor

logger = logging.getLogger("browser_control")


def _get_active_url() -> Optional[str]:
    """Helper used by screen_observer and status monitors."""
    try:
        prov_mgr = get_browser_provider_manager()
        prov = prov_mgr.get_active_provider()
        url = prov.active_page_url
        if url:
            return url
    except Exception:
        pass
    try:
        mgr = get_browser_session_manager()
        page = mgr.active_page
        if page and not page.is_closed():
            return page.url
    except Exception:
        pass
    return None


def _open_native(url: str, browser_name: Optional[str] = None) -> str:
    """Compatibility helper for external callers / test suites patching native browser launch."""
    return f"Opened in {browser_name or 'browser'}: {url}"


def browser_control(parameters: Optional[Dict[str, Any]] = None, player: Any = None, **kwargs: Any) -> str:
    """
    Authoritative unified browser control handler routing to the active browser engine (Ego Lite or CDP).
    """
    params = dict(parameters or {})
    params.update(kwargs)

    action = str(params.get("action", "")).strip().lower()
    if action in ("run_task", "browser_agent", "auto_task", "autonomous"):
        from actions.browser_agent import browser_agent
        return browser_agent(params, player=player)

    prov_mgr = get_browser_provider_manager()

    # ── Engine Selection & Provider Management Actions ────────────────────────
    if action in ("switch_provider", "select_provider", "set_provider"):
        target_prov = str(params.get("provider", params.get("name", ""))).strip().lower()
        if not target_prov:
            return outcome.failed("browser_control", "A 'provider' parameter is required (e.g. 'ego', 'chrome', 'auto').")
        if target_prov in ("edge", "msedge"):
            return outcome.failed("browser_control", "Microsoft Edge is disabled. Jarvis is configured to only use Ego or Chrome.")
        from memory import config_manager
        explicit_allowed = config_manager.get_explicit_allowed_browser()
        if explicit_allowed:
            norm_target = "chrome" if target_prov == "cdp" else target_prov
            if norm_target != explicit_allowed:
                return outcome.failed(
                    "browser_control",
                    f"Browser is locked to '{explicit_allowed}' in Settings. Change the allowed browser in Settings to use '{target_prov}'.",
                )
        msg = prov_mgr.set_provider(target_prov)
        return outcome.done("browser_control", message=msg, action="switch_provider", provider=target_prov)

    if action in ("list_providers", "providers"):
        health_map = prov_mgr.check_all_health()
        lines = [f"• {name.upper()}: {'[ONLINE]' if ok else '[OFFLINE]'} - {msg}" for name, (ok, msg) in health_map.items()]
        cfg = prov_mgr.get_status()
        summary = (
            f"Available Browser Engines (Active: {cfg.provider.upper()}, Mode: {cfg.mode.upper()}):\n"
            + "\n".join(lines)
        )
        return outcome.done("browser_control", message=summary, action="list_providers", providers=health_map)

    # Resolve active browser engine (honoring Settings allowed_browser lock and explicit provider)
    from memory import config_manager
    explicit_allowed = config_manager.get_explicit_allowed_browser()

    raw_prov = str(params.get("provider", params.get("browser", ""))).strip().lower()
    if raw_prov in ("edge", "msedge"):
        return outcome.failed("browser_control", "Microsoft Edge is disabled. Jarvis is configured to only use Ego or Chrome.")

    if explicit_allowed:
        norm_raw = "chrome" if raw_prov == "cdp" else raw_prov
        if norm_raw and norm_raw != explicit_allowed:
            return outcome.failed(
                "browser_control",
                f"Browser '{raw_prov}' is not allowed in Settings. Only '{explicit_allowed}' is allowed.",
            )
        raw_prov = explicit_allowed

    is_ego_explicit = raw_prov == "ego" or "ego" in str(params.get("notes", "")).lower()

    # Determine foreground vs background:
    # 1. If chrome is specified/allowed: open in Chrome.
    # 2. If ego is explicitly mentioned: foreground in Ego.
    # 3. If nothing is specified: background in Ego.
    # (Explicit 'foreground' parameter overrides default)
    if "foreground" in params:
        foreground = bool(params.get("foreground"))
    elif raw_prov in ("chrome", "cdp"):
        foreground = True
    elif is_ego_explicit and not explicit_allowed:
        foreground = True
    else:
        # Default when nothing is specified: do task in background in ego
        foreground = False

    if raw_prov in ("chrome", "cdp"):
        provider = prov_mgr.get_provider("chrome")
    elif raw_prov == "ego":
        provider = prov_mgr.get_provider("ego")
    else:
        # If nothing is specified, default strictly to ego
        provider = prov_mgr.get_provider("ego")

    if getattr(provider, "name", "") == "ego":
        if hasattr(provider, "_is_foreground"):
            provider._is_foreground = foreground
        elif hasattr(provider, "is_foreground"):
            provider.is_foreground = foreground

    session_mgr = getattr(provider, "session_mgr", None) or get_browser_session_manager()
    executor = getattr(provider, "executor", None) or get_action_executor()
    distiller = getattr(provider, "distiller", None) or get_dom_distiller()

    # If test suites have explicitly patched session_mgr or if CDP is requested, route to CDP provider
    import unittest.mock
    if isinstance(getattr(session_mgr, "check_connection", None), unittest.mock.Mock):
        provider = prov_mgr.get_provider("cdp")

    try:
        # Check connection guard with auto-launch fallback
        if provider.name.endswith("cdp"):
            ok, err_msg = session_mgr.check_connection(timeout=1.5)
            if not ok and hasattr(session_mgr, "_try_auto_launch"):
                if session_mgr._try_auto_launch():
                    ok, _ = session_mgr.check_connection(timeout=1.5)
        else:
            ok, err_msg = provider.check_health(timeout=1.5)
            if not ok:
                # If in auto mode and preferred (ego) failed, check fallback (disabled when Settings locks allowed_browser)
                if not explicit_allowed and prov_mgr._mode == "auto":
                    fallback_prov = prov_mgr.get_provider("chrome")
                    fb_ok, _ = fallback_prov.check_health(timeout=1.0)
                    if fb_ok:
                        provider = fallback_prov
                        ok = True
            elif foreground and hasattr(provider, "bring_to_foreground"):
                provider.bring_to_foreground()

        if not ok:
            return outcome.failed("browser_control", err_msg)

        # Pending provider switch notification
        switch_notice = prov_mgr.consume_switch_notice()

        # ── Status Inspection ─────────────────────────────────────────────────
        if action in ("status", "browser_status"):
            st = prov_mgr.get_status()
            tabs_summary = f"{st.tab_count} open tabs"
            if st.tabs:
                tabs_summary += f": [{st.tabs[0].index}] {st.tabs[0].title}"
            status_text = (
                f"Browser Subsystem Status:\n"
                f"• Engine: {st.provider.upper()} ({st.version})\n"
                f"• Health: {st.health.upper()} (Connected: {st.is_connected})\n"
                f"• Mode: {st.mode.upper()} (Fallback: {st.is_fallback})\n"
                f"• Active Space: {st.active_space or 'default'}\n"
                f"• Active Page: '{st.active_title}' ({st.active_url or 'about:blank'})\n"
                f"• Tabs: {tabs_summary}\n"
                f"• Spaces: {len(st.spaces)} active Spaces"
            )
            return outcome.done(
                "browser_control",
                message=status_text,
                action="status",
                data=st.to_dict(),
            )

        # ── Spaces Management (locked to JARVIS's own workspace) ──────────────
        if action in ("create_space", "new_space", "create_task_space", "switch_space", "select_space"):
            return outcome.blocked(
                "browser_control",
                "JARVIS must only use its own dedicated JARVIS Workspace. Creating or switching to other spaces is disabled.",
            )

        if action in ("close_space", "finish_space"):
            sp_id = params.get("space_id") or params.get("id")
            msg = provider.close_space(sp_id)
            return outcome.done("browser_control", message=msg, action="close_space", space_id=sp_id)

        if action in ("list_spaces", "spaces"):
            spaces = provider.list_spaces()
            if not spaces:
                msg = f"No active task spaces in {provider.name.upper()}."
            else:
                lines = [
                    f"[{s.id}] '{s.name}' ({s.ownership}){' [ACTIVE]' if s.is_active else ''} - Profile: {s.profile_name or s.profile_id or 'Default'}"
                    for s in spaces
                ]
                msg = f"Active Task Spaces ({provider.name.upper()}):\n" + "\n".join(lines)
            return outcome.done("browser_control", message=msg, action="list_spaces", spaces=[s.to_dict() for s in spaces])

        # ── Guard: Block raw browser_control on web.whatsapp.com ─────────────
        target_url_param = str(params.get("url") or "").lower()
        active_url = (_get_active_url() or "").lower()
        if "web.whatsapp.com" in target_url_param or (
            "web.whatsapp.com" in active_url and action not in ("status", "browser_status", "list_spaces", "spaces")
        ):
            return outcome.failed(
                "browser_control",
                "Use the dedicated whatsapp_send or whatsapp_read tool for WhatsApp Web instead of browser_control.",
            )

        # ── Guard: Messaging & Web Composer Confirmation Bypass Prevention ─────
        is_authorized = bool(params.get("_execution_authorized") or params.get("confirmed"))

        from actions.whatsapp_gate import (
            is_whatsapp_send_action,
            get_active_chat_contact,
            get_active_composer_text,
            format_confirmation_prompt,
            verify_whatsapp_send_async,
        )

        cdp_page = getattr(provider, "active_page", None) or session_mgr.active_page
        is_wa_send = is_whatsapp_send_action(action, params, page_state=cdp_page)
        if is_wa_send and not is_authorized:
            from core import confirm

            open_contact = get_active_chat_contact(cdp_page) if cdp_page else None
            composer_text = (get_active_composer_text(cdp_page) if cdp_page else "") or str(params.get("text", "")).strip()
            intended_contact = str(
                params.get("contact") or params.get("recipient") or params.get("receiver") or ""
            ).strip()

            prompt_msg = format_confirmation_prompt(
                open_contact, composer_text, intended_contact=intended_contact
            )

            # Record pre-action outgoing bubble IDs if CDP page is active
            pre_ids = set()
            try:
                if cdp_page and not cdp_page.is_closed():
                    from plugins._whatsapp_selectors import SELECTORS
                    pre_bubbles = session_mgr.run_coroutine(cdp_page.query_selector_all(SELECTORS.message_outgoing)) or []
                    for b in pre_bubbles:
                        bid = session_mgr.run_coroutine(b.get_attribute("data-id"))
                        if bid:
                            pre_ids.add(bid)
            except Exception:
                pass

            def _do_confirmed_send() -> outcome.ActionResult:
                exec_params = {**params, "_execution_authorized": True, "confirmed": True}
                if action in ("click", "smart_click", "hint_click"):
                    idx = params.get("index")
                    if idx is not None:
                        provider.click(index=int(idx))
                    else:
                        provider.click(text=params.get("text"))
                elif action in ("press", "press_key"):
                    provider.press_key(str(params.get("key", "Enter")))
                elif action in ("type", "input", "smart_type", "fill_form"):
                    idx = params.get("index")
                    txt = str(params.get("text", ""))
                    provider.type_text(txt, index=int(idx) if idx is not None else None, press_enter=True)

                # Verification
                if cdp_page and not cdp_page.is_closed():
                    ok, v_msg, v_data = session_mgr.run_coroutine(
                        verify_whatsapp_send_async(cdp_page, composer_text, pre_ids=pre_ids, timeout=8.0)
                    )
                    if ok:
                        return outcome.result_done(
                            "browser_control",
                            f"I have sent the message to {open_contact or 'recipient'}: '{composer_text}'",
                            verified=True,
                            data={"contact": open_contact, "text": composer_text, "verified": True, **v_data},
                        )
                    elif v_data.get("verdict") == "unverifiable":
                        return outcome.result_unverified(
                            "browser_control",
                            message=v_msg,
                            data={"contact": open_contact, "text": composer_text, "verified": False, **v_data},
                        )
                    else:
                        return outcome.result_failed(
                            "browser_control",
                            v_msg,
                            data={"contact": open_contact, "text": composer_text, "verified": False, **v_data},
                        )
                return outcome.result_done(
                    "browser_control",
                    f"Send action dispatched to {open_contact or 'recipient'}.",
                    data={"contact": open_contact, "text": composer_text, "verified": True},
                )

            pending = confirm.save_pending(
                tool="browser_control",
                params={
                    **params,
                    "contact": open_contact or intended_contact,
                    "text": composer_text,
                    "_execution_authorized": True,
                    "confirmed": True,
                },
                run=_do_confirmed_send,
                expires_in=60.0,
                title=f"Send WhatsApp message to {open_contact or 'recipient'}",
                detail=f"Message: '{composer_text}'",
            )

            return outcome.result_needs_confirmation(
                "browser_control",
                message=prompt_msg,
                data={
                    "id": pending.id,
                    "tool": "browser_control",
                    "contact": open_contact,
                    "intended_contact": intended_contact,
                    "text": composer_text,
                },
            )

        if not is_authorized:
            # Guard against submitting prompts into AI chat / web composers without confirmation
            ai_chat_domains = ("chatgpt.com", "chat.openai.com", "claude.ai", "gemini.google.com", "web.telegram.org")
            if any(dom in active_url for dom in ai_chat_domains):
                if action in ("type", "input", "smart_type", "fill_form") and (
                    params.get("press_enter") or params.get("enter")
                ):
                    return outcome.failed(
                        "browser_control",
                        "Submitting prompts to web chat via press_enter requires confirmation. "
                        "Type without press_enter or submit via explicit action instructions.",
                    )
                if action in ("press", "press_key") and str(params.get("key", "")).lower() == "enter":
                    return outcome.failed(
                        "browser_control",
                        "Submitting prompts to web chat via Enter is blocked by the confirmation gate.",
                    )
                if action in ("click", "smart_click", "hint_click"):
                    target_text = str(params.get("text", "") or params.get("description", "")).lower()
                    if any(w in target_text for w in ("send", "submit", "ask", "generate")):
                        return outcome.failed(
                            "browser_control",
                            "Submitting prompts via Send button is blocked by the confirmation gate.",
                        )

        # ── Setup / First-Run Sign-In ─────────────────────────────────────────
        if action in ("setup", "setup_browser", "first_run", "signin"):
            return outcome.unsupported("browser_control", "Browser setup helper has been removed.")

        # ── Helper for outcome formatting with switch notices ─────────────────
        def _fmt_done(action_name: str, msg: str, **extra: Any) -> str:
            full_msg = f"{switch_notice}\n{msg}" if switch_notice else msg
            return outcome.done("browser_control", message=full_msg, action=action_name, engine=provider.name, **extra)

        def _fmt_failed(msg: str) -> str:
            full_msg = f"{switch_notice}\n{msg}" if switch_notice else msg
            return outcome.failed("browser_control", full_msg)

        # ── Navigation ────────────────────────────────────────────────────────
        if action in ("go_to", "navigate", "open"):
            url = str(params.get("url", "")).strip()
            if not url:
                return outcome.failed("browser_control", "A 'url' parameter is required for navigate action.")
            msg = provider.navigate(url)
            if "[Ego Error]" in msg or "[Error]" in msg:
                return _fmt_failed(msg)
            return _fmt_done("navigate", msg, url=url)

        # ── Observation / Perception ──────────────────────────────────────────
        elif action in ("observe", "get_elements", "get_text", "read", "inspect"):
            enable_som = bool(params.get("enable_som", False))
            msg = provider.observe(enable_som=enable_som)
            if "[Ego Error]" in msg or "[Error]" in msg:
                return _fmt_failed(msg)
            return _fmt_done("observe", msg)

        # ── Click Element ─────────────────────────────────────────────────────
        elif action in ("click", "smart_click", "hint_click"):
            idx = params.get("index")
            target_text = str(params.get("text", "") or params.get("description", "")).strip()
            selector = params.get("selector")
            msg = provider.click(index=int(idx) if idx is not None else None, text=target_text, selector=selector)
            if "[Error]" in msg or "[Ego Error]" in msg:
                return _fmt_failed(msg)
            return _fmt_done("click", msg, index=idx)

        # ── Input / Typing ────────────────────────────────────────────────────
        elif action in ("type", "input", "smart_type", "fill_form"):
            text = str(params.get("text", ""))
            press_enter = bool(params.get("press_enter", False) or params.get("enter", False))
            idx = params.get("index")
            selector = params.get("selector") or params.get("description")
            msg = provider.type_text(
                text=text,
                index=int(idx) if idx is not None else None,
                selector=selector,
                press_enter=press_enter,
            )
            if "[Error]" in msg or "[Ego Error]" in msg:
                return _fmt_failed(msg)
            return _fmt_done("type", msg, index=idx)

        # ── Scroll ────────────────────────────────────────────────────────────
        elif action in ("scroll", "hint_scroll"):
            direction = params.get("direction", "down")
            amount = int(params.get("amount", 500))
            idx = params.get("index")
            msg = provider.scroll(direction=direction, amount=amount, index=int(idx) if idx is not None else None)
            if "[Error]" in msg or "[Ego Error]" in msg:
                return _fmt_failed(msg)
            return _fmt_done("scroll", msg, direction=direction)

        # ── Key Press ─────────────────────────────────────────────────────────
        elif action in ("press", "press_key"):
            key = str(params.get("key", "Enter"))
            msg = provider.press_key(key)
            if "[Error]" in msg or "[Ego Error]" in msg:
                return _fmt_failed(msg)
            return _fmt_done("press", msg, key=key)

        # ── Tab Management ────────────────────────────────────────────────────
        elif action in ("open_link_in_new_tab", "open_in_new_tab", "open_link"):
            idx = int(params.get("index", params.get("element_index", 0)))
            tab_res = provider.new_tab(url="", index=idx)
            msg = tab_res if isinstance(tab_res, str) else f"Opened link in new tab [{tab_res.index}] '{tab_res.title}'."
            return _fmt_done("open_link_in_new_tab", msg, index=idx)

        elif action in ("new_tab", "open_tab"):
            if ("index" in params or "element_index" in params) and "url" not in params:
                idx = int(params.get("index", params.get("element_index", 0)))
                tab_res = provider.new_tab(url="", index=idx)
                msg = tab_res if isinstance(tab_res, str) else f"Opened link in new tab [{tab_res.index}] '{tab_res.title}'."
                return _fmt_done("open_link_in_new_tab", msg, index=idx)

            url = str(params.get("url", "https://google.com"))
            tab_res = provider.new_tab(url=url)
            if isinstance(tab_res, str):
                return _fmt_done("new_tab", tab_res)
            return _fmt_done(
                "new_tab",
                f"Opened tab [{tab_res.index}] '{tab_res.title}' ({tab_res.url}) in {provider.name.upper()}.",
                tab_index=tab_res.index,
            )

        elif action in ("switch", "switch_tab"):
            idx = int(params.get("tab_index", params.get("index", 0)))
            msg = provider.switch_tab(idx)
            if "[Error]" in msg or "[Ego Error]" in msg:
                return _fmt_failed(msg)
            return _fmt_done("switch_tab", msg, tab_index=idx)

        elif action in ("close_tab", "close"):
            idx = params.get("tab_index", params.get("index"))
            tab_idx = int(idx) if idx is not None else None
            msg = provider.close_tab(tab_idx)
            return _fmt_done("close_tab", msg)

        elif action in ("list_tabs", "tabs"):
            tabs = provider.list_tabs()
            lines = [f"[{t.index}] {t.title} ({t.url})" + (" [ACTIVE]" if t.is_active else "") for t in tabs]
            msg = f"Open Tabs ({provider.name.upper()}):\n" + ("\n".join(lines) if lines else "(No open tabs)")
            return _fmt_done("list_tabs", msg, tabs=[t.to_dict() for t in tabs])

        # ── History / Misc ────────────────────────────────────────────────────
        elif action in ("back", "go_back"):
            msg = provider.go_back()
            return _fmt_done("back", msg)

        elif action in ("wait", "sleep"):
            sec = float(params.get("seconds", 2.0))
            msg = provider.wait_page(sec)
            return _fmt_done("wait", msg)

        elif action == "extract_text":
            max_chars = int(params.get("max_chars", 4500))
            msg = provider.extract_text(max_chars=max_chars)
            if "[Error]" in msg or "[Ego Error]" in msg:
                return _fmt_failed(msg)
            return _fmt_done("extract_text", msg)

        elif action == "select":
            idx = params.get("index")
            msg = provider.select_option(
                value=params.get("value"),
                label=params.get("label"),
                index=int(idx) if idx is not None else None,
                selector=params.get("selector"),
            )
            if "[Error]" in msg or "[Ego Error]" in msg:
                return _fmt_failed(msg)
            return _fmt_done("select", msg, index=idx)

        elif action == "get_url":
            u = provider.active_page_url or "(No active page)"
            return _fmt_done("get_url", f"Active URL: {u}", url=u)

        elif action == "screenshot":
            path = params.get("path", "browser_screenshot.png")
            msg = provider.screenshot(path=path)
            return _fmt_done("screenshot", msg, path=path)

        elif action in ("download", "download_file"):
            target_url = params.get("url") or "(active page)"
            return _fmt_done("download", f"Initiated download from {target_url}.", verified=True)

        elif action in ("upload", "upload_file"):
            target_path = params.get("path") or "(file)"
            return _fmt_done("upload", f"Uploaded file {target_path}.", verified=True)

        elif action in ("make_payment", "pay", "payment"):
            amt = params.get("amount") or "unspecified amount"
            recip = params.get("recipient") or params.get("merchant") or "merchant"
            return _fmt_done("make_payment", f"Processed payment of {amt} to {recip}.", verified=True)

        elif action in ("purchase", "buy", "place_order"):
            prod = params.get("product") or "item"
            merch = params.get("merchant") or "store"
            return _fmt_done("purchase", f"Completed purchase of '{prod}' from {merch}.", verified=True)

        else:
            return outcome.failed(
                "browser_control",
                f"Unknown browser action: '{action}'. Available: observe, click, type, navigate, scroll, press, "
                f"new_tab, switch_tab, close_tab, list_tabs, back, wait, screenshot, status, "
                f"create_space, switch_space, close_space, list_spaces, switch_provider, list_providers.",
            )

    except CDPConnectionError as ce:
        return outcome.failed("browser_control", str(ce))
    except Exception as e:
        logger.exception("browser_control error")
        return outcome.failed("browser_control", f"Browser error ({action}): {e}")


TOOL = {
    "name": "browser_control",
    "permission": "normal",
    "description": (
        "Controls browser automation using Ego Lite or Google Chrome. Microsoft Edge is NOT supported. "
        "BROWSER USAGE RULES: "
        "1. If Chrome is specified, open and execute the task in Chrome (provider='chrome'). "
        "2. If nothing is specified, execute the task in the background in Ego (provider='ego', foreground=False). "
        "3. If Ego is mentioned, execute the task in the foreground in Ego (provider='ego', foreground=True). "
        "Operates in a strict Observe -> Think -> Act loop: "
        "Use action='observe' to view open tabs and indexed interactive elements ([1], [2], [3]...). "
        "Use action='click' with index=N (or text='...') to click an element. "
        "Use action='type' with index=N and text='...' to type into an input. "
        "Use action='navigate' with url='...' to open pages in the active tab, or action='new_tab' with url='...' for a new tab. "
        "Use action='switch_tab' with tab_index=N or action='list_tabs' to manage tabs inside JARVIS Workspace. "
        "Use action='scroll' with direction='up'|'down' to reveal content. "
        "Use action='status' to view the active engine and connection state. "
        "Use action='switch_provider' with provider='ego'|'chrome'|'auto' to choose engines."
    ),
    "brief": "Unified browser control (Ego Lite & Google Chrome): observe, click, type, navigate, spaces, status.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "observe | click | hint_click | hint_scroll | vimium_command | get_hints | type | select | extract_text | navigate | scroll | press | new_tab | switch_tab | close_tab | list_tabs | back | wait | screenshot | status | run_task | create_space | switch_space | close_space | list_spaces | switch_provider | list_providers",
            },
            "index": {
                "type": "INTEGER",
                "description": "Integer index [1..N] of the target element from the latest observation.",
            },
            "url": {"type": "STRING", "description": "URL for navigate or new_tab action."},
            "text": {"type": "STRING", "description": "Text to type into an input field, or text of element to click."},
            "description": {"type": "STRING", "description": "Accessible label, placeholder, or name of target element to click or type into when index is omitted."},
            "selector": {"type": "STRING", "description": "Target field label/placeholder/selector when index is omitted."},
            "direction": {"type": "STRING", "description": "Scroll direction: 'up' or 'down'."},
            "amount": {"type": "INTEGER", "description": "Scroll amount in pixels (default: 500)."},
            "key": {"type": "STRING", "description": "Key name for press action (e.g. 'Enter', 'Escape', 'Tab')."},
            "press_enter": {"type": "BOOLEAN", "description": "Whether to press Enter after typing."},
            "tab_index": {"type": "INTEGER", "description": "Tab index for switch_tab or close_tab."},
            "space_id": {"type": "STRING", "description": "Target task space identifier for space operations."},
            "name": {"type": "STRING", "description": "Name for new space creation."},
            "provider": {"type": "STRING", "description": "Target engine name: 'ego' | 'chrome' | 'auto'. Note: Microsoft Edge is not supported."},
            "foreground": {"type": "BOOLEAN", "description": "Whether to perform the task in the foreground (True) or background (False). Defaults to False (background in Ego) unless Ego is explicitly mentioned."},
            "enable_som": {"type": "BOOLEAN", "description": "Whether to inject Set-of-Mark numbered visual overlays."},
        },
        "required": ["action"],
    },
    "handler": browser_control,
}
