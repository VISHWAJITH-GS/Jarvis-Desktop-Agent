import difflib
import json
import re
from datetime import datetime, timezone
from threading import Lock
from pathlib import Path
import sys
from typing import Any

SCHEMA_VERSION = 2


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
MEMORY_PATH = BASE_DIR / "memory" / "long_term.json"
_lock = Lock()
_fts_lock = Lock()
_fts_stores: dict[Path, Any] = {}
MAX_VALUE_LENGTH = 380


def _get_fts_store(memory: dict | None = None):
    """Return cached FTS5MemoryStore paired with the active MEMORY_PATH, lazy-syncing once."""
    from memory.fts_store import FTS5MemoryStore

    db_path = (MEMORY_PATH.parent / f"{MEMORY_PATH.stem}_fts.db").resolve()
    with _fts_lock:
        store = _fts_stores.get(db_path)
        if store is None:
            store = FTS5MemoryStore(db_path)
            _fts_stores[db_path] = store
            if memory is None and MEMORY_PATH.exists():
                try:
                    memory = load_memory()
                except Exception:
                    memory = None
            if isinstance(memory, dict):
                try:
                    store.sync_from_memory_dict(memory)
                except Exception as exc:
                    print(f"[Memory] ⚠️ FTS backfill skipped: {exc}")
        return store


def _sync_fts_updates(store, updates: dict, memory: dict) -> None:
    """Sync updated category/key facts into the SQLite FTS5 store."""
    if not isinstance(updates, dict) or not isinstance(memory, dict):
        return
    for cat, items in updates.items():
        if not isinstance(items, dict):
            continue
        bucket = memory.get(cat, {})
        if not isinstance(bucket, dict):
            continue
        for key in items:
            entry = bucket.get(key)
            val = _entry_value(entry) if entry is not None else ""
            if val:
                store.upsert_fact(f"{cat}/{key}", val)

# ── Why there are two very different numbers here ────────────────────────────
#
# There used to be one: MEMORY_MAX_CHARS = 2200, applied to the whole store. It
# was a *storage* limit, and it existed only because the entire memory was
# pasted into the system prompt on every connect — so growing the memory grew
# every single request. When it filled, _trim_to_limit() deleted the oldest
# entries and printed one line to a console nobody reads. A memory described as
# "deeply remembers projects, preferences and personal context" was in practice
# two pages long, and quietly forgot your sister's name after a few weeks.
#
# Storage and prompt budget are now separate concerns:
#
#   MEMORY_MAX_CHARS  — a runaway guard, not a feature limit. Nothing normal
#                       reaches it; a bug writing in a loop does.
#   PROMPT_CORE_CHARS — what actually rides in the system prompt every session.
#                       Smaller than the old whole-memory dump, so sessions
#                       start *faster* than before, not slower.
#
# Everything above the core stays on disk and is fetched on demand by the
# recall_memory tool — see search_memory() and format_memory_for_prompt().
MEMORY_MAX_CHARS = 200_000
PROMPT_CORE_CHARS = 900
PROMPT_INDEX_CHARS = 420
# Most entries any one category may contribute to the core block, so a person
# with forty stored preferences still gets their sister into the prompt.
PROMPT_MAX_PER_CATEGORY = 6

# ── In-Memory Short-Term and Task Memory ─────────────────────────────────────
_short_term_context: dict = {}
_task_history: list[dict] = []
_mem_lock = Lock()


def get_short_term_context() -> dict:
    """Return active short-term conversation & application context."""
    with _mem_lock:
        return dict(_short_term_context)


def update_short_term_context(updates: dict) -> None:
    """Update active temporary execution context (active window, task status)."""
    with _mem_lock:
        _short_term_context.update(updates or {})


def clear_short_term_context() -> None:
    """Clear active temporary context."""
    with _mem_lock:
        _short_term_context.clear()


def record_task_step(action: str, status: str, verified: bool, details: dict | None = None) -> None:
    """Record a completed or attempted task step into short-term task memory."""
    with _mem_lock:
        entry = {
            "timestamp": datetime.now().isoformat(),
            "action": action,
            "status": status,
            "verified": verified,
            "details": details or {},
        }
        _task_history.append(entry)
        if len(_task_history) > 100:
            _task_history.pop(0)


