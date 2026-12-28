"""Tests for Slider v2.5 fixes & UX rework (Standby stop, Moderation feed, Stage, Q&A, Wayland scroll)."""

from __future__ import annotations

import io
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.ctl import LoopbackControlClient, _ctl_stop
from slider.server import create_server
from slider.session_file import LocalSessionInfo, write_session_file
from slider.state import ServerState

try:
    from PySide6 import QtCore, QtGui, QtWidgets

    HAS_PYSIDE6 = True
except ImportError:
    HAS_PYSIDE6 = False


class V25BackendAndLifecycleTests(unittest.TestCase):
    """Verify GUI Standby external stop and complete Moderation audit wiring."""

    def test_ctl_stop_enters_standby_without_killing_gui_process(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="standby-tok", ephemeral=True)
        backend = MockBackend()
        backend.start()
        srv = create_server(cfg, backend)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        with tempfile.TemporaryDirectory() as td:
            sess_path = Path(td) / "session.json"
            sess = LocalSessionInfo(
                pid=os.getpid(),
                host="127.0.0.1",
                port=srv.server_address[1],
                connect_host="127.0.0.1",
                is_tls=False,
                tls_sha256="",
                token="standby-tok",
                ctl_secret=srv.state.ctl_secret,
                invite_url=f"http://127.0.0.1:{srv.server_address[1]}/standby-tok/",
                mode="presentation",
                admin_mode="first",
                started_at=time.time(),
            )
            write_session_file(sess, path=sess_path)
            standby_called = threading.Event()

            def _enter_standby() -> None:
                standby_called.set()
                sess_path.unlink(missing_ok=True)

            srv.state.shutdown_enters_standby = True
            srv.state.on_shutdown_requested = _enter_standby
            client = LoopbackControlClient(sess)
            out = io.StringIO()
            err = io.StringIO()
            try:
                with patch("slider.ctl.terminate_pid") as mock_term:
                    rc = _ctl_stop(
                        client,
                        sess,
                        session_path=sess_path,
                        stream=out,
                        err_stream=err,
                    )
                self.assertEqual(rc, 0)
                self.assertTrue(standby_called.is_set())
                mock_term.assert_not_called()
                self.assertIn("Standby", out.getvalue())
            finally:
                srv.shutdown()
                srv.server_close()
                srv.state.close()
                backend.stop()
                t.join(timeout=2.0)

    def test_admin_snapshot_includes_moderation_events_newest_first(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="mod-tok", ephemeral=True)
        backend = MockBackend()
        backend.start()
        st = ServerState(config=cfg, backend=backend)
        try:
            st.authorize("mod-tok", "198.51.100.20")
            st.set_client_muted("198.51.100.20", True, duration_s=120.0, caller_is_host=True)
            st.set_client_paint_blocked("198.51.100.20", True, caller_is_host=True)
            stroke = st.annotations.begin_stroke(
                slide_key="0:1",
                tool="pen",
                color="#ef4444",
                width=0.005,
                points=[[0.1, 0.1], [0.2, 0.2]],
                client_id="198.51.100.20",
            )
            self.assertTrue(st.delete_annotation_stroke(str(stroke["id"]), slide_key="0:1"))
            st.clear_client_annotations("198.51.100.20")

            snap = st.get_admin_snapshot()
            events = snap.get("moderation_events")
            self.assertIsInstance(events, list)
            assert isinstance(events, list)
            self.assertGreaterEqual(len(events), 4)
            actions = [ev["action"] for ev in events]
            # Newest first: clear_paints -> delete_stroke -> paint_block -> mute
            self.assertEqual(actions[0], "clear_paints")
            self.assertIn("delete_stroke", actions)
            self.assertIn("paint_block", actions)
            self.assertIn("mute", actions)
            self.assertEqual(snap["moderation_count"], len(events))
        finally:
            st.close()
            backend.stop()


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 not installed")
class V25QtGuiTests(unittest.TestCase):
    """Offscreen Qt 6 tests for Clients role borders, Stage polish, Q&A/Moderation & Wayland scroll."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def _make_window(self) -> tuple[object, object, object]:
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.window import SliderMainWindow

        cfg = RemoteConfig(host="127.0.0.1", port=0, token="qt-v25-tok", ephemeral=True)
        backend = MockBackend()
        backend.start()
        srv = create_server(cfg, backend)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        bridge = InProcessBackend(
            srv, remote_url=f"http://127.0.0.1:{srv.server_address[1]}/qt-v25-tok/"
        )
        win = SliderMainWindow(bridge, app=self._app, owned_server=True)
        win.resize(1280, 820)
        return win, srv, t

    def test_clients_role_borders_stage_polish_qa_cards_and_moderation_feed(self) -> None:
        from slider.qt_gui.page_clients import role_visual_spec

        win, srv, t = self._make_window()
        try:
            # 1. Clients role borders & matching filter chip styles
            win.page_clients.refresh(
                {
                    "clients_muted": False,
                    "clients": [
                        {
                            "ip": "192.168.1.10",
                            "display_name": "Finch",
                            "device": "Android/Chrome",
                            "role": "admin",
                            "is_admin": True,
                            "online": True,
                        },
                        {
                            "ip": "192.168.1.11",
                            "display_name": "Owl",
                            "device": "Linux/Firefox",
                            "role": "moderator",
                            "online": True,
                        },
                        {
                            "ip": "192.168.1.12",
                            "display_name": "Duck",
                            "device": "iOS/Safari",
                            "role": "presenter",
                            "online": True,
                        },
                        {
                            "ip": "192.168.1.13",
                            "display_name": "Fox",
                            "device": "Android/Chrome",
                            "role": "viewer",
                            "online": False,
                        },
                    ],
                }
            )
            self.assertEqual(len(win.page_clients.client_cards), 4)
            role_colors = {
                role_visual_spec(r, win._tokens)[1]
                for r in ("admin", "moderator", "presenter", "viewer")
            }
            self.assertEqual(len(role_colors), 4, "Each role must have a distinct border/filter color")
            for role_key in ("admin", "moderator", "presenter", "viewer"):
                self.assertIn("border:", win.page_clients._filter_buttons[role_key].styleSheet())

            # 2. Stage & Pacing: combined slide+red overtime colors, collapsible Live Monitor, YouTube title
            segs = [
                {
                    "slide": 1,
                    "title": "Intro",
                    "start_s": 0.0,
                    "end_s": 35.0,
                    "duration_s": 35.0,
                    "kind": "slide",
                },
                {
                    "slide": 2,
                    "title": "Architecture",
                    "start_s": 35.0,
                    "end_s": 70.0,
                    "duration_s": 35.0,
                    "kind": "slide",
                },
                {
                    "slide": 3,
                    "title": "Live Demo",
                    "start_s": 70.0,
                    "end_s": 100.0,
                    "duration_s": 30.0,
                    "kind": "slide",
                },
            ]
            win.page_room.refresh(
                {
                    "presentation": {
                        "presentation_phase": "idle",
                        "current_slide": 3,
                        "total_slides": 3,
                        "deck_name": "Keynote",
                    },
                    "rehearsal": {
                        "enabled": True,
                        "elapsed_s": 100.0,
                        "timeline_total_s": 100.0,
                        "target_minutes": 1.0,
                        "slides": [
                            {"slide": 1, "title": "Intro", "seconds": 35.0, "visits": 1},
                            {"slide": 2, "title": "Architecture", "seconds": 35.0, "visits": 1},
                            {"slide": 3, "title": "Live Demo", "seconds": 30.0, "visits": 1},
                        ],
                        "segments": segs,
                    },
                }
            )
            # Idle -> Live Monitor collapses automatically; Presenting -> auto-expands
            self.assertFalse(win.page_room.live_monitor.is_expanded)
            track = win.page_room.timeline_track
            c2_over = track._color_for_segment(segs[1], overtime=True)
            c3_over = track._color_for_segment(segs[2], overtime=True)
            self.assertNotEqual(
                c2_over.name(),
                c3_over.name(),
                "Overtime slides must retain distinct slide hues combined with red cue",
            )
            # Switch to presenting -> Live Monitor auto-expands
            win.page_room.refresh(
                {
                    "presentation": {
                        "presentation_phase": "presenting",
                        "current_slide": 2,
                        "total_slides": 3,
                        "deck_name": "Keynote",
                    },
                    "rehearsal": {"enabled": True, "segments": segs, "timeline_total_s": 100.0},
                }
            )
            self.assertTrue(win.page_room.live_monitor.is_expanded)
            # Manual collapse overrides auto-expand
            win.page_room.live_monitor.set_expanded(False, user_initiated=True)
            self.assertFalse(win.page_room.live_monitor.is_expanded)

            # 3. Live Q&A cards + Moderation feed
            win.page_reports.refresh(
                {
                    "qa": {
                        "enabled": True,
                        "items": [
                            {
                                "id": "q1",
                                "status": "pending",
                                "upvotes": 4,
                                "author": "Duck",
                                "slide": 2,
                                "tags": ["demo"],
                                "text": "Can we export to PDF?",
                            },
                            {
                                "id": "q2",
                                "status": "approved",
                                "pinned": True,
                                "upvotes": 7,
                                "author": "Finch",
                                "slide": 3,
                                "text": "What is the LAN latency?",
                            },
                        ],
                    },
                    "moderation_events": [
                        {
                            "ts": "2026-12-28T01:20:00+00:00",
                            "action": "clear_paints",
                            "target_name": "Duck",
                            "target_ip": "192.168.1.12",
                            "detail": "removed=3",
                        },
                        {
                            "ts": "2026-12-28T01:19:00+00:00",
                            "action": "mute",
                            "target_name": "Fox",
                            "target_ip": "192.168.1.13",
                            "detail": "duration=120s",
                        },
                    ],
                }
            )
            self.assertEqual(len(win.page_reports.qa_cards), 2)
            self.assertIs(win.page_reports.qa_stack.currentWidget(), win.page_reports.qa_scroll)
            # Pending card shows Approve & Decline, hides Mark Answered
            pending_card = next(c for c in win.page_reports.qa_cards if c.question_id == "q1")
            self.assertFalse(pending_card._btn_approve.isHidden())
            self.assertFalse(pending_card._btn_decline.isHidden())
            self.assertTrue(pending_card._btn_answer.isHidden())

            # Moderation feed renders friendly cards & supports category filtering
            self.assertEqual(len(win.page_reports.mod_cards), 2)
            self.assertIs(win.page_reports.mod_stack.currentWidget(), win.page_reports.mod_scroll)
            win.page_reports._set_mod_category("paint")
            self.assertEqual(len(win.page_reports.mod_cards), 1)
            self.assertEqual(win.page_reports.mod_cards[0]._badge.text(), "Paints Cleared")
        finally:
            win.close()
            srv.shutdown()
            srv.server_close()
            srv.state.close()
            t.join(timeout=2.0)

    def test_wayland_sway_smooth_inertial_touchpad_scrolling(self) -> None:
        from slider.qt_gui.animations import MotionConfig, SmoothScrollFilter

        motion = MotionConfig(reduce_motion=False)
        filt = SmoothScrollFilter(motion, enabled=True)

        area = QtWidgets.QScrollArea()
        area.resize(300, 200)
        inner = QtWidgets.QWidget()
        inner.setFixedSize(280, 2400)
        area.setWidget(inner)
        area.show()
        self._app.processEvents()

        vbar = area.verticalScrollBar()
        self.assertGreater(vbar.maximum(), 1000)

        def _send_wheel(
            phase: QtCore.Qt.ScrollPhase, px_y: int, ang_y: int, *, delay_s: float = 0.0
        ) -> bool:
            if delay_s > 0:
                time.sleep(delay_s)
            ev = QtGui.QWheelEvent(
                QtCore.QPointF(50, 50),
                QtCore.QPointF(50, 50),
                QtCore.QPoint(0, px_y),
                QtCore.QPoint(0, ang_y),
                QtCore.Qt.MouseButton.NoButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
                phase,
                False,
            )
            return filt.eventFilter(inner, ev)

        # 1. Exact Wayland/Sway sequence: ScrollBegin WITH non-zero delta, fast ScrollUpdate (|ang|>=120), ScrollEnd(0,0)
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollBegin, -18, -144))
        after_begin = vbar.value()
        self.assertGreater(after_begin, 0, "ScrollBegin delta must NOT be discarded on Wayland")

        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollUpdate, -26, -208, delay_s=0.014))
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollUpdate, -28, -224, delay_s=0.014))
        before_end = vbar.value()
        # Sway/wlroots emits TWO ScrollEnd events (vertical + horizontal wl_pointer.axis_stop);
        # the second duplicate ScrollEnd MUST NOT cancel the kinetic fling launched by the first!
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollEnd, 0, 0, delay_s=0.010))
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollEnd, 0, 0, delay_s=0.001))

        # Verify kinetic velocity launched and glides substantially further on subsequent ticks
        st = filt._states.get(id(vbar))
        self.assertIsNotNone(st)
        assert st is not None
        self.assertGreater(st.vel_px_s, 400.0)
        for _ in range(18):
            time.sleep(0.012)
            filt._tick()
        after_glide = vbar.value()
        self.assertGreater(
            after_glide,
            before_end + 80,
            f"Expected smooth inertial glide after ScrollEnd (before={before_end}, after={after_glide})",
        )

        # 2. Single-frame brisk flick (ScrollBegin -> immediate ScrollEnd) must also fling
        vbar.setValue(0)
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollBegin, -24, -192))
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollEnd, 0, 0, delay_s=0.012))
        st2 = filt._states.get(id(vbar))
        self.assertIsNotNone(st2)
        assert st2 is not None
        self.assertGreater(st2.vel_px_s, 200.0)

        # 3. Reduce UI animations bypasses filter immediately
        motion.reduce_motion = True
        filt.refresh_motion()
        self.assertEqual(len(filt._states), 0)
        self.assertFalse(_send_wheel(QtCore.Qt.ScrollPhase.ScrollUpdate, -12, -96))
        area.close()


if __name__ == "__main__":
    unittest.main()
