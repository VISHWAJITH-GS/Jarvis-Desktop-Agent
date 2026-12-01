"""Stdlib-only non-blocking EventBus with bounded per-subscriber queues."""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass(frozen=True)
class Event:
    topic: str
    payload: dict[str, Any] = field(default_factory=dict)
    turn_id: Optional[str] = None
    ts_ns: int = field(default_factory=time.monotonic_ns)
    lossless: bool = False


class Subscription:
    """Bounded per-subscriber queue handle."""

    def __init__(self, topic: str, maxsize: int = 256, lossless: bool = False):
        self.topic = topic
        self.lossless = lossless
        self._q: queue.Queue[Event] = queue.Queue(maxsize=maxsize)
        self.dropped: int = 0

    def push(self, event: Event) -> None:
        if self.lossless or event.lossless:
            self._q.put(event)
            return
        try:
            self._q.put_nowait(event)
        except queue.Full:
            try:
                self._q.get_nowait()
                self.dropped += 1
            except queue.Empty:
                pass
            try:
                self._q.put_nowait(event)
            except queue.Full:
                self.dropped += 1

    def get_nowait(self) -> Optional[Event]:
        try:
            return self._q.get_nowait()
        except queue.Empty:
            return None

    def drain(self) -> list[Event]:
        items: list[Event] = []
        while True:
            ev = self.get_nowait()
            if ev is None:
                break
            items.append(ev)
        return items


class EventBus:
    """Thread-safe non-blocking pub/sub EventBus (stdlib-only)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[str, list[Subscription]] = {}

    def subscribe(self, topic: str, maxsize: int = 256, lossless: bool = False) -> Subscription:
        sub = Subscription(topic=topic, maxsize=maxsize, lossless=lossless)
        with self._lock:
            self._subs.setdefault(topic, []).append(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            subs = self._subs.get(sub.topic)
            if subs and sub in subs:
                subs.remove(sub)

    def publish(
        self,
        topic: str,
        payload: Optional[dict[str, Any]] = None,
        *,
        turn_id: Optional[str] = None,
        lossless: bool = False,
    ) -> Event:
        ev = Event(
            topic=topic,
            payload=dict(payload) if payload else {},
            turn_id=turn_id,
            lossless=lossless,
        )
        with self._lock:
            targets = list(self._subs.get(topic, ())) + list(self._subs.get("*", ()))
        for sub in targets:
            sub.push(ev)
        return ev
