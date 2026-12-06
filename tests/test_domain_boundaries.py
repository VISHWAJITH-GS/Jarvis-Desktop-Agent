"""Enforce that core/domain/ imports only Python standard library modules."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

import core.domain
import core.outcome


def _check_source_stdlib_only(source: str, filename: str) -> None:
    stdlib = sys.stdlib_module_names
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                assert top in stdlib or alias.name.startswith(
                    "core.domain"
                ), f"{filename} imports non-stdlib module: {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module:
            top = node.module.split(".")[0]
            assert top in stdlib or node.module.startswith(
                "core.domain"
            ), f"{filename} imports non-stdlib module: {node.module}"


def test_core_domain_imports_only_stdlib():
    domain_dir = Path(__file__).resolve().parent.parent / "core" / "domain"
    for py_file in domain_dir.glob("*.py"):
        _check_source_stdlib_only(py_file.read_text(encoding="utf-8"), py_file.name)


def test_core_genui_imports_only_stdlib():
    genui_dir = Path(__file__).resolve().parent.parent / "core" / "genui"
    for py_file in genui_dir.glob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src)
        stdlib = sys.stdlib_module_names
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib or alias.name.startswith("core.genui"), f"{py_file.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                if py_file.name == "generator.py" and node.module == "core":
                    continue  # lazy import of core.gemini inside generate_spec
                top = node.module.split(".")[0]
                assert top in stdlib or node.module.startswith("core.genui"), f"{py_file.name} imports {node.module}"


def test_catches_function_level_and_conditional_imports():
    bad_src = """
def helper():
    if True:
        try:
            import requests
        except ImportError:
            pass
"""
    with pytest.raises(AssertionError, match="requests"):
        _check_source_stdlib_only(bad_src, "fixture.py")


def test_outcome_action_result_identity():
    assert core.outcome.ActionResult is core.domain.ActionResult
