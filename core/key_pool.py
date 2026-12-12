"""Thread-safe round-robin Gemini API key pool with per-(key, model, pool) cooldowns."""

from __future__ import annotations

import hashlib
import logging
import os
import random
import threading
import time
from typing import Any, Callable, Optional

from memory import config_manager

logger = logging.getLogger(__name__)

# Reuse existing cooldown constants from core.gemini semantics
QUOTA_COOLDOWN_SECONDS = 300.0
QUOTA_COOLDOWN_CAP_SECONDS = 3600.0
UNAVAILABLE_COOLDOWN_SECONDS = 30 * 60.0
GONE_COOLDOWN_SECONDS = 6 * 60 * 60.0

VALID_FAILURE_KINDS = frozenset({"quota", "unavailable", "invalid_argument", "auth"})
VALID_POOLS = frozenset({"rest", "live"})


def key_fingerprint(key: str) -> str:
    """Return a short non-reversible fingerprint for a key (never exposes raw key)."""
    if not key:
        return "none"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def _default_client_factory(api_key: str, timeout_ms: int, api_version: Optional[str]) -> Any:
    from google import genai
    from google.genai import types as gtypes

    if api_version:
        http_opts: Any = {"api_version": api_version}
        if timeout_ms and timeout_ms > 0:
            http_opts = gtypes.HttpOptions(timeout=max(10_000, int(timeout_ms)), api_version=api_version)
    else:
        http_opts = gtypes.HttpOptions(timeout=max(10_000, int(timeout_ms)))
    return genai.Client(api_key=api_key, http_options=http_opts)


