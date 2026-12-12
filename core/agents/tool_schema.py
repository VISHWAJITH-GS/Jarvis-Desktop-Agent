"""Intelligent tool schema discovery, argument validation/coercion, and LLM JSON repair."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class ParamSpec:
    name: str
    param_type: str = "STRING"
    description: str = ""
    required: bool = False
    default: Any = None
    enum: tuple[Any, ...] = ()


@dataclass(frozen=True)
class ToolDescriptor:
    name: str
    description: str = ""
    params: dict[str, ParamSpec] = field(default_factory=dict)
    required: tuple[str, ...] = ()

    @classmethod
    def from_declaration(cls, decl: dict[str, Any]) -> "ToolDescriptor":
        name = str(decl.get("name") or "").strip()
        desc = str(decl.get("description") or "").strip()
        params_block = decl.get("parameters") or {}
        props = params_block.get("properties") or {}
        req_list = [str(r) for r in (params_block.get("required") or [])]
        parsed: dict[str, ParamSpec] = {}
        for p_name, meta in props.items():
            if not isinstance(meta, dict):
                continue
            parsed[str(p_name)] = ParamSpec(
                name=str(p_name),
                param_type=str(meta.get("type") or "STRING").upper(),
                description=str(meta.get("description") or "").strip(),
                required=str(p_name) in req_list,
                default=meta.get("default"),
                enum=tuple(meta.get("enum") or ()),
            )
        return cls(name=name, description=desc, params=parsed, required=tuple(req_list))

    def format_for_prompt(self) -> str:
        if not self.params:
            return f"- {self.name}(): {self.description[:140]}"
        parts: list[str] = []
        for p_name, ps in self.params.items():
            req_tag = "required" if ps.required else "optional"
            extra = f", default={ps.default!r}" if ps.default is not None else ""
            enum_txt = f", enum={list(ps.enum)}" if ps.enum else ""
            parts.append(f"{p_name}: {ps.param_type} ({req_tag}{extra}{enum_txt})")
        return f"- {self.name}({'; '.join(parts)}): {self.description[:140]}"

    def validate_and_coerce_args(self, raw_args: Any) -> tuple[bool, dict[str, Any], list[str]]:
        """Validate required params and coerce recoverable primitive types."""
        if raw_args is None:
            args: dict[str, Any] = {}
        elif isinstance(raw_args, str):
            try:
                loaded = json.loads(raw_args)
                args = loaded if isinstance(loaded, dict) else {}
            except Exception:
                return False, {}, ["Tool arguments must be a JSON object/dict."]
        elif isinstance(raw_args, dict):
            args = dict(raw_args)
        else:
            return False, {}, [f"Invalid arguments container type: {type(raw_args).__name__}"]

        errors: list[str] = []
        coerced: dict[str, Any] = {}

        # Fill defaults for missing optional params if defined
        for p_name, ps in self.params.items():
            if p_name not in args and ps.default is not None:
                args[p_name] = ps.default

        # Check required parameters
        for req_name in self.required:
            val = args.get(req_name)
            if req_name not in args or val is None or (isinstance(val, str) and not val.strip()):
                errors.append(f"Missing required parameter '{req_name}'.")

        for k, v in args.items():
            ps = self.params.get(k)
            if ps is None:
                coerced[k] = v
                continue
            ptype = ps.param_type
            try:
                if ptype == "INTEGER" and not isinstance(v, int):
                    coerced[k] = int(float(str(v).strip()))
                elif ptype == "NUMBER" and not isinstance(v, (int, float)):
                    coerced[k] = float(str(v).strip())
                elif ptype == "BOOLEAN" and not isinstance(v, bool):
                    sval = str(v).strip().lower()
                    if sval in ("true", "1", "yes"):
                        coerced[k] = True
                    elif sval in ("false", "0", "no"):
                        coerced[k] = False
                    else:
                        errors.append(f"Parameter '{k}' must be a boolean, got {v!r}.")
                        continue
                elif ptype == "STRING" and not isinstance(v, str):
                    coerced[k] = str(v)
                else:
                    coerced[k] = v
            except Exception:
                errors.append(f"Parameter '{k}' expected {ptype}, got {v!r}.")
                continue

            if ps.enum and coerced[k] not in ps.enum:
                errors.append(f"Parameter '{k}' must be one of {list(ps.enum)}, got {coerced[k]!r}.")

        return len(errors) == 0, coerced, errors


def discover_tool_descriptors(
    allowed_tools: tuple[str, ...] | list[str] | set[str],
    *,
    action_registry: Any = None,
    plugin_registry: Any = None,
) -> dict[str, ToolDescriptor]:
    """Build ToolDescriptor map for allowlisted tools from ActionRegistry and PluginRegistry."""
    allowed_set = {str(t).strip() for t in allowed_tools if str(t).strip()}
    out: dict[str, ToolDescriptor] = {}
    if not allowed_set:
        return out

    def _ingest(reg: Any) -> None:
        if reg is None or not hasattr(reg, "get_tool_declarations"):
            return
        try:
            for decl in reg.get_tool_declarations():
                if not isinstance(decl, dict):
                    continue
                name = str(decl.get("name") or "").strip()
                if name in allowed_set and name not in out:
                    out[name] = ToolDescriptor.from_declaration(decl)
        except Exception:
            pass

    try:
        areg = action_registry
        if areg is None:
            from core.action_loader import get_default_registry

            areg = get_default_registry()
        _ingest(areg)
    except Exception:
        pass

    try:
        preg = plugin_registry
        if preg is None:
            from core.plugin_loader import discover_plugins

            plugins_dir = Path(__file__).resolve().parent.parent.parent / "plugins"
            if plugins_dir.exists():
                preg = discover_plugins(plugins_dir, logger=lambda _m: None)
        _ingest(preg)
    except Exception:
        pass

    for name in allowed_set:
        if name not in out:
            out[name] = ToolDescriptor(name=name, description="")
    return out


def extract_json_decision(raw: Any) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Parse or repair a model decision into a dict; return (None, error) if malformed."""
    if isinstance(raw, dict):
        return raw, None
    if raw is None:
        return None, "Model returned no response."

    text = str(raw).strip()
    if not text:
        return None, "Model returned empty response."

    # 1. Direct JSON
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed, None
    except Exception:
        pass

    # 2. Markdown code fence
    m = _JSON_FENCE_RE.search(text)
    if m:
        try:
            parsed = json.loads(m.group(1).strip())
            if isinstance(parsed, dict):
                return parsed, None
        except Exception:
            pass

    # 3. First balanced {...} block
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed, None
        except Exception:
            pass

    return None, f"Malformed JSON response from model: {text[:120]}"
