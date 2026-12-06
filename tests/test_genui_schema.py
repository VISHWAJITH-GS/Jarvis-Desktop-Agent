"""tests/test_genui_schema.py — Schema, validator, and security regression tests."""

from __future__ import annotations

import pytest

from core.genui.schema import SpecError, render_template, validate_spec


def test_valid_minimal_spec():
    spec = validate_spec({"version": 1, "title": "Hi", "state": {"x": 1}, "root": {"type": "text", "value": "{x}"}})
    assert spec["version"] == 1
    assert spec["state"]["x"] == 1


def test_fenced_and_prose_json_extraction():
    raw = 'Here is your panel:\n```json\n{"version":1,"title":"T","state":{},"root":{"type":"text","value":"ok"}}\n```\nEnjoy!'
    spec = validate_spec(raw)
    assert spec["title"] == "T"


def test_rejects_unknown_type_and_unknown_key():
    with pytest.raises(SpecError):
        validate_spec({"version": 1, "title": "T", "state": {}, "root": {"type": "webview"}})
    with pytest.raises(SpecError):
        validate_spec({"version": 1, "title": "T", "state": {}, "root": {"type": "text", "value": "a", "bogus": 1}})


def test_rejects_depth_7_and_81_nodes():
    node = {"type": "text", "value": "leaf"}
    for _ in range(6):
        node = {"type": "column", "children": [node]}
    with pytest.raises(SpecError, match="Max depth"):
        validate_spec({"version": 1, "title": "T", "state": {}, "root": node})

    many = {"type": "column", "children": [{"type": "text", "value": "x"} for _ in range(81)]}
    with pytest.raises(SpecError, match="Max nodes"):
        validate_spec({"version": 1, "title": "T", "state": {}, "root": many})


def test_rejects_duplicate_ids_and_unknown_visible_if_key():
    with pytest.raises(SpecError, match="Duplicate"):
        validate_spec(
            {
                "version": 1,
                "title": "T",
                "state": {},
                "root": {"type": "row", "children": [{"type": "text", "id": "a", "value": "1"}, {"type": "text", "id": "a", "value": "2"}]},
            }
        )
    with pytest.raises(SpecError, match="not declared"):
        validate_spec(
            {
                "version": 1,
                "title": "T",
                "state": {},
                "root": {"type": "text", "value": "1", "visible_if": {"key": "missing", "op": "truthy", "value": True}},
            }
        )


def test_template_security_dunder_stays_literal():
    assert render_template("{x.__class__}", {"x": "hi"}) == "{x.__class__}"
    assert render_template("{unknown}", {"x": "hi"}) == ""
    assert render_template("Val: {x}", {"x": 42}) == "Val: 42"


def test_rejects_disallowed_actions_and_nested_if():
    for bad in ("call_tool", "open_url", "eval"):
        with pytest.raises(SpecError, match="Disallowed action"):
            validate_spec(
                {
                    "version": 1,
                    "title": "T",
                    "state": {},
                    "root": {"type": "button", "label": "Go", "on_click": [{"do": bad}]},
                }
            )

    with pytest.raises(SpecError, match="Nested"):
        validate_spec(
            {
                "version": 1,
                "title": "T",
                "state": {"a": True},
                "root": {
                    "type": "button",
                    "label": "Go",
                    "on_click": [
                        {
                            "do": "if",
                            "cond": {"key": "a", "op": "truthy", "value": True},
                            "then": [{"do": "if", "cond": {"key": "a", "op": "truthy", "value": True}, "then": [], "else": []}],
                            "else": [],
                        }
                    ],
                },
            }
        )
