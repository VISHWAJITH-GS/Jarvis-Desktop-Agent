"""tests/test_genui_templates.py — Deterministic template tests."""

from __future__ import annotations

from core.genui.schema import validate_spec
from core.genui.templates import checklist_spec, form_spec, quiz_spec


def test_all_templates_pass_validate_spec():
    q = validate_spec(quiz_spec([{"question": "1+1?", "options": ["1", "2"], "answer": "2"}]))
    assert q["version"] == 1

    c = validate_spec(checklist_spec(["Buy milk", "Walk dog"]))
    assert c["version"] == 1

    f = validate_spec(form_spec([{"key": "email", "label": "Email"}]))
    assert f["version"] == 1
