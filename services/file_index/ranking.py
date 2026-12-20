"""
services/file_index/ranking.py — Fuzzy ranking, project root tagging, and alias resolution.
"""

from __future__ import annotations

import difflib
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from services.file_index.provider import FileRecord, SearchQuery
from services.file_index.rules import detect_project_root

try:
    from rapidfuzz import fuzz as _rapidfuzz

    _HAS_RAPIDFUZZ = True
except ImportError:
    _rapidfuzz = None
    _HAS_RAPIDFUZZ = False


def _clean_tokens(s: str) -> list[str]:
    cleaned = re.sub(r"[\W_]+", " ", (s or "").lower()).strip()
    return [t for t in cleaned.split() if t]


def score_file_match(filename: str, query: str, query_ext: str = "") -> tuple[float, bool]:
    """
    Score filename against query.
    Returns (score: float in [0.0, 1.0], is_exact: bool).
    """
    f_lower = (filename or "").lower()
    q_lower = (query or "").lower().strip()
    if not q_lower:
        return 0.0, False

    # 1. Exact literal substring match
    if q_lower in f_lower:
        return 1.0, True

    # 2. Clean alphanumeric match (ignoring symbols and underscores)
    f_clean = re.sub(r"[\W_]+", " ", f_lower).strip()
    q_clean = re.sub(r"[\W_]+", " ", q_lower).strip()
    if q_clean and (q_clean in f_clean or f_clean in q_clean):
        return 0.95, True

    stem = Path(filename).stem.lower()
    stem_clean = re.sub(r"[\W_]+", " ", stem).strip()
    ext = Path(filename).suffix.lower()

    q_tokens = _clean_tokens(query)
    stem_tokens = set(_clean_tokens(stem))

    if not q_tokens:
        return 0.0, False

    stop_words = {"and", "the", "in", "of", "to", "a", "an", "for", "with", "or"}
    significant_q = [t for t in q_tokens if t not in stop_words] or q_tokens

    ext_matched = False
    if query_ext and ext == query_ext.lower():
        ext_matched = True
    elif "text" in q_tokens and ext in (".txt", ".md", ".log", ".rtf"):
        ext_matched = True
    elif "doc" in q_tokens and ext in (".docx", ".doc", ".pdf", ".odt"):
        ext_matched = True
    elif "pdf" in q_tokens and ext == ".pdf":
        ext_matched = True

    overlap = [t for t in significant_q if t in stem_tokens or any(t in st for st in stem_tokens)]
    overlap_ratio = len(overlap) / max(len(significant_q), 1)

    if _HAS_RAPIDFUZZ and _rapidfuzz is not None:
        seq_ratio = max(
            _rapidfuzz.WRatio(q_clean, stem_clean) / 100.0,
            difflib.SequenceMatcher(None, q_clean, stem_clean).ratio(),
        )
    else:
        seq_ratio = difflib.SequenceMatcher(None, q_clean, stem_clean).ratio()

    composite = (overlap_ratio * 0.60) + (seq_ratio * 0.40)
    if ext_matched:
        composite = min(1.0, composite + 0.15)

    if len(overlap) == len(significant_q) and len(significant_q) >= 2:
        return max(0.85, composite), False

    return min(1.0, composite), False


