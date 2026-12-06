"""
actions/clipboard_manager.py — Clipboard history, secret filtering, pinned snippets & FTS search.

Consolidates:
  - clipboard_capture, clipboard_history, clipboard_pin, clipboard_pinned, clipboard_paste (clipboard_manager_tools.py)
  - clipboard_search, clipboard_get (clipboard_tools.py)
"""

from __future__ import annotations

from collections import deque
import os
import platform
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Optional

from core.lazyimport import LazyModule, installed
from core.outcome import ActionResult
from core.undo import push_undo

_PYPERCLIP = installed("pyperclip")
pyperclip = LazyModule("pyperclip")

# In-memory ring buffer (RAM only, never persisted to disk)
_RING_HISTORY: deque[str] = deque(maxlen=20)


def _record_ring_history(text: str) -> None:
    if text and (not _RING_HISTORY or _RING_HISTORY[-1] != text):
        _RING_HISTORY.append(text)


def _clip_retry(fn, *args, **kwargs):
    """Execute a clipboard operation with 5x50ms retry for Windows clipboard-busy errors."""
    last_err = None
    for attempt in range(5):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            last_err = e
            if attempt < 4:
                time.sleep(0.05)
    raise last_err  # type: ignore[misc]


def _clip_read() -> tuple[bool, str, str]:
    """Return (ok, text, error_or_reason). Never raises."""
    if not _PYPERCLIP:
        return False, "", "Clipboard backend (pyperclip) is not installed."
    try:
        val = _clip_retry(pyperclip.paste)
        return True, (val if isinstance(val, str) else ""), ""
    except Exception as e:
        return False, "", f"Clipboard backend unavailable: {e}"


def _clip_write(text: str) -> tuple[bool, str]:
    """Write text to clipboard with retry and read-back verification."""
    if not _PYPERCLIP:
        return False, "Clipboard backend (pyperclip) is not installed."
    try:
        _clip_retry(pyperclip.copy, text)
        ok, readback, err = _clip_read()
        if not ok:
            return False, err
        if readback != text:
            return False, "Clipboard write could not be verified on read-back."
        _record_ring_history(text)
        return True, ""
    except Exception as e:
        return False, f"Clipboard backend unavailable: {e}"


def _simulate_hotkey(*keys: str) -> tuple[bool, str]:
    """Simulate a keyboard shortcut in the currently focused app (lazy pyautogui)."""
    try:
        import pyautogui
        pyautogui.hotkey(*keys)
        return True, ""
    except Exception as e:
        return False, f"Keyboard simulation unavailable: {e}"


def _modifier_key() -> str:
    return "command" if platform.system() == "Darwin" else "ctrl"

