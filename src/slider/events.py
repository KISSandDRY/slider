"""Thread-safe publish/subscribe event bus for Server-Sent Events (SSE) and cache invalidation."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import queue
import threading
from typing import Any


@dataclass(frozen=True, slots=True)
class EventMessage:
    """Single serialized event pushed to subscribed clients."""

    event: str
    data: dict[str, Any]
    version: int


class Subscription:
    """Bounded per-client queue subscription with automatic cleanup."""

    def __init__(self, bus: EventBus, maxsize: int = 16) -> None:
        self._bus = bus
        self._queue: queue.Queue[EventMessage | None] = queue.Queue(maxsize=maxsize)
        self._closed = False

    def push(self, msg: EventMessage | None) -> None:
        if self._closed:
            return
        if msg is None:
            # Ensure shutdown sentinel is always deliverable even if queue is full.
            while True:
                try:
                    self._queue.put_nowait(None)
                    return
                except queue.Full:
                    try:
                        self._queue.get_nowait()
                    except queue.Empty:
                        return
        try:
            self._queue.put_nowait(msg)
        except queue.Full:
            # Drop oldest queued event so slow mobile connections never leak memory.
            with contextlib.suppress(queue.Empty):
                self._queue.get_nowait()
            with contextlib.suppress(queue.Full):
                self._queue.put_nowait(msg)

    def get(self, timeout: float = 25.0) -> EventMessage | None:
        """Wait up to *timeout* seconds for the next event; raises ``queue.Empty`` on timeout."""
        return self._queue.get(timeout=timeout)

    def close(self) -> None:
        self._closed = True
        self._bus.unsubscribe(self)


class EventBus:
    """Lightweight thread-safe pub/sub broker for presentation & preview state changes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[Subscription] = set()
        self._version = 1
        self._closed = False
        self._sub_event = threading.Event()

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def wait_for_subscribers(self, timeout: float | None = None) -> bool:
        """Block cleanly without polling until at least one subscriber joins or bus closes."""
        return self._sub_event.wait(timeout=timeout)

    def subscribe(self, *, maxsize: int = 16) -> Subscription:
        sub = Subscription(self, maxsize=maxsize)
        with self._lock:
            if self._closed:
                sub.push(None)
            else:
                self._subscribers.add(sub)
            self._sub_event.set()
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            self._subscribers.discard(sub)
            if not self._subscribers and not self._closed:
                self._sub_event.clear()

    def publish(self, event: str, data: dict[str, Any] | None = None) -> EventMessage:
        """Increment version and fan out an event to all active subscribers."""
        with self._lock:
            self._version += 1
            msg = EventMessage(
                event=event,
                data={"version": self._version, **(data or {})},
                version=self._version,
            )
            targets = list(self._subscribers)
        for sub in targets:
            sub.push(msg)
        return msg

    def close(self) -> None:
        """Wake and detach all active subscribers so SSE threads exit immediately."""
        with self._lock:
            self._closed = True
            targets = list(self._subscribers)
            self._subscribers.clear()
            self._sub_event.set()
        for sub in targets:
            sub.push(None)
