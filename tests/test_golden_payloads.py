"""Golden payload regression tests for tool declarations."""

from __future__ import annotations

import json
from pathlib import Path

from core.action_loader import discover_actions
from core.plugin_loader import discover_plugins
from core.prompt_builder import TOOL_DECLARATIONS
from core.schema_utils import strip_meta
from providers.schema import budget

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"


def _load_golden(name: str) -> list[dict]:
    return json.loads((GOLDEN_DIR / name).read_text(encoding="utf-8"))


def test_golden_bundled_actions_only():
    ar = discover_actions(Path("actions"), logger=lambda _m: None)
    actual = strip_meta(TOOL_DECLARATIONS + ar.get_tool_declarations())
    assert actual == _load_golden("bundled_actions_only.json")


def test_golden_gemini_full_and_bundled_plus_plugins():
    ar = discover_actions(Path("actions"), logger=lambda _m: None)
    core_names = {d["name"] for d in TOOL_DECLARATIONS} | {d["name"] for d in ar.get_tool_declarations()}
    pr = discover_plugins(Path("plugins"), core_tool_names=core_names, logger=lambda _m: None)
    actual = strip_meta(TOOL_DECLARATIONS + ar.get_tool_declarations() + pr.get_tool_declarations())
    assert actual == _load_golden("gemini_full.json")
    assert actual == _load_golden("bundled_plus_plugins.json")


def test_golden_local_budgeted():
    ar = discover_actions(Path("actions"), logger=lambda _m: None)
    core_names = {d["name"] for d in TOOL_DECLARATIONS} | {d["name"] for d in ar.get_tool_declarations()}
    pr = discover_plugins(Path("plugins"), core_tool_names=core_names, logger=lambda _m: None)
    all_decls_raw = TOOL_DECLARATIONS + ar.get_tool_declarations() + pr.get_tool_declarations()
    # Exact budget: max_tools=12, max_chars=6000 -> yields 7 declarations (6,359 chars)
    actual = budget(all_decls_raw, max_tools=12, max_chars=6000)
    assert actual == _load_golden("local_budgeted.json")
