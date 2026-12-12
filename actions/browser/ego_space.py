"""Authoritative JARVIS Ego Space manager, tab bookkeeper, and verified URL opener."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from actions.browser.browser_models import SpaceInfo, TabInfo
from core import outcome
from memory import config_manager

logger = logging.getLogger("ego_space")


@dataclass
class TrackedTab:
    target_id: str
    url: str
    title: str = ""
    purpose: str = ""
    tab_index: int = 0
    opened_at: float = field(default_factory=time.time)
    last_used_at: float = field(default_factory=time.time)


def _normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if not raw.startswith(("http://", "https://", "file://", "about:")):
        raw = f"https://{raw}"
    return raw


def _urls_match(expected: str, actual: str) -> bool:
    if not expected or not actual:
        return False
    e = expected.strip().rstrip("/").lower()
    a = actual.strip().rstrip("/").lower()
    if e == a or e in a or a in e:
        return True
    try:
        pe = urlparse(e)
        pa = urlparse(a)
        if pe.netloc and pa.netloc and pe.netloc == pa.netloc:
            if not pe.path or pe.path == "/" or pe.path in pa.path:
                return True
    except Exception:
        pass
    return False


class EgoSpaceManager:
    """Thread-safe owner of JARVIS's dedicated Ego space and JARVIS-opened tabs."""

    _instance: Optional[EgoSpaceManager] = None
    _singleton_lock = threading.Lock()

    def __init__(self, provider: Any = None, clock: Any = None) -> None:
        self._lock = threading.RLock()
        self._provider = provider
        self._clock = clock or time.monotonic
        self._warm_space: Optional[SpaceInfo] = None
        self._last_space_verified_ts: float = 0.0
        self._tracked_tabs: Dict[str, TrackedTab] = {}
        self._last_timings: Dict[str, float] = {}

    @classmethod
    def get_instance(cls) -> EgoSpaceManager:
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def _get_provider(self, provider: Any = None) -> Any:
        if provider is not None:
            return provider
        if self._provider is not None:
            return self._provider
        from actions.browser.provider_manager import get_browser_provider_manager

        return get_browser_provider_manager().get_provider("ego")

    def invalidate(self) -> None:
        """Invalidate cached space binding (e.g. after Ego crash or space deletion)."""
        with self._lock:
            self._warm_space = None
            self._last_space_verified_ts = 0.0

    def ensure_space(self, provider: Any = None, force_refresh: bool = False) -> SpaceInfo:
        """Idempotently find or create JARVIS's dedicated Ego space.

        Looks up by persisted ego_space_id first, then by ego_space_name.
        Recreates cleanly if the user deleted it. Thread-safe with no duplicate race.
        """
        with self._lock:
            prov = self._get_provider(provider)
            cfg = config_manager.get_ego_space_config()
            space_name = cfg["ego_space_name"]
            persisted_id = cfg["ego_space_id"]
            ttl = cfg["ego_health_ttl_seconds"]
            now = self._clock()

            if (
                not force_refresh
                and self._warm_space is not None
                and (now - self._last_space_verified_ts) < ttl
                and getattr(prov, "_active_space_id", None) == self._warm_space.id
            ):
                return self._warm_space

            spaces = prov.list_spaces() or []
            matched: Optional[SpaceInfo] = None

            if persisted_id is not None:
                for sp in spaces:
                    if str(sp.id) == str(persisted_id):
                        matched = sp
                        break

            if matched is None:
                for sp in spaces:
                    if sp.name == space_name and getattr(sp, "ownership", "agent") == "agent":
                        matched = sp
                        break
                if matched is None:
                    for sp in spaces:
                        if sp.name == space_name:
                            matched = sp
                            break

            if matched is None:
                created = prov.create_space(space_name)
                if isinstance(created, SpaceInfo):
                    matched = created
                else:
                    # Re-query if create_space returned a string
                    spaces_after = prov.list_spaces() or []
                    for sp in spaces_after:
                        if sp.name == space_name:
                            matched = sp
                            break
                    if matched is None:
                        raise RuntimeError(f"Failed to create Ego space '{space_name}': {created}")

            if hasattr(prov, "_active_space_id"):
                prov._active_space_id = matched.id
            if hasattr(prov, "_active_space_name"):
                prov._active_space_name = matched.name or space_name

            if str(persisted_id) != str(matched.id):
                try:
                    config_manager.save_ego_space_id(matched.id, matched.name or space_name)
                except Exception as e:
                    logger.debug("Could not persist ego_space_id: %s", config_manager.redact_secret(str(e)))

            self._warm_space = matched
            self._last_space_verified_ts = self._clock()
            return matched

    def _enforce_tab_cap_locked(self, prov: Any, max_tabs: int) -> None:
        """Close oldest-idle JARVIS-owned tabs if tracked count exceeds max_tabs."""
        if max_tabs <= 0 or len(self._tracked_tabs) < max_tabs:
            return
        ordered = sorted(self._tracked_tabs.values(), key=lambda t: t.last_used_at)
        while len(self._tracked_tabs) >= max_tabs and ordered:
            victim = ordered.pop(0)
            try:
                if hasattr(prov, "close_tab"):
                    try:
                        prov.close_tab(tab_index=victim.tab_index, target_id=victim.target_id)
                    except TypeError:
                        prov.close_tab(tab_index=victim.tab_index)
            except Exception as e:
                logger.debug("Tab cap cleanup failed for %s: %s", victim.target_id, config_manager.redact_secret(str(e)))
            self._tracked_tabs.pop(victim.target_id, None)

    def _record_timings(self, timings: Dict[str, float], url: str) -> None:
        self._last_timings = dict(timings)
        try:
            from core.telemetry_service import get_event_bus

            total_ms = sum(timings.values())
            get_event_bus().emit_action(
                label=f"ego.open_url {urlparse(url).netloc or url[:30]}",
                category="BR",
                duration_ms=total_ms,
                success=True,
            )
        except Exception:
            pass

    def get_last_timings(self) -> Dict[str, float]:
        with self._lock:
            return dict(self._last_timings)

    def get_tracked_tabs(self) -> List[TrackedTab]:
        with self._lock:
            return list(self._tracked_tabs.values())

    def is_jarvis_tab(self, url: str = "", title: str = "") -> bool:
        """Return True if the given URL or title matches an active JARVIS-owned tab."""
        u_low = (url or "").strip().lower()
        t_low = (title or "").strip().lower()
        with self._lock:
            for tab in self._tracked_tabs.values():
                if u_low and _urls_match(tab.url, u_low):
                    return True
                if t_low and tab.title and tab.title.strip().lower() in t_low:
                    return True
        return False

    def open_url(
        self,
        url: str,
        *,
        new_tab: bool = True,
        reuse_if_open: bool = False,
        foreground: bool = False,
        purpose: str = "",
        provider: Any = None,
        timeout: Optional[float] = None,
    ) -> str:
        """Open a URL strictly inside the JARVIS Ego space and verify it landed there."""
        clean_url = _normalize_url(url)
        if not clean_url:
            return outcome.failed("open_url", "No URL provided.")

        timings: Dict[str, float] = {}
        with self._lock:
            prov = self._get_provider(provider)
            cfg = config_manager.get_ego_space_config()
            max_tabs = cfg["max_jarvis_tabs"]

            # 1. Ensure JARVIS space
            t0 = self._clock()
            try:
                space = self.ensure_space(provider=prov)
            except Exception as e:
                timings["space_ensure_ms"] = round((self._clock() - t0) * 1000.0, 2)
                self.invalidate()
                if hasattr(prov, "invalidate_health_cache"):
                    prov.invalidate_health_cache()
                return outcome.failed(
                    "open_url",
                    f"Could not ensure JARVIS Ego space: {config_manager.redact_secret(str(e))}",
                    timings=timings,
                )
            timings["space_ensure_ms"] = round((self._clock() - t0) * 1000.0, 2)

            # 2. Reuse existing tab in JARVIS space if requested
            t_open0 = self._clock()
            reused_tab: Optional[TabInfo] = None
            if reuse_if_open:
                try:
                    existing_tabs = prov.list_tabs() or []
                    for tb in existing_tabs:
                        if _urls_match(clean_url, tb.url):
                            reused_tab = tb
                            if hasattr(prov, "switch_tab"):
                                prov.switch_tab(tb.index)
                            break
                except Exception:
                    reused_tab = None

            opened_info: Any = None
            if reused_tab is None:
                self._enforce_tab_cap_locked(prov, max_tabs)
                try:
                    if new_tab:
                        opened_info = prov.new_tab(clean_url)
                    else:
                        opened_info = prov.navigate(clean_url)
                except Exception as e:
                    timings["open_ms"] = round((self._clock() - t_open0) * 1000.0, 2)
                    self.invalidate()
                    if hasattr(prov, "invalidate_health_cache"):
                        prov.invalidate_health_cache()
                    return outcome.failed(
                        "open_url",
                        f"Failed to open URL in Ego space '{space.name}': {config_manager.redact_secret(str(e))}",
                        space_id=space.id,
                        space_name=space.name,
                        timings=timings,
                    )

                if isinstance(opened_info, str) and opened_info.startswith("[Ego Error]"):
                    timings["open_ms"] = round((self._clock() - t_open0) * 1000.0, 2)
                    self.invalidate()
                    if hasattr(prov, "invalidate_health_cache"):
                        prov.invalidate_health_cache()
                    return outcome.failed(
                        "open_url",
                        config_manager.redact_secret(opened_info),
                        space_id=space.id,
                        space_name=space.name,
                        timings=timings,
                    )

            if foreground and hasattr(prov, "bring_to_foreground"):
                try:
                    # Never pass url to bring_to_foreground so Ego GUI doesn't open a duplicate tab in user space
                    prov.bring_to_foreground()
                except Exception as e:
                    logger.debug("bring_to_foreground failed: %s", config_manager.redact_secret(str(e)))

            timings["open_ms"] = round((self._clock() - t_open0) * 1000.0, 2)

            # 3. Verify tab actually exists in JARVIS space
            t_ver0 = self._clock()
            verified_tab: Optional[TabInfo] = None
            try:
                space_tabs = prov.list_tabs() or []
                for tb in space_tabs:
                    if _urls_match(clean_url, tb.url):
                        verified_tab = tb
                        break
            except Exception as e:
                logger.debug("Tab verification list_tabs failed: %s", config_manager.redact_secret(str(e)))
                space_tabs = []

            timings["verify_ms"] = round((self._clock() - t_ver0) * 1000.0, 2)
            self._record_timings(timings, clean_url)

            now_wall = time.time()
            if verified_tab is not None:
                tid = verified_tab.target_id or f"space-{space.id}-tab-{verified_tab.index}"
                self._tracked_tabs[tid] = TrackedTab(
                    target_id=tid,
                    url=verified_tab.url or clean_url,
                    title=verified_tab.title or "",
                    purpose=purpose,
                    tab_index=verified_tab.index,
                    opened_at=self._tracked_tabs[tid].opened_at if tid in self._tracked_tabs else now_wall,
                    last_used_at=now_wall,
                )
                return outcome.done(
                    "open_url",
                    f"Opened {clean_url} in Ego space '{space.name}'.",
                    url=verified_tab.url or clean_url,
                    provider="ego",
                    space_id=space.id,
                    space_name=space.name,
                    tab_index=verified_tab.index,
                    target_id=tid,
                    verified=True,
                    timings=timings,
                )

            # Request went out without raising, but could not confirm in space's tab list
            if isinstance(opened_info, TabInfo):
                tid = opened_info.target_id or f"space-{space.id}-tab-{opened_info.index}"
                self._tracked_tabs[tid] = TrackedTab(
                    target_id=tid,
                    url=opened_info.url or clean_url,
                    title=opened_info.title or "",
                    purpose=purpose,
                    tab_index=opened_info.index,
                    opened_at=now_wall,
                    last_used_at=now_wall,
                )

            return outcome.unverified(
                "open_url",
                f"Requested opening {clean_url} in Ego space '{space.name}', but tab could not be verified in space.",
                url=clean_url,
                provider="ego",
                space_id=space.id,
                space_name=space.name,
                timings=timings,
            )


def get_ego_space_manager() -> EgoSpaceManager:
    """Return the singleton EgoSpaceManager."""
    return EgoSpaceManager.get_instance()
