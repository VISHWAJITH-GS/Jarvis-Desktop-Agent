"""core/genui/templates.py — Deterministic known-good GenUI spec builders."""

from __future__ import annotations

from typing import Any


def quiz_spec(questions: list[dict[str, Any]], title: str = "Interactive Quiz") -> dict[str, Any]:
    state: dict[str, Any] = {"score": 0, "submitted": False}
    children: list[dict[str, Any]] = [{"type": "heading", "value": title, "level": 2}]
    check_actions: list[dict[str, Any]] = [{"do": "set_state", "key": "score", "value": 0}]

    for idx, q in enumerate(questions[:10]):
        q_key = f"q_{idx}"
        state[q_key] = ""
        opts = [str(o) for o in q.get("options", ["A", "B"])][:10]
        if len(opts) < 2:
            opts = ["True", "False"]
        children.append(
            {
                "type": "card",
                "title": f"Question {idx + 1}",
                "children": [
                    {"type": "text", "value": str(q.get("question", ""))},
                    {"type": "radio", "bind": q_key, "options": opts},
                ],
            }
        )
        ans = str(q.get("answer", opts[0]))
        check_actions.append(
            {
                "do": "if",
                "cond": {"key": q_key, "op": "eq", "value": ans},
                "then": [{"do": "inc", "key": "score", "by": 1}],
                "else": [],
            }
        )

    check_actions.append({"do": "set_state", "key": "submitted", "value": True})
    children.append({"type": "button", "label": "Submit Quiz", "on_click": check_actions})
    children.append(
        {
            "type": "text",
            "value": "Score: {score} / " + str(len(questions[:10])),
            "visible_if": {"key": "submitted", "op": "truthy", "value": True},
        }
    )
    return {"version": 1, "title": title[:80], "state": state, "root": {"type": "column", "children": children}}


def checklist_spec(items: list[str], title: str = "Checklist") -> dict[str, Any]:
    state: dict[str, Any] = {}
    children: list[dict[str, Any]] = [{"type": "heading", "value": title, "level": 2}]
    for idx, item in enumerate(items[:20]):
        key = f"item_{idx}"
        state[key] = False
        children.append({"type": "checkbox", "bind": key, "label": str(item)[:120]})
    children.append({"type": "button", "label": "Close", "on_click": [{"do": "close"}]})
    return {"version": 1, "title": title[:80], "state": state, "root": {"type": "column", "children": children}}


def form_spec(fields: list[dict[str, Any]], title: str = "Form") -> dict[str, Any]:
    state: dict[str, Any] = {"submitted": False}
    children: list[dict[str, Any]] = [{"type": "heading", "value": title, "level": 2}]
    payload_keys: list[str] = []
    for idx, f in enumerate(fields[:15]):
        key = str(f.get("key") or f"field_{idx}")
        state[key] = ""
        payload_keys.append(key)
        children.append({"type": "text", "value": str(f.get("label", key))})
        children.append({"type": "input", "bind": key, "placeholder": str(f.get("placeholder", ""))[:100]})
    children.append(
        {
            "type": "button",
            "label": "Submit",
            "on_click": [
                {"do": "set_state", "key": "submitted", "value": True},
                {"do": "emit", "event": "form_submitted", "payload": payload_keys},
            ],
        }
    )
    children.append(
        {
            "type": "text",
            "value": "Submitted!",
            "visible_if": {"key": "submitted", "op": "truthy", "value": True},
        }
    )
    return {"version": 1, "title": title[:80], "state": state, "root": {"type": "column", "children": children}}