def get_task_history(limit: int = 20) -> list[dict]:
    """Retrieve recent task execution steps."""
    with _mem_lock:
        return list(_task_history[-limit:])


def clear_task_history() -> None:
    with _mem_lock:
        _task_history.clear()


def _empty_memory() -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "identity": {},
        "preferences": {},
        "projects": {},
        "relationships": {},
        "wishes": {},
        "notes": {},
        "_superseded": [],
        "_inferred_observations": {},
    }


def migrate_memory_schema(data: dict) -> dict:
    """Upgrade legacy long_term.json to schema_version=2 without deleting any user facts."""
    if not isinstance(data, dict):
        return _empty_memory()
    base = _empty_memory()
    for key in base:
        if key not in data:
            data[key] = base[key]
    now_iso = datetime.now(timezone.utc).isoformat()
    for cat in ("identity", "preferences", "projects", "relationships", "wishes", "notes"):
        bucket = data.get(cat)
        if not isinstance(bucket, dict):
            data[cat] = {}
            continue
        for k, v in list(bucket.items()):
            if isinstance(v, dict) and "value" in v:
                v.setdefault("category", cat)
                v.setdefault("source", "user_said")
                v.setdefault("confidence", 0.95)
                v.setdefault("first_seen", v.get("updated_at", now_iso))
                v.setdefault("last_confirmed", v.get("updated_at", now_iso))
                v.setdefault("evidence_count", 1)
                v.setdefault("supersedes", None)
                v.setdefault("approved", True)
            else:
                val_str = str(v) if v is not None else ""
                bucket[k] = {
                    "value": val_str,
                    "category": cat,
                    "source": "imported",
                    "confidence": 0.9,
                    "first_seen": now_iso,
                    "last_confirmed": now_iso,
                    "updated_at": now_iso,
                    "evidence_count": 1,
                    "supersedes": None,
                    "approved": True,
                }
    data["schema_version"] = SCHEMA_VERSION
    return data


def load_memory() -> dict:
    if not MEMORY_PATH.exists():
        return _empty_memory()
    with _lock:
        try:
            data = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return migrate_memory_schema(data)
            return _empty_memory()
        except Exception as e:
            print(f"[Memory] ⚠️ Load error: {e}")
            return _empty_memory()


def _all_entries(memory: dict) -> list[tuple]:
    entries = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            if isinstance(entry, dict) and "value" in entry:
                entries.append((cat, key, entry))
    return entries


# Set by main.py so a trim can reach the activity log. Deleting something a
# person told you and mentioning it only on stdout is how a memory loses trust.
_trim_notifier = None


def set_trim_notifier(fn) -> None:
    """Register a callable(str) that surfaces trims to the user."""
    global _trim_notifier
    _trim_notifier = fn


def _trim_to_limit(memory: dict) -> dict:
    if len(json.dumps(memory, ensure_ascii=False)) <= MEMORY_MAX_CHARS:
        return memory
    entries = _all_entries(memory)
    entries.sort(key=lambda t: t[2].get("updated", "0000-00-00"))
    dropped = []
    for cat, key, _ in entries:
        if len(json.dumps(memory, ensure_ascii=False)) <= MEMORY_MAX_CHARS:
            break
        del memory[cat][key]
        dropped.append(f"{cat}/{key}")
        print(f"[Memory] 🗑️  Trimmed {cat}/{key}")
    if dropped and _trim_notifier:
        try:
            _trim_notifier(
                f"SYS: Memory full — forgot {len(dropped)} oldest entries "
                f"({', '.join(dropped[:3])}{'…' if len(dropped) > 3 else ''})"
            )
        except Exception:
            pass
    return memory


