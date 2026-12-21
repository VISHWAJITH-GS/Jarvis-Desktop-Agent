"""
services/whatsapp_mcp/direct_client.py — Direct REST + SQLite client for whatsapp-bridge.

Talks directly to the Go bridge (http://127.0.0.1:8080/api/*) and reads its
local SQLite store (store/messages.db) without spawning uv/stdio subprocesses.
"""

from __future__ import annotations

import difflib
import logging
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Optional

import httpx

logger = logging.getLogger("whatsapp_mcp.direct")


def _norm(s: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(s or "")).strip().lower().split())


def _compact(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _norm(s))


def _jid_to_phone(jid: str) -> str:
    return str(jid or "").split("@", 1)[0]


def _score_contact_similarity(
    query: str,
    aliases: list[str],
    phone: str = "",
    jid: str = "",
) -> tuple[bool, float]:
    """Return (is_exact, similarity_0_to_1) checking exact match first, then high-similarity signals."""
    q = _norm(query)
    if not q:
        return False, 0.0
    q_comp = _compact(q)
    q_digits = "".join(ch for ch in q if ch.isdigit())

    if q == _norm(jid) or (phone and (q == _norm(phone) or (q_digits and len(q_digits) >= 6 and q_digits == phone))):
        return True, 1.0

    for raw_alias in aliases:
        cand = _norm(raw_alias)
        if not cand:
            continue
        if q == cand:
            return True, 1.0
        if q_comp and q_comp == _compact(cand):
            return True, 1.0

    best = 0.0
    for raw_alias in aliases:
        cand = _norm(raw_alias)
        if not cand:
            continue
        cand_comp = _compact(cand)
        tokens = [t for t in re.split(r"[\s._-]+", cand) if t]

        if cand.startswith(q) or (len(q) >= 2 and any(t.startswith(q) for t in tokens)):
            score = 0.85 + 0.10 * min(1.0, len(q) / max(len(cand), 1))
            best = max(best, score)
            continue

        if q in tokens:
            score = 0.84 + 0.10 * min(1.0, len(q) / max(len(cand), 1))
            best = max(best, score)
            continue

        if len(q) >= 2 and q in cand:
            score = 0.76 + 0.12 * min(1.0, len(q) / max(len(cand), 1))
            best = max(best, score)

        seq_full = difflib.SequenceMatcher(None, q, cand).ratio()
        seq_comp = difflib.SequenceMatcher(None, q_comp, cand_comp).ratio() if (q_comp and cand_comp) else 0.0
        seq_tok = max((difflib.SequenceMatcher(None, q, t).ratio() for t in tokens), default=0.0)
        if len(q) <= 3:
            seq_score = max(seq_full, seq_comp, seq_tok * 0.88)
        else:
            seq_score = max(seq_full, seq_comp, seq_tok * 0.94)
        best = max(best, seq_score)

    if phone and q_digits and len(q_digits) >= 4 and q_digits in phone:
        best = max(best, 0.78 + 0.15 * (len(q_digits) / max(len(phone), 1)))

    return False, min(0.99, best)


