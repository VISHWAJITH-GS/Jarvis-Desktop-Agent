# ADR 0009: Criteria and Timing to Flip `LEGACY_RETURN_MODE` to `"strict"`
- **Status**: Proposed
- **Context**: `LEGACY_RETURN_MODE` currently defaults to `"compat"` so unmigrated handlers preserve `13b5a5e` behavior.
- **Decision**: Flipping the default from `"compat"` to `"strict"` is a separate, deliberate PR that may only happen after:
  1. All seven high-risk handlers (`shutdown`, `restart`, `wifi`, `open_app`, `close_app`, `volume`, `brightness`) are migrated to typed `ActionResult` with real verification.
  2. The manual desktop smoke check (`docs/manual_checks.md`) passes.
  3. The remaining `tests/legacy_return_allowlist.txt` entries are reviewed.
