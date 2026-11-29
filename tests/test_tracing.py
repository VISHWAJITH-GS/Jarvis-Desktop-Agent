"""Tests for LocalTracer redaction and size-capped rotation."""

from __future__ import annotations

from services.tracing.tracer import LocalTracer, TurnTrace


def test_tracer_redacts_secrets_and_rotates(tmp_path):
    log_file = tmp_path / "trace.jsonl"
    tracer = LocalTracer(log_file, max_bytes=200)

    tracer.record(TurnTrace(turn_id="t1", engine="gemini_live", model_rung="AIzaSyDummyKey12345678901234567890"))
    content = log_file.read_text(encoding="utf-8")
    assert "AIzaSy" not in content
    assert "[REDACTED]" in content

    # Trigger rotation
    tracer.record(TurnTrace(turn_id="t2", engine="gemini_live", payload_chars=999))
    assert (tmp_path / "trace.jsonl.1").exists()
    assert log_file.exists()
