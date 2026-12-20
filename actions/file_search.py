"""
actions/file_search.py — Fast, persistent, voice-friendly file search, open, and reveal tool.
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from core.domain.result import ActionResult
from services.file_index.known_folders import (
    KNOWN_FOLDER_NAMES,
    get_all_known_folders,
    is_safe_path,
    resolve_known_folder,
    resolve_path_shortcut,
)
from services.file_index.provider import FileRecord, SearchQuery
from services.file_index.service import get_file_index_service

_OS = platform.system()


def _format_age(age_s: Optional[float]) -> str:
    if age_s is None:
        return "not yet indexed"
    if age_s < 60:
        return f"{int(age_s)}s ago"
    if age_s < 3600:
        return f"{int(age_s // 60)}m ago"
    return f"{age_s / 3600:.1f}h ago"


def _parse_timestamp(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().lower()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    now = datetime.now()
    if s == "today":
        return datetime(now.year, now.month, now.day).timestamp()
    if s == "yesterday":
        y = now - timedelta(days=1)
        return datetime(y.year, y.month, y.day).timestamp()
    m = re.match(r"^(\d+)\s*(d|day|days|h|hour|hours|w|week|weeks)\s*(?:ago)?$", s)
    if m:
        qty = int(m.group(1))
        unit = m.group(2)[0]
        delta = timedelta(days=qty) if unit == "d" else timedelta(hours=qty) if unit == "h" else timedelta(weeks=qty)
        return (now - delta).timestamp()
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def _parse_size_bytes(val: Any) -> Optional[int]:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return max(0, int(val))
    s = str(val).strip().upper()
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB)?$", s)
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2) or "B"
    mult = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}[unit]
    return int(num * mult)


def _launch_open(
    target: Path,
    *,
    opener: Optional[Callable[[Path], None]] = None,
) -> tuple[bool, str]:
    """Open file or folder with OS default application using safe APIs (no shell string)."""
    if opener is not None:
        opener(target)
        return True, "opened"
    if _OS == "Windows":
        os.startfile(str(target))  # type: ignore[attr-defined]
        return True, "opened via os.startfile"
    if _OS == "Darwin":
        subprocess.Popen(["open", str(target)])
        return True, "opened via open"
    subprocess.Popen(["xdg-open", str(target)])
    return True, "opened via xdg-open"


def _launch_reveal(
    target: Path,
    *,
    revealer: Optional[Callable[[list[str]], Any]] = None,
) -> tuple[bool, str]:
    """Reveal file or folder in native file manager using argument list (never shell string)."""
    if _OS == "Windows":
        cmd = ["explorer.exe", "/select,", str(target)]
    elif _OS == "Darwin":
        cmd = ["open", "-R", str(target)]
    else:
        folder = target if target.is_dir() else target.parent
        cmd = ["xdg-open", str(folder)]

    if revealer is not None:
        revealer(cmd)
        return True, "revealed"
    subprocess.Popen(cmd)
    return True, "revealed in file explorer"


def open_path(
    path_str: str,
    *,
    service=None,
    opener: Optional[Callable[[Path], None]] = None,
) -> ActionResult:
    if not path_str or not str(path_str).strip():
        return ActionResult.failed("open", "No file or folder path was provided.")
    target = resolve_path_shortcut(str(path_str))
    if not is_safe_path(target):
        return ActionResult.blocked("open", f"Access denied: {target}")
    if not target.exists():
        return ActionResult.failed("open", f"Path does not exist: {target}")
    try:
        resolved = target.resolve()
        ok, detail = _launch_open(resolved, opener=opener)
        if not ok:
            return ActionResult.unverified("open", f"Could not verify opening '{resolved.name}': {detail}")
        svc = service or get_file_index_service()
        svc.record_open(str(resolved))
        return ActionResult.done(
            "open",
            f"Opened {resolved.name} ({resolved}).",
            data={"path": str(resolved), "name": resolved.name},
            evidence=detail,
        )
    except Exception as e:
        return ActionResult.failed("open", f"Failed to open '{target.name}': {e}")


def reveal_path(
    path_str: str,
    *,
    revealer: Optional[Callable[[list[str]], Any]] = None,
) -> ActionResult:
    if not path_str or not str(path_str).strip():
        return ActionResult.failed("reveal", "No file or folder path was provided.")
    target = resolve_path_shortcut(str(path_str))
    if not is_safe_path(target):
        return ActionResult.blocked("reveal", f"Access denied: {target}")
    if not target.exists():
        return ActionResult.failed("reveal", f"Path does not exist: {target}")
    try:
        resolved = target.resolve()
        ok, detail = _launch_reveal(resolved, revealer=revealer)
        if not ok:
            return ActionResult.unverified("reveal", f"Could not verify revealing '{resolved.name}': {detail}")
        return ActionResult.done(
            "reveal",
            f"Showed {resolved.name} in Explorer ({resolved}).",
            data={"path": str(resolved), "name": resolved.name},
            evidence=detail,
        )
    except Exception as e:
        return ActionResult.failed("reveal", f"Failed to reveal '{target.name}': {e}")


def _is_clear_winner(results: list[FileRecord], alias_target: Optional[str]) -> bool:
    if not results:
        return False
    if alias_target:
        return True
    top = results[0]
    if len(results) == 1:
        return top.score >= 0.85
    second = results[1]
    return top.score >= 0.85 and (top.score - second.score) >= 0.15


def _format_choices(results: list[FileRecord], max_choices: int = 5) -> str:
    lines = []
    for i, rec in enumerate(results[:max_choices], 1):
        parent_label = Path(rec.parent).name or rec.parent
        proj_note = f" [project: {Path(rec.project_root).name}]" if rec.project_root else ""
        lines.append(f"{i}. {rec.name} (in {parent_label}{proj_note}) — {rec.path}")
    return "\n".join(lines)


def file_search(
    parameters: dict | None = None,
    response=None,
    player=None,
    session_memory=None,
    *,
    service=None,
    opener: Optional[Callable[[Path], None]] = None,
    revealer: Optional[Callable[[list[str]], Any]] = None,
) -> ActionResult:
    """
    Unified persistent file search, recent files, known folder locator, open, reveal, and reindex.
    """
    params = dict(parameters or {})
    action = str(params.get("action") or "search").strip().lower()
    svc = service or get_file_index_service()

    if action == "locate_known_folder":
        folder_key = str(params.get("folder") or params.get("name") or params.get("location") or "").strip().lower()
        if not folder_key:
            folders = {k: str(v) for k, v in get_all_known_folders().items()}
            lines = [f"{k}: {v}" for k, v in folders.items()]
            return ActionResult.done(
                "locate_known_folder",
                "Known folders:\n" + "\n".join(lines),
                data={"folders": folders},
            )
        if folder_key not in KNOWN_FOLDER_NAMES and folder_key != "home":
            return ActionResult.failed(
                "locate_known_folder",
                f"Unknown folder '{folder_key}'. Supported: {', '.join(KNOWN_FOLDER_NAMES)}, home.",
            )
        resolved = resolve_known_folder(folder_key)
        return ActionResult.done(
            "locate_known_folder",
            f"{folder_key.title()} is at {resolved}",
            data={"folder": folder_key, "path": str(resolved), "exists": resolved.exists()},
        )

    if action == "open":
        path_val = str(params.get("path") or params.get("name") or "").strip()
        if not path_val:
            return ActionResult.failed("open", "Please provide a path or file name to open.")
        # If path_val doesn't directly exist, try searching the index first
        candidate = resolve_path_shortcut(path_val)
        if candidate.exists():
            return open_path(str(candidate), service=svc, opener=opener)
        res_set = svc.search(SearchQuery(name=path_val, limit=5))
        if _is_clear_winner(res_set.results, res_set.alias_target):
            return open_path(res_set.results[0].path, service=svc, opener=opener)
        if res_set.results:
            choices = _format_choices(res_set.results, 5)
            return ActionResult.ask(
                "open",
                f"Found {len(res_set.results[:5])} close matches for '{path_val}':\n{choices}\nWhich one should I open?",
                data={"choices": [r.path for r in res_set.results[:5]]},
            )
        roots_desc = ", ".join(Path(r).name or r for r in res_set.searched_roots[:6]) or "none"
        return ActionResult.failed(
            "open",
            f"Could not find '{path_val}' to open. Searched: {roots_desc} (index age: {_format_age(res_set.index_age_s)}).",
        )

    if action == "reveal":
        path_val = str(params.get("path") or params.get("name") or "").strip()
        if not path_val:
            return ActionResult.failed("reveal", "Please provide a path or file name to show in Explorer.")
        candidate = resolve_path_shortcut(path_val)
        if candidate.exists():
            return reveal_path(str(candidate), revealer=revealer)
        res_set = svc.search(SearchQuery(name=path_val, limit=5))
        if _is_clear_winner(res_set.results, res_set.alias_target):
            return reveal_path(res_set.results[0].path, revealer=revealer)
        if res_set.results:
            choices = _format_choices(res_set.results, 5)
            return ActionResult.ask(
                "reveal",
                f"Found {len(res_set.results[:5])} close matches for '{path_val}':\n{choices}\nWhich one should I show?",
                data={"choices": [r.path for r in res_set.results[:5]]},
            )
        roots_desc = ", ".join(Path(r).name or r for r in res_set.searched_roots[:6]) or "none"
        return ActionResult.failed(
            "reveal",
            f"Could not find '{path_val}' to reveal. Searched: {roots_desc} (index age: {_format_age(res_set.index_age_s)}).",
        )

    if action == "recent":
        limit = max(1, min(int(params.get("limit") or 10), 25))
        items = svc.recent(limit=limit, opened_only=bool(params.get("opened_only", False)))
        if not items:
            return ActionResult.done(
                "recent",
                f"No recent files recorded yet (index age: {_format_age(svc.index_age())}).",
                data={"results": []},
            )
        return ActionResult.done(
            "recent",
            f"Recent files:\n{_format_choices(items, max_choices=limit)}",
            data={"results": [r.path for r in items]},
        )

    if action == "reindex":
        roots_param = params.get("roots")
        roots_list = list(roots_param) if isinstance(roots_param, list) else None
        if isinstance(params.get("path"), str) and params["path"].strip():
            roots_list = (roots_list or []) + [params["path"].strip()]
        t0 = time.perf_counter()
        stats = svc.reindex(roots=roots_list)
        ms = int((time.perf_counter() - t0) * 1000)
        return ActionResult.done(
            "reindex",
            f"Indexed {stats.get('total_indexed', 0)} items across {stats.get('roots', 0)} folder(s) in {ms} ms.",
            data=stats,
        )

    if action in ("set_alias", "alias"):
        alias_name = str(params.get("name") or "").strip()
        target_path = str(params.get("path") or "").strip()
        if not alias_name or not target_path:
            return ActionResult.failed("set_alias", "Both 'name' and 'path' are required to save an alias.")
        resolved = resolve_path_shortcut(target_path)
        if not is_safe_path(resolved):
            return ActionResult.blocked("set_alias", f"Access denied: {resolved}")
        if not resolved.exists():
            return ActionResult.failed("set_alias", f"Target path does not exist: {resolved}")
        svc.save_alias(alias_name, str(resolved.resolve()))
        return ActionResult.done(
            "set_alias",
            f"Saved alias '{alias_name}' -> {resolved.resolve()}",
            data={"alias": alias_name, "path": str(resolved.resolve())},
        )

    if action == "search":
        q = SearchQuery(
            name=str(params.get("name") or "").strip(),
            ext=str(params.get("ext") or "").strip(),
            kind=str(params.get("kind") or "").strip(),
            location=str(params.get("location") or "").strip(),
            modified_after=_parse_timestamp(params.get("modified_after")),
            modified_before=_parse_timestamp(params.get("modified_before")),
            size_min=_parse_size_bytes(params.get("size_min")),
            limit=max(1, min(int(params.get("limit") or 20), 50)),
        )
        res_set = svc.search(q)
        results = res_set.results

        if not results:
            roots_desc = ", ".join(Path(r).name or r for r in res_set.searched_roots[:6]) or "none"
            return ActionResult.done(
                "search",
                f"No matching files found. Searched: {roots_desc} (index age: {_format_age(res_set.index_age_s)}).",
                data={
                    "results": [],
                    "searched_roots": res_set.searched_roots,
                    "index_age_s": res_set.index_age_s,
                },
            )

        auto_open = params.get("auto_open", True)
        if auto_open and q.name and _is_clear_winner(results, res_set.alias_target):
            top = results[0]
            opened = open_path(top.path, service=svc, opener=opener)
            if opened.is_success():
                return ActionResult.done(
                    "search",
                    f"Found and opened {top.name} ({top.path}).",
                    data={
                        "opened": top.path,
                        "results": [r.path for r in results[:5]],
                        "score": top.score,
                        "index_age_s": res_set.index_age_s,
                        "meta": res_set.meta,
                    },
                    evidence=opened.evidence,
                )
            return opened

        top_choices = results[:5]
        choices_text = _format_choices(top_choices, max_choices=5)
        if q.name and len(top_choices) > 1 and auto_open:
            return ActionResult.ask(
                "search",
                f"Found {len(top_choices)} close matches:\n{choices_text}\nWhich one would you like?",
                data={
                    "results": [r.path for r in top_choices],
                    "scores": [r.score for r in top_choices],
                    "index_age_s": res_set.index_age_s,
                    "meta": res_set.meta,
                },
            )

        return ActionResult.done(
            "search",
            f"Found {len(results)} match(es):\n{choices_text}",
            data={
                "results": [r.path for r in results],
                "index_age_s": res_set.index_age_s,
                "meta": res_set.meta,
            },
        )

    return ActionResult.failed(
        "file_search",
        f"Unknown action '{action}'. Use: search, recent, locate_known_folder, open, reveal, reindex, or set_alias.",
    )


TOOL = {
    "name": "file_search",
    "description": (
        "Fast persistent file search, recent files, known-folder locator (OneDrive-aware), "
        "open file/folder, reveal in Explorer, and index refresh."
    ),
    "tier": "core",
    "brief": "Fast file search, recent files, known folders, open/reveal in Explorer.",
    "permission": "read_only",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "search | recent | locate_known_folder | open | reveal | reindex | set_alias",
            },
            "name": {"type": "STRING", "description": "File/folder name or alias name"},
            "ext": {"type": "STRING", "description": "File extension filter (e.g. .pdf, .py)"},
            "kind": {
                "type": "STRING",
                "description": "document | image | video | audio | code | archive | installer | folder",
            },
            "location": {
                "type": "STRING",
                "description": "Folder hint or shortcut: desktop, downloads, documents, pictures, music, videos, home",
            },
            "modified_after": {"type": "STRING", "description": "ISO date, 'today', 'yesterday', or '7d'"},
            "modified_before": {"type": "STRING", "description": "ISO date or timestamp"},
            "size_min": {"type": "INTEGER", "description": "Minimum file size in bytes"},
            "path": {"type": "STRING", "description": "Exact file/folder path for open, reveal, or set_alias"},
            "folder": {"type": "STRING", "description": "Known folder name for locate_known_folder"},
            "roots": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Extra roots for reindex"},
            "limit": {"type": "INTEGER", "description": "Max results (1-50)"},
            "auto_open": {"type": "BOOLEAN", "description": "Auto-open if search finds a single clear winner"},
            "opened_only": {"type": "BOOLEAN", "description": "Filter recent to previously opened files"},
        },
        "required": ["action"],
    },
    "handler": file_search,
}
