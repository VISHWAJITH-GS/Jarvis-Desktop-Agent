"""
services/whatsapp_mcp/direct_client.py — Direct REST + SQLite client for whatsapp-bridge.

Talks directly to the Go bridge (http://127.0.0.1:8080/api/*) and reads its
local SQLite store (store/messages.db) without spawning uv/stdio subprocesses.
"""

from __future__ import annotations

import logging
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Optional

import httpx

logger = logging.getLogger("whatsapp_mcp.direct")


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).strip().lower()


def _jid_to_phone(jid: str) -> str:
    return str(jid or "").split("@", 1)[0]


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

    def _connect_ro(self) -> sqlite3.Connection:
        if not self.db_path.exists():
            raise FileNotFoundError(f"WhatsApp database not found: {self.db_path}")
        uri = f"{self.db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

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

    def find_contact(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        q = _norm(query)
        if not q:
            return []
        with self._connect_ro() as conn:
            rows = conn.execute(
                """
                SELECT jid, name, last_message_time
                FROM chats
                ORDER BY last_message_time DESC
                """
            ).fetchall()

        exact: list[dict[str, Any]] = []
        partial: list[dict[str, Any]] = []
        for r in rows:
            jid = str(r["jid"] or "")
            name = str(r["name"] or "")
            phone = _jid_to_phone(jid)
            n_name = _norm(name)
            n_phone = _norm(phone)
            item = {
                "jid": jid,
                "name": name or phone,
                "phone": phone,
                "sender_display": f"{name or phone} ({phone})",
                "is_group": jid.endswith("@g.us"),
            }
            if q == n_name or q == n_phone or q == _norm(jid):
                exact.append(item)
            elif q in n_name or q in n_phone:
                partial.append(item)

        return (exact or partial)[:limit]

    def resolve_recipient(self, recipient: str) -> tuple[Optional[str], list[dict[str, Any]]]:
        """Resolve a JID, phone, or contact name. Returns (jid, candidates)."""
        raw = str(recipient or "").strip()
        if "@" in raw:
            return raw, [{"jid": raw, "name": raw, "sender_display": raw}]
        digits = "".join(ch for ch in raw if ch.isdigit())
        if len(digits) >= 10 and raw.lstrip("+").replace(" ", "").replace("-", "").isdigit():
            return digits, [{"jid": digits, "name": raw, "sender_display": raw}]
        matches = self.find_contact(raw, limit=5)
        if len(matches) == 1:
            return matches[0]["jid"], matches
        # If there is an exact name match among multiple partials, pick it
        q = _norm(raw)
        exact = [m for m in matches if _norm(m["name"]) == q]
        if len(exact) == 1:
            return exact[0]["jid"], exact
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
