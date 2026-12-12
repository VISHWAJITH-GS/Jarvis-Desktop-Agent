"""Unit tests for structured email display formatting, parsing, and deduplication."""

from __future__ import annotations

from datetime import datetime, timezone

from core.domain.display import EmailItem
from gui.email_list import (
    format_emails_plain_text,
    format_relative_time,
    normalize_email_items,
    parse_sender,
)


def test_parse_sender_variants():
    assert parse_sender("HackerRank Team <hackers@hackerrankmail.com>") == (
        "HackerRank Team",
        "hackers@hackerrankmail.com",
    )
    assert parse_sender("yo@dev.to") == ("yo", "yo@dev.to")
    assert parse_sender("") == ("Unknown Sender", "")


def test_normalize_email_items_edge_cases_and_dedupe():
    long_subj = "A" * 250
    items = [
        EmailItem(
            account="a@tce.edu",
            sender_name="Naukri",
            sender_email="eventnc@naukri.com",
            subject="Free English test, jobs up to ₹5 LPA",
            thread_id="t1",
            unread=True,
        ),
        # Same thread_id across second account -> deduped
        EmailItem(
            account="b@gmail.com",
            sender_name="Naukri",
            sender_email="eventnc@naukri.com",
            subject="Free English test, jobs up to ₹5 LPA",
            thread_id="t1",
        ),
        # Missing subject + very long subject + empty thread_id -> kept separate
        {"account": "b@gmail.com", "from": "yo@dev.to", "subject": ""},
        {"account": "b@gmail.com", "from": "ChatGPT <noreply@openai.com>", "subject": long_subj},
    ]

    norm = normalize_email_items(items)
    assert len(norm) == 3
    assert norm[0]["subject"] == "Free English test, jobs up to ₹5 LPA"
    assert norm[0]["unread"] is True
    assert norm[1]["subject"] == "(No Subject)"
    assert norm[2]["subject"] == long_subj


def test_zero_results_and_plain_text():
    assert normalize_email_items([]) == []
    assert format_emails_plain_text([]) == "No new emails."


def test_format_relative_time():
    now = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
    assert format_relative_time("2026-12-09T10:00:00Z", now=now) == "2h ago"
    assert format_relative_time("2026-12-09T11:55:00Z", now=now) == "5m ago"
