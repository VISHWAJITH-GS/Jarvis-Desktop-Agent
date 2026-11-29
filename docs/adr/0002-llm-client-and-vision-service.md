# ADR 0002: LLMClient & VisionService Interfaces
- **Status**: Proposed
- **Context**: 9 files outside `core/gemini.py` and `providers/` import `google.genai` directly.
- **Decision**: Define `LLMClient` and `VisionService` protocols in `core/domain/`; `core/gemini.py` is the sole implementation site.
- **Alternatives Rejected**: Leaving SDK types scattered (blocks engine swapping and strict typing).
- **Risk**: Low-Medium. **Rollback**: Revert adapter imports per file.
- **Tests**: Fake-engine contract tests + `tests/test_provider_fallback.py`.
