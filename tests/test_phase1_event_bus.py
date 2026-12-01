"""Phase 1 tests: stdlib EventBus (bounded drop-oldest, lossless, turn_id) and SessionState."""

from __future__ import annotations

from core.domain.events import EventBus


def test_event_bus_drop_oldest_telemetry():
    bus = EventBus()
    sub = bus.subscribe("telemetry", maxsize=2, lossless=False)
    bus.publish("telemetry", {"n": 1}, turn_id="t1")
    bus.publish("telemetry", {"n": 2}, turn_id="t1")
    bus.publish("telemetry", {"n": 3}, turn_id="t1")

    assert sub.dropped == 1
    events = sub.drain()
    assert [e.payload["n"] for e in events] == [2, 3]
    assert all(e.turn_id == "t1" and e.ts_ns > 0 for e in events)


def test_event_bus_lossless_lifecycle():
    bus = EventBus()
    sub = bus.subscribe("session.state", maxsize=4, lossless=True)
    for i in range(4):
        bus.publish("session.state", {"step": i}, turn_id="t2", lossless=True)
    assert sub.dropped == 0
    assert len(sub.drain()) == 4
