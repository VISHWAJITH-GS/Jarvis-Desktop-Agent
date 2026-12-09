"""Stdlib-only domain models for structured content display."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Kind = Literal["news", "search", "code", "table", "images", "emails", "text"]


@dataclass(frozen=True)
class EmailItem:
    """A structured email item for HUD display."""

    account: str
    sender_name: str = ""
    sender_email: str = ""
    subject: str = "(No Subject)"
    snippet: str = ""
    received_at: str = ""
    unread: bool = False
    thread_id: str = ""
    message_id: str = ""


@dataclass(frozen=True)
class Link:
    """A structured search or news link item."""

    title: str
    url: str
    source: str = ""
    snippet: str = ""
    published: str = ""


@dataclass(frozen=True)
class DisplayPayload:
    """Structured payload passed to the UI content renderer."""

    kind: Kind
    title: str
    items: list[Any] = field(default_factory=list)
    language: str = ""
    columns: list[str] = field(default_factory=list)
    raw: str = ""
