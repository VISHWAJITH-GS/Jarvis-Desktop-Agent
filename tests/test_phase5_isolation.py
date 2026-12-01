"""Phase 5 tests: GeminiLiveEngine & GeminiTextEngine contracts."""

from __future__ import annotations

from core.engines.gemini_engine import GeminiLiveEngine, GeminiTextEngine


def test_gemini_engines_capabilities():
    live = GeminiLiveEngine()
    assert live.caps.audio_out is True
    assert live.caps.barge_in is True
    assert live.caps.resumption is True

    text = GeminiTextEngine()
    assert text.caps.audio_out is False
    assert text.caps.tools is True
