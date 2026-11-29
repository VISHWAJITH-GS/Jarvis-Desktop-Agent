# ADR 0005: Splitting permissions.py, confirm.py, and dashboard/server.py
- **Status**: Proposed
- **Context**: `core/permissions.py` (2,212 LOC), `core/confirm.py` (1,411 LOC), and `dashboard/server.py` (2,021 LOC) are god-modules.
- **Decision**: Split into cohesive subpackages (`core/permissions/`, `core/confirm/`, `dashboard/`) while re-exporting all public symbols from the original module paths.
- **Alternatives Rejected**: Breaking import paths.
- **Risk**: Low. **Rollback**: Re-export facades keep all callers unchanged.
- **Tests**: `tests/test_characterization_safety.py`, `tests/test_permission_system.py`, `tests/test_dashboard_auth_hardened.py`.
