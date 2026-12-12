"""Tests for actions.browser.ego_space, BrowserProviderManager.open_url, and repo-wide URL guard."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from actions.browser.browser_models import SpaceInfo, TabInfo
from actions.browser.ego_provider import EgoLiteProvider
from actions.browser.ego_space import EgoSpaceManager
from actions.browser.provider_manager import BrowserProviderManager
from memory import config_manager


class FakeEgoBackend:
    """In-memory fake Ego backend simulating spaces, tabs, and failure modes."""

    def __init__(self, pre_existing_user_space: bool = True) -> None:
        self.spaces: dict[int, dict] = {}
        self.tabs_by_space: dict[int, list[TabInfo]] = {}
        self._next_space_id = 100
        self._next_tab_seq = 1
        self._lock = threading.Lock()
        self.create_calls = 0
        self.closed_tabs: list[tuple[int, str]] = []
        self.healthy = True
        self.drop_verify = False
        self.raise_on_open: Exception | None = None
        if pre_existing_user_space:
            self.spaces[1] = {"id": 1, "name": "User Personal Space", "ownership": "user"}
            self.tabs_by_space[1] = [TabInfo(index=0, title="User Mail", url="https://user.example.com", target_id="user-tab-0")]


class FakeEgoProvider:
    """Fake EgoLiteProvider backed by FakeEgoBackend."""

    def __init__(self, backend: FakeEgoBackend, clock=None) -> None:
        self.backend = backend
        self._clock = clock or time.monotonic
        self._active_space_id: int | str | None = None
        self._active_space_name: str = "JARVIS Workspace"
        self._health_cache = None
        self.health_probe_count = 0

    @property
    def name(self) -> str:
        return "ego"

    def invalidate_health_cache(self) -> None:
        self._health_cache = None

    def check_health(self, timeout: float = 2.0, force: bool = False):
        now = self._clock()
        if not force and self._health_cache is not None:
            ts, ok, msg = self._health_cache
            if (now - ts) < 15.0:
                return ok, msg
        self.health_probe_count += 1
        ok = self.backend.healthy
        msg = "Ego(lite) ok" if ok else "Ego(lite) unreachable"
        self._health_cache = (now, ok, msg)
        return ok, msg

    def open_browser(self, headed: bool = True, timeout: float | None = None) -> bool:
        return self.backend.healthy

    def bring_to_foreground(self, url: str | None = None) -> bool:
        return self.backend.healthy

    def list_spaces(self) -> list[SpaceInfo]:
        with self.backend._lock:
            time.sleep(0.005)
            return [
                SpaceInfo(
                    id=s["id"],
                    name=s["name"],
                    ownership=s["ownership"],
                    is_active=(s["id"] == self._active_space_id),
                )
                for s in self.backend.spaces.values()
            ]

    def create_space(self, name: str) -> SpaceInfo:
        with self.backend._lock:
            time.sleep(0.01)
            self.backend.create_calls += 1
            sid = self.backend._next_space_id
            self.backend._next_space_id += 1
            self.backend.spaces[sid] = {"id": sid, "name": name, "ownership": "agent"}
            self.backend.tabs_by_space[sid] = []
            self._active_space_id = sid
            self._active_space_name = name
            return SpaceInfo(id=sid, name=name, ownership="agent", is_active=True)

    def new_tab(self, url: str = "https://google.com") -> TabInfo:
        if self.backend.raise_on_open is not None:
            raise self.backend.raise_on_open
        with self.backend._lock:
            sid = int(self._active_space_id)
            tabs = self.backend.tabs_by_space.setdefault(sid, [])
            tid = f"ego-tab-{sid}-{self.backend._next_tab_seq}"
            self.backend._next_tab_seq += 1
            tab = TabInfo(index=len(tabs), title=url, url=url, target_id=tid, is_active=True)
            if not self.backend.drop_verify:
                tabs.append(tab)
            return tab

    def navigate(self, url: str) -> str:
        self.new_tab(url)
        return f"Navigated to {url}"

    def list_tabs(self) -> list[TabInfo]:
        with self.backend._lock:
            if self._active_space_id is None:
                return []
            return list(self.backend.tabs_by_space.get(int(self._active_space_id), []))

    def switch_tab(self, tab_index: int) -> str:
        return f"Switched to {tab_index}"

    def close_tab(self, tab_index: int | None = None, target_id: str | None = None) -> str:
        with self.backend._lock:
            sid = int(self._active_space_id)
            tabs = self.backend.tabs_by_space.get(sid, [])
            for i, t in enumerate(tabs):
                if (target_id and t.target_id == target_id) or (tab_index is not None and t.index == tab_index):
                    self.backend.closed_tabs.append((sid, t.target_id))
                    tabs.pop(i)
                    break
            return "Closed"


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    cfg = tmp_path / "api_keys.json"
    cfg.write_text(json.dumps({"ego_space_name": "JARVIS Workspace", "max_jarvis_tabs": 4}), encoding="utf-8")
    monkeypatch.setattr(config_manager, "CONFIG_FILE", cfg)
    monkeypatch.setattr(config_manager, "CONFIG_DIR", tmp_path)
    return cfg


def test_ensure_space_idempotent_under_20_concurrent_callers(isolated_config):
    backend = FakeEgoBackend()
    prov = FakeEgoProvider(backend)
    mgr = EgoSpaceManager(provider=prov)

    results: list[int] = []
    lock = threading.Lock()

    def worker():
        sp = mgr.ensure_space()
        with lock:
            results.append(sp.id)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert backend.create_calls == 1
    assert len(set(results)) == 1
    saved = json.loads(isolated_config.read_text(encoding="utf-8"))
    assert saved["ego_space_id"] == results[0]


def test_space_deleted_by_user_recreated_on_next_call(isolated_config):
    backend = FakeEgoBackend()
    prov = FakeEgoProvider(backend)
    mgr = EgoSpaceManager(provider=prov)

    sp1 = mgr.ensure_space()
    assert sp1.id in backend.spaces

    # User deletes the JARVIS space
    del backend.spaces[sp1.id]
    del backend.tabs_by_space[sp1.id]
    mgr.invalidate()

    sp2 = mgr.ensure_space()
    assert sp2.id != sp1.id
    assert sp2.id in backend.spaces
    assert backend.create_calls == 2


def test_open_url_youtube_search_gmail_open_app_all_land_in_jarvis_space(isolated_config):
    backend = FakeEgoBackend()
    prov = FakeEgoProvider(backend)
    space_mgr = EgoSpaceManager(provider=prov)

    bp_mgr = object.__new__(BrowserProviderManager)
    bp_mgr._lock = threading.Lock()
    bp_mgr._providers = {"ego": prov}
    bp_mgr._active_provider_name = "ego"
    bp_mgr._mode = "auto"
    bp_mgr._last_switch_notice = None
    bp_mgr._last_used_provider_name = "ego"

    with (
        patch("actions.browser.get_browser_provider_manager", return_value=bp_mgr),
        patch("actions.browser.provider_manager.get_browser_provider_manager", return_value=bp_mgr),
        patch("actions.browser.get_ego_space_manager", return_value=space_mgr),
        patch("actions.browser.ego_space.get_ego_space_manager", return_value=space_mgr),
    ):
        from actions import open_app, web_search, youtube_video

        # 1. Website via open_app
        r1 = open_app.open_app({"app_name": "https://example.com"})
        # 2. YouTube via youtube_video._open_url
        r2 = youtube_video._open_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        # 3. Web search result via web_search._open_search_result
        r3 = web_search._open_search_result("https://docs.python.org/3/")

    assert "status=done" in r1 and "verified=true" in r1.lower()
    assert "status=done" in r2 and "verified=true" in r2.lower()
    assert "status=done" in r3 and "verified=true" in r3.lower()

    jarvis_sid = space_mgr.ensure_space().id
    jarvis_urls = [t.url for t in backend.tabs_by_space[jarvis_sid]]
    assert "https://example.com" in jarvis_urls
    assert "https://www.youtube.com/watch?v=dQw4w9WgXcQ" in jarvis_urls
    assert "https://docs.python.org/3/" in jarvis_urls

    # User space (id=1) untouched
    assert [t.url for t in backend.tabs_by_space[1]] == ["https://user.example.com"]


def test_open_url_verification_done_unverified_failed(isolated_config):
    backend = FakeEgoBackend()
    prov = FakeEgoProvider(backend)
    mgr = EgoSpaceManager(provider=prov)

    # Done
    res_done = mgr.open_url("https://a.example.com")
    assert "status=done" in res_done
    assert "verified=true" in res_done.lower()

    # Unverified (tab not found on read-back)
    backend.drop_verify = True
    res_unver = mgr.open_url("https://b.example.com")
    assert "status=unverified" in res_unver

    # Failed (Ego crashed / threw mid-session)
    backend.drop_verify = False
    backend.raise_on_open = RuntimeError("Ego pipe broken")
    res_fail = mgr.open_url("https://c.example.com")
    assert "status=failed" in res_fail
    assert "Ego pipe broken" in res_fail


def test_fallback_to_chrome_cdp_is_reported_not_silent(isolated_config):
    backend = FakeEgoBackend()
    backend.healthy = False
    ego_prov = FakeEgoProvider(backend)

    chrome_prov = MagicMock()
    chrome_prov.name = "chrome_cdp"
    chrome_prov.check_health.return_value = (True, "Chrome CDP connected")
    chrome_prov.list_tabs.return_value = [TabInfo(index=0, title="Test", url="https://fallback.example.com", target_id="c0")]

    bp_mgr = object.__new__(BrowserProviderManager)
    bp_mgr._lock = threading.Lock()
    bp_mgr._providers = {"ego": ego_prov, "chrome": chrome_prov, "cdp": chrome_prov}
    bp_mgr._active_provider_name = "ego"
    bp_mgr._mode = "auto"
    bp_mgr._last_switch_notice = None
    bp_mgr._last_used_provider_name = None

    res = bp_mgr.open_url("https://fallback.example.com")
    assert "status=done" in res
    assert "provider=chrome_cdp" in res
    assert "fallback_from=ego" in res
    assert "Chrome CDP fallback" in res


def test_repo_wide_guard_no_direct_webbrowser_or_url_startfile_outside_actions_browser():
    root = Path(__file__).resolve().parent.parent
    forbidden_webbrowser = re.compile(r"\bwebbrowser\.open\s*\(")
    forbidden_url_startfile = re.compile(r'os\.startfile\s*\(\s*["\']https?://')
    violations: list[str] = []

    for folder in ("actions", "plugins", "core", "gui"):
        base = root / folder
        if not base.exists():
            continue
        for py in base.rglob("*.py"):
            rel = py.relative_to(root).as_posix()
            if rel.startswith("actions/browser/"):
                continue
            text = py.read_text(encoding="utf-8", errors="ignore")
            for lineno, line in enumerate(text.splitlines(), start=1):
                if forbidden_webbrowser.search(line) or forbidden_url_startfile.search(line):
                    violations.append(f"{rel}:{lineno}: {line.strip()}")

    assert not violations, f"Forbidden direct URL opener(s) found:\n" + "\n".join(violations)


def test_health_check_ttl_caching_and_invalidation(isolated_config):
    now = [100.0]
    backend = FakeEgoBackend()
    prov = FakeEgoProvider(backend, clock=lambda: now[0])

    assert prov.check_health()[0] is True
    assert prov.health_probe_count == 1

    # Within TTL -> cached
    now[0] += 5.0
    assert prov.check_health()[0] is True
    assert prov.health_probe_count == 1

    # Invalidated on failure -> re-probes immediately
    prov.invalidate_health_cache()
    assert prov.check_health()[0] is True
    assert prov.health_probe_count == 2


def test_tab_cap_cleanup_only_closes_jarvis_owned_tabs(isolated_config):
    backend = FakeEgoBackend()
    prov = FakeEgoProvider(backend)
    mgr = EgoSpaceManager(provider=prov)

    # max_jarvis_tabs is 4 in isolated_config
    for i in range(6):
        mgr.open_url(f"https://site{i}.example.com", purpose="test")

    # Oldest JARVIS tabs were closed; user space (id=1) untouched
    assert len(backend.closed_tabs) == 2
    assert all(sid != 1 for sid, _ in backend.closed_tabs)
    assert len(backend.tabs_by_space[1]) == 1


def test_focus_mode_protects_in_use_jarvis_tab_unless_blocked(isolated_config):
    from plugins import _focus_mode

    backend = FakeEgoBackend()
    prov = FakeEgoProvider(backend)
    mgr = EgoSpaceManager(provider=prov)
    mgr.open_url("https://docs.python.org/3/", purpose="research")
    # Update tracked title to match foreground window title
    for tab in mgr._tracked_tabs.values():
        tab.title = "Python 3 Documentation"

    with (
        patch("actions.browser.ego_space.get_ego_space_manager", return_value=mgr),
        patch.object(_focus_mode, "_get_foreground_window_info", return_value=("Python 3 Documentation - Ego", "ego.exe", 123)),
    ):
        closed, reason = _focus_mode.close_active_distraction_tab_mvp(
            blocked_keywords=["youtube.com", "instagram.com"],
            warn_first=False,
        )
    assert closed is False
    assert "JARVIS tab" in reason


def test_no_secrets_in_ego_space_logs(isolated_config, caplog):
    secret = "AIzaSySecretToken12345678901234567890"
    backend = FakeEgoBackend()
    backend.raise_on_open = RuntimeError(f"Auth token leaked: {secret}")
    prov = FakeEgoProvider(backend)
    mgr = EgoSpaceManager(provider=prov)

    with (
        patch.object(config_manager, "get_gemini_key", return_value=secret),
        caplog.at_level(logging.DEBUG),
    ):
        res = mgr.open_url("https://secret.example.com")

    assert "status=failed" in res
    assert secret not in res
    for rec in caplog.records:
        assert secret not in rec.getMessage()


def test_warm_second_open_is_faster_than_first(isolated_config):
    backend = FakeEgoBackend()
    prov = FakeEgoProvider(backend)
    mgr = EgoSpaceManager(provider=prov)

    r1 = mgr.open_url("https://first.example.com")
    t1 = mgr.get_last_timings()
    r2 = mgr.open_url("https://second.example.com")
    t2 = mgr.get_last_timings()
    r3 = mgr.open_url("https://third.example.com")
    t3 = mgr.get_last_timings()

    assert "status=done" in r1 and "status=done" in r2 and "status=done" in r3
    assert t2["space_ensure_ms"] < t1["space_ensure_ms"]
    assert t3["space_ensure_ms"] < t1["space_ensure_ms"]
