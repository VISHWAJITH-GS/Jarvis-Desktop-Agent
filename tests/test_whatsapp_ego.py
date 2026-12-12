"""Tests for WhatsApp Web Ego-space draft -> read-back -> confirm/revise -> send flow."""

from __future__ import annotations

import logging
import time
from unittest.mock import MagicMock, patch

import pytest

from core import confirm, outcome
from plugins._whatsapp_ego import WhatsAppEgoFlow


class FakeWhatsAppDOMDriver:
    """Simulated WhatsApp Web DOM + CDP driver for unit tests."""

    def __init__(self) -> None:
        self.logged_in = True
        self.candidates: list[dict] = [{"name": "Mom", "score": 1.0, "is_group": False}]
        self.active_header = "Mom"
        self.compose_text = ""
        self.send_clicks = 0
        self.sent_messages: list[str] = []
        self.verify_sent_ok = True
        self.clear_calls = 0

    def check_login_state(self):
        if not self.logged_in:
            return False, "WhatsApp Web is signed out. Please scan the QR code in the JARVIS Ego browser once."
        return True, "ok"

    def resolve_contact_candidates(self, query: str):
        return list(self.candidates)

    def get_active_header(self) -> str:
        return self.active_header

    def type_draft_only(self, text: str):
        self.compose_text = text
        return True, ""

    def read_composer_text(self) -> str:
        return self.compose_text

    def clear_composer(self) -> None:
        self.clear_calls += 1
        self.compose_text = ""

    def click_send_and_verify(self, text: str) -> outcome.ActionResult:
        self.send_clicks += 1
        if not self.verify_sent_ok:
            return outcome.result_unverified(
                "whatsapp_send",
                "I clicked send but couldn't confirm the outgoing bubble.",
            )
        self.sent_messages.append(text)
        return outcome.result_done("whatsapp_send", f"Sent to {self.active_header}.")


@pytest.fixture(autouse=True)
def clean_confirm_store():
    from plugins._whatsapp_ego import _send_timestamps

    _send_timestamps.clear()
    with confirm.ConfirmationManager._lock:
        confirm.ConfirmationManager._store.clear()
        confirm.ConfirmationManager._active_id = None
        confirm.ConfirmationManager._last_executed = None
        confirm.ConfirmationManager._last_expired = None
    yield
    _send_timestamps.clear()
    with confirm.ConfirmationManager._lock:
        confirm.ConfirmationManager._store.clear()
        confirm.ConfirmationManager._active_id = None


def _make_flow(drv: FakeWhatsAppDOMDriver):
    bm = MagicMock()
    bm.open_url.return_value = "status=done action=open_url url=https://web.whatsapp.com provider=ego space_id=100 verified=true"
    return WhatsAppEgoFlow(driver=drv, browser_mgr=bm), bm


def test_happy_path_draft_readback_confirm_send():
    drv = FakeWhatsAppDOMDriver()
    flow, bm = _make_flow(drv)
    spoken: list[str] = []

    res = flow.draft_and_park("mom", "what's up for dinner?", speak=spoken.append)
    assert res.status == outcome.STATUS_NEEDS_CONFIRMATION
    assert drv.send_clicks == 0
    assert drv.compose_text == "what's up for dinner?"
    assert any("To Mom: 'what's up for dinner?'" in s for s in spoken)

    # Confirm via code interception
    conf_res = confirm.intercept_confirmation("confirm", speak=spoken.append)
    assert conf_res is not None
    assert conf_res.status == outcome.STATUS_DONE
    assert drv.send_clicks == 1
    assert drv.sent_messages == ["what's up for dinner?"]
    assert drv.compose_text == ""
    bm.open_url.assert_called_once()


def test_correction_loop_and_superseded_draft_cannot_confirm():
    drv = FakeWhatsAppDOMDriver()
    flow, _ = _make_flow(drv)

    r1 = flow.draft_and_park("mom", "hi")
    d1 = r1.data["draft_id"]

    # "yes but change it to X" must NOT confirm!
    assert confirm.intercept_confirmation("yes but change it to what's for dinner tonight?") is None
    assert drv.send_clicks == 0

    r2 = flow.revise_draft(d1, "what's for dinner tonight?")
    d2 = r2.data["draft_id"]
    assert d2 != d1
    assert confirm.ConfirmationManager.get_pending(d1).status == "superseded"

    r3 = flow.revise_draft(d2, "what's for dinner tonight? please")
    d3 = r3.data["draft_id"]
    assert confirm.ConfirmationManager.get_pending(d2).status == "superseded"

    # Confirm final draft
    conf_res = confirm.intercept_confirmation("confirm")
    assert conf_res is not None and conf_res.status == outcome.STATUS_DONE
    assert drv.sent_messages == ["what's for dinner tonight? please"]
    assert drv.send_clicks == 1


def test_multilingual_confirm_phrases():
    for phrase in ("confirm", "haan", "aam", "confirmar"):
        drv = FakeWhatsAppDOMDriver()
        flow, _ = _make_flow(drv)
        flow.draft_and_park("mom", "hello")
        res = confirm.intercept_confirmation(phrase)
        assert res is not None and res.status == outcome.STATUS_DONE, f"Failed for {phrase}"
        assert drv.send_clicks == 1


