"""
actions/browser/provider_manager.py — Intelligent Hybrid Browser Provider Manager.

Coordinates interchangeable browser providers (EgoLite and CDP/Playwright),
handles health-aware provider selection, graceful auto-fallback, and session isolation.
"""

from __future__ import annotations

import logging
import threading
from typing import Dict, List, Optional, Tuple

from actions.browser.base_provider import BrowserProvider
from actions.browser.browser_models import BrowserStatus, SpaceInfo, TabInfo
from actions.browser.cdp_provider import CDPProvider
from actions.browser.ego_provider import EgoLiteProvider
from memory import config_manager

logger = logging.getLogger("provider_manager")


class BrowserProviderManager:
    """
    Unified manager for hybrid browser automation engines in JARVIS.
    Supports Ego(lite) and CDP (Chrome/Edge) with automatic and manual selection modes.
    """

    _instance: Optional[BrowserProviderManager] = None
    _singleton_lock = threading.Lock()

    def __init__(self):
        self._lock = threading.Lock()
        self._providers: Dict[str, BrowserProvider] = {}
        self._active_provider_name: Optional[str] = None
        self._mode: str = "auto"  # "auto" | "manual"
        self._last_switch_notice: Optional[str] = None
        self._last_used_provider_name: Optional[str] = None

        self._init_providers()

    @classmethod
    def get_instance(cls) -> BrowserProviderManager:
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def _init_providers(self) -> None:
        """Initialize provider registry based on system and config (Ego and Chrome strictly, no Edge)."""
        # 1. Ego(lite) provider
        try:
            self._providers["ego"] = EgoLiteProvider()
        except Exception as e:
            logger.warning(f"Failed to instantiate EgoLiteProvider: {e}")

        # 2. Chrome CDP provider (Edge is disallowed per strict browser policy)
        try:
            self._providers["chrome"] = CDPProvider(engine="chrome")
        except Exception as e:
            logger.warning(f"Failed to instantiate Chrome CDPProvider: {e}")

        # Default alias 'cdp' strictly maps to chrome
        if "chrome" in self._providers:
            self._providers["cdp"] = self._providers["chrome"]

        # Read config
        cfg = config_manager.get_browser_provider_config()
        self._mode = cfg.get("mode", "auto").lower()
        preferred = cfg.get("preferred", "ego").lower()
        if preferred in ("edge", "msedge"):
            preferred = "ego"
        self._active_provider_name = preferred

    # ── Provider Resolution & Selection ───────────────────────────────────────

    def get_provider(self, name: Optional[str] = None) -> BrowserProvider:
        """Retrieve a specific provider by name."""
        target = (name or self._active_provider_name or "ego").lower()
        if target in ("edge", "msedge"):
            raise RuntimeError("Microsoft Edge is disabled. Jarvis is restricted to Brave.")
        if target == "brave":
            target = "chrome"
        if target in self._providers:
            return self._providers[target]
        if "ego" in self._providers:
            return self._providers["ego"]
        if "chrome" in self._providers:
            return self._providers["chrome"]
        if "cdp" in self._providers:
            return self._providers["cdp"]
        raise RuntimeError(f"No valid browser provider registered for '{target}'.")
        if target in self._providers:
            return self._providers[target]
        if "ego" in self._providers:
            return self._providers["ego"]
        if "cdp" in self._providers:
            return self._providers["cdp"]
        raise RuntimeError(f"No valid browser provider registered for '{target}'.")

    def get_active_provider(self) -> BrowserProvider:
        """
        Intelligently resolves and returns the active BrowserProvider.
        In 'auto' mode:
          - Prefers Ego(lite) if installed and healthy.
          - Automatically falls back to CDP if Ego is unreachable.
          - Informs the system of the switch without misrepresenting session transfer.
        In 'manual' mode:
          - Strictly returns the explicitly configured provider.
        """
        with self._lock:
            explicit_allowed = config_manager.get_explicit_allowed_browser()
            if explicit_allowed:
                prov = self._providers.get(explicit_allowed)
                if prov is None and explicit_allowed == "chrome":
                    prov = self._providers.get("cdp")
                if prov is None:
                    raise RuntimeError(f"Allowed browser '{explicit_allowed}' is not registered.")
                self._mode = "manual"
                self._active_provider_name = explicit_allowed
                self._last_used_provider_name = prov.name
                return prov

            cfg = config_manager.get_browser_provider_config()
            mode = cfg.get("mode", self._mode).lower()
            preferred = cfg.get("preferred", "ego").lower()
            fallback_target = cfg.get("fallback", "cdp").lower()
            auto_fallback = bool(cfg.get("auto_fallback", True))

            # Manual mode
            if mode == "manual":
                target = self._active_provider_name or preferred
                prov = self._providers.get(target) or self._providers.get("cdp")
                self._last_used_provider_name = prov.name if prov else target
                return prov

            # Auto mode
            # 1. Test preferred (Ego)
            pref_prov = self._providers.get(preferred)
            if pref_prov:
                is_healthy, h_msg = pref_prov.check_health(timeout=1.5)
                if is_healthy:
                    if self._last_used_provider_name and self._last_used_provider_name != pref_prov.name:
                        self._last_switch_notice = (
                            f"[Provider Notice] Switched to {pref_prov.name.upper()} browser engine. "
                            "Note: Sessions and cookies are kept in this engine."
                        )
                    self._last_used_provider_name = pref_prov.name
                    self._active_provider_name = preferred
                    return pref_prov

            # 2. Preferred is unavailable; check auto_fallback
            if auto_fallback:
                fb_prov = self._providers.get(fallback_target) or self._providers.get("cdp") or self._providers.get("chrome")
                if fb_prov:
                    if self._last_used_provider_name != fb_prov.name:
                        self._last_switch_notice = (
                            f"[Provider Fallback Notice] {preferred.capitalize()}(lite) is unavailable; "
                            f"automatically using {fb_prov.name.upper()}. "
                            "Notice: Browser authentication and session states are NOT transferred between engines."
                        )
                        logger.info(self._last_switch_notice)
                    self._last_used_provider_name = fb_prov.name
                    self._active_provider_name = fallback_target
                    return fb_prov

            # Fallback to whatever provider is registered
            for p in self._providers.values():
                return p

            raise RuntimeError("No browser automation providers are available.")

    def set_provider(self, name: str) -> str:
        """Explicitly switch active browser provider (sets manual mode)."""
        clean = name.strip().lower()
        if clean in ("edge", "msedge"):
            return "Microsoft Edge is disabled. Jarvis is restricted to Brave."
        if clean == "brave":
            clean = "chrome"
        if clean not in self._providers and clean not in ("auto", "ego", "chrome", "cdp"):
            return f"Invalid provider '{name}'. Available: auto, ego, chrome."

        with self._lock:
            if clean == "auto":
                self._mode = "auto"
                config_manager.save_browser_provider_config(preferred="ego", mode="auto")
                return "Switched browser engine selection to AUTOMATIC mode (prefers Ego Lite with CDP fallback)."

            self._mode = "manual"
            self._active_provider_name = clean
            config_manager.save_browser_provider_config(preferred=clean, mode="manual")
            prov = self._providers.get(clean)
            if prov:
                self._last_switch_notice = (
                    f"Manually switched active browser provider to {prov.name.upper()}. "
                    "Notice: Session cookies and logins are engine-specific."
                )
            return f"Switched browser engine to {clean.upper()} (Manual mode)."

    def set_mode(self, mode: str) -> str:
        clean = mode.strip().lower()
        if clean not in ("auto", "manual"):
            return f"Invalid mode '{mode}'. Choose 'auto' or 'manual'."
        with self._lock:
            self._mode = clean
            config_manager.save_browser_provider_config(mode=clean)
            return f"Browser provider selection mode set to {clean.upper()}."

    def consume_switch_notice(self) -> Optional[str]:
        """Return and clear pending provider switch notice for inclusion in Gemini outputs."""
        with self._lock:
            n = self._last_switch_notice
            self._last_switch_notice = None
            return n

    def open_url(
        self,
        url: str,
        *,
        new_tab: bool = True,
        reuse_if_open: bool = False,
        foreground: bool = False,
        purpose: str = "",
        provider: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> str:
        """Authoritative entry point for opening a URL in JARVIS's browser.

        In 'auto' mode, prefers Ego (within JARVIS's dedicated Ego space),
        lazily starting Ego if needed. Falls back to Chrome CDP (never Edge,
        never default browser profile) and states any fallback in the ActionResult.
        """
        from actions.browser.ego_space import _normalize_url, _urls_match, get_ego_space_manager
        from core import outcome

        clean_url = _normalize_url(url)
        if not clean_url:
            return outcome.failed("open_url", "No URL provided.")

        req_prov = (provider or "").strip().lower()
        if req_prov in ("edge", "msedge"):
            return outcome.failed("open_url", "Microsoft Edge is disabled. Jarvis only uses Brave.")
        if req_prov == "brave":
            req_prov = "chrome"

        explicit_allowed = config_manager.get_explicit_allowed_browser()
        if explicit_allowed:
            req_norm = "chrome" if req_prov == "cdp" else req_prov
            if req_norm and req_norm != explicit_allowed:
                return outcome.failed(
                    "open_url",
                    f"Browser '{req_prov}' is not allowed by Settings. Only '{explicit_allowed}' is allowed.",
                )
            mode = "manual"
            preferred = explicit_allowed
            auto_fallback = False
        else:
            cfg = config_manager.get_browser_provider_config()
            mode = cfg.get("mode", self._mode).lower()
            preferred = req_prov or (self._active_provider_name or cfg.get("preferred", "ego")).lower()
            auto_fallback = bool(cfg.get("auto_fallback", True)) and not bool(req_prov)

        # 1. Try Ego when preferred is ego (or auto mode)
        if preferred == "ego":
            ego_prov = self._providers.get("ego")
            if ego_prov is not None:
                ok, h_msg = ego_prov.check_health(timeout=1.5)
                if not ok and hasattr(ego_prov, "open_browser"):
                    # Lazily start Ego if installed
                    if ego_prov.open_browser(headed=False):
                        ok, h_msg = ego_prov.check_health(timeout=2.0, force=True)
                if ok:
                    res = get_ego_space_manager().open_url(
                        clean_url,
                        new_tab=new_tab,
                        reuse_if_open=reuse_if_open,
                        foreground=foreground,
                        purpose=purpose,
                        provider=ego_prov,
                        timeout=timeout,
                    )
                    return res
                if not auto_fallback and mode == "manual":
                    return outcome.failed("open_url", f"Ego browser unavailable: {config_manager.redact_secret(h_msg)}")

        # 2. Fallback or explicit Chrome CDP (never Edge, always JarvisProfile)
        fb_prov = self._providers.get("chrome") or self._providers.get("cdp")
        if fb_prov is None:
            return outcome.failed("open_url", "No healthy browser provider (Ego or Chrome CDP) is available.")

        fb_ok, fb_msg = fb_prov.check_health(timeout=2.0)
        if not fb_ok:
            return outcome.failed(
                "open_url",
                f"Ego unavailable and Chrome CDP fallback failed: {config_manager.redact_secret(fb_msg)}",
                fallback_from="ego" if preferred == "ego" else None,
            )

        try:
            if new_tab:
                fb_prov.new_tab(clean_url)
            else:
                fb_prov.navigate(clean_url)
            tabs = fb_prov.list_tabs() or []
            verified = any(_urls_match(clean_url, t.url) for t in tabs)
            fb_notice = (
                f"Ego was unavailable; opened {clean_url} in Chrome CDP fallback (JarvisProfile)."
                if preferred == "ego"
                else f"Opened {clean_url} in Chrome CDP (JarvisProfile)."
            )
            if verified:
                return outcome.done(
                    "open_url",
                    fb_notice,
                    url=clean_url,
                    provider=fb_prov.name,
                    fallback_from="ego" if preferred == "ego" else None,
                    verified=True,
                )
            return outcome.unverified(
                "open_url",
                fb_notice + " (tab verification unconfirmed)",
                url=clean_url,
                provider=fb_prov.name,
                fallback_from="ego" if preferred == "ego" else None,
            )
        except Exception as e:
            return outcome.failed(
                "open_url",
                f"Chrome CDP fallback failed opening {clean_url}: {config_manager.redact_secret(str(e))}",
                provider=fb_prov.name,
                fallback_from="ego" if preferred == "ego" else None,
            )

    # ── Diagnostics & Telemetry ───────────────────────────────────────────────

    def check_all_health(self) -> Dict[str, Tuple[bool, str]]:
        """Run health check against all registered browser engines."""
        results = {}
        for name, prov in self._providers.items():
            if name == "cdp":
                continue  # Alias for chrome/edge
            try:
                ok, msg = prov.check_health(timeout=1.5)
                results[name] = (ok, msg)
            except Exception as e:
                results[name] = (False, str(e))
        return results

    def get_status(self) -> BrowserStatus:
        """Return comprehensive status for active browser provider and environment."""
        prov = self.get_active_provider()
        st = prov.get_status()
        st.mode = self._mode
        cfg = config_manager.get_browser_provider_config()
        preferred = cfg.get("preferred", "ego").lower()
        st.is_fallback = (self._mode == "auto" and prov.name != preferred and not prov.name.startswith(preferred))
        st.switch_notice = self._last_switch_notice
        return st

    def restart_active_provider(self) -> str:
        prov = self.get_active_provider()
        try:
            prov.disconnect()
            prov.open_browser(headed=True)
            return f"Restarted {prov.name} browser engine."
        except Exception as e:
            return f"Error restarting {prov.name}: {e}"

    def disconnect_all(self) -> None:
        for prov in self._providers.values():
            try:
                prov.disconnect()
            except Exception:
                pass


def get_browser_provider_manager() -> BrowserProviderManager:
    """Public singleton accessor."""
    return BrowserProviderManager.get_instance()
