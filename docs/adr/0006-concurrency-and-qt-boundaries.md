# ADR 0006: Concurrency Rules & Qt Thread Boundaries
- **Status**: Proposed
- **Context**: 8 thread/loop contexts interact; `sounddevice` callbacks and tool workers must never touch Qt or block `asyncio`.
- **Decision**: Enforce single-owner rules: Qt Main Thread owns UI via `ui/event_bus.py`; single `asyncio` loop owns engine; `sounddevice` uses lock-free/thread-safe queues; `send_tool_response()` never blocks `receive()`.
- **Alternatives Rejected**: Ad-hoc `threading.Thread` + direct callbacks.
- **Risk**: Medium. **Rollback**: Per-subsystem queue adapters.
- **Tests**: Deadlock regression test for tool call answered inside `receive()`.
