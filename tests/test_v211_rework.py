"""Regression & feature tests for Slider v2.11 Stage split, Qt animations/settings & Rehearsal clock."""

from __future__ import annotations

import os
import unittest

from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.rehearsal import RehearsalTracker
from slider.server import create_server


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class RehearsalClockContinuityTests(unittest.TestCase):
    """Ensure Rehearsal elapsed_s never resets or freezes across slides or unfocused gaps."""

    def test_elapsed_does_not_reset_across_slide_changes_or_idle_phase_flicker(self) -> None:
        clk = FakeClock()
        trk = RehearsalTracker(enabled=True, target_minutes=5.0, initial_slide=1, clock=clk)
        trk.start(current_slide=1, slide_title="Intro")

        clk.advance(10.0)
        snap1 = trk.snapshot(total_slides=5)
        self.assertAlmostEqual(snap1["elapsed_s"], 10.0, delta=0.2)

        # Simulate brief non-presenting / unfocused phase while running
        trk.on_presentation_phase_change(False, slide_num=1)
        clk.advance(5.0)
        snap_idle = trk.snapshot(total_slides=5)
        self.assertGreaterEqual(snap_idle["elapsed_s"], 14.9)

        # Advancing to slide 2 must keep continuous elapsed_s (never reset to 10.0 or 0.0)
        trk.on_slide_change(2, title="Architecture")
        clk.advance(7.0)
        snap2 = trk.snapshot(total_slides=5)
        self.assertGreaterEqual(snap2["elapsed_s"], 21.9)
        self.assertAlmostEqual(snap2["current_slide_elapsed_s"], 7.0, delta=0.2)

        # Explicit pause freezes elapsed_s; reset clears it back to 0.0
        trk.pause()
        clk.advance(20.0)
        snap_paused = trk.snapshot(total_slides=5)
        self.assertAlmostEqual(snap_paused["elapsed_s"], snap2["elapsed_s"], delta=0.2)

        snap_reset = trk.reset(current_slide=1, restart=False)
        self.assertEqual(snap_reset["elapsed_s"], 0.0)

    def test_state_trigger_action_and_jump_sync_rehearsal_slide(self) -> None:
        cfg = RemoteConfig(
            port=0,
            mode="presentation",
            enable_preview=False,
            rehearsal_mode=True,
            token="v211-reh-tok123",
        )
        srv = create_server(cfg, MockBackend())
        try:
            from slider.window_info import WindowInfo

            show_win = WindowInfo(
                title="Presenting: Talk.pptx",
                app_id="impress",
                icon_key="impress",
                is_fullscreen=True,
                source="sway",
                window_role="audience_slideshow",
            )
            srv.state.window_inspector.get_active_window = lambda force_refresh=False: show_win  # type: ignore[method-assign]
            srv.state.rehearsal.start(current_slide=1)
            srv.state.jump_to_slide(3, client_ip="127.0.0.1")
            snap = srv.state.rehearsal.snapshot()
            self.assertEqual(snap["current_slide"], 3)
        finally:
            srv.server_close()
            srv.state.close()


