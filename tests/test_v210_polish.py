"""Regression & UI tests for Slider v2.10 UX polish, Live Q&A, Moderation Log & Inline Stage Player."""

from __future__ import annotations

import os
import unittest

from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.qa import QaInbox


class V210QaAndQtGuiTests(unittest.TestCase):
    """Verify v2.10 Q&A Mark Answered/Pin fixes, Moderation Log move, Start/Stop & inline Stage player."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6 import QtWidgets
        except ImportError as exc:
            raise unittest.SkipTest(f"PySide6 unavailable: {exc}") from exc
        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_qa_mark_answered_and_pin_state_updates_cleanly_with_left_upvote_and_divider(
        self,
    ) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.page_reports import QaQuestionCard, _qa_effective_status, _qa_is_pinned
        from slider.qt_gui.theme import get_theme

        inbox = QaInbox(enabled=True, moderation_required=False)
        item = inbox.submit(
            "Does Mark Answered immediately flip the card?", client_id="10.0.0.2", author="Sloth"
        )
        qid = item["id"]
        # Pin alias works identically to star
        pinned = inbox.moderate(qid, action="pin")
        assert pinned is not None
        self.assertTrue(_qa_is_pinned(pinned))
        # Answering sets answered=True while status stays 'approved'
        answered = inbox.moderate(qid, action="answer")
        assert answered is not None
        self.assertEqual(answered["status"], "approved")
        self.assertTrue(answered["answered"])
        self.assertEqual(_qa_effective_status(answered), "answered")

        tk = get_theme("dark")
        motion = MotionConfig(reduce_motion=True)
        card = QaQuestionCard(item, tk, motion)
        # Upvote pill is on the LEFT end (index 0 of outer QHBoxLayout)
        outer_lay = card.layout()
        assert outer_lay is not None
        self.assertIs(outer_lay.itemAt(0).widget(), card._vote_box)
        self.assertIsNotNone(card._action_divider)
        self.assertFalse(card._btn_answer.isHidden())
        self.assertTrue(card._btn_reopen.isHidden())

        # After Mark Answered, Mark Answered hides and Reopen appears immediately!
        card.update_question(answered, tk)
        self.assertTrue(card._btn_answer.isHidden())
        self.assertFalse(card._btn_reopen.isHidden())
        self.assertEqual(card._status_badge.text(), "Answered")

        # Unpin alias works cleanly
        unpinned = inbox.moderate(qid, action="unpin")
        assert unpinned is not None
        self.assertFalse(_qa_is_pinned(unpinned))
        card.close()

    def test_window_header_start_stop_automatic_role_moderation_in_dev_and_inline_stage_player(
        self,
    ) -> None:
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.page_session import QR_ROLES
        from slider.qt_gui.widgets import AnimatedActionDropdown
        from slider.qt_gui.window import SliderMainWindow
        from slider.server import create_server

        # 1. Role link "Default" is renamed to "Automatic"
        self.assertEqual(QR_ROLES[0], ("remote", "Automatic"))

        cfg = RemoteConfig(
            port=0, mode="presentation", enable_preview=False, token="v210-tok-123456", ephemeral=True
        )
        srv = create_server(cfg, MockBackend())
        try:
            backend = InProcessBackend(srv, remote_url="http://127.0.0.1:41458/v210-tok-123456/")
            win = SliderMainWindow(backend, app=self._app)
            win.resize(1320, 800)
            win.show()
            self._app.processEvents()
            try:
                # 2. Header button says concise "Stop" with padded rounded icon
                self.assertEqual(win.stop_btn.text(), "Stop")
                self.assertGreaterEqual(win.stop_btn.iconSize().width(), 22)

                # 3. Moderation Log moved out of Stage into Dev Workbench
                self.assertNotIn("moderation", win.page_reports._tab_keys)
                self.assertIn("moderation", win.page_dev._tab_keys)
                mod_idx = win.page_dev._tab_keys.index("moderation")
                self.assertEqual(win.page_dev._tab_labels[mod_idx], "Moderation Log")

                # 4. Stage Rehearsal button uses modern AnimatedActionDropdown (no raw triangle)
                self.assertIsInstance(win.page_room.rehearsal_menu_btn, AnimatedActionDropdown)
                self.assertEqual(win.page_room.rehearsal_menu_btn.text(), "Rehearsal")

                # 5. Stage Rehearsal player dock shows YouTube-style timeline + Play/Prev/Next + Remaining/Speed/Follow Live
                self.assertTrue(win.page_room.phase_badge.isHidden())
                self.assertFalse(win.page_room.visited_badge.isHidden())
                self.assertFalse(win.page_room.annotated_badge.isHidden())
                self.assertFalse(win.page_room.remaining_pill.isHidden())
                self.assertEqual(win.page_room.follow_live_btn.text(), "Follow Live")

                # Remaining/overtime calculation on inline remaining_pill
                srv.state.rehearsal.load_replay_dict(
                    {
                        "schema_version": 1,
                        "kind": "slider_rehearsal_replay",
                        "total_slides": 4,
                        "target_minutes": 3,
                        "elapsed_s": 210.0,
                        "timeline_total_s": 210.0,
                        "segments": [
                            {
                                "slide": 1,
                                "start_s": 0.0,
                                "end_s": 100.0,
                                "duration_s": 100.0,
                                "kind": "slide",
                            },
                            {
                                "slide": 2,
                                "start_s": 100.0,
                                "end_s": 210.0,
                                "duration_s": 110.0,
                                "kind": "slide",
                            },
                        ],
                    }
                )
                win.navigate_to("room")
                win.refresh_now()
                self._app.processEvents()
                # At 210s with 180s (3 min) target -> overtime "+00:30"
                self.assertEqual(win.page_room.remaining_pill.text(), "+00:30")
                # Scrubbing back to 60s -> "-02:00" left
                win.page_room._on_timeline_scrubbed(60.0)
                self.assertEqual(win.page_room.remaining_pill.text(), "-02:00")
            finally:
                win._force_quit = True
                win._poll_timer.stop()
                win._unsubscribe_event_bus()
                win.close()
        finally:
            srv.server_close()
            srv.state.close()


if __name__ == "__main__":
    unittest.main()
