# ADR 0001: Domain Core & Typed ActionResult Enforcement
- **Status**: Proposed
- **Context**: `core/outcome.py` defines `ActionResult`, but 38/80 `actions/` and 4/12 `plugins/` still return raw `str`/`dict`.
- **Decision**: Extract pure `core/domain/` types and wrap legacy `str`/`dict` returns in a shim that increments a migration counter, with a CI gate blocking new raw-only handlers.
- **Alternatives Rejected**: Big-bang rewrite of all 42 raw handlers (high regression risk).
- **Risk**: Low. **Rollback**: Remove shim counter/CI gate.
- **Tests**: `tests/test_characterization_safety.py`, `tests/test_verify_outcome.py`.
