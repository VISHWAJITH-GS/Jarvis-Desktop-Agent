"""
services/file_index/crawler.py — Lazy low-priority os.scandir crawler + watchdog incremental updater.
"""

from __future__ import annotations

import ctypes
import os
import platform
import threading
import time
from pathlib import Path
from typing import Optional

from services.file_index.known_folders import get_all_known_folders
from services.file_index.rules import classify_kind, is_secret_path, should_skip_dir
from services.file_index.store import FileIndexStore

try:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    _HAS_WATCHDOG = True
except ImportError:
    FileSystemEventHandler = object  # type: ignore[misc,assignment]
    Observer = None  # type: ignore[misc,assignment]
    _HAS_WATCHDOG = False


def _lower_thread_priority() -> None:
    """Best-effort lower current thread priority so indexing stays unobtrusive."""
    try:
        if platform.system() == "Windows":
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.GetCurrentThread()
            # THREAD_PRIORITY_BELOW_NORMAL = -1
            kernel32.SetThreadPriority(handle, -1)
    except Exception:
        pass


def default_crawl_roots(extra_roots: Optional[list[str]] = None) -> list[Path]:
    """Return deduplicated existing root folders (resolved known folders + user-added roots)."""
    candidates: list[Path] = list(get_all_known_folders().values())
    if extra_roots:
        for r in extra_roots:
            if r:
                candidates.append(Path(r).expanduser())

    dedup: list[Path] = []
    seen_resolved: set[Path] = set()
    for p in candidates:
        try:
            if not p.exists() or not p.is_dir():
                continue
            rp = p.resolve()
            if rp not in seen_resolved:
                seen_resolved.add(rp)
                dedup.append(rp)
        except Exception:
            continue
    return dedup


class _IndexWatchHandler(FileSystemEventHandler):
    """Watchdog event handler applying incremental file-index updates."""

    def __init__(self, store: FileIndexStore, root_map: list[Path]):
        super().__init__()
        self._store = store
        self._roots = root_map

    def _find_root(self, p: Path) -> str:
        for r in self._roots:
            try:
                if p == r or p.is_relative_to(r):
                    return str(r)
            except Exception:
                continue
        return str(p.parent)

    def _upsert_single(self, path_str: str) -> None:
        p = Path(path_str)
        if is_secret_path(p):
            return
        # Skip if any parent dir is in SKIP_SEARCH_DIRS or dot-hidden
        for part in p.parts[:-1]:
            # Ignore drive anchor like "C:\\"
            if part.endswith((":\\", ":/", ":")):
                continue
            if should_skip_dir(part):
                return
        try:
            if not p.exists():
                return
            st = p.stat()
            is_dir = p.is_dir()
            if is_dir and should_skip_dir(p.name):
                return
            ext = "" if is_dir else p.suffix.lower()
            row = (
                str(p),
                p.name,
                ext,
                str(p.parent),
                0 if is_dir else int(st.st_size),
                float(st.st_mtime),
                1 if is_dir else 0,
                classify_kind(ext, is_dir),
                self._find_root(p),
            )
            self._store.upsert_batch([row])
            self._store.set_last_crawl_ts(time.time())
        except Exception:
            pass

    def on_created(self, event) -> None:  # type: ignore[override]
        self._upsert_single(event.src_path)

    def on_modified(self, event) -> None:  # type: ignore[override]
        if not getattr(event, "is_directory", False):
            self._upsert_single(event.src_path)

    def on_deleted(self, event) -> None:  # type: ignore[override]
        self._store.delete_path(event.src_path)
        self._store.set_last_crawl_ts(time.time())

    def on_moved(self, event) -> None:  # type: ignore[override]
        self._store.delete_path(event.src_path)
        dest = getattr(event, "dest_path", "")
        if dest:
            self._upsert_single(dest)


