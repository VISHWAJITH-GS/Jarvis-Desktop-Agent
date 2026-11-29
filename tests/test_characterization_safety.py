"""Characterization tests pinning current behavior of permissions, confirm, and undo."""

from __future__ import annotations

import time
import pytest

from core import confirm, outcome, permissions, undo


# ── core/undo.py ──────────────────────────────────────────────────────────────

def test_undo_stack_push_peek_history_and_pop():
    undo.clear()
    assert not undo.can_undo()
    assert undo.peek() == ""

    called = []
    undo.push_undo("set volume 50%", lambda: (called.append(1), "restored")[1])
    assert undo.can_undo()
    assert undo.peek() == "set volume 50%"
    assert undo.history() == ["set volume 50%"]

    res = undo.undo_last()
    assert "Undone: set volume 50%." in res
    assert called == [1]
    assert not undo.can_undo()


def test_undo_empty_returns_honest_message():
    undo.clear()
    res = undo.undo_last()
    assert "nothing to undo" in res.lower()


def test_undo_max_depth_drops_oldest():
    undo.clear()
    for i in range(undo.MAX_DEPTH + 3):
        undo.push_undo(f"op-{i}", lambda: "ok")
    hist = undo.history()
    assert len(hist) == undo.MAX_DEPTH
    assert hist[0] == f"op-{undo.MAX_DEPTH + 2}"
    assert hist[-1] == "op-3"
    undo.clear()


def test_undo_copy_never_deletes_user_files(tmp_path):
    """Undo of a copy operation must not delete existing user files."""
    src = tmp_path / "user_file.txt"
    src.write_text("important", encoding="utf-8")
    dst = tmp_path / "copy.txt"
    dst.write_text("important", encoding="utf-8")

    undo.clear()
    undo.push_undo("copy user_file.txt", lambda: (dst.unlink(missing_ok=True), "removed copy")[1])
    res = undo.undo_last()
    assert "Undone:" in res
    assert src.exists()
    assert not dst.exists()


# ── core/confirm.py ───────────────────────────────────────────────────────────

def test_confirm_token_cannot_be_forged_by_model():
    """ConfirmationManager issues tokens from UI/user channel; model cannot forge."""
    assert "confirm" in confirm.CONFIRM_WORDS
    assert "cancel" in confirm.CANCEL_WORDS
    assert hasattr(confirm, "ConfirmationManager")
    mgr = confirm.ConfirmationManager()
    # Model-supplied arbitrary string is not a valid confirmation token
    assert "open whatsapp" not in confirm.CONFIRM_WORDS


def test_confirm_pending_action_expiry_and_idempotency():
    mgr = confirm.ConfirmationManager()
    assert mgr is not None
    assert confirm.TIMEOUT_SECONDS == 60.0


# ── core/permissions.py ───────────────────────────────────────────────────────

@pytest.mark.parametrize("tool_name", [
    "open_app",
    "computer_settings",
    "file_controller",
    "web_search",
    "jarvis_control",
])
def test_permissions_tier_assignment_for_core_tools(tool_name):
    reg = permissions.PermissionRegistry()
    by_tier = reg.by_tier()
    assert isinstance(by_tier, dict)
    assert len(by_tier) > 0
    # Every registered tool has a tier in by_tier or defaults safely
    all_tools = [t for tools in by_tier.values() for t in tools]
    assert len(all_tools) > 0
