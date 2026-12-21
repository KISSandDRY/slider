"""Tests for opt-in Rehearsal pacing analytics and Live Audience Q&A inbox."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _server_helpers import ServerTestBase
from slider.config import ConfigError, RemoteConfig
from slider.qa import MAX_ACTIVE_PER_CLIENT, QaInbox, QaRateLimitError
from slider.rehearsal import RehearsalTracker


class RehearsalUnitTests(unittest.TestCase):
    def test_rehearsal_timing_pacing_and_csv_formula_sanitization(self) -> None:
        now = {"t": 1000.0}
        tracker = RehearsalTracker(
            enabled=True,
            target_minutes=10.0,
            initial_slide=1,
            clock=lambda: now["t"],
        )
        now["t"] += 120.0
        tracker.on_slide_change(2, title="=SUM(A1:A5)")
        now["t"] += 300.0
        tracker.pause()
        now["t"] += 500.0  # Paused time must NOT accumulate
        snap = tracker.snapshot(total_slides=10)

        self.assertEqual(snap["elapsed_s"], 420.0)
        self.assertEqual(snap["visited_slides"], 2)
        self.assertEqual(snap["slowest_slide"]["slide"], 2)
        # On slide 2 of 10 with 7 min elapsed out of 10 min -> behind schedule!
        self.assertEqual(snap["pace_status"], "behind")
        self.assertGreater(snap["pace_delta_s"], 0)

        csv_out = tracker.export_csv(total_slides=10)
        self.assertIn("slide,title,seconds,visits,share_pct", csv_out)
        self.assertIn("'=SUM(A1:A5)", csv_out)

        tracker.resume()
        now["t"] += 30.0
        tracker.stop()
        self.assertEqual(tracker.snapshot(total_slides=10)["elapsed_s"], 450.0)

        tracker.reset(current_slide=1, restart=False)
        self.assertEqual(tracker.snapshot()["elapsed_s"], 0.0)
        self.assertEqual(tracker.snapshot()["slides"], [])


class QaUnitTests(unittest.TestCase):
    def test_qa_rate_limits_upvotes_and_moderation(self) -> None:
        now = {"t": 500.0}
        inbox = QaInbox(enabled=False, clock=lambda: now["t"])
        with self.assertRaises(PermissionError):
            inbox.submit("Is this enabled?", client_id="c1")

        inbox.set_enabled(True)
        q1 = inbox.submit("  Hello\x1b[31m   world!  ", client_id="c1", author="Alice")
        self.assertEqual(q1["text"], "Hello world!")
        self.assertEqual(q1["upvotes"], 1)

        # Immediate second submission triggers cooldown
        with self.assertRaises(QaRateLimitError):
            inbox.submit("Too fast", client_id="c1")

        # Another client submits & upvotes q1
        q2 = inbox.submit("Second question", client_id="c2", author="Bob")
        up = inbox.upvote(q1["id"], client_id="c2")
        self.assertEqual(up["upvotes"], 2)
        # Toggling again removes c2's upvote
        down = inbox.upvote(q1["id"], client_id="c2")
        self.assertEqual(down["upvotes"], 1)

        # Star q2 -> q2 sorts ahead of q1
        inbox.moderate(q2["id"], action="star")
        snap = inbox.snapshot(client_id="c2")
        self.assertEqual(snap["items"][0]["id"], q2["id"])
        self.assertEqual(snap["starred_count"], 1)

        # Mark q2 answered -> moves below open q1; clear answered removes only q2
        inbox.moderate(q2["id"], action="answer")
        snap2 = inbox.snapshot()
        self.assertEqual(snap2["items"][-1]["id"], q2["id"])
        self.assertEqual(inbox.clear(answered_only=True), 1)
        self.assertEqual(inbox.snapshot()["total"], 1)

        # Enforce max active per client
        for idx in range(MAX_ACTIVE_PER_CLIENT - 1):
            now["t"] += 15.0
            inbox.submit(f"Q #{idx}", client_id="c1")
        now["t"] += 15.0
        with self.assertRaises(QaRateLimitError):
            inbox.submit("One too many", client_id="c1")


class RehearsalAndQaHttpTests(ServerTestBase):
    def test_config_rejects_out_of_range_target_minutes(self) -> None:
        with self.assertRaises(ConfigError):
            RemoteConfig(target_minutes=0.1)
        with self.assertRaises(ConfigError):
            RemoteConfig(target_minutes=999.0)

    def test_rehearsal_and_qa_http_endpoints_allow_muted_audience_qa(self) -> None:
        self.server.state.control_rehearsal("start", target_minutes=15.0, has_target=True)
        hdrs = {"Content-Type": "application/json"}

        # Rehearsal GET, POST control, and CSV export
        st, _, raw = self._request("GET", f"/{self.token}/api/rehearsal")
        self.assertEqual(st, 200)
        reh = json.loads(raw)
        self.assertTrue(reh["enabled"])
        self.assertEqual(reh["target_minutes"], 15.0)

        st, _, raw = self._request(
            "POST",
            f"/{self.token}/api/rehearsal",
            body=json.dumps({"action": "configure", "target_minutes": 20}).encode("utf-8"),
            headers=hdrs,
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["target_minutes"], 20.0)

        st, headers, csv_bytes = self._request("GET", f"/{self.token}/api/rehearsal/export?format=csv")
        self.assertEqual(st, 200)
        self.assertIn("text/csv", headers.get("content-type", ""))
        self.assertIn(b"slide,title,seconds,visits,share_pct", csv_bytes)

        # Enable Q&A via Admin API
        st, _, raw = self._request(
            "POST",
            f"/{self.token}/api/admin/qa/toggle",
            body=json.dumps({"enabled": True}).encode("utf-8"),
            headers=hdrs,
        )
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["qa"]["enabled"])

        # Mute 127.0.0.1: regular slide triggers are blocked (423), BUT Q&A submit/upvote SUCCEED!
        with self.server.state._ip_lock:
            self.server.state._muted_ips.add("127.0.0.1")
        st_trig, _, _ = self._request("POST", f"/{self.token}/api/trigger/next")
        self.assertEqual(st_trig, 423)

        st_sub, _, raw_sub = self._request(
            "POST",
            f"/{self.token}/api/qa/submit",
            body=json.dumps({"text": "Can you share the repo link?", "author": "Viewer"}).encode(
                "utf-8"
            ),
            headers=hdrs,
        )
        self.assertEqual(st_sub, 200)
        qid = json.loads(raw_sub)["item"]["id"]

        st_up, _, raw_up = self._request(
            "POST",
            f"/{self.token}/api/qa/upvote",
            body=json.dumps({"id": qid}).encode("utf-8"),
            headers=hdrs,
        )
        self.assertEqual(st_up, 200)
        self.assertEqual(json.loads(raw_up)["item"]["upvotes"], 0)

        # Admin moderation (host 127.0.0.1 is admin in first mode)
        st_mod, _, raw_mod = self._request(
            "POST",
            f"/{self.token}/api/admin/qa/update",
            body=json.dumps({"id": qid, "action": "star"}).encode("utf-8"),
            headers=hdrs,
        )
        self.assertEqual(st_mod, 200)
        self.assertTrue(json.loads(raw_mod)["qa"]["items"][0]["starred"])

        st_clr, _, raw_clr = self._request(
            "POST",
            f"/{self.token}/api/admin/qa/clear",
            body=json.dumps({"answered_only": False}).encode("utf-8"),
            headers=hdrs,
        )
        self.assertEqual(st_clr, 200)
        self.assertEqual(json.loads(raw_clr)["removed"], 1)


if __name__ == "__main__":
    unittest.main()
