# Shim Behavior Audit: Baseline (`13b5a5e`) vs Current (`arch/phase-2`)

Tested via `ActionExecutionGuard.guard_and_execute('web_search', {}, handler, {})`.

| Case | Baseline (`13b5a5e`) | Current (`LEGACY_RETURN_MODE="compat"`) | Current (`LEGACY_RETURN_MODE="strict"`) |
|---|---|---|---|
| `plain_str` (`"Opened WhatsApp."`) | `done`, `success=True`, `verified=True`, `msg='Opened WhatsApp.'` | `done`, `success=True`, `verified=True`, `msg='Opened WhatsApp.'` | `unverified`, `success=False`, `verified=False`, `msg='Opened WhatsApp.'` |
| `error_str` (`"Error: file not found"`) | `failed`, `success=False`, `verified=False`, `msg='Error: file not found'` | `failed`, `success=False`, `verified=False`, `msg='Error: file not found'` | `unverified`, `success=False`, `verified=False`, `msg='Error: file not found'` |
| `dict` (`{"ok": True, "value": 42}`) | `failed`, `success=False`, `verified=False`, `msg=''` | `failed`, `success=False`, `verified=False`, `msg=''` | `unverified`, `success=False`, `verified=False`, `msg="{'ok': True, 'value': 42}"` |
| `empty_str` (`""`) | `done`, `success=True`, `verified=True`, `msg='Done.'` | `done`, `success=True`, `verified=True`, `msg='Done.'` | `unverified`, `success=False`, `verified=False`, `msg=''` |
| `none` (`None`) | `done`, `success=True`, `verified=True`, `msg='Done.'` | `done`, `success=True`, `verified=True`, `msg='Done.'` | `unverified`, `success=False`, `verified=False`, `msg=''` |
| `action_result` (`ActionResult.done(...)`) | `done`, `success=True`, `verified=True`, `msg='Found 3 results'` | `done`, `success=True`, `verified=True`, `msg='Found 3 results'` | `done`, `success=True`, `verified=True`, `msg='Found 3 results'` |
