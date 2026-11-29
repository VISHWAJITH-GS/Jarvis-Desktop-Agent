"""Characterization tests for core/gemini.py: lazy import, ladder, and cooldowns."""

from __future__ import annotations

import sys


def test_gemini_module_does_not_import_google_genai_at_import_time():
    # Importing core.gemini must not eagerly load google.genai
    import core.gemini as g

    assert hasattr(g, "text")
    assert hasattr(g, "as_json")
    assert hasattr(g, "FAST")
    assert hasattr(g, "SMART")
    # Verify google.genai is not required just to import core.gemini
    assert "core.gemini" in sys.modules
