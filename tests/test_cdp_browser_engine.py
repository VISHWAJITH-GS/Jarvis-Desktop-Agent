import pytest

pytestmark = pytest.mark.requires_hardware

"""
tests/test_cdp_browser_engine.py — Unit Tests for CDP + AXTree + SoM Browser-Use Engine.
"""
import unittest
from unittest.mock import patch

from actions.browser_session import (
    BrowserSessionState,
    TabInfo,
    get_browser_session_manager,
)
from actions.dom_distiller import (
    BoundingBox,
    DistilledElement,
    get_dom_distiller,
)
from actions.action_executor import (
    KEY_MAP,
    get_action_executor,
)
from actions import browser_control
from core.action_loader import get_default_registry


class TestCDPBrowserEngine(unittest.TestCase):
    def setUp(self):
        self.session_mgr = get_browser_session_manager()
        self.distiller = get_dom_distiller()
        self.executor = get_action_executor()

    # ── Phase 2: Browser Session & Connection Guard ───────────────────────────

    def test_connection_guard_failure(self):
        """Verify connection guard raises clear actionable instructions when Edge is down."""
        with patch("urllib.request.urlopen", side_effect=Exception("Connection refused")):
            ok, msg = self.session_mgr.check_connection(timeout=0.1)
            self.assertFalse(ok)
            self.assertIn("msedge.exe --remote-debugging-port=9222", msg)
            self.assertIn("edge://inspect/#remote-debugging", msg)

    def test_tab_info_and_session_state(self):
        """Verify TabInfo and BrowserSessionState data contracts."""
        t1 = TabInfo(index=0, title="Google", url="https://google.com", is_active=True)
        t2 = TabInfo(index=1, title="WhatsApp", url="https://web.whatsapp.com", is_active=False)
        st = BrowserSessionState(
            is_connected=True,
            cdp_url="http://localhost:9222",
            active_title="Google",
            active_url="https://google.com",
            tab_count=2,
            tabs=[t1, t2],
        )
        self.assertTrue(st.is_connected)
        self.assertEqual(st.tab_count, 2)
        self.assertEqual(st.active_title, "Google")
        self.assertEqual(st.browser_type, "edge_cdp")

    # ── Phase 3: Perception Engine (AXTree & DOM Distiller) ────────────────────

    def test_distilled_element_serialization(self):
        """Verify that DistilledElement serializes into clean token-efficient prompt lines."""
        elem1 = DistilledElement(
            index=1,
            backend_node_id=101,
            tag="input",
            role="textbox",
            aria_label="Search Google",
            placeholder="Search",
            bounding_box=BoundingBox(10, 20, 200, 30),
            is_focused=True,
        )
        line1 = elem1.to_prompt_line()
        self.assertEqual(line1, '[1] <textbox> aria-label="Search Google" placeholder="Search" focused=true')

        elem2 = DistilledElement(
            index=2,
            backend_node_id=102,
            tag="button",
            role="button",
            text="Google Search",
            bounding_box=BoundingBox(50, 80, 100, 35),
            is_focused=False,
        )
        line2 = elem2.to_prompt_line()
        self.assertEqual(line2, '[2] <button> text="Google Search"')

        elem3 = DistilledElement(
            index=3,
            backend_node_id=103,
            tag="div",
            role="tab",
            aria_label="Unread",
            is_selected=False,
            bounding_box=BoundingBox(0, 0, 80, 40),
        )
        line3 = elem3.to_prompt_line()
        self.assertIn("[3] <tab>", line3)
        self.assertIn('aria-label="Unread"', line3)

    def test_bounding_box_center_calculation(self):
        """Verify center calculation for trusted mouse clicks."""
        box = BoundingBox(x=100.0, y=200.0, width=50.0, height=20.0)
        cx, cy = box.center
        self.assertEqual(cx, 125.0)
        self.assertEqual(cy, 210.0)

    def test_distiller_cache_invalidation(self):
        """Verify strict invalidation of lookup cache."""
        self.distiller._last_distilled_map[1] = DistilledElement(
            index=1, backend_node_id=99, tag="button", role="button"
        )
        self.assertIsNotNone(self.distiller.get_element_by_index(1))
        self.distiller.invalidate_cache()
        self.assertIsNone(self.distiller.get_element_by_index(1))

    # ── Phase 4: Action Executor & Tool Registration ──────────────────────────

    def test_key_map_coverage(self):
        """Verify common keys are correctly mapped to CDP keyboard codes."""
        for key in ("Enter", "Escape", "Tab", "Backspace", "ArrowDown", "ArrowUp"):
            self.assertIn(key, KEY_MAP)
            self.assertIn("windowsVirtualKeyCode", KEY_MAP[key])

    def test_atomic_tools_in_registry(self):
        """Verify that action_loader auto-discovers and registers atomic browser tools."""
        reg = get_default_registry()
        expected_tools = [
            "observe_page",
            "click_element",
            "input_text",
            "scroll_page",
            "scroll_element",
            "press_key",
            "navigate_to",
            "switch_tab",
            "go_back",
            "wait_page",
            "browser_control",
        ]
        for tool_name in expected_tools:
            self.assertTrue(reg.has(tool_name), f"Tool '{tool_name}' missing from ActionRegistry")

    # ── Phase 5: Browser Control Routing & Compatibility ──────────────────────

    def test_browser_control_unreachable_returns_actionable_error(self):
        """Verify browser_control returns helpful error when Edge is unreachable."""
        with patch.object(self.session_mgr, "check_connection", return_value=(False, "Edge not running")):
            res = browser_control.browser_control({"action": "observe"})
            self.assertIn("status=failed", res)
            self.assertIn("Edge not running", res)

    def test_browser_control_unknown_action(self):
        """Verify unknown actions fail gracefully with available actions list."""
        with patch.object(self.session_mgr, "check_connection", return_value=(True, "Connected")):
            res = browser_control.browser_control({"action": "fly_to_mars"})
            self.assertIn("status=failed", res)
            self.assertIn("Unknown browser action", res)

    def test_gmail_compose_fields_allowed_and_typed(self):
        """Verify Gmail To, Subject, Message Body, and Compose/Send clicks are not blocked."""
        import asyncio
        from unittest.mock import AsyncMock, MagicMock
        from actions.action_executor import ActionExecutor
        from actions.dom_distiller import BoundingBox, DistilledElement, DOMDistiller

        distiller = DOMDistiller()
        distiller._last_distilled_map = {
            1: DistilledElement(
                index=1,
                backend_node_id=101,
                tag="input",
                role="combobox",
                aria_label="To recipients",
                bounding_box=BoundingBox(100, 100, 200, 30),
            ),
            2: DistilledElement(
                index=2,
                backend_node_id=102,
                tag="input",
                role="textbox",
                name="subjectbox",
                placeholder="Subject",
                bounding_box=BoundingBox(100, 140, 200, 30),
            ),
            3: DistilledElement(
                index=3,
                backend_node_id=103,
                tag="div",
                role="textbox",
                aria_label="Message Body",
                bounding_box=BoundingBox(100, 200, 300, 150),
            ),
            4: DistilledElement(
                index=4,
                backend_node_id=104,
                tag="div",
                role="button",
                aria_label="Send",
                text="Send",
                bounding_box=BoundingBox(100, 380, 80, 32),
            ),
        }

        mock_page = MagicMock()
        mock_page.url = "https://mail.google.com/mail/u/0/#inbox?compose=new"
        mock_page.is_closed.return_value = False
        mock_page.title = AsyncMock(return_value="Inbox - Gmail")
        mock_page.evaluate = AsyncMock(return_value=[])

        mock_cdp = MagicMock()
        mock_cdp.send = AsyncMock(return_value={"model": {"border": [100, 100, 300, 100, 300, 130, 100, 130]}})

        mock_mgr = MagicMock()
        mock_mgr.active_page = mock_page
        mock_mgr._get_cdp_session = AsyncMock(return_value=mock_cdp)

        executor = ActionExecutor(session_manager=mock_mgr, distiller=distiller)

        async def _run():
            r_to = await executor.input_text(1, "friend@example.com", press_enter=True)
            self.assertNotIn("[Security Block]", r_to)
            self.assertIn("Typed 'friend@example.com'", r_to)

            # Re-populate map after post-action refresh cleared it
            distiller._last_distilled_map[2] = DistilledElement(
                index=2, backend_node_id=102, tag="input", role="textbox", placeholder="Subject",
                bounding_box=BoundingBox(100, 140, 200, 30),
            )
            r_subj = await executor.input_text(2, "Hello")
            self.assertNotIn("[Security Block]", r_subj)
            self.assertIn("Typed 'Hello'", r_subj)

            distiller._last_distilled_map[3] = DistilledElement(
                index=3, backend_node_id=103, tag="div", role="textbox", aria_label="Message Body",
                bounding_box=BoundingBox(100, 200, 300, 150),
            )
            r_body = await executor.input_text(3, "How are you?")
            self.assertNotIn("[Security Block]", r_body)
            self.assertIn("Typed 'How are you?'", r_body)

            distiller._last_distilled_map[4] = DistilledElement(
                index=4, backend_node_id=104, tag="div", role="button", aria_label="Send", text="Send",
                bounding_box=BoundingBox(100, 380, 80, 32),
            )
            r_send = await executor.click_element(4)
            self.assertNotIn("[Security Block]", r_send)
            self.assertIn("Clicked [4]", r_send)

        asyncio.run(_run())

    def test_cdp_provider_type_text_matches_combobox_and_refreshes(self):
        """Verify CDPProvider.type_text matches combobox/textarea by label and doesn't fall back to wrong box."""
        from unittest.mock import MagicMock
        from actions.browser.cdp_provider import CDPProvider
        from actions.dom_distiller import BoundingBox, DistilledElement, DOMDistiller

        distiller = DOMDistiller()
        distiller._last_distilled_map = {
            1: DistilledElement(
                index=1, backend_node_id=10, tag="input", role="searchbox",
                aria_label="Search mail", bounding_box=BoundingBox(0, 0, 100, 30),
            ),
            2: DistilledElement(
                index=2, backend_node_id=11, tag="input", role="combobox",
                aria_label="To recipients", value="a@b.com", bounding_box=BoundingBox(0, 50, 100, 30),
            ),
        }
        self.assertIn('value="a@b.com"', distiller._last_distilled_map[2].to_prompt_line())

        mock_executor = MagicMock()
        mock_executor.input_text = MagicMock(return_value="coro_input")
        mock_executor.observe_page = MagicMock(return_value="coro_obs")
        mock_mgr = MagicMock()
        mock_mgr.run_coroutine = MagicMock(side_effect=lambda c: "Typed OK" if c == "coro_input" else "")

        prov = CDPProvider(session_manager=mock_mgr, distiller=distiller, executor=mock_executor)
        res = prov.type_text("friend@example.com", selector="To recipients")
        self.assertEqual(res, "Typed OK")
        mock_executor.input_text.assert_called_once_with(2, "friend@example.com", press_enter=False)

        # Named field that doesn't exist must return an error instead of typing into Search mail [1]
        res_missing = prov.type_text("secret", selector="NonExistentField")
        self.assertIn("[Error]", res_missing)

    def test_allowed_browser_setting_enforced(self):
        """Verify Settings allowed_browser ('ego' or 'chrome') restricts browser_control, open_app, and provider_manager."""
        from actions.browser.cdp_provider import CDPProvider
        from actions.browser.ego_provider import EgoLiteProvider
        from actions import open_app

        # 1. Locked to Chrome only
        with patch("memory.config_manager.get_explicit_allowed_browser", return_value="chrome"):
            with patch.object(CDPProvider, "check_health", return_value=(True, "Chrome online")):
                with patch.object(CDPProvider, "navigate", return_value="Navigated in Chrome"):
                    # Unspecified provider must use Chrome
                    res = browser_control.browser_control({"action": "navigate", "url": "https://example.com"})
                    self.assertIn("status=done", res)
                    self.assertIn("engine=chrome_cdp", res)

            # Requesting Ego must be rejected
            res_ego = browser_control.browser_control({"action": "navigate", "url": "https://example.com", "provider": "ego"})
            self.assertIn("status=failed", res_ego)
            self.assertIn("not allowed", res_ego.lower())

            # open_app("ego") must be rejected
            res_open_ego = open_app.open_app({"app_name": "ego"})
            self.assertIn("status=failed", res_open_ego)
            self.assertIn("not allowed", res_open_ego.lower())

        # 2. Locked to Ego only
        with patch("memory.config_manager.get_explicit_allowed_browser", return_value="ego"):
            with patch.object(EgoLiteProvider, "check_health", return_value=(True, "Ego online")):
                with patch.object(EgoLiteProvider, "navigate", return_value="Navigated in Ego"):
                    res = browser_control.browser_control({"action": "navigate", "url": "https://example.com"})
                    self.assertIn("status=done", res)
                    self.assertIn("engine=ego", res)

            # Requesting Chrome must be rejected
            res_chr = browser_control.browser_control({"action": "navigate", "url": "https://example.com", "provider": "chrome"})
            self.assertIn("status=failed", res_chr)
            self.assertIn("not allowed", res_chr.lower())

            # open_app("chrome") must be rejected
            res_open_chr = open_app.open_app({"app_name": "chrome"})
            self.assertIn("status=failed", res_open_chr)
            self.assertIn("not allowed", res_open_chr.lower())


if __name__ == "__main__":
    unittest.main()