def rank_candidates(
    candidates: list[FileRecord],
    query: SearchQuery,
    *,
    now: Optional[float] = None,
    min_name_score: float = 0.38,
    detect_projects: bool = True,
) -> list[FileRecord]:
    """
    Score and sort candidates using:
      fuzzy name match + recency + open_count + location-hint match + shallow-depth bonus.
    """
    t_now = now if now is not None else time.time()
    name_q = (query.name or "").strip()
    loc_hint = (query.location or "").strip().lower()
    ext_q = (query.ext or "").strip().lower()
    if ext_q and not ext_q.startswith("."):
        ext_q = f".{ext_q}"

    scored: list[FileRecord] = []
    for rec in candidates:
        if name_q:
            name_score, is_exact = score_file_match(rec.name, name_q, ext_q)
            if not is_exact and name_score < min_name_score:
                continue
        else:
            name_score = 0.50  # metadata-only query baseline

        # Recency bonus (up to +0.20 based on newer of last_opened and mtime)
        ref_ts = max(rec.last_opened, rec.mtime)
        age_s = max(0.0, t_now - ref_ts) if ref_ts > 0 else 1e9
        if age_s <= 86_400:  # <= 1 day
            recency_bonus = 0.20
        elif age_s <= 7 * 86_400:  # <= 7 days
            recency_bonus = 0.14
        elif age_s <= 30 * 86_400:  # <= 30 days
            recency_bonus = 0.08
        else:
            recency_bonus = max(0.0, 0.04 * math.exp(-age_s / (365 * 86_400)))

        # Open frequency + explicit last_opened bonus (up to +0.25)
        open_bonus = min(0.18, 0.06 * math.log1p(max(0, rec.open_count)))
        if rec.last_opened > 0:
            open_age_s = max(0.0, t_now - rec.last_opened)
            open_bonus += 0.08 * math.exp(-open_age_s / (7 * 86_400))

        # Location hint bonus (+0.12 if parent/root matches location)
        loc_bonus = 0.0
        if loc_hint:
            parent_low = rec.parent.lower()
            root_low = rec.root.lower()
            if loc_hint in parent_low or loc_hint in root_low:
                loc_bonus = 0.12

        # Shallow-depth bonus (up to +0.06 relative to root)
        depth = 0
        try:
            if rec.root and rec.path.lower().startswith(rec.root.lower()):
                rel = rec.path[len(rec.root) :].strip("\\/")
                depth = len([seg for seg in rel.replace("\\", "/").split("/") if seg]) - 1
            else:
                depth = len(Path(rec.path).parts)
        except Exception:
            depth = 3
        shallow_bonus = 0.06 / (1.0 + max(0, depth) * 0.35)

        total = name_score + recency_bonus + open_bonus + loc_bonus + shallow_bonus
        rec.score = round(total, 4)
        scored.append(rec)

    scored.sort(key=lambda r: (r.score, r.last_opened, r.mtime), reverse=True)

    if detect_projects:
        # Tag top results with enclosing project root (.git, pyproject.toml, package.json)
        for rec in scored[: min(10, len(scored))]:
            proj = detect_project_root(Path(rec.path))
            if proj is not None:
                rec.project_root = str(proj)

    return scored


def _normalize_alias_key(alias_name: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_.\-]+", "_", (alias_name or "").strip().lower()).strip("_")
    if clean.startswith("alias."):
        return clean
    return f"alias.{clean}"


def save_alias(alias_name: str, target_path: str, fts_store: Any = None) -> int:
    """Persist an alias.<name> -> path mapping in FTS5MemoryStore."""
    key = _normalize_alias_key(alias_name)
    if key == "alias.":
        raise ValueError("Alias name cannot be empty.")
    store = fts_store
    if store is None:
        from memory.memory_manager import _get_fts_store

        store = _get_fts_store()
    return int(store.upsert_fact(key, str(target_path)))


def resolve_alias(alias_name: str, fts_store: Any = None) -> Optional[Path]:
    """Resolve alias.<name> from active (non-superseded, non-quarantined) facts."""
    key = _normalize_alias_key(alias_name)
    if key == "alias.":
        return None
    store = fts_store
    if store is None:
        try:
            from memory.memory_manager import _get_fts_store

            store = _get_fts_store()
        except Exception:
            return None

    try:
        with sqlite3.connect(store.db_path) as conn:
            row = conn.execute(
                "SELECT value FROM facts WHERE key = ? AND superseded_by IS NULL AND quarantined = 0 "
                "ORDER BY id DESC LIMIT 1",
                (key,),
            ).fetchone()
            if row and row[0]:
                return Path(str(row[0]))
    except Exception:
        return None
    return None
