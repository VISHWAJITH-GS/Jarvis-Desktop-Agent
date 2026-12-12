"""
core/genui/schema.py — Strict whitelist validator, normalizer, and prompt for GenUI v1 specs.
Stdlib-only. Never imports Qt.
"""

from __future__ import annotations

import json
import re
from typing import Any

MAX_DEPTH = 6
MAX_NODES = 80
MAX_STRING_LEN = 500
MAX_TITLE_LEN = 80
MAX_STATE_KEYS = 40
MAX_ACTIONS_PER_HANDLER = 12
MAX_TABLE_CELLS = 1000
MAX_SERIALIZED_BYTES = 32 * 1024
MAX_TABS = 8
MAX_CHART_SERIES = 12
MAX_CHART_POINTS = 200

_ID_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
_EVENT_RE = re.compile(r"^[a-z0-9_]{1,40}$")
_TEMPLATE_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]{0,31})\}")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_OPS = {"eq", "ne", "gt", "lt", "gte", "lte", "truthy", "falsy"}
_EMPHASIS = {"normal", "muted", "accent", "success", "danger"}
_SIZES = {"sm", "md", "lg"}
_ALLOWED_ACTIONS = {"set_state", "inc", "toggle", "if", "emit", "speak", "close"}

_COMMON_NODE_KEYS = {"type", "id", "visible_if", "style"}
_NODE_PROPS: dict[str, set[str]] = {
    "column": {"children"},
    "row": {"children"},
    "card": {"title", "children"},
    "tabs": {"tabs"},
    "spacer": set(),
    "text": {"value"},
    "heading": {"value", "level"},
    "progress": {"bind", "value", "max"},
    "badge": {"value"},
    "table": {"columns", "rows", "max_rows"},
    "chart": {"kind", "labels", "series", "title"},
    "input": {"bind", "placeholder", "multiline", "max_len"},
    "radio": {"bind", "options"},
    "checkbox": {"bind", "label"},
    "select": {"bind", "options"},
    "slider": {"bind", "min", "max", "step"},
    "number": {"bind", "min", "max"},
    "button": {"label", "on_click"},
}


class SpecError(ValueError):
    """Raised when a GenUI spec fails validation."""


def _clean_str(val: Any, max_len: int = MAX_STRING_LEN) -> str:
    if not isinstance(val, str):
        raise SpecError(f"Expected string, got {type(val).__name__}")
    if "\x00" in val:
        val = val.replace("\x00", "")
    cleaned = _CONTROL_RE.sub("", val)
    return cleaned[:max_len]


def _is_literal(val: Any) -> bool:
    return val is None or isinstance(val, (str, int, float, bool))


def render_template(text: str, state: dict[str, Any]) -> str:
    """Substitute {key} placeholders from state using strict regex (no str.format)."""
    if not isinstance(text, str):
        return ""

    def _repl(match: re.Match[str]) -> str:
        key = match.group(1)
        val = state.get(key, "")
        return "" if val is None else str(val)

    return _TEMPLATE_RE.sub(_repl, text)