class QtGuiV211Tests(unittest.TestCase):
    """Qt 6 Host GUI regression tests for v2.11 features and bug fixes."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6 import QtWidgets
        except ImportError as exc:  # pragma: no cover
            raise unittest.SkipTest("PySide6 not installed") from exc
        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_stage_split_live_and_rehearsal_plus_in_app_qa_toast(self) -> None:
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.page_room import LiveStagePage, RoomToolsPage
        from slider.qt_gui.window import SliderMainWindow

        cfg = RemoteConfig(
            port=0,
            mode="presentation",
            enable_preview=False,
            qa_enabled=True,
            token="v211-qt-tok123",
            ephemeral=True,
        )
        srv = create_server(cfg, MockBackend())
        try:
            backend = InProcessBackend(srv, remote_url="http://127.0.0.1:41458/v211-qt-tok123/")
            win = SliderMainWindow(backend, app=self._app)
            win.resize(1320, 820)
            win.show()
            self._app.processEvents()
            try:
                # 1. Stage tabs split cleanly into Live | Rehearsal | Live Q&A | Reports
                self.assertEqual(win.page_reports._tab_keys, ["live", "rehearsal", "qa", "reports"])
                self.assertEqual(
                    win.page_reports._tab_labels, ["Live", "Rehearsal", "Live Q&&A", "Reports"]
                )
                self.assertIsInstance(win.page_live, LiveStagePage)
                self.assertIsInstance(win.page_room, RoomToolsPage)

                # 2. Rehearsal player restores YouTube-style controls (Play/Pause + timecode + Follow Live)
                self.assertEqual(win.page_room.play_btn.text(), "Play")
                self.assertEqual(win.page_room.follow_live_btn.text(), "Follow Live")
                self.assertFalse(win.page_room.timecode_lbl.isHidden())
                self.assertFalse(win.page_room.visited_badge.isHidden())

                # 3. Bold rounded Stop icon at 28x20 with custom SVG bypass
                from slider.qt_gui.icons import _PREFER_CUSTOM_SVG

                self.assertIn("stop_round", _PREFER_CUSTOM_SVG)
                self.assertIn("play_round", _PREFER_CUSTOM_SVG)
                self.assertEqual(win.stop_btn.text(), "Stop")
                self.assertEqual(win.stop_btn.iconSize().width(), 28)
                self.assertEqual(win.stop_btn.iconSize().height(), 20)

                # 4. In-app Qt toast fires when a new client Q&A question arrives (no OS notification)
                toasts: list[tuple[str, str, str | None]] = []
                orig_toast = win.show_toast
                win.show_toast = lambda msg, kind="info", title=None: toasts.append((msg, kind, title))  # type: ignore[method-assign]
                try:
                    win.refresh_now()
                    toasts.clear()
                    srv.state.qa.submit(
                        "Can we share the deck?",
                        client_id="198.51.100.77",
                        author="Fox",
                        slide_num=2,
                    )
                    win.refresh_now()
                    self.assertTrue(
                        any("New Q&A" in (t or "") and "Fox" in m for m, _k, t in toasts),
                        f"Expected in-app Q&A toast, got {toasts!r}",
                    )
                finally:
                    win.show_toast = orig_toast  # type: ignore[method-assign]
            finally:
                win._force_quit = True
                win._poll_timer.stop()
                win._unsubscribe_event_bus()
                win.close()
        finally:
            srv.server_close()
            srv.state.close()

    def test_sidebar_fixed_anchor_segmented_single_theme_settings_pin_and_empty_state_height(
        self,
    ) -> None:
        from slider.qt_gui.animations import _AnimatedNavButton
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.window import SliderMainWindow

        cfg = RemoteConfig(
            port=0, mode="presentation", enable_preview=False, token="v211-qt-ui-123", ephemeral=True
        )
        srv = create_server(cfg, MockBackend())
        try:
            backend = InProcessBackend(srv, remote_url="http://127.0.0.1:41458/v211-qt-ui-123/")
            win = SliderMainWindow(backend, app=self._app)
            win.resize(1320, 820)
            win.show()
            self._app.processEvents()
            try:
                # 1. Sidebar uses custom-painted _AnimatedNavButton keeping icon anchor fixed
                #    and Theme defaults to System in Settings
                self.assertEqual(win._prefs.theme, "system")
                self.assertEqual(win.page_config.theme_seg.current_key(), "system")
                home_btn = win.nav_rail._buttons["home"]
                self.assertIsInstance(home_btn, _AnimatedNavButton)
                self.assertEqual(home_btn._ICON_ANCHOR_X, 13)
                win.nav_rail.set_collapsed(True)
                win.nav_rail._set_rail_width(win.nav_rail._collapsed_width)
                self.assertEqual(home_btn._label_opacity, 0.0)
                win.nav_rail.set_collapsed(False)
                win.nav_rail._set_rail_width(win.nav_rail._expanded_width)
                self.assertEqual(home_btn._label_opacity, 1.0)

                # 2. First open of Settings never highlights multiple themes in SegmentedControl
                win.navigate_to("config")
                self._app.processEvents()
                seg = win.page_config.theme_seg
                seg._snap()
                active_btn = seg._buttons[seg.current_key()]
                self.assertEqual(round(seg._thumb_x), active_btn.x())
                self.assertEqual(round(seg._thumb_w), active_btn.width())

                # 3. UI Refresh Interval removed from Settings -> Appearance
                self.assertFalse(hasattr(win.page_config, "telemetry_combo"))

                # 4. Dynamic Enable PIN button generates random PIN, reveals editable input & flips to Disable PIN
                self.assertEqual(win.page_config.pin_enable_btn.text(), "Enable PIN")
                self.assertTrue(win.page_config._pin_input_wrap.isHidden())
                win.page_config.pin_enable_btn.click()
                self._app.processEvents()
                self.assertEqual(win.page_config.pin_enable_btn.text(), "Disable PIN")
                self.assertFalse(win.page_config._pin_input_wrap.isHidden())
                self.assertGreaterEqual(len(win.page_config.join_pin_edit.text().strip()), 4)
                win.page_config.pin_enable_btn.click()
                self._app.processEvents()
                self.assertEqual(win.page_config.pin_enable_btn.text(), "Enable PIN")
                self.assertEqual(win.page_config.join_pin_edit.text(), "")

                # 5. EmptyStateWidget height accommodates wrapped subtitle without clipping
                empty = win.page_logs.client_rtt_empty
                self.assertGreaterEqual(
                    win.page_logs.client_rtt_stack.minimumHeight(),
                    empty.minimumSizeHint().height(),
                )

                # 6. Toast title & body colors re-theme immediately on live Light -> Dark switches
                from slider.qt_gui.theme import THEMES

                win._toast.set_theme(THEMES["light"])
                win.show_toast("Theme: Light", "info")
                self._app.processEvents()
                self.assertGreaterEqual(len(win._toast._toasts), 1)
                frame = win._toast._toasts[-1]
                title_lbl = win._toast._toast_parts[id(frame)][0]
                self.assertIn(THEMES["light"].text, title_lbl.styleSheet())
                win._toast.set_theme(THEMES["dark"])
                self.assertIn(THEMES["dark"].text, title_lbl.styleSheet())

                # 7. SegmentedControl restores sliding animation after Reduce UI animations toggle ON -> OFF
                from PySide6 import QtCore, QtWidgets

                win._motion.reduce_motion = True
                win.page_config.theme_seg.set_current("light", emit=False)
                self.assertNotEqual(
                    win.page_config.theme_seg._anim_group.state(),
                    QtCore.QAbstractAnimation.State.Running,
                )
                win._motion.reduce_motion = False
                win.page_config.theme_seg.set_current("dark", emit=False)
                self.assertEqual(
                    win.page_config.theme_seg._anim_group.state(),
                    QtCore.QAbstractAnimation.State.Running,
                )

                # 8. HeaderPowerButton morphs smoothly between Stop (0.0) and Start (1.0),
                #    surviving consecutive _sync_standby_button() refreshes without cancelling animation
                from slider.qt_gui.widgets import HeaderPowerButton, PlayPauseMorphButton

                self.assertIsInstance(win.stop_btn, HeaderPowerButton)
                win.stop_btn.set_standby(False, animate=False)
                win.stop_btn.set_standby(True, animate=True)
                self.assertEqual(
                    win.stop_btn._morph_anim.state(),
                    QtCore.QAbstractAnimation.State.Running,
                )
                # Redundant same-state sync must NOT cancel the running morph animation
                win.stop_btn.set_standby(True, animate=True)
                self.assertEqual(
                    win.stop_btn._morph_anim.state(),
                    QtCore.QAbstractAnimation.State.Running,
                )
                win.stop_btn.set_standby(True, animate=False)
                self.assertAlmostEqual(win.stop_btn._morph, 1.0, delta=0.01)
                win.stop_btn.set_standby(False, animate=False)
                self.assertAlmostEqual(win.stop_btn._morph, 0.0, delta=0.01)

                # 9. Rehearsal Play/Pause button keeps identical fixed width & morphs smoothly
                play_btn = win.page_room.play_btn
                self.assertIsInstance(play_btn, PlayPauseMorphButton)
                w_play = play_btn.width()
                play_btn.set_playing(True, animate=False)
                self.assertEqual(play_btn.text(), "Pause")
                self.assertEqual(play_btn.width(), w_play)
                play_btn.set_playing(False, animate=False)
                self.assertEqual(play_btn.text(), "Play")
                self.assertEqual(play_btn.width(), w_play)

                # 10. Theme SegmentedControl stays animating even when emit=True triggers full theme switch
                win.navigate_to("config")
                self._app.processEvents()
                win.page_config.theme_seg.set_current("dark", emit=False)
                self._app.processEvents()
                win.page_config.theme_seg.set_current("light", emit=True)
                self.assertEqual(
                    win.page_config.theme_seg._anim_group.state(),
                    QtCore.QAbstractAnimation.State.Running,
                )

                # 11. Firewall auto-open failure notifies the user in GUI once (deduplicated)
                def _fw_toasts() -> list[QtWidgets.QWidget]:
                    return [
                        toast
                        for toast in win._toast._toasts
                        if any(
                            "Firewall Port Not Opened" in lbl.text()
                            for lbl in toast.findChildren(QtWidgets.QLabel)
                        )
                    ]

                self.assertEqual(len(_fw_toasts()), 0)
                srv.state.set_firewall_status(
                    state="failed",
                    opened=False,
                    failed=True,
                    manager="firewalld",
                    port=41458,
                    reason="Authorization failed. Make sure polkit agent is running.",
                    command="sudo firewall-cmd --zone=home --add-port=41458/tcp",
                )
                win.refresh_now()
                self._app.processEvents()
                fw_matches = _fw_toasts()
                self.assertEqual(len(fw_matches), 1)
                fw_texts = [lbl.text() for lbl in fw_matches[0].findChildren(QtWidgets.QLabel)]
                self.assertTrue(any("Firewall Port Not Opened" in t for t in fw_texts))
                self.assertTrue(any("41458" in t and "firewall-cmd" in t for t in fw_texts))
                # Subsequent refresh must NOT spam duplicate firewall notifications
                win.refresh_now()
                self._app.processEvents()
                self.assertEqual(len(_fw_toasts()), 1)
            finally:
                win._force_quit = True
                win._poll_timer.stop()
                win._unsubscribe_event_bus()
                win.close()
        finally:
            srv.server_close()
            srv.state.close()

    def test_qa_client_can_delete_own_question_but_not_others(self) -> None:
        from slider.qa import QaInbox

        inbox = QaInbox(enabled=True)
        q1 = inbox.submit("My question?", client_id="alice", author="Alice")
        q2 = inbox.submit("Someone else's?", client_id="bob", author="Bob")
        snap_alice = inbox.snapshot(client_id="alice")
        by_id = {it["id"]: it for it in snap_alice["items"]}
        self.assertTrue(by_id[q1["id"]]["is_mine"])
        self.assertFalse(by_id[q2["id"]]["is_mine"])

        with self.assertRaises(PermissionError):
            inbox.delete_own(q2["id"], client_id="alice")

        removed = inbox.delete_own(q1["id"], client_id="alice")
        self.assertEqual(removed["id"], q1["id"])
        snap_after = inbox.snapshot(client_id="alice")
        self.assertEqual([it["id"] for it in snap_after["items"]], [q2["id"]])

    def test_http_qa_delete_own_endpoint(self) -> None:
        import json
        import threading
        import urllib.error
        import urllib.request

        cfg = RemoteConfig(
            mode="presentation",
            backend="mock",
            host="127.0.0.1",
            port=0,
            token="qadel-token-1234",
            tls=False,
            enable_mdns=False,
            enable_preview=False,
            enable_overlay=False,
            qa_enabled=True,
            lock_ip=False,
        )
        srv = create_server(cfg, MockBackend())
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            port = srv.server_address[1]
            base = f"http://127.0.0.1:{port}/{cfg.token}"
            # Submit a question as this loopback client
            req = urllib.request.Request(
                f"{base}/api/qa/submit",
                data=json.dumps({"text": "Can I delete this?"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body["ok"])
            qid = body["item"]["id"]
            self.assertTrue(any(it["id"] == qid and it["is_mine"] for it in body["qa"]["items"]))

            # Inject another client's question directly and verify HTTP 403 on cross-client delete
            other = srv.state.qa.submit("Other user Q", client_id="other-cid", author="Other")
            req_forbid = urllib.request.Request(
                f"{base}/api/qa/delete",
                data=json.dumps({"id": other["id"]}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req_forbid, timeout=3)
            self.assertEqual(ctx.exception.code, 403)

            # Delete own question succeeds and removes it from snapshot
            req_del = urllib.request.Request(
                f"{base}/api/qa/delete",
                data=json.dumps({"id": qid}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"},
                method="POST",
            )
            with urllib.request.urlopen(req_del, timeout=3) as resp:
                del_body = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(del_body["ok"])
            self.assertEqual(del_body["deleted"], qid)
            self.assertFalse(any(it["id"] == qid for it in del_body["qa"]["items"]))
        finally:
            srv.shutdown()
            srv.server_close()
            srv.state.close()

    def test_overlay_resumes_cleanly_after_standby_stop_for_laser_and_ink(self) -> None:
        from slider.overlay import ScreenOverlayController

        pushes: list[tuple[str, dict[str, object]]] = []

        class FakeOverlayBackend:
            def __init__(self) -> None:
                self.started = False
                self.stopped = False

            def start(self) -> None:
                self.started = True

            def push_state(self, snapshot: dict[str, object]) -> None:
                pushes.append(("state", dict(snapshot)))

            def push_laser(self, laser: dict[str, object]) -> None:
                pushes.append(("laser", dict(laser)))

            def stop(self) -> None:
                self.stopped = True

        ctrl = ScreenOverlayController(
            enabled=True, backend_factory=lambda: (FakeOverlayBackend(), "fake")
        )
        try:
            self.assertTrue(ctrl.can_render)
            ctrl.push_laser({"active": True, "x": 0.4, "y": 0.6}, strokes_version=0)
            import time

            deadline = time.monotonic() + 1.5
            while not pushes and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(any(k == "laser" for k, _ in pushes))

            # Simulate Standby Stop -> overlay stops
            ctrl.stop()
            self.assertFalse(ctrl.can_render)

            # Simulate Start from Standby -> overlay must re-arm and render new laser frames!
            pushes.clear()
            ctrl.reset_for_resume(enabled=True)
            self.assertTrue(ctrl.can_render)
            ctrl.push_laser({"active": True, "x": 0.7, "y": 0.3}, strokes_version=0)
            deadline = time.monotonic() + 1.5
            while not pushes and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(
                any(k == "laser" and d.get("active") is True for k, d in pushes),
                f"Expected laser frame after Standby resume, got: {pushes}",
            )
        finally:
            ctrl.stop()

    def test_linux_system_theme_detection_and_persistence(self) -> None:
        from pathlib import Path
        import tempfile

        from slider.qt_gui.theme import (
            GuiPreferences,
            _detect_linux_system_theme,
            load_gui_preferences,
            save_gui_preferences,
        )

        # Default preference is always "system"
        self.assertEqual(GuiPreferences().theme, "system")

        # GTK_THEME env var detection
        self.assertEqual(_detect_linux_system_theme(env={"GTK_THEME": "Adwaita:dark"}), "dark")
        self.assertEqual(_detect_linux_system_theme(env={"GTK_THEME": "Adwaita:light"}), "light")

        # GTK settings.ini detection (Sway/wlroots without portal dark bit)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_home = Path(tmp)
            gtk3 = tmp_home / ".config" / "gtk-3.0"
            gtk3.mkdir(parents=True)
            (gtk3 / "settings.ini").write_text(
                "[Settings]\ngtk-theme-name=adw-gtk3-dark\n", encoding="utf-8"
            )
            self.assertEqual(_detect_linux_system_theme(env={}, home=tmp_home), "dark")

            # Persistence round-trip: changing System -> Dark survives restart
            prefs_file = tmp_home / "prefs.json"
            p = GuiPreferences(theme="dark")
            self.assertTrue(save_gui_preferences(p, ephemeral=False, path=prefs_file))
            reloaded = load_gui_preferences(ephemeral=False, path=prefs_file)
            self.assertEqual(reloaded.theme, "dark")


if __name__ == "__main__":
    unittest.main()
