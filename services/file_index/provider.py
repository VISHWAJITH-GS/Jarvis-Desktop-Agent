"""
services/file_index/provider.py — Search provider interface and data contracts.

Allows swapping or adding providers (e.g. local SQLite index, Everything es.exe,
or Windows Search) without changing callers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Protocol, runtime_checkable


@dataclass
class FileRecord:
    id: int = 0
    path: str = ""
    name: str = ""
    ext: str = ""
    parent: str = ""
    size: int = 0
    mtime: float = 0.0
    is_dir: bool = False
    kind: str = "other"
    root: str = ""
    last_opened: float = 0.0
    open_count: int = 0
    score: float = 0.0
    project_root: Optional[str] = None


@dataclass
class SearchQuery:
    name: str = ""
    ext: str = ""
    kind: str = ""
    location: str = ""
    modified_after: Optional[float] = None
    modified_before: Optional[float] = None
    size_min: Optional[int] = None
    limit: int = 20
    include_dirs: bool = True


@dataclass
class SearchResultSet:
    results: list[FileRecord] = field(default_factory=list)
    index_age_s: Optional[float] = None
    total_indexed: int = 0
    searched_roots: list[str] = field(default_factory=list)
    alias_target: Optional[str] = None
    meta: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class FileSearchProvider(Protocol):
    def search(self, query: SearchQuery) -> SearchResultSet:
        """Execute a structured file search."""
        ...

    def reindex(self, roots: Optional[list[str]] = None) -> dict[str, Any]:
        """Rebuild or refresh the file index."""
        ...

    def index_age(self) -> Optional[float]:
        """Seconds since last completed index refresh, or None if never indexed."""
        ...

    def record_open(self, path: str) -> None:
        """Update open_count and last_opened for an opened file/folder."""
        ...