def test_cancel_and_timeout_clear_compose_box_and_send_nothing():
    drv = FakeWhatsAppDOMDriver()
    flow, _ = _make_flow(drv)
    flow.draft_and_park("mom", "secret draft")
    assert drv.compose_text == "secret draft"

    canc = confirm.intercept_confirmation("cancel")
    assert canc is not None and (canc.data or {}).get("cancelled") is True
    assert drv.compose_text == ""
    assert drv.send_clicks == 0

    # Timeout
    r2 = flow.draft_and_park("mom", "expiring draft")
    p = confirm.ConfirmationManager.get_pending(r2.data["draft_id"])
    p.created_at = time.monotonic() - 200.0
    assert confirm.ConfirmationManager.get_pending() is None
    assert drv.compose_text == ""
    assert drv.send_clicks == 0


def test_double_confirm_sends_once():
    drv = FakeWhatsAppDOMDriver()
    flow, _ = _make_flow(drv)
    flow.draft_and_park("mom", "once only")

    r1 = confirm.intercept_confirmation("confirm")
    r2 = confirm.intercept_confirmation("confirm")
    assert r1.status == outcome.STATUS_DONE
    assert drv.send_clicks == 1
    assert r2 is not None and r2.status != outcome.STATUS_DONE or "Already" in r2.message


def test_ambiguous_zero_and_header_mismatch():
    drv = FakeWhatsAppDOMDriver()
    flow, _ = _make_flow(drv)

    # Ambiguous
    drv.candidates = [
        {"name": "Rahul Sharma", "score": 0.88, "is_group": False},
        {"name": "Rahul Verma", "score": 0.86, "is_group": False},
    ]
    res_amb = flow.draft_and_park("Rahul", "hey")
    assert res_amb.data and res_amb.data.get("ambiguous") is True
    assert "Rahul Sharma" in res_amb.message and "Rahul Verma" in res_amb.message

    # Zero matches
    drv.candidates = []
    res_zero = flow.draft_and_park("UnknownPerson", "hey")
    assert res_zero.status == outcome.STATUS_FAILED

    # Header mismatch
    drv.candidates = [{"name": "Mom", "score": 1.0, "is_group": False}]
    drv.active_header = "Boss"
    res_hdr = flow.draft_and_park("Mom", "hey")
    assert res_hdr.status == outcome.STATUS_FAILED
    assert drv.send_clicks == 0


def test_group_chat_wording_in_readback():
    drv = FakeWhatsAppDOMDriver()
    drv.candidates = [{"name": "Family", "score": 1.0, "is_group": True}]
    drv.active_header = "Family"
    flow, _ = _make_flow(drv)

    res = flow.draft_and_park("Family", "dinner at 8")
    assert res.status == outcome.STATUS_NEEDS_CONFIRMATION
    assert "(group)" in res.message


def test_presend_recheck_header_or_compose_changed_aborts():
    drv = FakeWhatsAppDOMDriver()
    flow, _ = _make_flow(drv)
    flow.draft_and_park("mom", "original")

    # User switches chat before confirming
    drv.active_header = "Other Contact"
    res = confirm.intercept_confirmation("confirm")
    assert res is not None and res.status == outcome.STATUS_FAILED
    assert drv.send_clicks == 0


def test_logged_out_qr_returns_blocked():
    drv = FakeWhatsAppDOMDriver()
    drv.logged_in = False
    flow, _ = _make_flow(drv)

    res = flow.draft_and_park("mom", "hi")
    assert res.status == outcome.STATUS_BLOCKED
    assert "QR" in res.message


def test_unicode_emoji_multiline_draft():
    drv = FakeWhatsAppDOMDriver()
    flow, _ = _make_flow(drv)
    msg = "வணக்கம் அம்மா 🙏\nLine 2: नमस्ते"
    res = flow.draft_and_park("mom", msg)
    assert res.status == outcome.STATUS_NEEDS_CONFIRMATION
    assert drv.compose_text == msg
    assert drv.send_clicks == 0


def test_sent_bubble_not_found_returns_unverified():
    drv = FakeWhatsAppDOMDriver()
    drv.verify_sent_ok = False
    flow, _ = _make_flow(drv)
    flow.draft_and_park("mom", "hi")
    res = confirm.intercept_confirmation("confirm")
    assert res is not None
    assert res.status == outcome.STATUS_UNVERIFIED


def test_no_message_body_or_contact_in_logs(caplog):
    drv = FakeWhatsAppDOMDriver()
    drv.active_header = "SecretContactName"
    drv.candidates = [{"name": "SecretContactName", "score": 1.0, "is_group": False}]
    flow, _ = _make_flow(drv)

    with caplog.at_level(logging.INFO, logger="whatsapp_ego"):
        flow.draft_and_park("SecretContactName", "SuperSecretMessageBody123")
        confirm.intercept_confirmation("confirm")

    for rec in caplog.records:
        msg = rec.getMessage()
        assert "SuperSecretMessageBody123" not in msg
        assert "SecretContactName" not in msg


