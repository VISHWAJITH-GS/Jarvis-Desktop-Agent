"""Phase 2 tests: <5ms fast intent matcher, risk-tier gating, miss logger, clause chunker."""

from __future__ import annotations

from core.fast_intent import VAD_HANGOVER_MS_DEFAULT, FastIntentMatcher, chunk_clauses


def test_fast_intent_matcher_speed_and_tiers():
    matcher = FastIntentMatcher()
    m1 = matcher.match("what time is it?")
    assert m1 is not None
    assert m1.tool == "get_time"
    assert m1.auto_execute is True
    assert m1.latency_ms < 5.0

    m2 = matcher.match("open spotify")
    assert m2 is not None
    assert m2.tool == "open_app"
    assert m2.args["app"] == "spotify"
    assert m2.auto_execute is True

    m3 = matcher.match("delete C:\\temp\\foo.txt")
    assert m3 is not None
    assert m3.risk_tier == "DESTRUCTIVE"
    assert m3.auto_execute is False

    miss = matcher.match("explain quantum entanglement in detail")
    assert miss is None
    assert len(matcher.misses) == 1


def test_clause_chunker_and_vad_hangover():
    assert 250 <= VAD_HANGOVER_MS_DEFAULT <= 400
    text = "one two three four five six seven eight nine ten eleven twelve"
    chunks = chunk_clauses(text, min_words=6, max_words=10)
    assert len(chunks) == 2
    assert len(chunks[0].split()) == 10
    assert len(chunks[1].split()) == 2
