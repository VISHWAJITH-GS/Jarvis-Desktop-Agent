"""Ego-space WhatsApp Web draft -> read-back -> confirm/revise -> send engine."""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from core import confirm, outcome
from memory import config_manager

logger = logging.getLogger("whatsapp_ego")

MAX_MESSAGE_LENGTH = 4096
RATE_LIMIT_WINDOW_S = 60.0
RATE_LIMIT_MAX_SENDS = 10

try:
    from rapidfuzz import fuzz as _rf_fuzz

    def _fuzzy_score(q: str, cand: str) -> float:
        ql, cl = (q or "").strip().lower(), (cand or "").strip().lower()
        if not ql or not cl:
            return 0.0
        if ql == cl:
            return 1.0
        if ql in cl or cl in ql:
            return 0.95
        return max(_rf_fuzz.ratio(ql, cl), _rf_fuzz.partial_ratio(ql, cl)) / 100.0
except ImportError:
    import difflib

    def _fuzzy_score(q: str, cand: str) -> float:
        ql, cl = (q or "").strip().lower(), (cand or "").strip().lower()
        if not ql or not cl:
            return 0.0
        if ql == cl:
            return 1.0
        if ql in cl or cl in ql:
            return 0.95
        return difflib.SequenceMatcher(None, ql, cl).ratio()


_send_timestamps: List[float] = []
_rate_lock = threading.Lock()


def _check_rate_limit() -> bool:
    now = time.monotonic()
    with _rate_lock:
        _send_timestamps[:] = [t for t in _send_timestamps if (now - t) < RATE_LIMIT_WINDOW_S]
        if len(_send_timestamps) >= RATE_LIMIT_MAX_SENDS:
            return False
        _send_timestamps.append(now)
        return True


def _resolve_alias(query: str) -> str:
    """Resolve contact alias from memory/config if available."""
    q = (query or "").strip()
    if not q:
        return q
    try:
        from memory.memory_manager import load_memory

        mem = load_memory() or {}
        aliases = mem.get("contact_aliases") or mem.get("contacts") or {}
        if isinstance(aliases, dict):
            for k, v in aliases.items():
                if str(k).strip().lower() == q.lower():
                    val = v.get("value") if isinstance(v, dict) else v
                    if isinstance(val, str) and val.strip():
                        return val.strip()
    except Exception:
        pass
    return q


def save_contact_alias(alias: str, contact_name: str) -> None:
    """Persist a confirmed contact alias in memory."""
    try:
        from memory.memory_manager import update_memory

        update_memory({"contact_aliases": {alias.strip().lower(): {"value": contact_name.strip()}}})
    except Exception:
        pass


def _is_focus_blocked() -> Optional[str]:
    try:
        from plugins._focus_mode import is_focus_mode_active, _read_state_file

        if not is_focus_mode_active():
            return None
        st = _read_state_file() or {}
        blocked = [str(d).lower() for d in (st.get("blocked_domains") or [])]
        if any("whatsapp" in d for d in blocked):
            return "WhatsApp is currently blocked by Focus Mode. Disable Focus Mode or remove WhatsApp from the blocklist first."
    except Exception:
        pass
    return None


def _notify_contact_watcher_outgoing(contact: str) -> None:
    """Prevent ContactWatcher from alerting on JARVIS's own outgoing message."""
    try:
        from core.watchers import WatcherManager

        wm = WatcherManager.get_instance()
        cw = getattr(wm, "contact_watcher", None)
        if cw is not None and hasattr(cw, "_seen_hashes"):
            import hashlib

            h = hashlib.sha256(f"outgoing:{contact}:{int(time.time() // 5)}".encode("utf-8")).hexdigest()[:16]
            with cw._lock:
                cw._seen_hashes[h] = time.time()
    except Exception:
        pass


def format_draft_readback(contact: str, text: str, is_group: bool = False) -> str:
    group_tag = " (group)" if is_group else ""
    return f"To {contact}{group_tag}: '{text}'. Say confirm to send, or tell me what to change."