def _extract_json_object(raw: str) -> dict[str, Any]:
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise SpecError("No JSON object found in input")
    try:
        obj = json.loads(s[start : end + 1])
    except json.JSONDecodeError as exc:
        raise SpecError(f"Invalid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise SpecError("Top-level JSON must be an object")
    return obj


def _validate_cond(cond: Any, state: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(cond, dict):
        raise SpecError("Condition must be an object")
    key = cond.get("key")
    op = cond.get("op")
    if not isinstance(key, str) or key not in state:
        raise SpecError(f"Condition key {key!r} not declared in state")
    if op not in _OPS:
        raise SpecError(f"Invalid condition op {op!r}")
    val = cond.get("value")
    if not _is_literal(val):
        raise SpecError("Condition value must be a literal")
    return {"key": key, "op": op, "value": val}


def _validate_actions(actions: Any, state: dict[str, Any], allow_if: bool = True) -> list[dict[str, Any]]:
    if not isinstance(actions, list):
        raise SpecError("on_click must be a list of actions")
    if len(actions) > MAX_ACTIONS_PER_HANDLER:
        raise SpecError(f"Too many actions (max {MAX_ACTIONS_PER_HANDLER})")
    out: list[dict[str, Any]] = []
    for act in actions:
        if not isinstance(act, dict):
            raise SpecError("Action must be an object")
        do = act.get("do")
        if do not in _ALLOWED_ACTIONS:
            raise SpecError(f"Disallowed action {do!r}")
        if do == "set_state":
            k = act.get("key")
            if not isinstance(k, str) or k not in state:
                raise SpecError(f"set_state key {k!r} not in state")
            v = act.get("value")
            if not _is_literal(v):
                raise SpecError("set_state value must be literal")
            out.append({"do": "set_state", "key": k, "value": _clean_str(v) if isinstance(v, str) else v})
        elif do == "inc":
            k = act.get("key")
            by = act.get("by", 1)
            if not isinstance(k, str) or k not in state:
                raise SpecError(f"inc key {k!r} not in state")
            if not isinstance(by, (int, float)) or isinstance(by, bool):
                raise SpecError("inc 'by' must be a number")
            out.append({"do": "inc", "key": k, "by": by})
        elif do == "toggle":
            k = act.get("key")
            if not isinstance(k, str) or k not in state:
                raise SpecError(f"toggle key {k!r} not in state")
            out.append({"do": "toggle", "key": k})
        elif do == "if":
            if not allow_if:
                raise SpecError("Nested 'if' actions are not allowed")
            cond = _validate_cond(act.get("cond"), state)
            then_acts = _validate_actions(act.get("then", []), state, allow_if=False)
            else_acts = _validate_actions(act.get("else", []), state, allow_if=False)
            out.append({"do": "if", "cond": cond, "then": then_acts, "else": else_acts})
        elif do == "emit":
            ev = act.get("event")
            if not isinstance(ev, str) or not _EVENT_RE.match(ev):
                raise SpecError(f"Invalid emit event name {ev!r}")
            pl = act.get("payload", [])
            if not isinstance(pl, list) or not all(isinstance(x, str) and x in state for x in pl):
                raise SpecError("emit payload must be list of declared state keys")
            out.append({"do": "emit", "event": ev, "payload": list(pl)})
        elif do == "speak":
            txt = _clean_str(act.get("text", ""), 300)
            out.append({"do": "speak", "text": txt})
        elif do == "close":
            out.append({"do": "close"})
    return out


def validate_spec(raw: str | dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a GenUI v1 spec. Raises SpecError on invalid input."""
    obj = _extract_json_object(raw) if isinstance(raw, str) else dict(raw)
    if len(json.dumps(obj, ensure_ascii=False).encode("utf-8")) > MAX_SERIALIZED_BYTES:
        raise SpecError("Spec exceeds 32 KB limit")

    if obj.get("version") != 1:
        raise SpecError("Spec version must be 1")
    title = _clean_str(obj.get("title", "Interactive Panel"), MAX_TITLE_LEN)

    raw_state = obj.get("state", {})
    if not isinstance(raw_state, dict):
        raise SpecError("state must be an object")
    if len(raw_state) > MAX_STATE_KEYS:
        raise SpecError(f"Too many state keys (max {MAX_STATE_KEYS})")
    state: dict[str, Any] = {}
    for k, v in raw_state.items():
        if not isinstance(k, str) or not _is_literal(v):
            raise SpecError(f"Invalid state entry {k!r}")
        state[k] = _clean_str(v) if isinstance(v, str) else v

    root = obj.get("root")
    if not isinstance(root, dict):
        raise SpecError("root must be an object")

    seen_ids: set[str] = set()
    node_count = 0

    def _walk(node: Any, depth: int) -> dict[str, Any]:
        nonlocal node_count
        if depth > MAX_DEPTH:
            raise SpecError(f"Max depth {MAX_DEPTH} exceeded")
        if not isinstance(node, dict):
            raise SpecError("Node must be an object")
        node_count += 1
        if node_count > MAX_NODES:
            raise SpecError(f"Max nodes {MAX_NODES} exceeded")

        ntype = node.get("type")
        if ntype not in _NODE_PROPS:
            raise SpecError(f"Unknown component type {ntype!r}")

        allowed_keys = _COMMON_NODE_KEYS | _NODE_PROPS[ntype]
        extra = set(node.keys()) - allowed_keys
        if extra:
            raise SpecError(f"Unknown keys on {ntype}: {sorted(extra)}")

        out: dict[str, Any] = {"type": ntype}
        if "id" in node:
            nid = node["id"]
            if not isinstance(nid, str) or not _ID_RE.match(nid):
                raise SpecError(f"Invalid node id {nid!r}")
            if nid in seen_ids:
                raise SpecError(f"Duplicate node id {nid!r}")
            seen_ids.add(nid)
            out["id"] = nid

        if "visible_if" in node:
            out["visible_if"] = _validate_cond(node["visible_if"], state)

        if "style" in node:
            st = node["style"]
            if not isinstance(st, dict):
                raise SpecError("style must be an object")
            clean_st: dict[str, str] = {}
            if "emphasis" in st:
                if st["emphasis"] not in _EMPHASIS:
                    raise SpecError(f"Invalid emphasis {st['emphasis']!r}")
                clean_st["emphasis"] = st["emphasis"]
            if "size" in st:
                if st["size"] not in _SIZES:
                    raise SpecError(f"Invalid size {st['size']!r}")
                clean_st["size"] = st["size"]
            out["style"] = clean_st

        # Component-specific validation
        if ntype in ("column", "row"):
            ch = node.get("children", [])
            if not isinstance(ch, list):
                raise SpecError(f"{ntype}.children must be a list")
            out["children"] = [_walk(c, depth + 1) for c in ch]
        elif ntype == "card":
            if "title" in node:
                out["title"] = _clean_str(node["title"], MAX_TITLE_LEN)
            ch = node.get("children", [])
            if not isinstance(ch, list):
                raise SpecError("card.children must be a list")
            out["children"] = [_walk(c, depth + 1) for c in ch]
        elif ntype == "tabs":
            tabs = node.get("tabs", [])
            if not isinstance(tabs, list) or len(tabs) > MAX_TABS:
                raise SpecError("tabs.tabs must be a list (max 8)")
            out["tabs"] = [
                {
                    "label": _clean_str(t.get("label", "Tab"), 40),
                    "children": [_walk(c, depth + 1) for c in t.get("children", [])],
                }
                for t in tabs
                if isinstance(t, dict)
            ]
        elif ntype in ("text", "badge"):
            out["value"] = _clean_str(node.get("value", ""))
        elif ntype == "heading":
            out["value"] = _clean_str(node.get("value", ""))
            lvl = int(node.get("level", 2))
            out["level"] = max(1, min(3, lvl))
        elif ntype == "progress":
            if "bind" in node:
                b = node["bind"]
                if not isinstance(b, str) or b not in state:
                    raise SpecError(f"progress.bind {b!r} not in state")
                out["bind"] = b
            if "value" in node:
                out["value"] = float(node["value"])
            out["max"] = max(1.0, float(node.get("max", 100)))
        elif ntype == "table":
            cols = [_clean_str(c, 80) for c in node.get("columns", [])]
            rows = node.get("rows", [])
            max_rows = min(200, max(1, int(node.get("max_rows", 200))))
            if len(cols) * len(rows) > MAX_TABLE_CELLS:
                raise SpecError("Table exceeds 1000 cells")
            out["columns"] = cols
            out["rows"] = [[_clean_str(str(cell)) if cell is not None else "" for cell in r] for r in rows[:max_rows]]
            out["max_rows"] = max_rows
        elif ntype == "chart":
            kind = node.get("kind", "bar")
            if kind not in ("bar", "line"):
                raise SpecError("chart.kind must be 'bar' or 'line'")
            labels = [_clean_str(str(l), 40) for l in node.get("labels", [])[:MAX_CHART_POINTS]]
            series = node.get("series", [])[:MAX_CHART_SERIES]
            out["kind"] = kind
            out["labels"] = labels
            out["series"] = [
                {
                    "name": _clean_str(s.get("name", "Series"), 40),
                    "values": [float(v) for v in s.get("values", [])[:MAX_CHART_POINTS]],
                }
                for s in series
                if isinstance(s, dict)
            ]
            if "title" in node:
                out["title"] = _clean_str(node["title"], MAX_TITLE_LEN)
        elif ntype in ("input", "radio", "checkbox", "select", "slider", "number"):
            b = node.get("bind")
            if not isinstance(b, str) or not b:
                raise SpecError(f"{ntype}.bind is required")
            if b not in state:
                if len(state) >= MAX_STATE_KEYS:
                    raise SpecError("Too many state keys")
                state[b] = None
            out["bind"] = b
            if ntype == "input":
                if "placeholder" in node:
                    out["placeholder"] = _clean_str(node["placeholder"], 100)
                out["multiline"] = bool(node.get("multiline", False))
                out["max_len"] = min(MAX_STRING_LEN, max(1, int(node.get("max_len", 200))))
            elif ntype == "radio":
                opts = [_clean_str(str(o), 100) for o in node.get("options", [])]
                if not (2 <= len(opts) <= 10):
                    raise SpecError("radio.options must have 2-10 items")
                out["options"] = opts
            elif ntype == "select":
                opts = [_clean_str(str(o), 100) for o in node.get("options", [])]
                if not (1 <= len(opts) <= 30):
                    raise SpecError("select.options must have 1-30 items")
                out["options"] = opts
            elif ntype == "checkbox":
                out["label"] = _clean_str(node.get("label", ""), 120)
            elif ntype in ("slider", "number"):
                mn = float(node.get("min", 0))
                mx = float(node.get("max", 100))
                if mx < mn:
                    mx = mn
                out["min"] = mn
                out["max"] = mx
                if ntype == "slider":
                    out["step"] = max(0.01, float(node.get("step", 1)))
        elif ntype == "button":
            out["label"] = _clean_str(node.get("label", "Button"), 80)
            out["on_click"] = _validate_actions(node.get("on_click", []), state)

        return out

    norm_root = _walk(root, 1)
    return {"version": 1, "title": title, "state": state, "root": norm_root}


SPEC_PROMPT = """Output ONE JSON object and nothing else.
Use only these components: column, row, card, tabs, spacer, text, heading, progress, badge, table, chart, input, radio, checkbox, select, slider, number, button.
Use only these actions: set_state, inc, toggle, if, emit, speak, close.
Plain text only. Prefer local actions (set_state/inc/if) over emit. Keep it small (< 40 nodes). Every input needs a bind. Never include URLs, HTML, or code.

Example 1 (Quiz):
{"version":1,"title":"Quick Quiz","state":{"ans":"","score":0},"root":{"type":"column","children":[{"type":"heading","value":"2 + 2 = ?","level":2},{"type":"radio","bind":"ans","options":["3","4","5"]},{"type":"button","label":"Check","on_click":[{"do":"if","cond":{"key":"ans","op":"eq","value":"4"},"then":[{"do":"inc","key":"score","by":1}],"else":[]}]},{"type":"text","value":"Score: {score}"}]}}

Example 2 (Counter):
{"version":1,"title":"Counter","state":{"n":0},"root":{"type":"row","children":[{"type":"text","value":"Count: {n}"},{"type":"button","label":"+1","on_click":[{"do":"inc","key":"n","by":1}]}]}}
"""


def response_json_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["version", "title", "state", "root"],
        "properties": {
            "version": {"type": "integer", "enum": [1]},
            "title": {"type": "string"},
            "state": {"type": "object"},
            "root": {"type": "object"},
        },
    }