def test_one_space_and_tab_reused_across_5_sends_never_foreground(tmp_path, monkeypatch):
    import json as _json
    from memory import config_manager
    from actions.browser.ego_space import EgoSpaceManager
    from tests.test_ego_space import FakeEgoBackend, FakeEgoProvider
    from actions.browser.provider_manager import BrowserProviderManager
    import threading

    cfg = tmp_path / "api_keys.json"
    cfg.write_text(_json.dumps({"ego_space_name": "JARVIS Workspace", "max_jarvis_tabs": 8}), encoding="utf-8")
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg)
    monkeypatch.setattr(config_manager, "CONFIG_DIR", tmp_path)

    backend = FakeEgoBackend()
    prov = FakeEgoProvider(backend)
    fg_calls = []
    prov.bring_to_foreground = lambda url=None: fg_calls.append(url) or True
    space_mgr = EgoSpaceManager(provider=prov)

    bp_mgr = object.__new__(BrowserProviderManager)
    bp_mgr._lock = threading.Lock()
    bp_mgr._providers = {"ego": prov}
    bp_mgr._active_provider_name = "ego"
    bp_mgr._mode = "auto"
    bp_mgr._last_switch_notice = None
    bp_mgr._last_used_provider_name = "ego"

    drv = FakeWhatsAppDOMDriver()
    with (
        patch("actions.browser.ego_space.get_ego_space_manager", return_value=space_mgr),
        patch("actions.browser.get_ego_space_manager", return_value=space_mgr),
    ):
        flow = WhatsAppEgoFlow(driver=drv, browser_mgr=bp_mgr)
        for i in range(5):
            r = flow.draft_and_park("mom", f"msg {i}")
            assert r.status == outcome.STATUS_NEEDS_CONFIRMATION
            c = confirm.intercept_confirmation("confirm")
            assert c is not None and c.status == outcome.STATUS_DONE

    assert backend.create_calls == 1
    assert fg_calls == []
    sid = space_mgr.ensure_space().id
    wa_tabs = [t for t in backend.tabs_by_space[sid] if "web.whatsapp.com" in t.url]
    assert len(wa_tabs) == 1


def test_message_body_utterance_while_pending_is_not_cancelled():
    drv = FakeWhatsAppDOMDriver()
    flow, _ = _make_flow(drv)
    r = flow.draft_and_park("mom", "initial")
    did = r.data["draft_id"]

    # User dictates a new message body instead of confirm/cancel
    assert confirm.intercept_confirmation("tell her I am on my way home") is None
    p = confirm.ConfirmationManager.get_pending(did)
    assert p is not None and p.status == "needs_confirmation"


def test_failed_send_then_retry_works_not_already_sent():
    drv = FakeWhatsAppDOMDriver()
    drv.verify_sent_ok = False
    flow, _ = _make_flow(drv)

    flow.draft_and_park("mom", "retry me")
    r1 = confirm.intercept_confirmation("confirm")
    assert r1 is not None and r1.status == outcome.STATUS_UNVERIFIED

    # Retry must NOT return "already sent"
    assert confirm.get_recent_execution("whatsapp_send", {"contact": "Mom", "text": "retry me"}) is None
    drv.verify_sent_ok = True
    flow.draft_and_park("mom", "retry me")
    r2 = confirm.intercept_confirmation("confirm")
    assert r2 is not None and r2.status == outcome.STATUS_DONE


def test_browser_control_on_whatsapp_is_rejected():
    from actions.browser_control import browser_control

    res = browser_control({"action": "navigate", "url": "https://web.whatsapp.com"})
    assert "status=failed" in res
    assert "whatsapp_send" in res


def test_visual_verifier_skips_whatsapp():
    from actions.visual_verifier import should_auto_verify

    assert should_auto_verify("whatsapp_send", {"contact": "Mom"}) is False
    assert should_auto_verify("send_message", {"platform": "whatsapp", "receiver": "Mom"}) is False


def test_action_result_done_all_call_sites_match_signature():
    import ast
    import inspect
    from pathlib import Path

    sig = inspect.signature(outcome.ActionResult.done)
    valid_kwargs = {
        name for name, p in sig.parameters.items()
        if name != "cls" and p.kind in (inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    }

    root = Path(__file__).resolve().parent.parent
    bad: list[str] = []
    for folder in ("actions", "plugins", "core"):
        for py in (root / folder).rglob("*.py"):
            tree = ast.parse(py.read_text(encoding="utf-8", errors="ignore"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                is_done = (
                    isinstance(fn, ast.Attribute)
                    and (
                        (fn.attr == "done" and getattr(fn.value, "id", "") == "ActionResult")
                        or (fn.attr == "result_done" and getattr(fn.value, "id", "") == "outcome")
                    )
                ) or (isinstance(fn, ast.Name) and fn.id == "result_done")
                if is_done:
                    for kw in node.keywords:
                        if kw.arg and kw.arg not in valid_kwargs:
                            bad.append(f"{py.relative_to(root)}:{node.lineno} invalid kwarg '{kw.arg}'")
    assert not bad, "\n".join(bad)
