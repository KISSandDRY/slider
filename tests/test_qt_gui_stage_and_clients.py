"""Consolidated Qt 6 GUI tests for Stage player, Live Q&A, Moderation, Clients, Settings & Standby."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _qt_test_helpers import close_qt_window, stub_fast_window_inspector
from _server_helpers import start_http_server, stop_http_server
from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.server import create_server

_HAS_PYSIDE6 = importlib.util.find_spec("PySide6") is not None


@unittest.skipUnless(_HAS_PYSIDE6, "PySide6 is not installed")
class QtGuiStageClientsAndSettingsTests(unittest.TestCase):
    """Share one clean offscreen SliderMainWindow across Stage, Clients, Settings, i18n & Standby tests."""

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6 import QtWidgets

        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.window import SliderMainWindow

        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        cfg = RemoteConfig(
            host="127.0.0.1", port=0, token="qt-stage-tok-999", lock_ip=True, ephemeral=True
        )
        cls._srv = create_server(cfg, MockBackend())
        stub_fast_window_inspector(cls._srv.state)
        cls._thread = start_http_server(cls._srv)
        cls._standby_flag = [False]
        cls._backend = InProcessBackend(
            cls._srv,
            remote_url=f"http://127.0.0.1:{cls._srv.server_address[1]}/qt-stage-tok-999/",
            standby_fns=(
                lambda: (cls._standby_flag.__setitem__(0, True), {"ok": True, "standby": True})[1],
                lambda: (cls._standby_flag.__setitem__(0, False), {"ok": True, "standby": False})[1],
                lambda: cls._standby_flag[0],
            ),
        )
        cls._win = SliderMainWindow(cls._backend, app=cls._app, owned_server=True)
        cls._win.resize(1280, 820)
        cls._win.show()
        cls._app.processEvents()

    @classmethod
    def tearDownClass(cls) -> None:
        close_qt_window(cls._win, cls._app)
        stop_http_server(cls._srv, cls._thread)

    def test_stage_player_live_monitor_overtime_and_drawings_replay(self) -> None:
        win = self._win
        self.assertEqual(win.page_reports._tab_keys, ["live", "rehearsal", "qa", "reports"])
        self.assertIn("moderation", win.page_dev._tab_keys)
        self.assertFalse(hasattr(win.page_room, "rehearsal_toggle_btn"))
        self.assertFalse(hasattr(win.page_room, "kpi_qa"))
        self.assertFalse(hasattr(win.page_room, "slide_spin"))
        self.assertTrue(win.page_room.scrubber_lbl.isHidden())
        win.page_room._refresh_review_canvas({"rehearsal": {"slides": []}})
        self.assertIn("drawings", win.page_room.preview_canvas._subtitle)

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
            {
                "slide": 3,
                "title": "Demo",
                "start_s": 90.0,
                "end_s": 110.0,
                "duration_s": 20.0,
                "kind": "slide",
            },
        ]
        win.page_room.refresh(
            {
                "presentation": {
                    "current_slide": 2,
                    "total_slides": 4,
                    "presentation_phase": "idle",
                    "deck_name": "Keynote",
                },
                "rehearsal": {
                    "enabled": True,
                    "running": False,
                    "elapsed_s": 95.0,
                    "timeline_total_s": 110.0,
                    "target_minutes": 1.0,
                    "slides": [
                        {"slide": 1, "title": "Intro", "seconds": 40.0, "visits": 1},
                        {"slide": 2, "title": "Deep Dive", "seconds": 35.0, "visits": 1},
                        {"slide": 3, "title": "Demo", "seconds": 20.0, "visits": 1},
                    ],
                    "segments": segs,
                },
            }
        )
        self.assertFalse(hasattr(win.page_room, "live_monitor"))
        track = win.page_room.timeline_track
        self.assertEqual(
            track._split_overtime_slices(segs[2]), [(55.0, 60.0, False), (60.0, 90.0, True)]
        )
        self.assertIn("Overtime", win.page_room.pace_badge.text())
        self.assertNotEqual(
            track._color_for_segment(segs[2], overtime=True).name(),
            track._color_for_segment(segs[3], overtime=True).name(),
        )

        # Scrub into idle gap + play/pause
        win.page_room._on_timeline_scrubbed(45.0)
        self.assertTrue(win.page_room._review_idle)
        self.assertFalse(win.page_room._follow_live)
        win.page_room._toggle_playback()
        self.assertTrue(win.page_room._playing)
        self.assertIn("Pause", win.page_room.play_btn.toolTip())
        self.assertEqual(win.page_room.play_btn.objectName(), "WarnBtn")
        win.page_room._toggle_playback()
        self.assertFalse(win.page_room._playing)

        # Unified Stage header updates live phase badge and deck label without a collapsible drawer
        win.page_room.refresh(
            {
                "presentation": {
                    "presentation_phase": "presenting",
                    "deck_name": "Keynote.pptx",
                    "current_slide": 2,
                    "total_slides": 4,
                },
                "rehearsal": {"enabled": True, "segments": segs, "timeline_total_s": 110.0},
            }
        )
        self.assertIn("Presenting", win.page_room.phase_badge.text())
        self.assertIn("Keynote.pptx", win.page_room.deck_lbl.text())

    def test_clients_list_role_borders_live_qa_fuzzy_and_moderation_feed(self) -> None:
        from PySide6 import QtWidgets

        from slider.qt_gui.page_clients import role_visual_spec
        from slider.qt_gui.widgets import StyledComboBox

        win = self._win
        self.assertIsInstance(win.page_clients._cards_lay, QtWidgets.QVBoxLayout)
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
        card0 = win.page_clients.client_cards[0]
        self.assertFalse(hasattr(card0, "_role_apply_btn"))
        self.assertIsInstance(card0._mute_combo, StyledComboBox)
        self.assertEqual(card0._os_badge.text(), "Android/Chrome")
        self.assertGreaterEqual(card0.maximumWidth(), 10000)
        self.assertEqual(win.page_clients.sort_combo.itemText(0), "Last Active")
        self.assertEqual(win.page_clients.mute_all_btn.text(), "Mute All")
        role_colors = {
            role_visual_spec(r, win._tokens)[1] for r in ("admin", "moderator", "presenter", "viewer")
        }
        self.assertEqual(len(role_colors), 4)

        # Live Q&A disabled hides top toggle; enabled shows cards + Fuzzy search
        win.page_reports.refresh({"qa": {"enabled": False, "items": []}, "moderation_events": []})
        self.assertTrue(win.page_reports.qa_toggle_btn.isHidden())
        qa_items = [
            {
                "id": "q1",
                "status": "pending",
                "upvotes": 4,
                "author": "Duck",
                "slide": 2,
                "text": "How does WebSocket reconnection handle firewalls?",
            },
            {
                "id": "q2",
                "status": "approved",
                "pinned": True,
                "upvotes": 7,
                "author": "Finch",
                "slide": 3,
                "text": "Can we export slides to PDF?",
            },
        ]
        mod_events = [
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
        ]
        win.page_reports.refresh(
            {"qa": {"enabled": True, "items": qa_items}, "moderation_events": mod_events}
        )
        self.assertFalse(win.page_reports.qa_toggle_btn.isHidden())
        self.assertEqual(len(win.page_reports.qa_cards), 2)
        pending_card = next(c for c in win.page_reports.qa_cards if c.question_id == "q1")
        self.assertFalse(pending_card._btn_approve.isHidden())
        self.assertTrue(pending_card._btn_answer.isHidden())

        win.page_reports.qa_search_mode_seg.set_current("regular", emit=True)
        win.page_reports.qa_search_edit.setText("ws recon")
        self.assertEqual(len(win.page_reports.qa_cards), 0)
        win.page_reports.qa_search_mode_seg.set_current("fuzzy", emit=True)
        self.assertEqual(len(win.page_reports.qa_cards), 1)
        self.assertEqual(win.page_reports.qa_cards[0].question_id, "q1")
        win.page_reports.qa_search_edit.clear()

        # Moderation category filter
        self.assertEqual(len(win.page_reports.mod_cards), 2)
        win.page_reports._set_mod_category("paint")
        self.assertEqual(len(win.page_reports.mod_cards), 1)
        self.assertEqual(win.page_reports.mod_cards[0]._badge.text(), "Paints Cleared")
        win.page_reports._set_mod_category("all")

    def test_settings_pickers_hints_ctrl_f_i18n_and_standby_ui(self) -> None:
        from PySide6 import QtCore

        from slider.qt_gui.i18n import VALID_LANGUAGES, tr_text
        from slider.qt_gui.widgets import HelpHintButton, StyledComboBox, ToggleSwitch
        from slider.qt_gui.window import NAV_ITEMS

        win = self._win
        pc = win.page_config
        self.assertEqual([k for k, _l, _i in NAV_ITEMS], ["home", "room", "clients", "config", "dev"])
        self.assertFalse(hasattr(pc, "auto_apply_chk"))
        self.assertIsInstance(pc.join_policy_combo, StyledComboBox)
        self.assertIsInstance(pc.log_level_combo, StyledComboBox)
        self.assertIsInstance(win.page_home.quick_tls_chk, ToggleSwitch)
        self.assertIsInstance(win.page_home.quick_qa_chk, ToggleSwitch)
        self.assertIsInstance(win.page_home.quick_rehearsal_chk, ToggleSwitch)
        self.assertIn("rehearsal", pc._sections)
        self.assertIn("input", pc._sections)
        self.assertTrue(pc._sections["input"].isAncestorOf(pc.backend_combo))
        self.assertFalse(pc._sections["privacy"].isAncestorOf(pc.backend_combo))

        for hidden_edit in (
            pc.deck_edit,
            pc.tls_cert_edit,
            pc.tls_key_edit,
            pc.log_file_edit,
            pc.config_file_edit,
        ):
            self.assertTrue(hidden_edit.isHidden())
        pc._log_file_picker.set_path("/tmp/custom-slider.log", emit=False)
        self.assertEqual(pc._log_file_picker.badge.text(), "custom-slider.log")
        self.assertGreaterEqual(len(pc.findChildren(HelpHintButton)), 8)

        # Auto Tab Title & Room Access live apply
        pc.room_mode_seg.set_current("multi", emit=True)
        self.assertFalse(self._srv.state.config.lock_ip)
        slide_idx = pc.auto_title_combo.findData("slide")
        self.assertGreaterEqual(slide_idx, 0)
        pc.auto_title_combo.setCurrentIndex(slide_idx)
        self.assertEqual(self._srv.state.config.auto_title_mode, "slide")

        # Ctrl+F routing & non-clipping placeholders
        win.navigate_to("clients")
        self.assertTrue(win.focus_active_search())
        win.navigate_to("room")
        win.page_reports.select_tab("qa")
        self.assertTrue(win.focus_active_search())
        win.navigate_to("dev")
        win.page_dev.tabs.setCurrentIndex(win.page_dev._tab_keys.index("moderation"))
        self.assertTrue(win.focus_active_search())
        win.navigate_to("config")
        self.assertTrue(win.focus_active_search())
        pc.settings_search_edit.setText("Theme")
        self.assertFalse(pc._sections["appearance"].isHidden())
        self.assertTrue(pc._sections["network"].isHidden())
        pc.settings_search_edit.clear()
        self.assertLessEqual(len(win.page_logs.log_search.placeholderText()), 24)
        self.assertLessEqual(len(win.page_dev.state_filter.placeholderText()), 26)
        self.assertLessEqual(len(win.page_reports.mod_search_edit.placeholderText()), 26)
        self.assertLessEqual(len(win.page_reports.qa_search_edit.placeholderText()), 24)

        # Comprehensive 7-locale i18n + RTL switch & clean revert to English
        for lang in VALID_LANGUAGES:
            if lang != "en":
                self.assertNotEqual(tr_text("Scan to Connect", lang=lang), "Scan to Connect")
                self.assertNotEqual(tr_text("Quick Setup", lang=lang), "Quick Setup")
                self.assertNotEqual(tr_text("Live Q&A", lang=lang), "Live Q&A")

        win._prefs.language = "uk"
        win.retranslate_ui()
        self.assertEqual(win.page_home.setup_title_lbl.text(), "Швидке налаштування")
        self.assertEqual(pc.language_combo.itemText(0), "English")
        win._prefs.language = "ar"
        win.retranslate_ui()
        self.assertEqual(win.layoutDirection(), QtCore.Qt.LayoutDirection.RightToLeft)
        win._prefs.language = "en"
        win.retranslate_ui()
        self.assertEqual(win.layoutDirection(), QtCore.Qt.LayoutDirection.LeftToRight)
        self.assertEqual(win.page_home.setup_title_lbl.text(), "Quick Setup")

        # Standby UI & context-aware Quit dialog
        self._standby_flag[0] = True
        win.refresh_now()
        self.assertEqual(win.hdr_status.text(), "Standby")
        self.assertEqual(win.status_dot._state, "standby")
        self.assertEqual(win.stop_btn.objectName(), "PrimaryBtn")
        captured: list[tuple[str, str]] = []
        with patch(
            "slider.qt_gui.window.confirm_danger",
            side_effect=lambda _p, title, _msg, confirm_label="": (
                captured.append((title, confirm_label)) or False
            ),
        ):
            win.request_stop_and_quit()
        self.assertEqual(captured, [("Quit Slider?", "Quit")])
        self._standby_flag[0] = False
        win.refresh_now()

        # Reduce UI animations stops active timers immediately
        prev_reduce = bool(win._prefs.reduce_motion)
        try:
            win._prefs.reduce_motion = True
            win._apply_preferences(win._prefs)
            self.assertEqual(win._motion.duration(200), 0)
            self.assertFalse(win.page_logs.rtt_chart.canvas._scroll_timer.isActive())
            self.assertFalse(win._scroll_filter._timer.isActive())
        finally:
            win._prefs.reduce_motion = prev_reduce
            win._apply_preferences(win._prefs)
            self._app.setProperty("slider_reduce_motion", False)


if __name__ == "__main__":
    unittest.main()
