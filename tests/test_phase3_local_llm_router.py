"""Phase 3 tests: LocalLLMEngine, circuit breaker, deterministic router, KV-cache prompt."""

from __future__ import annotations

from core.engines.local_llm import LocalLLMEngine
from core.router import build_kv_cache_prompt, route_utterance


def test_local_llm_engine_payload_and_circuit():
    eng = LocalLLMEngine(model="qwen2.5:7b", num_ctx=4096, keep_alive=-1)
    assert eng.cached_healthy() is True
    payload = eng.build_ollama_payload("hello", tools=[{"name": f"t{i}"} for i in range(15)])
    assert payload["keep_alive"] == -1
    assert payload["options"]["num_ctx"] == 4096
    assert len(payload["tools"]) == 12
    assert payload["format"] == "json"

    for _ in range(3):
        eng.circuit.record_failure()
    assert eng.cached_healthy() is False
    eng.circuit.record_success()
    assert eng.cached_healthy() is True


def test_deterministic_router_and_kv_prompt():
    tools = [f"tool_{i}" for i in range(15)]
    d_fast = route_utterance("what time is it", tools)
    assert d_fast.tier == "fast"
    assert 5 <= len(d_fast.tool_shortlist) <= 12

    d_smart = route_utterance("analyze and refactor the architecture", tools)
    assert d_smart.tier == "smart"
    assert len(d_smart.tool_shortlist) == 12

    prompt = build_kv_cache_prompt("SYSTEM PREFIX", "fact: python 3.11", "what python?")
    assert prompt.startswith("SYSTEM PREFIX")
    assert "<reference_data>" in prompt
