"""
services/file_index/service.py — High-level FileIndexService implementing FileSearchProvider.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Optional

from services.file_index.crawler import IndexCrawler, default_crawl_roots
from services.file_index.known_folders import resolve_path_shortcut
from services.file_index.provider import FileRecord, FileSearchProvider, SearchQuery, SearchResultSet
from services.file_index.ranking import rank_candidates, resolve_alias, save_alias
from services.file_index.store import FileIndexStore


class FileIndexService(FileSearchProvider):
    """Unified lazy persistent file index + ranked search service."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        roots: Optional[list[Path]] = None,
        enable_watchdog: bool = True,
        fts_store: Any = None,
    ):
        self.store = FileIndexStore(db_path=db_path)
        self._explicit_roots = roots
        self.crawler = IndexCrawler(self.store, enable_watchdog=enable_watchdog)
        self._fts_store = fts_store

    def index_age(self) -> Optional[float]:
        return self.crawler.index_age()

    def add_root(self, root_path: str | Path) -> bool:
        p = resolve_path_shortcut(str(root_path))
        if not p.exists() or not p.is_dir():
            return False
        rp = str(p.resolve())
        current = self.store.get_configured_roots()
        if rp not in current:
            current.append(rp)
            self.store.set_configured_roots(current)
        return True

    def reindex(self, roots: Optional[list[str]] = None) -> dict[str, Any]:
        target_roots: Optional[list[Path]] = None
        if roots:
            target_roots = []
            for r in roots:
                p = resolve_path_shortcut(r)
                if p.exists() and p.is_dir():
                    target_roots.append(p.resolve())
                    self.add_root(p)
        elif self._explicit_roots is not None:
            target_roots = self._explicit_roots
        stats = self.crawler.crawl_roots_sync(roots=target_roots)
        self.crawler.ensure_watcher(roots=target_roots)
        return stats

    def record_open(self, path: str) -> None:
        self.store.record_open(path)

    def resolve_alias(self, name: str) -> Optional[Path]:
        return resolve_alias(name, fts_store=self._fts_store)

    def save_alias(self, name: str, path: str) -> int:
        return save_alias(name, path, fts_store=self._fts_store)

    def recent(self, limit: int = 10, opened_only: bool = False) -> list[FileRecord]:
        self.crawler.ensure_fresh(wait_if_empty_s=3.0, roots=self._explicit_roots)
        return self.store.get_recent(limit=limit, include_opened_only=opened_only)

    def search(self, query: SearchQuery) -> SearchResultSet:
        self.crawler.ensure_fresh(wait_if_empty_s=5.0, roots=self._explicit_roots)

        # Resolve location shortcut if provided (e.g. "downloads" -> resolved OneDrive/Known Folder path)
        effective_query = SearchQuery(
            name=query.name,
            ext=query.ext,
            kind=query.kind,
            location=query.location,
            modified_after=query.modified_after,
            modified_before=query.modified_before,
            size_min=query.size_min,
            limit=max(1, min(int(query.limit or 20), 50)),
            include_dirs=query.include_dirs,
        )

        # 1. Alias check before searching
        alias_target: Optional[Path] = None
        if effective_query.name:
            alias_target = self.resolve_alias(effective_query.name)
            if alias_target is not None and alias_target.exists():
                st = alias_target.stat()
                is_dir = alias_target.is_dir()
                ext = "" if is_dir else alias_target.suffix.lower()
                rec = FileRecord(
                    path=str(alias_target),
                    name=alias_target.name,
                    ext=ext,
                    parent=str(alias_target.parent),
                    size=0 if is_dir else int(st.st_size),
                    mtime=float(st.st_mtime),
                    is_dir=is_dir,
                    kind="folder" if is_dir else ext.lstrip(".") or "other",
                    root=str(alias_target.parent),
                    score=2.0,
                )
                return SearchResultSet(
                    results=[rec],
                    index_age_s=self.index_age(),
                    total_indexed=self.store.count_files(),
                    searched_roots=[str(alias_target.parent)],
                    alias_target=str(alias_target),
                )

        if effective_query.location:
            loc_low = effective_query.location.strip().lower()
            if loc_low in ("desktop", "downloads", "documents", "pictures", "music", "videos", "home"):
                effective_query.location = str(resolve_path_shortcut(loc_low))

        t0 = time.perf_counter()
        candidates = self.store.query_candidates(effective_query, max_candidates=500)
        ranked = rank_candidates(candidates, effective_query)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        active_roots = (
            [str(r) for r in self._explicit_roots]
            if self._explicit_roots is not None
            else [str(r) for r in default_crawl_roots(self.store.get_configured_roots())]
        )

        return SearchResultSet(
            results=ranked[: effective_query.limit],
            index_age_s=self.index_age(),
            total_indexed=self.store.count_files(),
            searched_roots=active_roots,
            meta={"query_ms": round(elapsed_ms, 2), "candidate_count": len(candidates)},
        )

    def stop(self) -> None:
        self.crawler.stop()


_service_lock = threading.Lock()
_default_service: Optional[FileIndexService] = None


def get_file_index_service() -> FileIndexService:
    """Lazy singleton accessor — zero work until first call."""
    global _default_service
    with _service_lock:
        if _default_service is None:
            _default_service = FileIndexService()
        return _default_service