class WhatsAppEgoFlow:
    """Orchestrates background WhatsApp Web drafting, revision, and verified sending in Ego."""

    def __init__(self, driver: Any = None, browser_mgr: Any = None) -> None:
        self._driver = driver
        self._browser_mgr = browser_mgr

    def _get_browser_mgr(self):
        if self._browser_mgr is not None:
            return self._browser_mgr
        from actions.browser import get_browser_provider_manager

        return get_browser_provider_manager()

    def ensure_whatsapp_session(self) -> Tuple[bool, str, float]:
        """Open/reuse web.whatsapp.com in JARVIS's Ego space in the background."""
        t0 = time.monotonic()
        blocked_reason = _is_focus_blocked()
        if blocked_reason:
            return False, blocked_reason, 0.0

        mgr = self._get_browser_mgr()
        res = mgr.open_url(
            "https://web.whatsapp.com",
            new_tab=True,
            reuse_if_open=True,
            foreground=False,
            purpose="whatsapp",
        )
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        if isinstance(res, str) and res.startswith("status=failed"):
            return False, config_manager.redact_secret(res), elapsed_ms
        return True, "ok", elapsed_ms

    def draft_and_park(
        self,
        contact_query: str,
        message_text: str,
        *,
        explicit_group: bool = False,
        player: Any = None,
        speak: Optional[Callable[[str], None]] = None,
        turn_id: Optional[str] = None,
    ) -> outcome.ActionResult:
        """Open WhatsApp in Ego space, resolve contact, verify header, type draft, and park PendingAction."""
        timings: Dict[str, float] = {}
        draft_id = f"wa_{uuid.uuid4().hex[:10]}"

        if not message_text or not message_text.strip():
            return outcome.result_failed("whatsapp_send", "Cannot send an empty message.")
        if len(message_text) > MAX_MESSAGE_LENGTH:
            return outcome.result_failed(
                "whatsapp_send",
                f"Message is too long ({len(message_text)} chars; max {MAX_MESSAGE_LENGTH}). Please shorten it.",
            )

        ok, msg, ensure_ms = self.ensure_whatsapp_session()
        timings["space_ensure_ms"] = ensure_ms
        if not ok:
            if "Focus Mode" in msg or "signed out" in msg.lower():
                return outcome.result_blocked("whatsapp_send", msg)
            return outcome.result_failed("whatsapp_send", msg)

        drv = self._driver
        if drv is None:
            from plugins import _whatsapp_web

            drv = _whatsapp_web.get_driver()

        # Check login / QR state
        if hasattr(drv, "check_login_state"):
            logged_in, login_reason = drv.check_login_state()
            if not logged_in:
                return outcome.result_blocked("whatsapp_send", login_reason)

        resolved_query = _resolve_alias(contact_query)
        t_search = time.monotonic()
        if hasattr(drv, "resolve_contact_candidates"):
            cands = drv.resolve_contact_candidates(resolved_query)
        else:
            cands = []
            if hasattr(drv, "resolve_contact"):
                r = drv.resolve_contact(resolved_query)
                if isinstance(r, outcome.ActionResult):
                    if not r.is_success():
                        return r
                    cands = [{"name": (r.data or {}).get("open_contact") or resolved_query, "score": 1.0, "is_group": False}]

        timings["search_ms"] = round((time.monotonic() - t_search) * 1000.0, 2)
        if not cands:
            return outcome.result_failed(
                "whatsapp_send",
                f"No WhatsApp contact found matching '{contact_query}'.",
            )

        # Ambiguity check: multiple plausible matches with close scores
        if len(cands) > 1:
            top_score = cands[0].get("score", 1.0)
            second_score = cands[1].get("score", 0.0)
            if abs(top_score - second_score) <= 0.12 and top_score < 0.99:
                names = ", ".join(c.get("name", "?") for c in cands[:3])
                return outcome.ActionResult.ask(
                    "whatsapp_send",
                    f"I found multiple matching contacts: {names}. Which one should I message?",
                    data={"ambiguous": True, "candidates": [c.get("name") for c in cands[:3]]},
                )

        chosen = cands[0]
        chosen_name = chosen.get("name") or resolved_query
        is_group = bool(chosen.get("is_group", False))

        # Verify header
        t_hdr = time.monotonic()
        header_title = chosen_name
        if hasattr(drv, "get_active_header"):
            header_title = drv.get_active_header() or ""
            if not header_title or _fuzzy_score(chosen_name, header_title) < 0.65:
                if hasattr(drv, "clear_composer"):
                    drv.clear_composer()
                return outcome.result_failed(
                    "whatsapp_send",
                    "Opened chat header did not match the intended contact. Aborted without typing.",
                )
        timings["verify_header_ms"] = round((time.monotonic() - t_hdr) * 1000.0, 2)

        # Group safety
        if is_group and not explicit_group and "group" not in contact_query.lower():
            logger.info("[WhatsAppEgo] draft_id=%s target is a group chat; flagging in read-back.", draft_id)

        # Type draft without sending, then read back from DOM
        t_draft = time.monotonic()
        if hasattr(drv, "type_draft_only"):
            typed_ok, typed_err = drv.type_draft_only(message_text)
            if not typed_ok:
                return outcome.result_failed("whatsapp_send", typed_err or "Failed to type draft.")
        elif hasattr(drv, "prepare_draft"):
            dr = drv.prepare_draft(chosen_name, message_text)
            if isinstance(dr, outcome.ActionResult) and not dr.is_success():
                return dr
        timings["draft_ms"] = round((time.monotonic() - t_draft) * 1000.0, 2)

        t_rb = time.monotonic()
        actual_text = message_text
        if hasattr(drv, "read_composer_text"):
            actual_text = drv.read_composer_text()
            if actual_text != message_text:
                # Retype once
                if hasattr(drv, "clear_composer"):
                    drv.clear_composer()
                if hasattr(drv, "type_draft_only"):
                    drv.type_draft_only(message_text)
                actual_text = drv.read_composer_text()
                if actual_text != message_text:
                    if hasattr(drv, "clear_composer"):
                        drv.clear_composer()
                    return outcome.result_failed(
                        "whatsapp_send",
                        "Compose box text did not match the intended draft after retry. Cleared compose box.",
                    )
        timings["read_back_ms"] = round((time.monotonic() - t_rb) * 1000.0, 2)

        readback_prompt = format_draft_readback(header_title or chosen_name, actual_text, is_group=is_group)

        def _clear_on_cancel():
            try:
                if hasattr(drv, "clear_composer"):
                    drv.clear_composer()
            except Exception:
                pass

        def _execute_confirmed_send() -> outcome.ActionResult:
            # Pre-send recheck: header + compose box must still match
            if hasattr(drv, "get_active_header"):
                cur_hdr = drv.get_active_header() or ""
                if _fuzzy_score(header_title, cur_hdr) < 0.65:
                    return outcome.result_failed(
                        "whatsapp_send",
                        "Active chat changed before sending. Message was NOT sent.",
                    )
            if hasattr(drv, "read_composer_text"):
                cur_txt = drv.read_composer_text()
                if cur_txt != actual_text:
                    return outcome.result_failed(
                        "whatsapp_send",
                        "Compose box text changed before sending. Message was NOT sent.",
                    )

            if not _check_rate_limit():
                return outcome.result_failed(
                    "whatsapp_send",
                    "WhatsApp send rate limit reached. Please wait a moment before sending another message.",
                )

            t_send = time.monotonic()
            if hasattr(drv, "click_send_and_verify"):
                send_res = drv.click_send_and_verify(actual_text)
            elif hasattr(drv, "send_message"):
                send_res = drv.send_message(chosen_name, actual_text)
            else:
                return outcome.result_failed("whatsapp_send", "WhatsApp driver has no send method.")
            timings["send_ms"] = round((time.monotonic() - t_send) * 1000.0, 2)

            if hasattr(drv, "clear_composer"):
                try:
                    drv.clear_composer()
                except Exception:
                    pass

            _notify_contact_watcher_outgoing(chosen_name)
            logger.info("[WhatsAppEgo] draft_id=%s status=%s timings=%s", draft_id, getattr(send_res, "status", "done"), timings)
            return send_res

        pending = confirm.save_pending(
            tool="whatsapp_send",
            params={"draft_id": draft_id, "contact": chosen_name, "text": actual_text, "is_group": is_group},
            expires_in=confirm.DRAFT_TIMEOUT_SECONDS,
            title=f"WhatsApp to {header_title or chosen_name}",
            detail=readback_prompt,
            tier="MEDIUM",
            run=_execute_confirmed_send,
            turn_id=turn_id,
        )
        pending.on_cancel = _clear_on_cancel
        draft_id = pending.id
        if player and hasattr(player, "show_confirm"):
            try:
                player.show_confirm(pending.title, readback_prompt, tier="MEDIUM")
            except Exception:
                pass
        if speak:
            try:
                speak(readback_prompt)
            except Exception:
                pass
        logger.info("[WhatsAppEgo] parked draft_id=%s timings=%s", draft_id, timings)

        return outcome.ActionResult(
            status=outcome.STATUS_NEEDS_CONFIRMATION,
            action="whatsapp_send",
            success=False,
            verified=False,
            message=readback_prompt,
            data={"draft_id": draft_id, "is_group": is_group, "timings": timings},
        )

    def revise_draft(
        self,
        draft_id: str,
        new_text: str,
        *,
        player: Any = None,
        speak: Optional[Callable[[str], None]] = None,
        turn_id: Optional[str] = None,
    ) -> outcome.ActionResult:
        """Replace compose box text, supersede old PendingAction, and park a new one."""
        old_p = confirm.ConfirmationManager.get_pending(draft_id)
        if old_p is None or old_p.status in ("executed", "cancelled", "superseded", "expired"):
            return outcome.result_failed("whatsapp_revise_draft", "No active draft found to revise.")

        contact_name = (old_p.params or {}).get("contact") or "contact"
        is_group = bool((old_p.params or {}).get("is_group", False))

        # Supersede old draft so it can never be confirmed
        confirm.supersede_pending(draft_id)

        return self.draft_and_park(
            contact_name,
            new_text,
            explicit_group=is_group,
            player=player,
            speak=speak,
            turn_id=turn_id,
        )
