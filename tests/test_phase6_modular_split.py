"""Phase 6 tests: declarative permission policy evaluator & sync confirm gate."""

from __future__ import annotations

from core.confirm_gate import SyncConfirmGate
from core.permissions_policy import evaluate_policy


def test_declarative_policy_default_deny():
    assert evaluate_policy("get_time").allowed is True
    d_confirm = evaluate_policy("delete_file")
    assert d_confirm.allowed is False
    assert d_confirm.requires_confirm is True
    d_unknown = evaluate_policy("unknown_tool")
    assert d_unknown.allowed is False
    assert d_unknown.reason == "default_deny"


def test_sync_confirm_gate():
    gate = SyncConfirmGate(timeout_s=0.2)
    assert gate.request_confirm("delete?") is False
    assert gate.request_confirm("delete?", responder=lambda _: True) is True
    assert gate.request_confirm("delete?", responder=lambda _: (_ for _ in ()).throw(RuntimeError("boom"))) is False
