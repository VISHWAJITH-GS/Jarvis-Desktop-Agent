# ADR 0008: Legacy Return `compat` vs `strict` Mode
- **Status**: Accepted
- **Context**: Auditing `ActionExecutionGuard.guard_and_execute` against baseline `13b5a5e` showed that unconditionally mapping raw `str`/`dict`/`None` returns to `unverified` changed behavior for existing unmigrated handlers.
- **Decision**: Introduce `LEGACY_RETURN_MODE = "compat" | "strict"` in `core/permissions.py`, defaulting to `"compat"` (exact baseline mapping) while still incrementing `_LEGACY_RETURN_COUNTS` in both modes.
- **Future**: Flipping the default to `"strict"` is a separate, deliberate PR only after the seven high-risk handlers (`shutdown`, `restart`, `wifi`, `open_app`, `close_app`, `volume`, `brightness`) are migrated to typed `ActionResult`.