# Secret detection patterns: tokens, API keys, private keys, passwords
SECRET_PATTERNS = [
    re.compile(r"sk-[a-zA-Z0-9_-]{20,}"),                          # OpenAI / Anthropic
    re.compile(r"ghp_[a-zA-Z0-9]{30,}"),                           # GitHub Personal Access Token
    re.compile(r"AKIA[0-9A-Z]{16}"),                               # AWS Access Key
    re.compile(r"AIza[0-9A-Za-z\-_]{35}"),                         # Google API Key
    re.compile(r"Bearer\s+[a-zA-Z0-9_\-\.]{20,}", re.I),           # Bearer Tokens
    re.compile(r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"),        # Private Keys
    re.compile(r"(?:password|passwd|pwd)\s*[:=]\s*\S+", re.I),     # Inline passwords
]

_DB_PATH: Optional[Path] = None


def _get_db() -> sqlite3.Connection:
    global _DB_PATH
    if _DB_PATH is None:
        try:
            from memory.config_manager import get_user_data_dir
            base_dir = get_user_data_dir()
        except Exception:
            base_dir = Path("memory")
        base_dir.mkdir(parents=True, exist_ok=True)
        _DB_PATH = base_dir / "clipboard.db"

    conn = sqlite3.connect(str(_DB_PATH), timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS clipboard_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            timestamp REAL NOT NULL,
            is_pinned INTEGER DEFAULT 0,
            pin_title TEXT,
            is_secret INTEGER DEFAULT 0,
            char_count INTEGER NOT NULL
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_clip_time ON clipboard_entries(timestamp);")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_clip_pinned ON clipboard_entries(is_pinned);")
    conn.commit()
    return conn


def detect_and_mask_secrets(text: str) -> tuple[bool, str]:
    """Check for credentials or secret keys; mask them if found."""
    is_secret = False
    cleaned = text
    for pat in SECRET_PATTERNS:
        if pat.search(cleaned):
            is_secret = True
            cleaned = pat.sub("[REDACTED_SECRET]", cleaned)
    return is_secret, cleaned


def _save_to_history(text: str) -> int:
    """Save an item to clipboard history unless it duplicates the most recent entry."""
    if not text or not text.strip():
        return 0
    is_sec, masked = detect_and_mask_secrets(text)
    conn = _get_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT content FROM clipboard_entries ORDER BY id DESC LIMIT 1;")
        row = cur.fetchone()
        if row and row[0] == masked:
            return 0  # Deduplicate identical consecutive captures

        cur.execute(
            """
            INSERT INTO clipboard_entries (content, timestamp, is_pinned, is_secret, char_count)
            VALUES (?, ?, 0, ?, ?);
            """,
            (masked, time.time(), 1 if is_sec else 0, len(masked)),
        )
        conn.commit()
        return cur.lastrowid or 0
    finally:
        conn.close()


def _unsupported(err: str) -> ActionResult:
    return ActionResult(
        status="unsupported",
        action="clipboard_manager",
        success=False,
        verified=False,
        message=err,
        error=err,
    )


def clipboard_manager(
    parameters: Optional[Dict[str, Any]] = None,
    player: Any = None,
    session_memory: Any = None,
) -> ActionResult:
    params = parameters or {}
    action = str(params.get("action") or "read").strip().lower()
    text = str(params.get("text") or "")
    query = str(params.get("query") or "").strip()
    title = str(params.get("title") or "").strip()
    path_arg = str(params.get("path") or "").strip()
    limit = int(params.get("limit") or 20)
    entry_id = params.get("id")
    reveal_secret = bool(params.get("reveal_secret", False))

    # ── Read current clipboard ───────────────────────────────────────────────
    if action in ("read", "get", "what"):
        ok, content, err = _clip_read()
        if not ok:
            return _unsupported(err)
        if not content:
            # Check for non-text content (image or file list) lazily
            try:
                from PIL import ImageGrab
                grabbed = ImageGrab.grabclipboard()
                if isinstance(grabbed, list) and grabbed:
                    return ActionResult.done(
                        "clipboard_manager",
                        message=f"The clipboard contains {len(grabbed)} file(s).",
                        data={"type": "files", "count": len(grabbed)},
                    )
                if grabbed is not None:
                    w, h = getattr(grabbed, "size", (0, 0))
                    return ActionResult.done(
                        "clipboard_manager",
                        message=f"The clipboard contains an image ({w}x{h}).",
                        data={"type": "image", "size": [w, h]},
                    )
            except Exception:
                pass
            return ActionResult.done(
                "clipboard_manager",
                message="The clipboard is empty.",
                data={"type": "empty", "text": ""},
            )

        is_sec, masked = detect_and_mask_secrets(content)
        if is_sec and not reveal_secret:
            return ActionResult.done(
                "clipboard_manager",
                message="The clipboard looks like a secret key or credential, so I won't read it aloud.",
                data={"type": "text", "is_secret": True, "length": len(content), "text": masked},
            )

        if len(content) > 300:
            speech = f"Clipboard has {len(content)} characters. Starts with: {content[:300]}..."
        else:
            speech = f"Clipboard says: {content}"
        return ActionResult.done(
            "clipboard_manager",
            message=speech,
            data={"type": "text", "is_secret": is_sec, "length": len(content), "text": content},
        )

    # ── Write / Copy ─────────────────────────────────────────────────────────
    if action in ("write", "copy", "set"):
        if not text:
            return ActionResult.failed("clipboard_manager", "No text provided to copy.")
        ok, err = _clip_write(text)
        if not ok:
            return _unsupported(err) if "unavailable" in err or "not installed" in err else ActionResult.failed("clipboard_manager", err)
        return ActionResult.done(
            "clipboard_manager",
            message=f"Copied {len(text)} characters to the clipboard.",
            data={"length": len(text)},
        )

    # ── Append ───────────────────────────────────────────────────────────────
    if action == "append":
        if not text:
            return ActionResult.failed("clipboard_manager", "No text provided to append.")
        ok, current, err = _clip_read()
        if not ok:
            return _unsupported(err)
        new_text = f"{current}{text}" if not current else f"{current}\n{text}"
        ok_w, err_w = _clip_write(new_text)
        if not ok_w:
            return ActionResult.failed("clipboard_manager", err_w)
        return ActionResult.done(
            "clipboard_manager",
            message=f"Appended to clipboard (now {len(new_text)} characters).",
            data={"length": len(new_text)},
        )

    # ── Clear clipboard (with undo) ──────────────────────────────────────────
    if action in ("clear_clipboard", "empty"):
        ok, previous, err = _clip_read()
        if not ok:
            return _unsupported(err)
        if previous:
            def _undo_clear(prev=previous):
                _clip_write(prev)
            push_undo("Restore cleared clipboard", _undo_clear)
        try:
            _clip_retry(pyperclip.copy, "")
            ok_r, after, _ = _clip_read()
            if not ok_r or after != "":
                return ActionResult.failed("clipboard_manager", "Clipboard clear could not be verified.")
            return ActionResult.done("clipboard_manager", message="Clipboard cleared.")
        except Exception as e:
            return ActionResult.failed("clipboard_manager", f"Failed to clear clipboard: {e}")

    # ── Paste / Paste plain (SENSITIVE) ──────────────────────────────────────
    if action in ("paste_app", "paste_plain"):
        if text:
            ok_w, err_w = _clip_write(text)
            if not ok_w:
                return ActionResult.failed("clipboard_manager", err_w)
        elif action == "paste_plain":
            ok_r, current, err_r = _clip_read()
            if not ok_r:
                return _unsupported(err_r)
            if current:
                _clip_write(current)
        mod = _modifier_key()
        ok_k, err_k = _simulate_hotkey(mod, "v")
        if not ok_k:
            return _unsupported(err_k)
        return ActionResult(
            status="unverified",
            action="clipboard_manager",
            success=True,
            verified=False,
            message="Sent paste shortcut to the focused window (unverified).",
        )

    # ── Cut / Copy selection / Select all and copy (SENSITIVE) ───────────────
    if action in ("cut", "copy_selection", "select_all_and_copy"):
        ok_b, before, err_b = _clip_read()
        if not ok_b:
            return _unsupported(err_b)
        mod = _modifier_key()
        if action == "select_all_and_copy":
            ok_a, err_a = _simulate_hotkey(mod, "a")
            if not ok_a:
                return _unsupported(err_a)
            time.sleep(0.05)
        key = "x" if action == "cut" else "c"
        ok_k, err_k = _simulate_hotkey(mod, key)
        if not ok_k:
            return _unsupported(err_k)
        time.sleep(0.1)
        ok_after, after, _ = _clip_read()
        if ok_after and after and after != before:
            _record_ring_history(after)
            return ActionResult.done(
                "clipboard_manager",
                message=f"Captured {len(after)} characters from selection.",
                data={"length": len(after)},
            )
        return ActionResult(
            status="unverified",
            action="clipboard_manager",
            success=False,
            verified=False,
            message="Shortcut sent, but clipboard content did not change.",
        )

    # ── In-memory ring buffer restore / clear ────────────────────────────────
    if action == "restore_history":
        if not _RING_HISTORY:
            return ActionResult.done("clipboard_manager", message="In-memory clipboard history is empty.")
        idx = int(entry_id) if entry_id is not None else 1
        items = list(reversed(_RING_HISTORY))
        if idx < 1 or idx > len(items):
            return ActionResult.failed("clipboard_manager", f"History index {idx} out of range (1..{len(items)}).")
        target = items[idx - 1]
        ok_w, err_w = _clip_write(target)
        if not ok_w:
            return ActionResult.failed("clipboard_manager", err_w)
        return ActionResult.done("clipboard_manager", message=f"Restored history item {idx} to clipboard.")

    if action == "clear_history":
        _RING_HISTORY.clear()
        conn = _get_db()
        try:
            cur = conn.cursor()
            cur.execute("DELETE FROM clipboard_entries WHERE is_pinned = 0;")
            deleted = cur.rowcount
            conn.commit()
            return ActionResult.done("clipboard_manager", message=f"Cleared in-memory history and {deleted} DB items.")
        finally:
            conn.close()

    # ── Save to file ─────────────────────────────────────────────────────────
    if action == "save_to_file":
        if not path_arg:
            return ActionResult.failed("clipboard_manager", "No file path provided.")
        ok_r, content, err_r = _clip_read()
        if not ok_r:
            return _unsupported(err_r)
        if not content:
            return ActionResult.failed("clipboard_manager", "Clipboard is empty.")
        try:
            from core.workspace import resolve_workspace_path
            out_path = resolve_workspace_path(path_arg, default_subdir="Documents")
            out_path.write_text(content, encoding="utf-8")
            return ActionResult.done("clipboard_manager", message=f"Saved {len(content)} characters to {out_path}.")
        except Exception as e:
            return ActionResult.failed("clipboard_manager", f"Failed to save clipboard to file: {e}")

    # ── Search / Transform helpers ───────────────────────────────────────────
    if action in ("word_count", "uppercase", "lowercase", "strip_formatting", "trim", "summarize"):
        ok_r, content, err_r = _clip_read()
        if not ok_r:
            return _unsupported(err_r)
        if not content:
            return ActionResult.failed("clipboard_manager", "Clipboard is empty.")
        if action == "word_count":
            words = len(content.split())
            lines = len(content.splitlines())
            return ActionResult.done(
                "clipboard_manager",
                message=f"Clipboard has {words} words, {len(content)} characters, and {lines} lines.",
                data={"words": words, "chars": len(content), "lines": lines},
            )
        if action == "uppercase":
            transformed = content.upper()
        elif action == "lowercase":
            transformed = content.lower()
        elif action == "trim":
            transformed = content.strip()
        elif action == "strip_formatting":
            transformed = re.sub(r"\s+", " ", content).strip()
        else:  # summarize
            try:
                from core import gemini
                summary = gemini.text(f"Summarize this clipboard text concisely:\n\n{content[:4000]}", tier=gemini.FAST)
                if not summary:
                    return ActionResult.failed("clipboard_manager", "Summarization returned empty.")
                transformed = summary.strip()
            except Exception as e:
                return ActionResult.failed("clipboard_manager", f"Summarization failed: {e}")
        ok_w, err_w = _clip_write(transformed)
        if not ok_w:
            return ActionResult.failed("clipboard_manager", err_w)
        return ActionResult.done(
            "clipboard_manager",
            message=f"Transformed clipboard ({action}) and copied result back.",
            data={"length": len(transformed)},
        )

    # ── Image clipboard: save_image / describe_image ─────────────────────────
    if action in ("save_image", "describe_image"):
        try:
            from PIL import ImageGrab
            img = ImageGrab.grabclipboard()
        except Exception as e:
            return _unsupported(f"Image clipboard unavailable: {e}")
        if img is None or isinstance(img, list):
            return ActionResult.failed("clipboard_manager", "No image found on the clipboard.")
        if action == "save_image":
            if not path_arg:
                return ActionResult.failed("clipboard_manager", "No file path provided for saving image.")
            try:
                from core.workspace import resolve_workspace_path
                out_path = resolve_workspace_path(path_arg, default_subdir="Images")
                img.save(str(out_path))
                return ActionResult.done("clipboard_manager", message=f"Saved clipboard image to {out_path}.")
            except Exception as e:
                return ActionResult.failed("clipboard_manager", f"Failed to save image: {e}")
        else:  # describe_image
            try:
                import io
                from core import gemini
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                desc = gemini.vision("Describe this clipboard image concisely.", buf.getvalue(), mime_type="image/png")
                if not desc:
                    return ActionResult.failed("clipboard_manager", "Vision service could not describe the image.")
                return ActionResult.done("clipboard_manager", message=desc)
            except Exception as e:
                return ActionResult.failed("clipboard_manager", f"Image description failed: {e}")

    # ── 1. History ───────────────────────────────────────────────────────────
    if action in ("history", "list", "recent"):
        conn = _get_db()
        try:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, content, timestamp, is_pinned, pin_title, is_secret, char_count
                FROM clipboard_entries
                ORDER BY is_pinned DESC, id DESC LIMIT ?;
                """,
                (limit,),
            )
            rows = cur.fetchall()
            items = []
            for r in rows:
                items.append({
                    "id": r[0],
                    "content": r[1][:120] + ("..." if len(r[1]) > 120 else ""),
                    "timestamp": r[2],
                    "is_pinned": bool(r[3]),
                    "pin_title": r[4],
                    "is_secret": bool(r[5]),
                    "char_count": r[6],
                })
            return ActionResult.done(
                "clipboard_manager",
                message=f"Retrieved {len(items)} clipboard entries.",
                data={"entries": items, "count": len(items)},
            )
        finally:
            conn.close()

    # ── 2. Capture / Read current clipboard ──────────────────────────────────
    elif action in ("capture", "read", "get"):
        clip_text = pyperclip.paste() if _PYPERCLIP else ""
        if not clip_text:
            return ActionResult.done(
                "clipboard_manager",
                message="Clipboard is empty.",
                data={"content": ""},
            )
        _save_to_history(clip_text)
        is_sec, masked = detect_and_mask_secrets(clip_text)
        safe_preview = masked[:200] + ("..." if len(masked) > 200 else "")
        return ActionResult.done(
            "clipboard_manager",
            message=f"Clipboard contents: '{safe_preview}'.",
            data={
                "content": safe_preview,
                "is_secret": is_sec,
                "length": len(clip_text),
            },
        )

    # ── 3. Paste / Copy to OS clipboard ──────────────────────────────────────
    elif action in ("paste", "copy", "set", "write"):
        target_text = text
        if not target_text and entry_id is not None:
            # Load text from history ID
            conn = _get_db()
            try:
                cur = conn.cursor()
                cur.execute("SELECT content FROM clipboard_entries WHERE id = ?;", (int(entry_id),))
                row = cur.fetchone()
                if row:
                    target_text = row[0]
            finally:
                conn.close()

        if not target_text:
            return ActionResult.failed(
                "clipboard_manager",
                error="No text or valid history entry ID provided to copy to clipboard.",
            )

        if not _PYPERCLIP:
            return ActionResult.unsupported(
                "clipboard_manager",
                "pyperclip is not available on this platform.",
            )

        old_text = pyperclip.paste()
        pyperclip.copy(target_text)
        _save_to_history(target_text)

        # Register undo
        push_undo(
            f"clipboard paste '{target_text[:30]}'",
            lambda: pyperclip.copy(old_text),
        )

        return ActionResult.done(
            "clipboard_manager",
            message=f"Copied {len(target_text)} characters to clipboard.",
            data={"length": len(target_text)},
        )

    # ── 4. Search history ────────────────────────────────────────────────────
    elif action in ("search", "find"):
        if not query:
            return ActionResult.failed("clipboard_manager", error="Parameter 'query' is required for search.")

        conn = _get_db()
        try:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, content, timestamp, is_pinned, pin_title, char_count
                FROM clipboard_entries
                WHERE content LIKE ? OR pin_title LIKE ?
                ORDER BY id DESC LIMIT ?;
                """,
                (f"%{query}%", f"%{query}%", limit),
            )
            rows = cur.fetchall()
            matches = [
                {
                    "id": r[0],
                    "content": r[1][:140] + ("..." if len(r[1]) > 140 else ""),
                    "timestamp": r[2],
                    "is_pinned": bool(r[3]),
                    "pin_title": r[4],
                    "char_count": r[5],
                }
                for r in rows
            ]
            return ActionResult.done(
                "clipboard_manager",
                message=f"Found {len(matches)} clipboard entries matching '{query}'.",
                data={"matches": matches, "query": query},
            )
        finally:
            conn.close()

    # ── 5. Pin snippet ───────────────────────────────────────────────────────
    elif action in ("pin", "bookmark"):
        if entry_id is None and not text:
            return ActionResult.failed("clipboard_manager", error="Provide 'id' or 'text' to pin.")

        conn = _get_db()
        try:
            cur = conn.cursor()
            if entry_id is not None:
                cur.execute(
                    "UPDATE clipboard_entries SET is_pinned = 1, pin_title = ? WHERE id = ?;",
                    (title or "Pinned Snippet", int(entry_id)),
                )
            else:
                is_sec, masked = detect_and_mask_secrets(text)
                cur.execute(
                    """
                    INSERT INTO clipboard_entries (content, timestamp, is_pinned, pin_title, is_secret, char_count)
                    VALUES (?, ?, 1, ?, ?, ?);
                    """,
                    (masked, time.time(), title or "Pinned Snippet", 1 if is_sec else 0, len(masked)),
                )
            conn.commit()
            return ActionResult.done(
                "clipboard_manager",
                message=f"Snippet pinned successfully with title '{title or 'Pinned Snippet'}'.",
            )
        finally:
            conn.close()

    # ── 6. Pinned snippets ───────────────────────────────────────────────────
    elif action in ("pinned", "get_pinned"):
        conn = _get_db()
        try:
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, content, timestamp, pin_title, char_count
                FROM clipboard_entries
                WHERE is_pinned = 1
                ORDER BY id DESC;
                """
            )
            rows = cur.fetchall()
            pinned = [
                {
                    "id": r[0],
                    "content": r[1],
                    "timestamp": r[2],
                    "title": r[3] or f"Snippet #{r[0]}",
                    "char_count": r[4],
                }
                for r in rows
            ]
            return ActionResult.done(
                "clipboard_manager",
                message=f"Retrieved {len(pinned)} pinned snippets.",
                data={"pinned": pinned, "count": len(pinned)},
            )
        finally:
            conn.close()

    # ── 7. Clear history ─────────────────────────────────────────────────────
    elif action in ("clear", "delete_all"):
        conn = _get_db()
        try:
            cur = conn.cursor()
            cur.execute("DELETE FROM clipboard_entries WHERE is_pinned = 0;")
            deleted = cur.rowcount
            conn.commit()
            return ActionResult.done(
                "clipboard_manager",
                message=f"Cleared {deleted} unpinned clipboard history items.",
            )
        finally:
            conn.close()

    else:
        return ActionResult.unsupported(
            "clipboard_manager",
            f"Unsupported clipboard action '{action}'. Use 'history', 'capture', 'paste', 'search', 'pin', 'pinned', or 'clear'.",
        )


TOOL = {
    "name": "clipboard_manager",
    "description": (
        "Full OS clipboard control: read, write/copy, append, clear (with undo), paste/paste_plain, "
        "cut, copy_selection, select_all_and_copy, in-memory & persistent history, save_to_file, "
        "text transforms (word_count, uppercase, lowercase, strip_formatting, trim, summarize), "
        "and image clipboard (describe_image, save_image)."
    ),
    "brief": "Read, write, append, clear, paste, transform, history, and image clipboard",
    "tier": "core",
    "permission": "normal",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "Clipboard action: 'read', 'write', 'copy', 'append', 'clear_clipboard', "
                    "'paste_app', 'paste_plain', 'cut', 'copy_selection', 'select_all_and_copy', "
                    "'history', 'restore_history', 'clear_history', 'capture', 'paste', 'search', "
                    "'pin', 'pinned', 'clear', 'save_to_file', 'word_count', 'uppercase', "
                    "'lowercase', 'strip_formatting', 'trim', 'summarize', 'describe_image', 'save_image'"
                ),
            },
            "text": {
                "type": "STRING",
                "description": "Text content to copy, append, paste, or pin",
            },
            "path": {
                "type": "STRING",
                "description": "File path for save_to_file or save_image",
            },
            "query": {
                "type": "STRING",
                "description": "Search term for clipboard history query",
            },
            "id": {
                "type": "INTEGER",
                "description": "Clipboard entry ID or 1-based ring-buffer index",
            },
            "title": {
                "type": "STRING",
                "description": "Optional title for pinned snippets",
            },
            "limit": {
                "type": "INTEGER",
                "description": "Maximum number of history entries to return (default: 20)",
            },
            "reveal_secret": {
                "type": "BOOLEAN",
                "description": "Set true only if user explicitly asks to reveal a masked secret",
            },
        },
        "required": ["action"],
    },
    "handler": clipboard_manager,
}
