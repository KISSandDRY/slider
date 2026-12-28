"""Tests for Slider v2.6 GUI & Rehearsal polish (dropdown wheel lock, pickers, Ctrl+F, slide drawings)."""

from __future__ import annotations

import os
import threading
import time
import unittest

from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.ctl import LoopbackControlClient
from slider.server import create_server
from slider.session_file import LocalSessionInfo

try:
    from PySide6 import QtCore, QtGui, QtWidgets

    HAS_PYSIDE6 = True
except ImportError:
    HAS_PYSIDE6 = False


class V26BackendRehearsalAndDrawingsTests(unittest.TestCase):
    """Verify Rehearsal arming without auto-start and Stage slide-review drawing persistence."""

    def test_rehearsal_enable_arms_without_auto_start_and_records_slide_drawings(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="v26-tok", ephemeral=True)
        backend = MockBackend()
        backend.start()
        srv = create_server(cfg, backend)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            st = srv.state
            # Enabling rehearsal arms it without starting the timer immediately
            snap_en = st.control_rehearsal("enable")
            self.assertTrue(snap_en["enabled"])
            self.assertFalse(snap_en["running"])

            # Configure target before pressing Start
            st.control_rehearsal("configure", target_minutes=5.0, has_target=True)
            st.set_client_paint_enabled(True)
            st.annotations.set_active_slide("1:3")
            st.handle_annotation_action(
                {
                    "op": "begin",
                    "slide_key": "1:3",
                    "tool": "pen",
                    "color": "#ef4444",
                    "width": 0.006,
                    "points": [[0.2, 0.2], [0.4, 0.4]],
                },
                client_ip="198.51.100.22",
            )

            # Even when current deck_id is 0 (deck closed), slide_review_data finds slide 3 drawings
            review = st.get_slide_review_data(3)
            self.assertEqual(review["slide"], 3)
            self.assertEqual(len(review["strokes"]), 1)
            self.assertGreaterEqual(review["annotated_slides"], 1)

            # Clearing live annotations still preserves recorded rehearsal drawings for replay
            st.annotations.clear_all()
            review_after_clear = st.get_slide_review_data(3)
            self.assertEqual(len(review_after_clear["strokes"]), 1)

            # Attached DaemonBackend fetches the same slide review over loopback HTTP API
            sess = LocalSessionInfo(
                pid=os.getpid(),
                host="127.0.0.1",
                port=srv.server_address[1],
                connect_host="127.0.0.1",
                is_tls=False,
                tls_sha256="",
                token="v26-tok",
                ctl_secret=st.ctl_secret,
                invite_url=f"http://127.0.0.1:{srv.server_address[1]}/v26-tok/",
                mode="presentation",
                admin_mode="first",
                started_at=time.time(),
            )
            client = LoopbackControlClient(sess)
            api_data = client._request_json("GET", "api/admin/stage/slide-review?slide=3")
            self.assertTrue(api_data.get("ok"))
            self.assertEqual(len(api_data.get("strokes") or []), 1)
        finally:
            srv.shutdown()
            srv.server_close()
            srv.state.close()
            backend.stop()
            t.join(timeout=2.0)


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 not installed")
class V26QtGuiPolishTests(unittest.TestCase):
    """Offscreen Qt 6 tests for dropdown wheel lock, Settings pickers/hints, Q&A & Ctrl+F."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_dropdown_ignores_wheel_and_settings_pickers_hints_stage_qa_ctrl_f(self) -> None:
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.widgets import HelpHintButton, StyledComboBox
        from slider.qt_gui.window import SliderMainWindow

        cfg = RemoteConfig(host="127.0.0.1", port=0, token="qt-v26-tok", ephemeral=True)
        backend = MockBackend()
        backend.start()
        srv = create_server(cfg, backend)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        bridge = InProcessBackend(
            srv, remote_url=f"http://127.0.0.1:{srv.server_address[1]}/qt-v26-tok/"
        )
        win = SliderMainWindow(bridge, app=self._app, owned_server=True)
        try:
            win.resize(1300, 820)
            win.show()
            self._app.processEvents()

            # 1. StyledComboBox ignores wheel events (no accidental value changes!)
            combo = StyledComboBox()
            combo.addItems(["Alpha", "Beta", "Gamma"])
            combo.setCurrentIndex(1)
            ev = QtGui.QWheelEvent(
                QtCore.QPointF(10, 10),
                QtCore.QPointF(10, 10),
                QtCore.QPoint(0, 0),
                QtCore.QPoint(0, -120),
                QtCore.Qt.MouseButton.NoButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
                QtCore.Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            combo.wheelEvent(ev)
            self.assertFalse(ev.isAccepted())
            self.assertEqual(combo.currentIndex(), 1)

            # 2. Settings path inputs are hidden behind clean picker buttons + '?' help hints exist
            pc = win.page_config
            for hidden_edit in (
                pc.deck_edit,
                pc.tls_cert_edit,
                pc.tls_key_edit,
                pc.log_file_edit,
                pc.config_file_edit,
            ):
                self.assertTrue(hidden_edit.isHidden())
            pc._log_file_picker.set_path("/tmp/custom-slider.log", emit=False)
            self.assertEqual(pc.log_file_edit.text(), "/tmp/custom-slider.log")
            self.assertEqual(pc._log_file_picker.badge.text(), "custom-slider.log")
            hints = pc.findChildren(HelpHintButton)
            self.assertGreaterEqual(len(hints), 8)

            # 3. Stage hides bottom redundant scrubber_lbl & uses 'drawings' wording
            self.assertTrue(win.page_room.scrubber_lbl.isHidden())
            win.page_room._refresh_review_canvas({"rehearsal": {"slides": []}})
            self.assertIn("drawings", win.page_room.preview_canvas._subtitle)

            # 4. Live Q&A hides top Enable button when Q&A is disabled, shows Disable when enabled
            win.page_reports.refresh({"qa": {"enabled": False, "items": []}, "moderation_events": []})
            self.assertTrue(win.page_reports.qa_toggle_btn.isHidden())
            win.page_reports.refresh({"qa": {"enabled": True, "items": []}, "moderation_events": []})
            self.assertFalse(win.page_reports.qa_toggle_btn.isHidden())

            # 5. Global Ctrl+F routes to active page's search bar
            win.navigate_to("clients")
            self.assertTrue(win.focus_active_search())

            win.navigate_to("room")
            win.page_reports.tabs.setCurrentIndex(1)  # Live Q&A
            self.assertTrue(win.focus_active_search())

            win.page_reports.tabs.setCurrentIndex(2)  # Moderation
            self.assertTrue(win.focus_active_search())

            win.navigate_to("config")
            self.assertTrue(win.focus_active_search())
            pc.settings_search_edit.setText("Refresh")
            self.assertFalse(pc._sections["appearance"].isHidden())
            self.assertTrue(pc._sections["network"].isHidden())

            # 6. Concise non-clipping search placeholders across Logs, State, Moderation & Q&A
            self.assertLessEqual(len(win.page_logs.log_search.placeholderText()), 24)
            self.assertLessEqual(len(win.page_dev.state_filter.placeholderText()), 26)
            self.assertLessEqual(len(win.page_reports.mod_search_edit.placeholderText()), 26)
            self.assertLessEqual(len(win.page_reports.qa_search_edit.placeholderText()), 24)

            # 7. Live Q&A Regular vs Fuzzy search + default_search_mode sync
            qa_items = [
                {
                    "id": "q1",
                    "text": "How does WebSocket reconnection handle firewalls?",
                    "author": "Fox",
                    "status": "approved",
                    "upvotes": 4,
                    "slide_num": 3,
                    "tags": ["network"],
                },
                {
                    "id": "q2",
                    "text": "Can we export presentation slides to PDF?",
                    "author": "Owl",
                    "status": "approved",
                    "upvotes": 1,
                    "slide_num": 7,
                    "tags": ["export"],
                },
            ]
            win.page_reports.refresh(
                {"qa": {"enabled": True, "items": qa_items}, "moderation_events": []}
            )
            win.page_reports.qa_search_mode_seg.set_current("regular", emit=True)
            win.page_reports.qa_search_edit.setText("ws recon")
            self.assertEqual(len(win.page_reports.qa_cards), 0)
            win.page_reports.qa_search_mode_seg.set_current("fuzzy", emit=True)
            self.assertEqual(len(win.page_reports.qa_cards), 1)
            self.assertEqual(win.page_reports.qa_cards[0].question_id, "q1")
            win.page_reports.set_default_search_mode("regular")
            self.assertEqual(win.page_reports.qa_search_mode_seg.current_key(), "regular")
            win.page_reports.qa_search_edit.clear()

            # 8. Smooth Qt chart keeps prefix cushion across shifts so ends never teleport
            chart_canvas = win.page_logs.rtt_chart.canvas
            win._motion.reduce_motion = False
            base_hist = [
                {"ts": 1000 + i * 1000, "rtt_ms": 10.0 + (i % 5), "jitter_ms": 1.0} for i in range(36)
            ]
            win.page_logs.rtt_chart.update_history(base_hist)
            self.assertGreater(len(chart_canvas._render_data[0]), chart_canvas._VISIBLE_SLOTS)
            # Push 2 consecutive new samples while previous glide is still in-flight
            base_hist.append({"ts": 37_000, "rtt_ms": 18.0, "jitter_ms": 2.0})
            win.page_logs.rtt_chart.update_history(base_hist)
            base_hist.append({"ts": 38_000, "rtt_ms": 22.0, "jitter_ms": 2.5})
            win.page_logs.rtt_chart.update_history(base_hist)
            self.assertGreater(chart_canvas._scroll_offset, 1.5)
            # Even with scroll_offset > 1.5, render_data has enough left cushion to cover pad_l
            extra_slots = len(chart_canvas._render_data[0]) - chart_canvas._VISIBLE_SLOTS
            self.assertGreater(float(extra_slots), chart_canvas._scroll_offset)
            # A non-shift update does NOT snap scroll_offset back to 0
            offset_before = chart_canvas._scroll_offset
            base_hist[-1]["rtt_ms"] = 22.1
            win.page_logs.rtt_chart.update_history(base_hist)
            self.assertAlmostEqual(chart_canvas._scroll_offset, offset_before, places=2)

            # 9. Comprehensive Qt GUI i18n translates pages live across all 7 locales & reverts cleanly
            from slider.qt_gui.i18n import VALID_LANGUAGES, tr_text

            for lang in VALID_LANGUAGES:
                if lang == "en":
                    continue
                self.assertNotEqual(tr_text("Scan to Connect", lang=lang), "Scan to Connect")
                self.assertNotEqual(tr_text("Quick Session Setup", lang=lang), "Quick Session Setup")
                self.assertNotEqual(tr_text("Live Q&A", lang=lang), "Live Q&A")

            win._prefs.language = "uk"
            win.retranslate_ui()
            self.assertEqual(win.page_home.qr_card.title_label.text(), "Скануйте для входу")
            self.assertEqual(
                win.page_config.settings_search_edit.placeholderText(), "Пошук налаштувань… (Ctrl+F)"
            )
            # Native language names stay intact in Interface Language combo
            self.assertEqual(win.page_config.language_combo.itemText(0), "English")

            # RTL switches cleanly on Arabic and reverts to exact English on 'en'
            win._prefs.language = "ar"
            win.retranslate_ui()
            self.assertEqual(win.layoutDirection(), QtCore.Qt.LayoutDirection.RightToLeft)
            win._prefs.language = "en"
            win.retranslate_ui()
            self.assertEqual(win.layoutDirection(), QtCore.Qt.LayoutDirection.LeftToRight)
            self.assertEqual(win.page_home.qr_card.title_label.text(), "Scan to Connect")
        finally:
            win.close()
            srv.shutdown()
            srv.server_close()
            srv.state.close()
            backend.stop()
            t.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
