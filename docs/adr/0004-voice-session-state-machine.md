# ADR 0004: Explicit Voice-Session State Machine
- **Status**: Proposed
- **Context**: Voice session state is implicit across `core/live_session.py`, `core/session_voice.py`, `core/session_audio.py`, and `core/session_monitors.py`.
- **Decision**: Extract `runtime/orchestrator.py` with explicit states (`IDLE`, `LISTENING`, `THINKING`, `ACTING`, `VERIFYING`, `SPEAKING`, `SLEEPING`, `ERROR`), a single transition table, and first-class cancellation/barge-in.
- **Alternatives Rejected**: Keeping implicit boolean flags across 4 files.
- **Risk**: Medium-High. **Rollback**: Route `JarvisLive` back to legacy loop.
- **Tests**: Fake-engine integration tests + `tests/test_orchestrator_and_acceptance.py`.
