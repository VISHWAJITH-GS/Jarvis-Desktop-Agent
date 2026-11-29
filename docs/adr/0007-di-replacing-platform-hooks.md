# ADR 0007: Replacing core/platform_hooks.py with Explicit DI
- **Status**: Proposed
- **Context**: `core/platform_hooks.py` is a global mutable service locator hiding `core -> actions` dependencies.
- **Decision**: Replace with typed `PlatformServices` / `SessionHooks` dataclasses constructed in `main.py` and passed explicitly.
- **Alternatives Rejected**: Keeping global mutable dict.
- **Risk**: Low. **Rollback**: Keep `platform_hooks.get_hook()` as a deprecated fallback during migration.
- **Tests**: `tests/test_import_boundaries.py`.