class IndexCrawler:
    """Background os.scandir crawler + optional watchdog observer."""

    def __init__(
        self,
        store: FileIndexStore,
        *,
        batch_size: int = 500,
        rescan_interval_s: float = 300.0,
        enable_watchdog: bool = True,
    ):
        self.store = store
        self.batch_size = max(50, batch_size)
        self.rescan_interval_s = rescan_interval_s
        self.enable_watchdog = enable_watchdog

        self._lock = threading.Lock()
        self._crawl_thread: Optional[threading.Thread] = None
        self._crawling = False
        self._stop_event = threading.Event()
        self._observer = None
        self._watch_roots: list[Path] = []

    def index_age(self) -> Optional[float]:
        last = self.store.get_last_crawl_ts()
        if last is None:
            return None
        return max(0.0, time.time() - last)

    def crawl_roots_sync(self, roots: Optional[list[Path]] = None) -> dict[str, int]:
        """Synchronously scan roots via os.scandir and update SQLite store."""
        target_roots = roots if roots is not None else default_crawl_roots(self.store.get_configured_roots())
        scanned_files = 0
        scanned_dirs = 0
        batch: list[tuple[str, str, str, str, int, float, int, str, str]] = []

        for root in target_roots:
            if self._stop_event.is_set():
                break
            root_str = str(root)
            seen_paths: set[str] = set()
            stack: list[Path] = [root]

            while stack and not self._stop_event.is_set():
                cur_dir = stack.pop()
                try:
                    with os.scandir(cur_dir) as it:
                        for entry in it:
                            if self._stop_event.is_set():
                                break
                            name = entry.name
                            try:
                                is_dir = entry.is_dir(follow_symlinks=False)
                            except OSError:
                                continue

                            if is_dir:
                                if should_skip_dir(name):
                                    continue
                                scanned_dirs += 1
                                try:
                                    st = entry.stat(follow_symlinks=False)
                                    epath = entry.path
                                    seen_paths.add(epath)
                                    batch.append(
                                        (epath, name, "", str(cur_dir), 0, float(st.st_mtime), 1, "folder", root_str)
                                    )
                                except OSError:
                                    pass
                                stack.append(Path(entry.path))
                            else:
                                if name.startswith(".") and name.lower() == ".env":
                                    continue
                                if is_secret_path(entry.path):
                                    continue
                                scanned_files += 1
                                try:
                                    st = entry.stat(follow_symlinks=False)
                                    epath = entry.path
                                    ext = Path(name).suffix.lower()
                                    seen_paths.add(epath)
                                    batch.append(
                                        (
                                            epath,
                                            name,
                                            ext,
                                            str(cur_dir),
                                            int(st.st_size),
                                            float(st.st_mtime),
                                            0,
                                            classify_kind(ext, False),
                                            root_str,
                                        )
                                    )
                                except OSError:
                                    continue

                            if len(batch) >= self.batch_size:
                                self.store.upsert_batch(batch)
                                batch.clear()
                except (PermissionError, OSError):
                    continue

            if batch:
                self.store.upsert_batch(batch)
                batch.clear()

            if not self._stop_event.is_set():
                self.store.delete_missing_under_root(root_str, seen_paths)

        self.store.set_last_crawl_ts(time.time())
        return {
            "roots": len(target_roots),
            "files": scanned_files,
            "dirs": scanned_dirs,
            "total_indexed": self.store.count_files(),
        }

    def start_background_crawl(self, roots: Optional[list[Path]] = None) -> threading.Thread:
        """Start a low-priority daemon crawl if one is not already running."""
        with self._lock:
            if self._crawl_thread is not None and self._crawl_thread.is_alive():
                return self._crawl_thread

            def _worker():
                _lower_thread_priority()
                self._crawling = True
                try:
                    self.crawl_roots_sync(roots=roots)
                finally:
                    self._crawling = False

            t = threading.Thread(target=_worker, name="file-index-crawler", daemon=True)
            self._crawl_thread = t
            t.start()
            return t

    def ensure_watcher(self, roots: Optional[list[Path]] = None) -> None:
        """Start watchdog observer on roots once (lazy)."""
        if not self.enable_watchdog or not _HAS_WATCHDOG or Observer is None:
            return
        with self._lock:
            if self._observer is not None:
                return
            watch_roots = roots if roots is not None else default_crawl_roots(self.store.get_configured_roots())
            if not watch_roots:
                return
            try:
                obs = Observer()
                handler = _IndexWatchHandler(self.store, watch_roots)
                for r in watch_roots:
                    if r.exists() and r.is_dir():
                        obs.schedule(handler, str(r), recursive=True)
                obs.daemon = True
                obs.start()
                self._observer = obs
                self._watch_roots = watch_roots
            except Exception:
                self._observer = None

    def ensure_fresh(self, *, wait_if_empty_s: float = 5.0, roots: Optional[list[Path]] = None) -> None:
        """
        Lazy initialization hook called on first query:
        - If never crawled, start background crawl and wait up to wait_if_empty_s.
        - If stale (> rescan_interval_s), trigger background mtime rescan.
        - Ensure watchdog observer is running for incremental updates.
        """
        age = self.index_age()
        if age is None:
            t = self.start_background_crawl(roots=roots)
            if wait_if_empty_s > 0:
                t.join(timeout=wait_if_empty_s)
        elif age > self.rescan_interval_s:
            self.start_background_crawl(roots=roots)

        self.ensure_watcher(roots=roots)

    def stop(self) -> None:
        """Stop watchdog observer and signal any active crawl to halt."""
        self._stop_event.set()
        with self._lock:
            if self._observer is not None:
                try:
                    self._observer.stop()
                    self._observer.join(timeout=2.0)
                except Exception:
                    pass
                self._observer = None
