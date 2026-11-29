# ADR 0003: Engine Protocol & Registry
- **Status**: Proposed
- **Context**: `providers/base.py` defines an informal Live-shaped contract; Gemini Live and `PipelineEngine` should share one registry and cooldown state.
- **Decision**: Formalize `Engine` protocol + `Capabilities` + `EngineRegistry` with decorator registration, health probing, and shared model-ladder cooldown.
- **Alternatives Rejected**: Separate registries for Live vs local pipeline.
- **Risk**: Medium. **Rollback**: Keep `main.py` direct `JarvisLive` instantiation behind feature flag.
- **Tests**: `tests/test_engine_switching.py` + engine contract tests.
