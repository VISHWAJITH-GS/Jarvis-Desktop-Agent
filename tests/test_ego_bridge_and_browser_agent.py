"""Tests for the warm Ego Node.js session bridge and closed-loop browser_agent action."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from actions import browser_control
from actions.browser.browser_models import ElementRef
from actions.browser.ego_provider import EgoLiteProvider
from actions.browser_agent import (
    BrowserAgentRunConfig,
    ClosedLoopBrowserAgent,
    browser_agent,
)
from core import confirm, outcome
from core.action_loader import discover_actions
from core.dispatcher import BackgroundWorkflowDispatcher, STATE_DONE, STATE_WAITING_APPROVAL
from core.permissions import PermissionRegistry, resolve_action_policy
from core.risk_tiers import RiskTier, get_action_tier


class _FakeEgoAgentProvider:
    """In-memory mock BrowserProvider simulating multi-step page transitions."""

    def __init__(self, initial_url: str = "about:blank"):
        self.name = "ego"
        self.active_page_url = initial_url
        self.active_page_title = "Blank"
        self._element_map: dict[int, ElementRef] = {}
        self.calls: list[tuple[str, dict]] = []
        self.handed_off = False
        self.pages: dict[str, tuple[str, str]] = {
            "https://shop.example.com": (
                "Shop Home",
                "Page: 'Shop Home' (https://shop.example.com)\n"
                "Interactive Elements:\n"
                "[1] <textbox> placeholder=\"Search products\"\n"
                "[2] <button> text=\"Search\"",
            ),
            "https://shop.example.com/search?q=mouse": (
                "Search Results",
                "Page: 'Search Results' (https://shop.example.com/search?q=mouse)\n"
                "Interactive Elements:\n"
                "[10] <link> text=\"Ergo Mouse Pro - $29\"\n"
                "[11] <button> text=\"Place Order\"",
            ),
            "https://shop.example.com/product/mouse": (
                "Ergo Mouse Pro",
                "Page: 'Ergo Mouse Pro' (https://shop.example.com/product/mouse)\n"
                "Interactive Elements:\n"
                "[20] <button> text=\"Add to Cart\"",
            ),
        }

    def check_health(self, timeout: float = 2.0):
        return True, "ok"

    def navigate(self, url: str) -> str:
        self.calls.append(("navigate", {"url": url}))
        self.active_page_url = url
        title, snap = self.pages.get(url, ("Loaded Page", f"Page: 'Loaded Page' ({url})\n[1] <button> text=\"Continue\""))
        self.active_page_title = title
        return snap

    def observe(self, enable_som: bool = False) -> str:
        self.calls.append(("observe", {"enable_som": enable_som}))
        _, snap = self.pages.get(self.active_page_url, (self.active_page_title, "(No interactive elements identified in viewport)"))
        return snap

    def type_text(self, text: str, index=None, selector=None, press_enter: bool = False) -> str:
        self.calls.append(("type", {"text": text, "index": index, "press_enter": press_enter}))
        if press_enter and "shop.example.com" in self.active_page_url:
            next_url = "https://shop.example.com/search?q=mouse"
            self.active_page_url = next_url
            self.active_page_title, snap = self.pages[next_url]
            return f"Typed '{text}' with Enter.\n{snap}"
        return f"Typed '{text}'.\n{self.observe()}"

    def click(self, index=None, text=None, selector=None) -> str:
        self.calls.append(("click", {"index": index, "text": text}))
        if index == 10:
            next_url = "https://shop.example.com/product/mouse"
            self.active_page_url = next_url
            self.active_page_title, snap = self.pages[next_url]
            return f"Clicked @10.\n{snap}"
        return f"Clicked @{index or text}.\n{self.observe()}"

    def extract_text(self, max_chars: int = 4000) -> str:
        self.calls.append(("extract_text", {"max_chars": max_chars}))
        return f"Page: '{self.active_page_title}' ({self.active_page_url})\nExtracted Text:\nErgo Mouse Pro costs $29 and has 4.8 stars."

    def scroll(self, direction: str = "down", amount: int = 500, index=None) -> str:
        self.calls.append(("scroll", {"direction": direction, "amount": amount}))
        return f"Scrolled {direction}.\n{self.observe()}"

    def press_key(self, key: str) -> str:
        self.calls.append(("press_key", {"key": key}))
        return f"Pressed {key}"

    def select_option(self, value=None, label=None, index=None, selector=None) -> str:
        self.calls.append(("select", {"value": value, "label": label, "index": index}))
        return f"Selected {label or value}.\n{self.observe()}"

    def wait_page(self, seconds: float = 2.0) -> str:
        self.calls.append(("wait", {"seconds": seconds}))
        return self.observe()

    def go_back(self) -> str:
        self.calls.append(("back", {}))
        return self.observe()

    def new_tab(self, url: str = "https://google.com", index=None):
        self.calls.append(("new_tab", {"url": url}))
        self.active_page_url = url
        return f"Opened {url}"

    def switch_tab(self, tab_index: int) -> str:
        self.calls.append(("switch_tab", {"tab_index": tab_index}))
        return f"Switched to {tab_index}"

    def screenshot(self, path: str = "shot.png") -> str:
        return "[Error] No screenshot in fake provider"

    def hand_off(self) -> str:
        self.handed_off = True
        return "Handed off to user."


class _FakePlayer:
    def __init__(self):
        self.logs: list[str] = []
        self.progress: list[dict] = []
        self.contents: list[tuple[str, str]] = []

    def write_log(self, msg: str) -> None:
        self.logs.append(msg)

    def show_task_progress(self, data: dict) -> None:
        self.progress.append(data)

    def show_content(self, title: str, text: str) -> None:
        self.contents.append((title, text))


@pytest.fixture(autouse=True)
def _reset_confirm():
    with confirm.ConfirmationManager._lock:
        confirm.ConfirmationManager._store.clear()
        confirm.ConfirmationManager._active_id = None
    yield
    with confirm.ConfirmationManager._lock:
        confirm.ConfirmationManager._store.clear()
        confirm.ConfirmationManager._active_id = None


# ── 1. Warm Ego Node.js Session Bridge Tests ──────────────────────────────────

def test_ego_session_bridge_wraps_and_runs_with_fallback():
    prov = EgoLiteProvider(executable_path=r"C:\fake\ego-browser.exe", session_id="test-bridge", use_session=True)

    wrapped = prov._wrap_session_script('const x = 1;\nconsole.log("OK_BRIDGE");')
    assert "await (async () => {" in wrapped
    assert "return __logs.join('\\n');" in wrapped
    assert not wrapped.rstrip().endswith(";")

    preamble = prov._build_space_preamble()
    assert "__jarvisEgoBridge" in preamble

    # Verify --session arguments and warm flag on success
    fake_proc = MagicMock()
    fake_proc.returncode = 0
    fake_proc.communicate.return_value = ("", "OK_BRIDGE\n")

    with patch("actions.browser.ego_provider.subprocess.Popen", return_value=fake_proc) as mock_popen:
        rc, out, err = prov._run_script('console.log("OK_BRIDGE");', timeout=10.0)
        assert rc == 0
        assert "OK_BRIDGE" in err
        assert prov._session_warm is True
        cmd = mock_popen.call_args[0][0]
        assert "--session" in cmd and "test-bridge" in cmd
        assert "--timeout-ms=10000" in cmd

    # Verify graceful fallback if binary doesn't support --session
    err_proc = MagicMock()
    err_proc.returncode = 2
    err_proc.communicate.return_value = ("", "error: unknown option '--session'")
    ok_proc = MagicMock()
    ok_proc.returncode = 0
    ok_proc.communicate.return_value = ("FALLBACK_OK\n", "")

    with patch("actions.browser.ego_provider.subprocess.Popen", side_effect=[err_proc, ok_proc]):
        rc, out, err = prov._run_script('console.log("FALLBACK_OK");', timeout=5.0)
        assert rc == 0
        assert "FALLBACK_OK" in out
        assert prov._use_session is False


def test_ego_extended_helpers_extract_select_handoff_finish():
    prov = EgoLiteProvider(executable_path=r"C:\fake\ego-browser.exe")
    prov._element_map[4] = ElementRef(index=4, role="combobox", tag="select", loc="css=select#sort")

    ext_out = "===EXTRACT_TEXT===\n" + json.dumps({
        "spaceId": 2,
        "pageLabel": "p1",
        "title": "Article",
        "url": "https://example.com/article",
        "text": "Clean article body",
    })
    with patch.object(prov, "_run_script", return_value=(0, ext_out, "")):
        txt = prov.extract_text(2000)
        assert "Clean article body" in txt
        assert prov.active_page_url == "https://example.com/article"

    sel_out = "===SELECT_RESULT===\n" + json.dumps({
        "spaceId": 2,
        "pageLabel": "p1",
        "title": "Shop",
        "url": "https://example.com/shop",
        "snap": 'combobox [ref=4] text="Price: Low to High"',
    })
    with patch.object(prov, "_run_script", return_value=(0, sel_out, "")):
        sel_res = prov.select_option(label="Price: Low to High", index=4)
        assert "Selected option" in sel_res

    with patch.object(prov, "_run_script", return_value=(0, "HANDED_OFF", "")):
        with patch.object(prov, "bring_to_foreground", return_value=True):
            assert "Handed off" in prov.hand_off()

    with patch.object(prov, "_run_script", return_value=(0, "SPACE_FINISHED", "")):
        prov._active_space_id = 2
        assert "Finished JARVIS Ego workspace" in prov.finish_space(keep_active=False)
        assert prov._active_space_id is None


# ── 2. Closed-Loop Browser Agent Tests ────────────────────────────────────────

def test_closed_loop_agent_multi_step_happy_path():
    prov = _FakeEgoAgentProvider()
    player = _FakePlayer()
    decisions = iter([
        json.dumps({"thought": "Search for mouse", "action": "type", "index": 1, "text": "mouse", "press_enter": True}),
        json.dumps({"thought": "Open product page", "action": "click", "index": 10}),
        json.dumps({"thought": "Read price and rating", "action": "extract_text"}),
        json.dumps({"thought": "Answer ready", "action": "done", "final_answer": "Ergo Mouse Pro is $29 (4.8 stars)."}),
    ])

    agent = ClosedLoopBrowserAgent(
        provider=prov,
        player=player,
        llm_fn=lambda _prompt, _tier: next(decisions),
    )
    res = agent.run(BrowserAgentRunConfig(goal="Find Ergo Mouse price", start_url="https://shop.example.com", max_steps=8))

    assert res.status == outcome.STATUS_DONE
    assert res.verified is True
    assert "$29" in res.message
    assert [c[0] for c in prov.calls] == ["navigate", "type", "click", "extract_text"]
    assert len(player.progress) >= 3
    assert player.progress[-1]["status"] == "done"


def test_closed_loop_agent_confirmation_gate_and_handoff():
    prov = _FakeEgoAgentProvider("https://shop.example.com/search?q=mouse")
    prov._element_map[11] = ElementRef(index=11, role="button", tag="button", text="Place Order")

    # Without approval_fn -> returns STATUS_NEEDS_CONFIRMATION and does NOT click
    agent = ClosedLoopBrowserAgent(
        provider=prov,
        llm_fn=lambda _p, _t: json.dumps({
            "thought": "Ready to place order",
            "action": "click",
            "index": 11,
            "requires_confirmation": True,
            "confirmation_reason": "Place Order charges your card",
        }),
    )
    res = agent.run(BrowserAgentRunConfig(goal="Buy mouse", max_steps=4))
    assert res.status == outcome.STATUS_NEEDS_CONFIRMATION
    assert not any(c[0] == "click" for c in prov.calls)

    # Confirming executes the parked click
    conf_res = confirm.intercept_confirmation("confirm")
    assert conf_res is not None and conf_res.status == outcome.STATUS_DONE
    assert any(c[0] == "click" for c in prov.calls)

    # CAPTCHA / manual step hands off to user
    prov2 = _FakeEgoAgentProvider("https://accounts.example.com/login")
    agent2 = ClosedLoopBrowserAgent(
        provider=prov2,
        llm_fn=lambda _p, _t: json.dumps({
            "thought": "Login required",
            "action": "need_user",
            "final_answer": "Please sign in to your account.",
        }),
    )
    res2 = agent2.run(BrowserAgentRunConfig(goal="Check account", max_steps=4))
    assert res2.status == outcome.STATUS_BLOCKED
    assert prov2.handed_off is True


def test_closed_loop_agent_stuck_detection_and_whatsapp_guard():
    prov = _FakeEgoAgentProvider("https://shop.example.com")
    agent = ClosedLoopBrowserAgent(
        provider=prov,
        llm_fn=lambda _p, _t: json.dumps({"thought": "Click again", "action": "click", "index": 2}),
    )
    res = agent.run(BrowserAgentRunConfig(goal="Loop forever", max_steps=8, enable_vision_fallback=False))
    assert res.status == outcome.STATUS_FAILED
    assert "repeated" in res.message.lower()

    wa_res = agent.run(BrowserAgentRunConfig(goal="Send hi", start_url="https://web.whatsapp.com"))
    assert wa_res.status == outcome.STATUS_BLOCKED


# ── 3. Dispatcher, Registry, Permissions & Risk Integration ───────────────────

def test_dispatcher_runs_browser_agent_with_hitl_approval():
    async def _run():
        d = BackgroundWorkflowDispatcher(player=_FakePlayer(), live_session=None)
        loop = asyncio.get_running_loop()
        d.start(loop=loop)

        prov = _FakeEgoAgentProvider("https://shop.example.com/search?q=mouse")
        prov._element_map[11] = ElementRef(index=11, role="button", tag="button", text="Place Order")
        calls = iter([
            json.dumps({"thought": "Click Place Order", "action": "click", "index": 11, "requires_confirmation": True, "confirmation_reason": "Confirm purchase"}),
            json.dumps({"thought": "Done", "action": "done", "final_answer": "Order submitted."}),
        ])

        async def _fake_gen(_w, _p):
            return next(calls)

        try:
            with patch("actions.browser_agent.ClosedLoopBrowserAgent._resolve_provider", return_value=(prov, False)):
                with patch.object(d, "_worker_generate_text", side_effect=_fake_gen):
                    r = d.dispatch_background_workflow(
                        "Place order",
                        [{"title": "Run browser agent", "action": "browser_agent", "params": {"goal": "Place order"}}],
                    )
                    for _ in range(60):
                        if d.tasks[r["task_id"]].status == STATE_WAITING_APPROVAL:
                            break
                        await asyncio.sleep(0.02)

                    assert d.tasks[r["task_id"]].status == STATE_WAITING_APPROVAL
                    d.resolve_worker_approval(r["task_id"], True)

                    for _ in range(60):
                        if d.tasks[r["task_id"]].status == STATE_DONE:
                            break
                        await asyncio.sleep(0.02)

                    assert d.tasks[r["task_id"]].status == STATE_DONE
                    assert "Order submitted" in str(d.tasks[r["task_id"]].accumulated_context.get("last_output"))
        finally:
            d.stop()

    asyncio.run(_run())


def test_action_discovery_permissions_and_browser_control_delegation():
    reg = discover_actions(Path("actions"), logger=lambda _m: None)
    assert reg.has("browser_agent")

    pr = PermissionRegistry()
    assert pr.find_by_action("browser_agent", {"goal": "Search docs"}).id == "browser:navigate"
    assert pr.find_by_action("browser_agent", {"goal": "Go to checkout and pay"}).id == "browser:payment"
    _pol, _entry = resolve_action_policy("browser_agent", {"goal": "Search docs"})
    assert _entry is not None and _entry.id == "browser:navigate"
    assert get_action_tier("browser_agent", {"goal": "checkout cart"}) == RiskTier.HIGH

    with patch("actions.browser_agent.browser_agent", return_value="status=done action=browser_agent") as mock_ba:
        out = browser_control.browser_control({"action": "run_task", "goal": "Search python docs"})
        assert "status=done" in out
        mock_ba.assert_called_once()

    # Inline execution when background=False
    with patch("actions.browser_agent.ClosedLoopBrowserAgent.run", return_value=outcome.result_done("browser_agent", "Found docs.", verified=True)):
        out2 = browser_agent({"goal": "Search python docs", "background": False})
        assert "status=done" in out2
        assert "Found docs" in out2