class DirectWhatsAppClient:
    """Direct REST + read-only SQLite client for the Go WhatsApp bridge."""

    def __init__(
        self,
        install_dir: str,
        bridge_token: str = "",
        base_url: str = "http://127.0.0.1:8080",
        timeout: float = 10.0,
    ) -> None:
        self.install_dir = Path(install_dir) if install_dir else Path(".")
        if not (self.install_dir / "whatsapp-bridge").exists():
            local_fallback = Path(__file__).resolve().parent.parent.parent / "tools" / "whatsapp-mcp"
            if (local_fallback / "whatsapp-bridge").exists():
                self.install_dir = local_fallback
        self.bridge_token = bridge_token or ""
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)

    @property
    def db_path(self) -> Path:
        return self.install_dir / "whatsapp-bridge" / "store" / "messages.db"

    @property
    def contacts_db_path(self) -> Path:
        return self.install_dir / "whatsapp-bridge" / "store" / "whatsapp.db"

    def _connect_ro_path(self, path: Path) -> sqlite3.Connection:
        if not path.exists():
            raise FileNotFoundError(f"WhatsApp database not found: {path}")
        uri = f"{path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _connect_ro(self) -> sqlite3.Connection:
        return self._connect_ro_path(self.db_path)

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.bridge_token:
            h["Authorization"] = f"Bearer {self.bridge_token}"
        return h

    def list_chats(self, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 20), 100))
        with self._connect_ro() as conn:
            rows = conn.execute(
                """
                SELECT jid, name, last_message_time
                FROM chats
                ORDER BY last_message_time DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out = []
            for r in rows:
                jid = r["jid"]
                name = r["name"] or _jid_to_phone(jid)
                out.append({
                    "jid": jid,
                    "name": name,
                    "sender_display": f"{name} ({_jid_to_phone(jid)})",
                    "last_message_time": str(r["last_message_time"] or ""),
                    "is_group": str(jid).endswith("@g.us"),
                })
            return out

    def _load_all_contacts(self) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}

        def _add_entry(jid: str, aliases: list[str], last_time: str = "") -> None:
            if not jid or jid == "status@broadcast":
                return
            clean_aliases = [str(a).strip() for a in aliases if str(a or "").strip()]
            phone = _jid_to_phone(jid)
            entry = merged.get(jid)
            if entry is None:
                primary = clean_aliases[0] if clean_aliases else phone
                merged[jid] = {
                    "jid": jid,
                    "name": primary,
                    "phone": phone,
                    "aliases": list(dict.fromkeys(clean_aliases)),
                    "last_message_time": str(last_time or ""),
                    "is_group": jid.endswith("@g.us"),
                }
            else:
                for a in clean_aliases:
                    if a not in entry["aliases"]:
                        entry["aliases"].append(a)
                if clean_aliases and (not entry["name"] or entry["name"] == phone):
                    entry["name"] = clean_aliases[0]
                if last_time and last_time > entry["last_message_time"]:
                    entry["last_message_time"] = last_time

        with self._connect_ro() as conn:
            rows = conn.execute(
                """
                SELECT jid, name, last_message_time
                FROM chats
                ORDER BY last_message_time DESC
                """
            ).fetchall()
            for r in rows:
                _add_entry(
                    str(r["jid"] or ""),
                    [str(r["name"] or "")],
                    str(r["last_message_time"] or ""),
                )

        if self.contacts_db_path.exists():
            try:
                with self._connect_ro_path(self.contacts_db_path) as cconn:
                    crows = cconn.execute(
                        """
                        SELECT their_jid, full_name, push_name, first_name, business_name
                        FROM whatsmeow_contacts
                        """
                    ).fetchall()
                    for r in crows:
                        _add_entry(
                            str(r["their_jid"] or ""),
                            [
                                str(r["full_name"] or ""),
                                str(r["first_name"] or ""),
                                str(r["push_name"] or ""),
                                str(r["business_name"] or ""),
                            ],
                        )
            except sqlite3.Error:
                pass

        return list(merged.values())

    def find_contact(self, query: str, limit: int = 10, min_similarity: float = 0.58) -> list[dict[str, Any]]:
        """Search contacts: exact matches first; if none exist, return high-similarity candidates."""
        q = _norm(query)
        if not q:
            return []

        exact: list[dict[str, Any]] = []
        similar: list[tuple[float, int, str, dict[str, Any]]] = []

        for entry in self._load_all_contacts():
            jid = entry["jid"]
            name = entry["name"]
            phone = entry["phone"]
            is_exact, score = _score_contact_similarity(q, entry["aliases"], phone=phone, jid=jid)
            item = {
                "jid": jid,
                "name": name,
                "phone": phone,
                "sender_display": f"{name} ({phone})",
                "is_group": entry["is_group"],
                "exact_match": is_exact,
                "similarity": round(score, 3),
            }
            if is_exact:
                exact.append(item)
            elif score >= min_similarity:
                similar.append((score, 0 if entry["is_group"] else 1, entry["last_message_time"], item))

        if exact:
            return exact[:limit]

        similar.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)
        return [t[3] for t in similar[:limit]]

    def resolve_recipient(self, recipient: str) -> tuple[Optional[str], list[dict[str, Any]]]:
        """Resolve a JID, explicit phone, or exact contact name. Non-exact names return similar candidates for confirmation."""
        raw = str(recipient or "").strip()
        if not raw:
            return None, []
        if "@" in raw:
            return raw, [{"jid": raw, "name": raw, "sender_display": raw, "exact_match": True, "similarity": 1.0}]
        digits = "".join(ch for ch in raw if ch.isdigit())
        if len(digits) >= 10 and raw.lstrip("+").replace(" ", "").replace("-", "").isdigit():
            return digits, [{"jid": digits, "name": raw, "sender_display": raw, "exact_match": True, "similarity": 1.0}]

        matches = self.find_contact(raw, limit=6)
        exact = [m for m in matches if m.get("exact_match")]
        if len(exact) == 1:
            return exact[0]["jid"], exact
        if len(exact) > 1:
            return None, exact
        return None, matches

    def read_messages(self, recipient: str = "", limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 20), 100))
        chat_jid = ""
        if recipient:
            jid, matches = self.resolve_recipient(recipient)
            chat_jid = jid or (matches[0]["jid"] if matches else "")

        with self._connect_ro() as conn:
            if chat_jid:
                rows = conn.execute(
                    """
                    SELECT m.id, m.chat_jid, c.name AS chat_name, m.sender, m.content,
                           m.timestamp, m.is_from_me, m.media_type
                    FROM messages m
                    LEFT JOIN chats c ON c.jid = m.chat_jid
                    WHERE m.chat_jid = ? AND m.deleted_at IS NULL
                    ORDER BY m.timestamp DESC
                    LIMIT ?
                    """,
                    (chat_jid, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT m.id, m.chat_jid, c.name AS chat_name, m.sender, m.content,
                           m.timestamp, m.is_from_me, m.media_type
                    FROM messages m
                    LEFT JOIN chats c ON c.jid = m.chat_jid
                    WHERE m.deleted_at IS NULL
                    ORDER BY m.timestamp DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()

        return [
            {
                "id": r["id"],
                "chat_jid": r["chat_jid"],
                "chat_name": r["chat_name"] or _jid_to_phone(r["chat_jid"]),
                "sender": "Me" if r["is_from_me"] else (r["chat_name"] or _jid_to_phone(r["sender"] or r["chat_jid"])),
                "content": r["content"] or (f"[{r['media_type']}]" if r["media_type"] else ""),
                "timestamp": str(r["timestamp"] or ""),
                "is_from_me": bool(r["is_from_me"]),
            }
            for r in rows
        ]

    def send_message(self, recipient_jid: str, message: str, reply_to: str = "") -> dict[str, Any]:
        payload: dict[str, Any] = {
            "recipient": recipient_jid,
            "message": message,
        }
        if reply_to:
            payload["quoted_message_id"] = reply_to

        with httpx.Client(trust_env=False, timeout=self.timeout) as client:
            resp = client.post(f"{self.base_url}/api/send", json=payload, headers=self._headers())
            data = resp.json() if resp.text.strip() else {}
            if resp.status_code >= 400 or not data.get("success", False):
                raise RuntimeError(data.get("message") or f"Bridge send failed (HTTP {resp.status_code})")
            return data

    def verify_sent_message(self, chat_jid: str, message: str) -> bool:
        try:
            msgs = self.read_messages(chat_jid, limit=5)
            for m in msgs:
                if m.get("is_from_me") and (m.get("content") or "").strip() == message.strip():
                    return True
        except Exception:
            pass
        return False

    def mark_read(self, chat_jid: str) -> dict[str, Any]:
        with httpx.Client(trust_env=False, timeout=self.timeout) as client:
            resp = client.post(f"{self.base_url}/api/mark-read", json={"chat_jid": chat_jid}, headers=self._headers())
            resp.raise_for_status()
            return resp.json() if resp.text.strip() else {"success": True}
