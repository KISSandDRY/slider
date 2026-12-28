"""Unit and offscreen Qt 6 tests covering v2.4 Eraser, Rehearsal Timeline, Clients List & Reduce Motion."""

from __future__ import annotations

import importlib.util
import unittest

from _server_helpers import start_http_server, stop_http_server
from slider.annotations import AnnotationState
from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.rehearsal import RehearsalTracker
from slider.server import create_server
from slider.state import ServerState

HAS_PYSIDE6 = importlib.util.find_spec("PySide6") is not None


class V24BackendTests(unittest.TestCase):
    """Verify partial-stroke eraser splitting, RBAC, and rich Rehearsal timeline segments."""

    def test_eraser_splits_partial_stroke_and_respects_client_rbac(self) -> None:
        ann = AnnotationState()
        # Draw a horizontal line from x=0.1..0.9 at y=0.5 by Alice, and another by Bob
        pts_a = [[0.1 + i * 0.05, 0.5] for i in range(17)]
        pts_b = [[0.1 + i * 0.05, 0.6] for i in range(17)]
        ann.begin_stroke(
            stroke_id="s_alice",
            tool="pen",
            color="#ef4444",
            width=0.005,
            points=pts_a,
            client_id="192.168.1.10",
            client_name="Alice",
        )
        ann.begin_stroke(
            stroke_id="s_bob",
            tool="pen",
            color="#38bdf8",
            width=0.005,
            points=pts_b,
            client_id="192.168.1.20",
            client_name="Bob",
        )

        # Bob tries to erase across Alice's middle (y=0.5) -> blocked by client_id scoping
        changed, affected = ann.erase_at([[0.5, 0.5]], radius=0.04, client_id="192.168.1.20")
        self.assertFalse(changed)
        self.assertEqual(affected, 0)

        # Admin (client_id=None) erases through the middle of Alice's line -> splits into 2 surviving segments
        changed, affected = ann.erase_at([[0.5, 0.5]], radius=0.06, client_id=None)
        self.assertTrue(changed)
        self.assertEqual(affected, 1)
        snap = ann.snapshot()
        alice_strokes = [s for s in snap["strokes"] if s.get("client_id") == "192.168.1.10"]
        self.assertEqual(len(alice_strokes), 2)
        self.assertLess(max(p[0] for p in alice_strokes[0]["points"]), 0.5)
        self.assertGreater(min(p[0] for p in alice_strokes[1]["points"]), 0.5)

        # ServerState handles op='erase' cleanly
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="er-tok", lock_ip=False)
        state = ServerState(cfg, MockBackend())
        try:
            state.set_client_paint_enabled(True)
            state.handle_annotation_action(
                {"op": "begin", "id": "st1", "tool": "pen", "points": [[0.2, 0.2], [0.25, 0.2]]},
                client_ip="127.0.0.1",
            )
            res = state.handle_annotation_action(
                {"op": "erase", "radius": 0.06, "points": [[0.2, 0.2], [0.26, 0.2]]},
                client_ip="127.0.0.1",
            )
            self.assertEqual(len(res["strokes"]), 0)
        finally:
            state.close()

    def test_rehearsal_records_slide_and_not_presenting_idle_segments(self) -> None:
        now = [100.0]
        tracker = RehearsalTracker(enabled=True, target_minutes=1.0, clock=lambda: now[0])
        now[0] += 30.0
        tracker.on_slide_change(2, title="Architecture")
        now[0] += 25.0
        tracker.on_presentation_phase_change(False)  # Not presenting gap
        now[0] += 20.0
        tracker.on_presentation_phase_change(True, slide_num=3, title="Demo")
        now[0] += 15.0
        snap = tracker.snapshot(total_slides=4)
        segs = snap["segments"]
        self.assertEqual(len(segs), 4)
        self.assertEqual(segs[0]["kind"], "slide")
        self.assertEqual(segs[0]["slide"], 1)
        self.assertAlmostEqual(segs[0]["duration_s"], 30.0, places=1)
        self.assertEqual(segs[2]["kind"], "idle")
        self.assertIsNone(segs[2]["slide"])
        self.assertAlmostEqual(segs[2]["duration_s"], 20.0, places=1)
        self.assertGreater(snap["timeline_total_s"], 89.0)


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 is not installed")
class V24QtGuiTests(unittest.TestCase):
    """Offscreen Qt 6 tests for Stage video-player timeline, Clients list, Settings & Reduce Motion."""

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6 import QtWidgets

        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_stage_video_player_clients_list_settings_sections_and_reduce_motion(self) -> None:
        from PySide6 import QtWidgets

        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.widgets import StyledComboBox
        from slider.qt_gui.window import SliderMainWindow

        cfg = RemoteConfig(host="127.0.0.1", port=0, token="qt-v24-tok", lock_ip=False, ephemeral=True)
        srv = create_server(cfg, MockBackend())
        thread = start_http_server(srv)
        backend = InProcessBackend(srv, remote_url="http://127.0.0.1/qt-v24-tok/")
        win = SliderMainWindow(backend, app=self._app, owned_server=True)
        try:
            win.resize(1240, 780)
            win.show()
            QtWidgets.QApplication.processEvents()

            # 1. Stage sub-tabs no longer include Analytics; Q&A tile & Start Rehearsal removed from Stage & Pacing
            self.assertNotIn("rehearsal", win.page_reports._tab_keys)
            self.assertEqual(win.page_reports._tab_keys, ["stage", "qa", "moderation", "reports"])
            self.assertFalse(hasattr(win.page_room, "rehearsal_toggle_btn"))
            self.assertFalse(hasattr(win.page_room, "kpi_qa"))

            # 2. Video-player Stage & Pacing timeline handles slide, idle (dark gray), and overtime (> target) slices
            segs = [
                {
                    "slide": 1,
                    "title": "Intro",
                    "start_s": 0.0,
                    "end_s": 40.0,
                    "duration_s": 40.0,
                    "kind": "slide",
                },
                {
                    "slide": None,
                    "title": "Not Presenting",
                    "start_s": 40.0,
                    "end_s": 55.0,
                    "duration_s": 15.0,
                    "kind": "idle",
                },
                {
                    "slide": 2,
                    "title": "Deep Dive",
                    "start_s": 55.0,
                    "end_s": 90.0,
                    "duration_s": 35.0,
                    "kind": "slide",
                },
            ]
            win.page_room.refresh(
                {
                    "presentation": {
                        "current_slide": 2,
                        "total_slides": 4,
                        "presentation_phase": "presenting",
                    },
                    "rehearsal": {
                        "enabled": True,
                        "running": False,
                        "elapsed_s": 75.0,
                        "timeline_total_s": 90.0,
                        "target_minutes": 1.0,  # 60s target -> 60..90s is overtime!
                        "slides": [
                            {"slide": 1, "title": "Intro", "seconds": 40.0, "visits": 1},
                            {"slide": 2, "title": "Deep Dive", "seconds": 35.0, "visits": 1},
                        ],
                        "segments": segs,
                    },
                }
            )
            track = win.page_room.timeline_track
            slices = track._split_overtime_slices(segs[2])
            self.assertEqual(slices, [(55.0, 60.0, False), (60.0, 90.0, True)])
            self.assertIn("Overtime", win.page_room.pace_badge.text())
            self.assertTrue(win.page_room.play_btn.isEnabled())

            # Scrubbing into the idle gap sets review_idle=True and switches off Follow Live
            win.page_room._on_timeline_scrubbed(45.0)
            self.assertTrue(win.page_room._review_idle)
            self.assertFalse(win.page_room._follow_live)

            # Clicking Play starts playback and updates button to Pause
            win.page_room._toggle_playback()
            self.assertTrue(win.page_room._playing)
            self.assertEqual(win.page_room.play_btn.text(), "Pause")
            win.page_room._toggle_playback()
            self.assertFalse(win.page_room._playing)

            # 3. Clients tab uses full-width vertical list (QVBoxLayout) and animated StyledComboBox Mute dropdown
            self.assertIsInstance(win.page_clients._cards_lay, QtWidgets.QVBoxLayout)
            win.page_clients.refresh(
                {
                    "clients_muted": False,
                    "clients": [
                        {
                            "ip": "192.168.1.50",
                            "display_name": "Wren",
                            "device": "Android/Chrome",
                            "device_type": "mobile",
                            "role": "presenter",
                            "online": True,
                            "ws": True,
                            "requests": 10,
                        }
                    ],
                }
            )
            card = win.page_clients.client_cards[0]
            self.assertIsInstance(card._mute_combo, StyledComboBox)
            self.assertGreaterEqual(card.maximumWidth(), 10000)

            # 4. Settings has dedicated Rehearsal & Input Backend sections separated from Privacy
            self.assertIn("rehearsal", win.page_config._sections)
            self.assertIn("input", win.page_config._sections)
            self.assertIn("privacy", win.page_config._sections)
            self.assertIn("diagnostics", win.page_config._sections)
            self.assertTrue(
                win.page_config._sections["input"].isAncestorOf(win.page_config.backend_combo)
            )
            self.assertFalse(
                win.page_config._sections["privacy"].isAncestorOf(win.page_config.backend_combo)
            )

            # 5. Global Reduce UI animations propagates immediately across app & stops active timers
            prev_reduce = bool(win._prefs.reduce_motion)
            try:
                win._prefs.reduce_motion = True
                win._apply_preferences(win._prefs)
                self.assertTrue(bool(self._app.property("slider_reduce_motion")))
                self.assertEqual(win._motion.duration(200), 0)
                self.assertFalse(win.page_logs.rtt_chart.canvas._scroll_timer.isActive())
                self.assertFalse(win._scroll_filter._timer.isActive())
            finally:
                win._prefs.reduce_motion = prev_reduce
                win._apply_preferences(win._prefs)
                self._app.setProperty("slider_reduce_motion", False)
        finally:
            win._force_quit = True
            win._poll_timer.stop()
            win._unsubscribe_event_bus()
            win._tray.hide()
            win.close()
            stop_http_server(srv, thread)
