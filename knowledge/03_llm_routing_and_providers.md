# 03 — LLM Routing, Gemini Ladders, Providers, and Prompts

This document explains how JARVIS selects models, handles API quotas and fallbacks, isolates `google.genai`, adapts tool schemas for smaller local models, and constructs its dynamic system prompt.

---

## 1. Centralized Gemini Client & Model Ladders (`core/gemini.py`)

Previously, 16 files constructed `genai.Client(...)` inline with no timeouts and hardcoded model aliases. `core/gemini.py` centralizes all one-shot LLM, vision, and grounded-search calls behind three tiers:

| Tier | Constant | Purpose | Lead Rung & Fallback Ladder |
|---|---|---|---|
| **Fast** | `gemini.FAST` | Short classification, extraction, one-line decisions | `LIVE` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemini-flash-lite-latest` → `gemini-2.5-flash` → `gemini-3.5-flash` → `gemini-3.6-flash` → `gemini-3-flash-preview` |
| **Smart** | `gemini.SMART` | Reasoning, code generation, long documents, screen vision | `LIVE` → `gemini-2.5-flash` → `gemini-3.5-flash` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite` → `gemini-3.6-flash` → `gemini-3-flash-preview` → `gemini-flash-latest` |
| **Search** | `gemini.SEARCH` | Grounded web search (requires `grounding_metadata`, REST-only) | `gemini-2.5-flash` → `gemini-3.5-flash` → `gemini-flash-latest` |

### Why `LIVE` Leads `FAST` and `SMART`
- On Gemini's free tier, the **REST text quota pool** exhausts quickly, whereas the **Live API quota pool** is separate.
- For text/image one-shot calls, `core/gemini.py` opens a throwaway Live session (`connect ~0.24s`, structured JSON `1.7–2.8s`) and reads the reply from `output_transcription` (since Live models refuse `response_modalities=["TEXT"]` with `1007`).
- **Exception**: Recorded audio files are never sent to the `LIVE` rung (Live rejects finished audio client content with `1008`), so `LIVE` is skipped cleanly without triggering a cooldown.
- **Provider Rung (`prov:<id>`)**: Users can point one-shot calls at a configured provider from `providers/` while keeping Gemini Live for voice.

### Cooldowns & Live Session Models
- Every rung tracks failures/429s with a cooldown timer so dead or quota-exhausted models are skipped automatically on subsequent calls.
- The main conversation uses `LIVE_MODELS`:
  1. `models/gemini-3.1-flash-live-preview`
  2. Fallback native-audio model behind it.

---

## 2. Engines & Deterministic Router (`core/engines/`, `core/router.py`)

- **`core/engines/gemini_engine.py`**: Implements `GeminiLiveEngine` and `GeminiTextEngine` conforming to `core.domain.engine.Engine`.
- **`core/engines/local_llm.py`**: Resident `LocalLLMEngine` for Ollama (`keep_alive=-1`, `num_ctx=4096`) with a `CircuitBreaker` to avoid hanging on an unresponsive local server.
- **`core/router.py`**: Deterministic `fast` / `default` / `smart` router with a static-prefix KV-cache prompt layout to maximize prompt-cache hits on local models.

---

## 3. Pluggable Providers (`providers/`)

The `providers/` package is **never imported at startup** (zero cost unless enabled in the Providers drawer; engine selection takes ~0.16 ms via mtime-cached config).

### Supported Backends
- **LLM (`providers/llm_openai.py`)**: OpenAI-compatible chat completions (Ollama, llama.cpp, LM Studio, vLLM, Groq, OpenAI, etc.).
  - **Windows `localhost` Fix**: Normalizes `localhost` → `127.0.0.1` because Windows resolves `localhost` to `::1` (IPv6) first while Ollama/llama.cpp bind to IPv4.
  - **Proxy Bypass**: Local/loopback endpoints bypass `HTTP_PROXY`/`HTTPS_PROXY` so corporate/system proxies don't cause false timeouts.
- **STT (`providers/stt_whisper.py`)**: Local `faster-whisper` speech-to-text with auto language detection and startup warmup.
- **TTS**:
  - `providers/tts_piper.py`: Fast local neural TTS using ONNX voices (e.g., `providers/voices/en_US-lessac-medium.onnx`).
  - `providers/tts_elevenlabs.py`: ElevenLabs cloud TTS.
  - `providers/tts_system.py`: OS native TTS (SAPI5/NSSpeechSynthesizer/espeak) with silent-failure detection (catches voices returning 0 bytes for unsupported scripts).

### Tool Schema Budgeting (`providers/schema.py`)
JARVIS declares ~45 tools totaling ~56,148 characters. Gemini handles the full payload, but small local models (e.g., 8B) degrade or emit invalid JSON when overloaded:
- **Dual Budget**: `providers/schema.py` enforces both a **tool count** limit and a **character size** limit (whichever bites first) for local/private-network endpoints.
- **Tier & Brief Metadata**: Tools declare optional `tier` (`"core"` vs `"extra"`) and `brief` (short description) in `TOOL`/`PLUGIN` dicts.
  - `strip_meta()` removes `tier` and `brief` before sending declarations to Gemini (so Gemini's 56,148-char payload is byte-for-byte unchanged).
  - Local engines use `tier` and `brief` to keep essential tools within budget.
- **Capability Gating**: If an engine's `Capabilities.vision` is `False`, `screen_process` is omitted from its tool list and `_describe_limits()` informs the model it cannot see the screen.

---

## 4. System Prompt & Runtime Self-Knowledge (`core/prompt_builder.py`, `core/self_knowledge.py`)

`core/prompt_builder.py` builds the system instruction dynamically on every session connect:
1. **Base Prompt (`core/prompt.txt`)**: Core persona, voice style, and behavioral rules.
2. **Runtime Self-Knowledge**:
   - `_describe_tools()`: Lists currently enabled actions and plugins.
   - `_describe_limits()`: Lists real-time OS/platform constraints (e.g., Wayland restrictions, missing macOS Accessibility, or text-only engine limits).
   - `JARVIS_SELF_KNOWLEDGE` (`core/self_knowledge.py`): Concise architectural summary of JARVIS's own mechanisms.
3. **Memory Core (`format_memory_for_prompt()`)**: Injects up to `PROMPT_CORE_CHARS` (900 chars) of key user facts/preferences + a compact `PROMPT_INDEX_CHARS` (420 chars) index of remaining categories.
4. **Persona & Language**: Injects assistant name, user name, and language preferences from `memory/config_manager.py`.
