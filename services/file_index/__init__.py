"""
services/file_index — Persistent SQLite FTS5 trigram file index and Known Folder resolver.
"""

from services.file_index.known_folders import (
    KNOWN_FOLDER_NAMES,
    get_all_known_folders,
    get_desktop,
    get_documents,
    get_downloads,
    get_music,
    get_pictures,
    get_safe_roots,
    get_videos,
    is_safe_path,
    resolve_known_folder,
    resolve_path_shortcut,
)
from services.file_index.provider import FileRecord, FileSearchProvider, SearchQuery, SearchResultSet
from services.file_index.rules import (
    EXT_TO_KIND,
    PROJECT_MARKERS,
    SKIP_SEARCH_DIRS,
    classify_kind,
    detect_project_root,
    is_project_root,
    is_secret_path,
    should_skip_dir,
)
from services.file_index.service import FileIndexService, get_file_index_service

__all__ = [
    "EXT_TO_KIND",
    "FileIndexService",
    "FileRecord",
    "FileSearchProvider",
    "KNOWN_FOLDER_NAMES",
    "PROJECT_MARKERS",
    "SKIP_SEARCH_DIRS",
    "SearchQuery",
    "SearchResultSet",
    "classify_kind",
    "detect_project_root",
    "get_all_known_folders",
    "get_desktop",
    "get_documents",
    "get_downloads",
    "get_file_index_service",
    "get_music",
    "get_pictures",
    "get_safe_roots",
    "get_videos",
    "is_project_root",
    "is_safe_path",
    "is_secret_path",
    "resolve_known_folder",
    "resolve_path_shortcut",
    "should_skip_dir",
]
