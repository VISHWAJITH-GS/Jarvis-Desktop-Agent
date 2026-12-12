"""Tests for lazy tool loading and the persistent tool manifest cache."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from core import outcome
from core.action_loader import discover_actions
from core.plugin_loader import discover_plugins


def _write_action(directory: Path, filename: str, name: str, desc: str = "Test action") -> Path:
    p = directory / filename
    p.write_text(
        f'''
def run_it(parameters=None):
    return "ok:{name}"

TOOL = {{
    "name": "{name}",
    "description": "{desc}",
    "parameters": {{
        "type": "OBJECT",
        "properties": {{
            "text": {{"type": "STRING", "description": "input"}}
        }},
        "required": ["text"],
    }},
    "handler": run_it,
    "permission": "normal",
    "tier": "core",
    "brief": "short {name}",
}}
''',
        encoding="utf-8",
    )
    return p


def _write_plugin(directory: Path, filename: str, name: str, desc: str = "Test plugin") -> Path:
    p = directory / filename
    p.write_text(
        f'''
PLUGIN = {{
    "name": "{name}",
    "description": "{desc}",
    "parameters": {{
        "type": "OBJECT",
        "properties": {{}},
    }},
    "tier": "extra",
    "brief": "short {name}",
}}

def run(parameters, player=None, session_memory=None):
    return "plugin:{name}"
''',
        encoding="utf-8",
    )
    return p


def test_action_manifest_build_and_zero_import_on_second_run(tmp_path: Path):
    actions_dir = tmp_path / "actions"
    actions_dir.mkdir()
    manifest_path = tmp_path / "memory" / "tool_manifest.json"

    _write_action(actions_dir, "alpha_tool.py", "alpha_tool")
    _write_action(actions_dir, "beta_tool.py", "beta_tool")

    logs1: list[str] = []
    reg1 = discover_actions(actions_dir, logger=logs1.append, manifest_path=manifest_path)
    assert reg1.has("alpha_tool")
    assert reg1.has("beta_tool")
    assert manifest_path.is_file()
    assert any("[Actions] 2 tools from manifest" in line for line in logs1)

    # Clear any accidental sys.modules entries
    for mod in list(sys.modules):
        if mod.startswith("actions.alpha_tool") or mod.startswith("actions.beta_tool"):
            sys.modules.pop(mod, None)

    logs2: list[str] = []
    reg2 = discover_actions(actions_dir, logger=logs2.append, manifest_path=manifest_path)
    assert reg2.has("alpha_tool")
    assert reg2.has("beta_tool")
    assert "actions.alpha_tool" not in sys.modules
    assert "actions.beta_tool" not in sys.modules
    assert any("(0 re-scanned, 0 imported)" in line for line in logs2)

    # Declarations from manifest must be identical to first run
    assert json.dumps(reg1.get_tool_declarations(), sort_keys=True) == json.dumps(
        reg2.get_tool_declarations(), sort_keys=True
    )

    # Parameter validation works from manifest without importing
    ok, err = reg2._actions["alpha_tool"].validate_parameters({})
    assert not ok
    assert "text" in err
    assert "actions.alpha_tool" not in sys.modules


def test_action_manifest_edit_delete_and_corrupt_self_heal(tmp_path: Path):
    actions_dir = tmp_path / "actions"
    actions_dir.mkdir()
    manifest_path = tmp_path / "memory" / "tool_manifest.json"

    p_alpha = _write_action(actions_dir, "alpha_tool.py", "alpha_tool", "v1")
    _write_action(actions_dir, "beta_tool.py", "beta_tool", "v1")

    discover_actions(actions_dir, logger=lambda _: None, manifest_path=manifest_path)

    # Edit alpha_tool -> only 1 re-scanned
    _write_action(actions_dir, "alpha_tool.py", "alpha_tool", "v2 updated")
    logs_edit: list[str] = []
    reg_edit = discover_actions(actions_dir, logger=logs_edit.append, manifest_path=manifest_path)
    assert reg_edit._actions["alpha_tool"].description == "v2 updated"
    assert any("(1 re-scanned," in line for line in logs_edit)

    # Delete beta_tool -> removed from manifest
    (actions_dir / "beta_tool.py").unlink()
    reg_del = discover_actions(actions_dir, logger=lambda _: None, manifest_path=manifest_path)
    assert not reg_del.has("beta_tool")
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert "actions/beta_tool.py" not in manifest_data["files"]

    # Corrupt manifest -> self-heals
    manifest_path.write_text("{not valid json!!!", encoding="utf-8")
    reg_heal = discover_actions(actions_dir, logger=lambda _: None, manifest_path=manifest_path)
    assert reg_heal.has("alpha_tool")
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["schema_version"] == 1


def test_action_duplicate_rejection_from_manifest(tmp_path: Path):
    actions_dir = tmp_path / "actions"
    actions_dir.mkdir()
    manifest_path = tmp_path / "memory" / "tool_manifest.json"

    _write_action(actions_dir, "a_first.py", "dup_tool")
    _write_action(actions_dir, "b_second.py", "dup_tool")

    discover_actions(actions_dir, logger=lambda _: None, manifest_path=manifest_path)
    logs: list[str] = []
    reg = discover_actions(actions_dir, logger=logs.append, manifest_path=manifest_path)
    assert reg.has("dup_tool")
    assert any("already used by action" in line for line in logs)


def test_lazy_import_failure_returns_failed_action_result(tmp_path: Path):
    actions_dir = tmp_path / "actions"
    actions_dir.mkdir()
    manifest_path = tmp_path / "memory" / "tool_manifest.json"

    _write_action(actions_dir, "ghost_tool.py", "ghost_tool")
    reg = discover_actions(actions_dir, logger=lambda _: None, manifest_path=manifest_path)

    # Point handler to a non-existent module so lazy import fails
    reg._actions["ghost_tool"].handler.module_name = "actions.does_not_exist_xyz"
    res = reg.execute("ghost_tool", {"text": "hi"})
    assert res.status == outcome.STATUS_FAILED
    assert not res.success


def test_plugin_manifest_zero_import_on_second_run(tmp_path: Path):
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir()
    manifest_path = tmp_path / "memory" / "tool_manifest.json"

    _write_plugin(plugins_dir, "sample_plug.py", "sample_plug")

    # First run imports sample_plug
    sys.modules.pop("plugins.sample_plug", None)
    reg1 = discover_plugins(plugins_dir, set(), logger=lambda _: None, manifest_path=manifest_path)
    assert reg1.has("sample_plug")

    # Second run with clean sys.modules does NOT import sample_plug
    sys.modules.pop("plugins.sample_plug", None)
    logs2: list[str] = []
    reg2 = discover_plugins(plugins_dir, set(), logger=logs2.append, manifest_path=manifest_path)
    assert reg2.has("sample_plug")
    assert "plugins.sample_plug" not in sys.modules
    assert any("(0 re-scanned, 0 imported" in line for line in logs2)