class KeyPool:
    """Thread-safe round-robin pool across configured Gemini API keys.

    - Safe to call from both the asyncio voice loop and worker/executor threads.
    - Never blocks on network I/O; hot-reloads via config file mtime check.
    - Tracks cooldowns per (key_index, model, pool) where pool is 'rest' or 'live'.
    - Caches one genai.Client lazily per (key, timeout_ms, api_version).
    """

    def __init__(
        self,
        keys_loader: Optional[Callable[[], list[str]]] = None,
        clock: Optional[Callable[[], float]] = None,
        rng: Optional[random.Random] = None,
        client_factory: Optional[Callable[[str, int, Optional[str]], Any]] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._keys_loader = keys_loader or config_manager.get_gemini_keys
        self._is_default_loader = keys_loader is None
        self._clock = clock or time.monotonic
        self._rng = rng or random.Random()
        self._client_factory = client_factory or _default_client_factory

        self._keys: list[str] = []
        self._rr_index: int = 0
        self._cooldowns: dict[tuple[int, str, str], float] = {}
        self._fail_counts: dict[tuple[int, str, str], int] = {}
        self._disabled: set[int] = set()
        self._clients: dict[tuple[str, int, Optional[str]], Any] = {}
        self._live_key_index: Optional[int] = None

        self._last_mtime_ns: Optional[int] = None
        self._last_env_sig: Optional[tuple[str, ...]] = None
        self._loaded_once = False

    def _config_signature(self) -> tuple[Optional[int], tuple[str, ...]]:
        mtime_ns: Optional[int] = None
        try:
            if config_manager.CONFIG_FILE.exists():
                mtime_ns = config_manager.CONFIG_FILE.stat().st_mtime_ns
        except OSError:
            mtime_ns = None
        env_sig = (
            os.environ.get("GEMINI_API_KEY", ""),
            os.environ.get("GEMINI_API_KEYS", ""),
            os.environ.get("GEMINI_WORKER_KEY_1", ""),
            os.environ.get("GEMINI_WORKER_KEY_2", ""),
        )
        return mtime_ns, env_sig

    def _maybe_reload_locked(self, force: bool = False) -> None:
        if self._is_default_loader:
            mtime_ns, env_sig = self._config_signature()
            if (
                not force
                and self._loaded_once
                and mtime_ns == self._last_mtime_ns
                and env_sig == self._last_env_sig
            ):
                return
            self._last_mtime_ns = mtime_ns
            self._last_env_sig = env_sig
        elif not force and self._loaded_once:
            return

        try:
            new_keys = [k.strip() for k in (self._keys_loader() or []) if isinstance(k, str) and k.strip()]
        except Exception as e:
            logger.warning("[KeyPool] Failed to reload keys: %s", self.redact(str(e)))
            self._loaded_once = True
            return

        if new_keys != self._keys or force:
            old_set = set(self._keys)
            new_set = set(new_keys)
            removed = old_set - new_set
            if removed:
                for ck in [k for k in self._clients if k[0] in removed]:
                    self._clients.pop(ck, None)
            # Config changed: re-enable any auth-disabled keys and clear stale cooldowns
            self._disabled.clear()
            if new_keys != self._keys:
                self._cooldowns.clear()
                self._fail_counts.clear()
                if self._rr_index >= len(new_keys):
                    self._rr_index = 0
                if self._live_key_index is not None and self._live_key_index >= len(new_keys):
                    self._live_key_index = None
            self._keys = new_keys
        elif force:
            self._disabled.clear()

        self._loaded_once = True

    def reload(self, force: bool = True) -> None:
        """Reload keys from config_manager."""
        with self._lock:
            self._maybe_reload_locked(force=force)

    @property
    def size(self) -> int:
        with self._lock:
            self._maybe_reload_locked()
            return len(self._keys)

    def redact(self, text: str) -> str:
        """Redact all pool keys and known secret patterns from text."""
        if not isinstance(text, str) or not text:
            return text
        out = config_manager.redact_secret(text)
        for k in self._keys:
            if k and len(k) >= 4 and k in out:
                out = out.replace(k, "[REDACTED_API_KEY]")
        return out

    def set_live_key_index(self, index: Optional[int]) -> None:
        with self._lock:
            self._live_key_index = index

    def get_live_key_index(self) -> Optional[int]:
        with self._lock:
            return self._live_key_index

    def _is_cooling_locked(self, index: int, model: str, pool: str, now: float) -> bool:
        key = (index, model, pool)
        until = self._cooldowns.get(key)
        if until is None:
            return False
        if now < until:
            return True
        self._cooldowns.pop(key, None)
        return False

    def next_key(
        self,
        model: str,
        pool: str = "rest",
        prefer: Optional[int] = None,
        avoid: Optional[int] = None,
    ) -> Optional[tuple[int, str]]:
        """Select the next healthy key via round-robin, skipping cooling/disabled keys.

        If ``prefer`` is provided and that key index is healthy, it is returned.
        If ``avoid`` is provided (e.g. the key serving the live voice session),
        it is skipped unless no other healthy key is available.
        """
        pool_norm = pool if pool in VALID_POOLS else "rest"
        with self._lock:
            self._maybe_reload_locked()
            n = len(self._keys)
            if n == 0:
                return None

            now = self._clock()
            healthy = [
                i
                for i in range(n)
                if i not in self._disabled and not self._is_cooling_locked(i, model, pool_norm, now)
            ]
            if not healthy:
                return None

            if prefer is not None and 0 <= prefer < n and prefer in healthy:
                return prefer, self._keys[prefer]

            candidates = healthy
            if avoid is not None:
                non_avoid = [i for i in healthy if i != avoid]
                if non_avoid:
                    candidates = non_avoid

            candidate_set = set(candidates)
            start = self._rr_index % n
            chosen: Optional[int] = None
            for offset in range(n):
                idx = (start + offset) % n
                if idx in candidate_set:
                    chosen = idx
                    break

            if chosen is None:
                return None

            self._rr_index = (chosen + 1) % n
            return chosen, self._keys[chosen]

    def report_success(self, index: int, model: str, pool: str = "rest") -> None:
        pool_norm = pool if pool in VALID_POOLS else "rest"
        with self._lock:
            self._maybe_reload_locked()
            k = (index, model, pool_norm)
            self._cooldowns.pop(k, None)
            self._fail_counts.pop(k, None)

    def report_failure(self, index: int, model: str, pool: str = "rest", kind: str = "quota") -> None:
        pool_norm = pool if pool in VALID_POOLS else "rest"
        kind_norm = kind if kind in VALID_FAILURE_KINDS else "quota"
        with self._lock:
            self._maybe_reload_locked()
            if index < 0 or index >= len(self._keys):
                return

            if kind_norm == "invalid_argument":
                # Config/capability mismatch (e.g. _tuned_live/_enhanced_live), not a key fault
                return

            if kind_norm == "auth":
                self._disabled.add(index)
                fp = key_fingerprint(self._keys[index])
                logger.warning("[KeyPool] Key #%d (fp=%s) disabled due to auth failure until config reload.", index, fp)
                return

            k = (index, model, pool_norm)
            count = self._fail_counts.get(k, 0)
            self._fail_counts[k] = count + 1

            if kind_norm == "quota":
                base = QUOTA_COOLDOWN_SECONDS
                cap = QUOTA_COOLDOWN_CAP_SECONDS
            else:  # unavailable
                base = UNAVAILABLE_COOLDOWN_SECONDS
                cap = GONE_COOLDOWN_SECONDS

            dur = min(cap, base * (2 ** min(count, 4)))
            jitter = self._rng.uniform(0.0, 0.15)
            dur = dur * (1.0 + jitter)
            self._cooldowns[k] = self._clock() + dur

            fp = key_fingerprint(self._keys[index])
            logger.info(
                "[KeyPool] Key #%d (fp=%s) cooling for %.1fs on (%s, %s) [kind=%s].",
                index,
                fp,
                dur,
                model,
                pool_norm,
                kind_norm,
            )

    def get_client(
        self,
        index: int,
        timeout_ms: int = 10_000,
        api_version: Optional[str] = None,
    ) -> Any:
        """Lazily construct and cache one genai.Client per (key, timeout_ms, api_version)."""
        with self._lock:
            self._maybe_reload_locked()
            if index < 0 or index >= len(self._keys):
                raise IndexError(f"Key index {index} out of range (pool size {len(self._keys)})")
            raw_key = self._keys[index]
            eff_timeout = max(10_000, int(timeout_ms))
            cache_key = (raw_key, eff_timeout, api_version)
            client = self._clients.get(cache_key)

        if client is not None:
            return client

        new_client = self._client_factory(raw_key, eff_timeout, api_version)
        with self._lock:
            existing = self._clients.get(cache_key)
            if existing is not None:
                return existing
            self._clients[cache_key] = new_client
            return new_client

    def status(self) -> dict[str, Any]:
        """Return per-key health/cooldown status with redacted fingerprints only."""
        with self._lock:
            self._maybe_reload_locked()
            now = self._clock()
            items: list[dict[str, Any]] = []
            for i, raw_key in enumerate(self._keys):
                fp = key_fingerprint(raw_key)
                if i in self._disabled:
                    state = "disabled"
                    active_cools: dict[str, float] = {}
                else:
                    active_cools = {}
                    expired: list[tuple[int, str, str]] = []
                    for (k_idx, model, pool), until in self._cooldowns.items():
                        if k_idx != i:
                            continue
                        rem = until - now
                        if rem > 0:
                            active_cools[f"{pool}:{model}"] = round(rem, 1)
                        else:
                            expired.append((k_idx, model, pool))
                    for exp_k in expired:
                        self._cooldowns.pop(exp_k, None)
                    state = "cooling" if active_cools else "healthy"

                items.append({
                    "index": i,
                    "fingerprint": fp,
                    "state": state,
                    "is_live": i == self._live_key_index,
                    "cooldowns": active_cools,
                })

            return {
                "total_keys": len(self._keys),
                "live_key_index": self._live_key_index,
                "keys": items,
            }


_GLOBAL_POOL: Optional[KeyPool] = None
_GLOBAL_POOL_LOCK = threading.Lock()


def get_key_pool() -> KeyPool:
    """Return the process-wide KeyPool singleton."""
    global _GLOBAL_POOL
    with _GLOBAL_POOL_LOCK:
        if _GLOBAL_POOL is None:
            _GLOBAL_POOL = KeyPool()
        return _GLOBAL_POOL


def key_pool_status() -> dict[str, Any]:
    """Return current status of the global KeyPool (safe for logs/UI/system_status)."""
    return get_key_pool().status()