def save_memory(memory: dict) -> None:
    if not isinstance(memory, dict):
        return
    memory = _trim_to_limit(memory)
    MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        MEMORY_PATH.write_text(
            json.dumps(memory, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )


def _truncate_value(val: str) -> str:
    if isinstance(val, str) and len(val) > MAX_VALUE_LENGTH:
        return val[:MAX_VALUE_LENGTH].rstrip() + "…"
    return val


def _recursive_update(target: dict, updates: dict) -> bool:
    changed = False
    for key, value in updates.items():
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        if isinstance(value, dict) and "value" not in value:
            if key not in target or not isinstance(target[key], dict):
                target[key] = {}
                changed = True
            if _recursive_update(target[key], value):
                changed = True
        else:
            raw_v = str(value["value"] if isinstance(value, dict) else value)
            from memory.fts_store import is_injection_quarantined, redact_secrets as _fts_redact

            if is_injection_quarantined(raw_v):
                print(f"[Memory] 🛡️ Quarantined unsafe memory content for '{key}'")
                continue
            # Security: redact secrets or API keys from being stored into long-term memory
            from memory.config_manager import redact_secret

            clean_val = _fts_redact(redact_secret(raw_v))
            new_val = _truncate_value(clean_val)
            entry = {"value": new_val, "updated": datetime.now().strftime("%Y-%m-%d")}
            existing = target.get(key, {})
            if not isinstance(existing, dict) or existing.get("value") != new_val:
                target[key] = entry
                changed = True
    return changed


def update_memory(memory_update: dict) -> dict:
    if not isinstance(memory_update, dict) or not memory_update:
        return load_memory()
    memory = load_memory()
    if _recursive_update(memory, memory_update):
        save_memory(memory)
        try:
            store = _get_fts_store(memory)
            _sync_fts_updates(store, memory_update, memory)
        except Exception as exc:
            print(f"[Memory] ⚠️ FTS update skipped: {exc}")
        print(f"[Memory] 💾 Saved: {list(memory_update.keys())}")
    return memory


def _entry_value(entry) -> str:
    """Accept both the {'value': ..., 'updated': ...} shape and a bare string,
    because early versions of the store wrote plain strings."""
    if isinstance(entry, dict):
        return str(entry.get("value", "") or "").strip()
    return str(entry or "").strip()


def _pretty(key: str) -> str:
    return key.replace("_", " ").strip()


# Identity is always in the prompt; these categories compete for the remaining
# budget by recency.
_CATEGORY_LABELS = {
    "preferences": "Preferences",
    "projects": "Active projects / goals",
    "relationships": "People in their life",
    "wishes": "Wishes / plans",
    "notes": "Notes",
}

_IDENTITY_FIELDS = ["name", "age", "birthday", "city", "job", "language", "school", "nationality"]


def format_memory_for_prompt(memory: dict | None) -> str:
    """Build the memory block that goes into the system prompt.

    This used to dump everything. It now sends three things:

      1. IDENTITY  - always, in full. It is small, and it is wrong for the
         assistant to have to look up your name.
      2. RECENT    - the most recently updated entries from every other
         category, up to PROMPT_CORE_CHARS. Recency is the cheapest useful
         relevance signal available without embeddings.
      3. AN INDEX  - the *keys* of everything else, values omitted.

    Point 3 is what makes recall work at all. A model cannot decide to look
    something up if it does not know the thing exists: with only points 1 and 2,
    "who is Ayse?" would get "I don't know" while ayse_sister sat on disk
    unread. The index costs a few hundred characters and turns recall from a
    gamble into a lookup.

    Net effect on latency: this block is SMALLER than the old full dump, so
    every session connects with fewer tokens. Occasionally the model spends one
    extra round trip on recall_memory - covered by the acknowledgment it
    already speaks before any slow step."""
    if not memory:
        return ""

    core_lines: list[str] = []

    # 1. Identity - always, in full
    identity = memory.get("identity", {}) or {}
    for field in _IDENTITY_FIELDS:
        val = _entry_value(identity.get(field))
        if not val:
            continue
        if field == "language":
            # Labelled as an observation, not a setting. A bare "Language:
            # English" line written months ago reads like a standing order and
            # was one of the reasons a Turkish question came back in English.
            core_lines.append(
                f"Has spoken to you in: {val} (an observation about the past — "
                f"always answer in the language of their CURRENT message)"
            )
        else:
            core_lines.append(f"{field.title()}: {val}")
    for key, entry in identity.items():
        if key in _IDENTITY_FIELDS:
            continue
        val = _entry_value(entry)
        if val:
            core_lines.append(f"{_pretty(key).title()}: {val}")

    # 2. Everything else, most recently updated first
    rest: list[tuple[str, str, str, str]] = []  # (updated, cat, key, value)
    for cat in _CATEGORY_LABELS:
        for key, entry in (memory.get(cat, {}) or {}).items():
            val = _entry_value(entry)
            if not val:
                continue
            updated = (entry.get("updated", "") if isinstance(entry, dict) else "") or "0000-00-00"
            rest.append((updated, cat, key, val))
    rest.sort(key=lambda t: t[0], reverse=True)

    used = sum(len(l) + 1 for l in core_lines)
    shown: dict[str, list[str]] = {}
    overflow: dict[str, list[str]] = {}

    # Recency decides order, but no single category may take the whole budget.
    # Without the cap, someone with forty stored preferences gets a prompt that
    # is forty preferences and not one person's name — the categories that
    # matter most in conversation are also the ones that change least often, so
    # pure recency systematically buries them.
    per_cat_used: dict[str, int] = {}
    for _updated, cat, key, val in rest:
        line = f"  - {_pretty(key).title()}: {val}"
        if per_cat_used.get(cat, 0) < PROMPT_MAX_PER_CATEGORY and used + len(line) + 1 <= PROMPT_CORE_CHARS:
            shown.setdefault(cat, []).append(line)
            per_cat_used[cat] = per_cat_used.get(cat, 0) + 1
            used += len(line) + 1
        else:
            overflow.setdefault(cat, []).append(_pretty(key))

    # The index is a table of contents, so it is interleaved across categories
    # rather than continuing in recency order. Sorted by recency it would list
    # twenty-four preferences before the first relationship, and the one entry
    # the index exists for — the old fact the model has no other way to know
    # about — would fall off the end.
    indexed: list[str] = []
    if overflow:
        cats = [c for c in _CATEGORY_LABELS if overflow.get(c)]
        cursor = {c: 0 for c in cats}
        while cats:
            for cat in list(cats):
                i = cursor[cat]
                if i >= len(overflow[cat]):
                    cats.remove(cat)
                    continue
                indexed.append(overflow[cat][i])
                cursor[cat] = i + 1

    for cat, label in _CATEGORY_LABELS.items():
        if shown.get(cat):
            core_lines.append("")
            core_lines.append(f"{label}:")
            core_lines.extend(shown[cat])

    if not core_lines and not indexed:
        return ""

    out = [
        "[WHAT YOU KNOW ABOUT THIS PERSON — use naturally, never recite like a list]",
        *core_lines,
    ]

    # 3. The index of what is on disk but not in this prompt
    if indexed:
        budget, names = PROMPT_INDEX_CHARS, []
        for n in indexed:
            if budget - len(n) - 2 < 0:
                break
            names.append(n)
            budget -= len(n) + 2
        if names:
            out.append("")
            out.append(
                "[ALSO REMEMBERED — values not shown here. Call recall_memory "
                "with a keyword to read any of these before saying you do not know]"
            )
            out.append(
                ", ".join(names) + (f" (+{len(indexed) - len(names)} more)" if len(indexed) > len(names) else "")
            )

    return "\n".join(out) + "\n"


# ── Recall ────────────────────────────────────────────────────────────────────


def _score(query_words: list[str], cat: str, key: str, value: str) -> int:
    """Cheap lexical relevance. No embeddings, no network, no model call - this
    runs in well under a millisecond, which is the entire point: recall must
    cost one model round trip, never two."""
    hay_key = _pretty(key).lower()
    hay_val = value.lower()
    score = 0
    for w in query_words:
        if not w:
            continue
        if w == hay_key:
            score += 10
        elif w in hay_key:
            score += 6
        if w in hay_val:
            score += 3
        if w in cat:
            score += 1
    return score


def search_memory(query: str, limit: int = 8) -> str:
    """Find stored facts matching `query`. Backs the recall_memory tool.

    Combines fast in-memory lexical scoring with SQLite FTS5 Porter-stemmed BM25
    and RRF fusion, plus session episode recall. An empty query returns all facts."""
    from memory.fts_store import is_injection_quarantined, redact_secrets, rrf_fuse

    memory = load_memory()
    q_str = (query or "").strip()
    words = [w for w in re.split(r"[^\w]+", q_str.lower()) if len(w) > 1]

    facts_by_id: dict[str, tuple[str, str, str]] = {}
    lexical_ranked: list[tuple[int, str]] = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue  # skip 'sessions', which is a list
        for key, entry in items.items():
            val = _entry_value(entry)
            if not val or is_injection_quarantined(val):
                continue
            full_key = f"{cat}/{key}"
            facts_by_id[full_key] = (cat, key, redact_secrets(val))
            s = _score(words, cat, key, val) if words else 1
            if s > 0:
                lexical_ranked.append((s, full_key))

    lexical_ranked.sort(key=lambda r: (-r[0], r[1]))
    ordered_keys: list[str] = []
    episodes: list[dict] = []

    if not q_str:
        ordered_keys = [fk for _s, fk in lexical_ranked]
    else:
        fts_keys: list[str] = []
        try:
            store = _get_fts_store(memory)
            for row in store.search_facts(q_str, limit=max(10, limit * 2)):
                fk = str(row.get("key", ""))
                if fk in facts_by_id and fk not in fts_keys:
                    fts_keys.append(fk)
            episodes = store.search_episodes(q_str, limit=2)
        except Exception as exc:
            print(f"[Memory] ⚠️ FTS search fallback to lexical: {exc}")

        lex_keys = [fk for _s, fk in lexical_ranked]
        if fts_keys or lex_keys:
            pool_keys = list(dict.fromkeys([*fts_keys, *lex_keys]))
            key_to_idx = {fk: idx for idx, fk in enumerate(pool_keys)}
            fused_idx = rrf_fuse(
                [key_to_idx[fk] for fk in fts_keys],
                [key_to_idx[fk] for fk in lex_keys],
            )
            ordered_keys = [pool_keys[idx] for idx in fused_idx]

    if not ordered_keys and not episodes:
        return f"Nothing stored about '{query}'." if query else "I have not stored anything about this person yet."

    max_items = max(1, limit)
    shown_keys = ordered_keys[:max_items]
    lines = [
        f"{facts_by_id[fk][0]}/{_pretty(facts_by_id[fk][1])}: {facts_by_id[fk][2]}"
        for fk in shown_keys
    ]
    if episodes:
        ep_lines = [f"- {redact_secrets(str(ep.get('summary', '')))}" for ep in episodes if ep.get("summary")]
        if ep_lines:
            lines.append("Past sessions:\n" + "\n".join(ep_lines))

    head = f"Stored facts matching '{query}':" if query else "Everything currently stored:"
    more = (
        f"\n(+{len(ordered_keys) - len(shown_keys)} more — search with a narrower keyword)"
        if len(ordered_keys) > len(shown_keys)
        else ""
    )
    return head + "\n" + "\n".join(lines) + more


def all_entries_for_ui() -> list[dict]:
    """Flat list for the memory panel: what JARVIS knows, and when it learned it.
    Sorted newest first so the panel opens on what changed most recently."""
    memory = load_memory()
    rows = []
    for cat, items in memory.items():
        if not isinstance(items, dict):
            continue
        for key, entry in items.items():
            val = _entry_value(entry)
            if not val:
                continue
            rows.append(
                {
                    "category": cat,
                    "key": key,
                    "value": val,
                    "updated": (entry.get("updated", "") if isinstance(entry, dict) else ""),
                }
            )
    rows.sort(key=lambda r: r["updated"] or "0000-00-00", reverse=True)
    return rows


def remember(key: str, value: str, category: str = "notes") -> str:
    valid = {"identity", "preferences", "projects", "relationships", "wishes", "notes"}
    if category not in valid:
        category = "notes"
    update_memory({category: {key: {"value": value}}})
    return f"Remembered: {category}/{key} = {value}"


def forget(key: str, category: str = "notes") -> str:
    memory = load_memory()
    cat = memory.get(category, {})
    if key in cat:
        del cat[key]
        memory[category] = cat
        save_memory(memory)
        try:
            _get_fts_store(memory).delete_fact(f"{category}/{key}")
        except Exception:
            pass
        return f"Forgotten: {category}/{key}"
    return f"Not found: {category}/{key}"


forget_memory = forget


# ── Session memory ─────────────────────────────────────────────────────────────

_SESSION_MAX = 3  # safety cap — in practice 0-1 entries after pop


def save_session_summary(summary: str, language: str = "") -> None:
    """Append a 1-2 sentence session summary to long_term.json['sessions']."""
    summary = (summary or "").strip()
    if not summary:
        return
    memory = load_memory()
    sessions = memory.get("sessions", [])
    if not isinstance(sessions, list):
        sessions = []
    entry: dict = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "summary": summary[:280],
    }
    if language:
        entry["language"] = language
    sessions.append(entry)
    memory["sessions"] = sessions[-_SESSION_MAX:]
    with _lock:
        MEMORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        MEMORY_PATH.write_text(
            json.dumps(memory, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    try:
        _get_fts_store(memory).add_episode(f"[{entry['date']}] {entry['summary']}")
    except Exception:
        pass
    print(f"[Memory] 📝 Session saved ({entry['date']}): {summary[:60]}…")


def pop_last_session() -> dict | None:
    """
    Return AND remove the most recent session entry.
    Calling this consumes the entry so it is never repeated in future briefings.
    """
    with _lock:
        if not MEMORY_PATH.exists():
            return None
        try:
            memory = json.loads(MEMORY_PATH.read_text(encoding="utf-8"))
            sessions = memory.get("sessions", [])
            if not isinstance(sessions, list) or not sessions:
                return None
            entry = sessions.pop()  # remove the last entry
            memory["sessions"] = sessions
            MEMORY_PATH.write_text(
                json.dumps(memory, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            return entry
        except Exception as e:
            print(f"[Memory] ⚠️ pop_last_session error: {e}")
            return None


def record_fact(
    key: str,
    value: str,
    category: str = "notes",
    source: str = "user_said",
    confidence: float = 0.95,
    approved: bool = True,
) -> dict:
    """Store or update a structured fact, versioning contradictions instead of silently overwriting."""
    from memory.config_manager import redact_secret
    from memory.fts_store import is_injection_quarantined, redact_secrets as _fts_redact

    raw_val = str(value or "").strip()
    if is_injection_quarantined(raw_val):
        return {"changed": False, "key": str(key or "").strip(), "value": "", "quarantined": True, "superseded": None}

    clean_key = str(key or "").strip()
    clean_val = _truncate_value(_fts_redact(redact_secret(raw_val)))
    cat = category if category in ("identity", "preferences", "projects", "relationships", "wishes", "notes") else "notes"
    now_iso = datetime.now(timezone.utc).isoformat()

    mem = load_memory()
    bucket = mem.setdefault(cat, {})
    existing = bucket.get(clean_key)

    if isinstance(existing, dict) and existing.get("value") == clean_val:
        existing["last_confirmed"] = now_iso
        existing["updated_at"] = now_iso
        existing["evidence_count"] = int(existing.get("evidence_count", 1)) + 1
        existing["confidence"] = min(1.0, max(float(existing.get("confidence", 0.5)), float(confidence)))
        save_memory(mem)
        return {"changed": False, "key": clean_key, "value": clean_val, "superseded": None}

    superseded_info = None
    if existing is not None:
        old_val = existing.get("value") if isinstance(existing, dict) else str(existing)
        superseded_info = {
            "category": cat,
            "key": clean_key,
            "old_value": old_val,
            "superseded_at": now_iso,
            "superseded_by": clean_val,
        }
        mem.setdefault("_superseded", []).append(superseded_info)

    bucket[clean_key] = {
        "value": clean_val,
        "category": cat,
        "source": source,
        "confidence": float(confidence),
        "first_seen": (existing.get("first_seen") if isinstance(existing, dict) else None) or now_iso,
        "last_confirmed": now_iso,
        "updated_at": now_iso,
        "evidence_count": (int(existing.get("evidence_count", 1)) + 1) if isinstance(existing, dict) and not superseded_info else 1,
        "supersedes": superseded_info["old_value"] if superseded_info else None,
        "approved": bool(approved),
    }
    save_memory(mem)
    try:
        _get_fts_store(mem).upsert_fact(f"{cat}/{clean_key}", clean_val)
    except Exception:
        pass
    return {
        "changed": True,
        "key": clean_key,
        "value": clean_val,
        "superseded": superseded_info,
    }


def record_inferred_observation(category: str, key: str, value: str) -> dict:
    """Record an inferred preference observation; promotes to pending inferred fact after 3 consistent observations."""
    mem = load_memory()
    obs_map = mem.setdefault("_inferred_observations", {})
    obs_key = f"{category}:{key}"
    entry = obs_map.get(obs_key, {"value": value, "count": 0})
    if entry.get("value") == value:
        entry["count"] = int(entry.get("count", 0)) + 1
    else:
        entry = {"value": value, "count": 1}
    obs_map[obs_key] = entry
    save_memory(mem)

    if entry["count"] >= 3:
        res = record_fact(
            key=key,
            value=value,
            category=category,
            source="inferred",
            confidence=0.6,
            approved=False,
        )
        return {"promoted": True, "count": entry["count"], "fact": res}
    return {"promoted": False, "count": entry["count"]}


def list_inferred_pending() -> list[dict]:
    """Return inferred facts awaiting user approval."""
    mem = load_memory()
    pending: list[dict] = []
    for cat in ("identity", "preferences", "projects", "relationships", "wishes", "notes"):
        for k, v in (mem.get(cat) or {}).items():
            if isinstance(v, dict) and v.get("source") == "inferred" and not v.get("approved", True):
                pending.append({"category": cat, "key": k, **v})
    return pending


def approve_inferred_fact(key: str, category: str = "preferences") -> bool:
    """Approve an inferred fact so it can enter the prompt core."""
    mem = load_memory()
    bucket = mem.get(category, {})
    entry = bucket.get(key)
    if isinstance(entry, dict):
        entry["approved"] = True
        entry["last_confirmed"] = datetime.now(timezone.utc).isoformat()
        save_memory(mem)
        return True
    return False


def consolidate_facts(stale_days: int = 90) -> dict:
    """Dedupe near-duplicate keys via difflib, decay unconfirmed inferred facts, and mark stale entries."""
    mem = load_memory()
    now = datetime.now(timezone.utc)
    merged_count = 0
    decayed_count = 0
    stale_count = 0

    for cat in ("identity", "preferences", "projects", "relationships", "wishes", "notes"):
        bucket = mem.get(cat)
        if not isinstance(bucket, dict):
            continue
        keys = list(bucket.keys())
        # Dedupe near-duplicate keys
        seen: list[str] = []
        for k in keys:
            if k not in bucket:
                continue
            norm_k = k.lower().replace("_", " ").strip()
            matched_k = None
            for s in seen:
                norm_s = s.lower().replace("_", " ").strip()
                if difflib.SequenceMatcher(None, norm_k, norm_s).ratio() >= 0.90:
                    matched_k = s
                    break
            if matched_k and matched_k in bucket:
                cur_e = bucket[k]
                tgt_e = bucket[matched_k]
                if isinstance(cur_e, dict) and isinstance(tgt_e, dict) and cur_e.get("value") == tgt_e.get("value"):
                    tgt_e["evidence_count"] = int(tgt_e.get("evidence_count", 1)) + int(cur_e.get("evidence_count", 1))
                    del bucket[k]
                    merged_count += 1
                    continue
            seen.append(k)

        # Decay unconfirmed inferred facts & mark stale
        for k, v in bucket.items():
            if not isinstance(v, dict):
                continue
            if v.get("source") == "inferred" and not v.get("approved", True):
                v["confidence"] = round(max(0.1, float(v.get("confidence", 0.6)) * 0.9), 3)
                decayed_count += 1
            lc = v.get("last_confirmed") or v.get("updated_at")
            if lc:
                try:
                    dt = datetime.fromisoformat(str(lc).replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    if (now - dt).days >= stale_days:
                        v["stale"] = True
                        stale_count += 1
                except Exception:
                    pass

    save_memory(mem)
    try:
        _get_fts_store(mem).upsert_fact(f"{cat}/{clean_key}", clean_val)
    except Exception:
        pass
    return {"merged": merged_count, "decayed": decayed_count, "stale": stale_count}
