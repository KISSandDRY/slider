"""Tests for the EventBus pub/sub broker and bounded SSE subscriptions."""

from __future__ import annotations

from pathlib import Path
import queue
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.events import EventBus


class EventBusTests(unittest.TestCase):
    def test_publish_delivers_and_bumps_version(self) -> None:
        bus = EventBus()
        sub = bus.subscribe()
        self.assertEqual(bus.subscriber_count, 1)

        msg = bus.publish("state", {"current_slide": 3})
        self.assertEqual(msg.version, 2)
        received = sub.get(timeout=0.5)
        self.assertIsNotNone(received)
        assert received is not None
        self.assertEqual(received.event, "state")
        self.assertEqual(received.data["current_slide"], 3)

        sub.close()
        self.assertEqual(bus.subscriber_count, 0)

    def test_full_queue_drops_oldest_without_blocking(self) -> None:
        bus = EventBus()
        sub = bus.subscribe(maxsize=2)
        bus.publish("state", {"n": 1})
        bus.publish("state", {"n": 2})
        bus.publish("state", {"n": 3})

        m1 = sub.get(timeout=0.5)
        m2 = sub.get(timeout=0.5)
        assert m1 is not None and m2 is not None
        self.assertEqual(m1.data["n"], 2)
        self.assertEqual(m2.data["n"], 3)
        with self.assertRaises(queue.Empty):
            sub.get(timeout=0.05)

    def test_close_wakes_subscribers_with_none(self) -> None:
        bus = EventBus()
        sub = bus.subscribe()
        bus.close()
        self.assertIsNone(sub.get(timeout=0.5))
        self.assertEqual(bus.subscriber_count, 0)

    def test_wait_for_subscribers_sleeps_until_client_subscribes_or_closes(self) -> None:
        bus = EventBus()
        self.assertFalse(bus.wait_for_subscribers(timeout=0.02))

        woke = threading.Event()
        result_holder: list[bool] = []

        def _waiter() -> None:
            result_holder.append(bus.wait_for_subscribers(timeout=2.0))
            woke.set()

        t = threading.Thread(target=_waiter, daemon=True)
        t.start()
        time.sleep(0.03)
        self.assertFalse(woke.is_set())

        sub = bus.subscribe()
        self.assertTrue(woke.wait(timeout=1.0))
        self.assertEqual(result_holder, [True])
        sub.close()

        bus.close()
        self.assertTrue(bus.wait_for_subscribers(timeout=0.02))


if __name__ == "__main__":
    unittest.main()
