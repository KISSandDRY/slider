"""Comprehensive unit & offscreen Qt GUI tests for Slider v2.8 rework."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from slider.backends.mock import MockBackend
from slider.config import MODES, RemoteConfig
from slider.ctl import ControlError, ctl_main
from slider.launch_mode import _count_external_win32_console_pids
from slider.rehearsal import RehearsalTracker
from slider.state import ServerState
from slider.window_info import (
    parse_hyprctl_clients_presentation,
    parse_sway_tree_presentation,
)

try:
    from PySide6 import QtCore, QtGui, QtWidgets

    HAS_PYSIDE6 = True
except ImportError:
    HAS_PYSIDE6 = False


class V28BackendAndCliTests(unittest.TestCase):
    def test_win32_console_pid_classifier_excludes_pyinstaller_bootloader_and_conhost(self) -> None:
        exe = r"C:\Users\demo\Downloads\slider.exe"
        images = {
            1000: exe,  # PyInstaller bootloader parent
            1001: exe,  # Self process
            1002: r"C:\Windows\System32\conhost.exe",
            1003: r"C:\Program Files\WindowsApps\OpenConsole.exe",
        }
        ext = _count_external_win32_console_pids(
            [1000, 1001, 1002, 1003],
            self_pid=1001,
            self_exe=exe,
            pid_to_image=lambda pid: images.get(pid, ""),
        )
        # 1 == own console only (PyInstaller bootloader + conhost excluded -> auto-launch GUI)
        self.assertEqual(ext, 1)

        images_cli = dict(images)
        images_cli[2000] = r"C:\Windows\System32\cmd.exe"
        ext_cli = _count_external_win32_console_pids(
            [1000, 1001, 1002, 2000],
            self_pid=1001,
            self_exe=exe,
            pid_to_image=lambda pid: images_cli.get(pid, ""),
        )
        # 2 == external interactive shell attached -> stay in CLI
        self.assertEqual(ext_cli, 2)

    def test_remote_mode_removes_redundant_prev_next_esc_actions(self) -> None:
        remote_ids = [a.id for a in MODES["remote"].actions]
        self.assertEqual(remote_ids, ["vol_down", "play_pause", "vol_up"])
        for removed in ("prev", "next", "exit"):
            self.assertNotIn(removed, remote_ids)

    def test_randomized_mac_roaming_deduplicates_client_entries_by_device_id(self) -> None:
        cfg = RemoteConfig(mode="presentation", token="tok-roam", lock_ip=False, enable_preview=False)
        state = ServerState(cfg, MockBackend())
        try:
            ok1 = state.access.authorize("tok-roam", "192.168.1.10", user_agent="Android/Chrome")
            self.assertTrue(ok1)
            tok = state.access.get_client_cookie_for_ip("192.168.1.10")
            self.assertTrue(tok)
            state.presence.record_client_activity("192.168.1.10")
            state.client_resolver.observe("192.168.1.10", user_agent="Android/Chrome")

            ok2 = state.access.authorize(
                "tok-roam",
                "192.168.1.55",
                user_agent="Android/Chrome",
                cookie_header=f"slider_client={tok}",
            )
            self.assertTrue(ok2)

            self.assertFalse(state.client_resolver.has_client("192.168.1.10"))
            self.assertTrue(state.client_resolver.has_client("192.168.1.55"))
            snap_all = state.client_resolver.snapshot_all()
            entry = next((c for c in snap_all if c.get("ip") == "192.168.1.55"), None)
            self.assertIsNotNone(entry)
            assert entry is not None
            self.assertTrue(entry.get("device_id"))
            self.assertFalse(state.presence.is_online("192.168.1.10"))
        finally:
            state.close()

    def test_rotate_token_kick_spares_password_admins_and_closes_kicked_sse_synchronously(
        self,
    ) -> None:
        cfg = RemoteConfig(
            mode="presentation",
            token="tok-v1",
            admin_mode="password",
            admin_password="secret",
            lock_ip=False,
            enable_preview=False,
        )
        state = ServerState(cfg, MockBackend())
        try:
            state.access.authorize("tok-v1", "198.51.100.10", user_agent="Desktop/Firefox")
            state.access.authorize("tok-v1", "198.51.100.20", user_agent="Android/Chrome")
            ok_login, _retry_after, admin_cookie = state.attempt_admin_login("198.51.100.10", "secret")
            self.assertTrue(ok_login)
            self.assertTrue(admin_cookie)
            self.assertIn("198.51.100.10", state.admin_policy.get_active_admin_ips())

            q_admin = state.event_bus.subscribe()
            q_guest = state.event_bus.subscribe()
            state.register_sse(q_admin, "198.51.100.10")
            state.register_sse(q_guest, "198.51.100.20")

            res = state.rotate_session_token(grace_seconds=0.0, kick_guests=True)
            self.assertTrue(res.get("new_base_path"))
            self.assertEqual(res["kicked_guests"], 1)

            # Guest SSE received None sentinel (disconnected) and never received token_rotated
            guest_msgs: list[object] = []
            while True:
                item = q_guest.get(timeout=0.01)
                if item is None:
                    break
                guest_msgs.append(item)
            self.assertFalse(any("token_rotated" in str(m) for m in guest_msgs))
            # Password-mode Web Admin stayed connected and received token_rotated
            import queue as _queue

            admin_msgs: list[object] = []
            while True:
                try:
                    item = q_admin.get(timeout=0.05)
                except _queue.Empty:
                    break
                if item is None:
                    break
                admin_msgs.append(item)
            self.assertTrue(any("token_rotated" in str(m) for m in admin_msgs))
        finally:
            state.close()

    def test_set_join_pin_noop_does_not_spam_moderation_log(self) -> None:
        cfg = RemoteConfig(mode="presentation", token="tok-pin", enable_preview=False)
        state = ServerState(cfg, MockBackend())
        try:
            before = len(state.moderation_log.snapshot())
            state.set_join_pin(enabled=False)
            self.assertEqual(len(state.moderation_log.snapshot()), before)

            state.set_join_pin(enabled=True, pin="4321")
            after_on = len(state.moderation_log.snapshot())
            self.assertEqual(after_on, before + 1)
            state.set_join_pin(enabled=False)
            after_off = len(state.moderation_log.snapshot())
            self.assertEqual(after_off, after_on + 1)
            state.set_join_pin(enabled=False)
            self.assertEqual(len(state.moderation_log.snapshot()), after_off)
        finally:
            state.close()

    def test_status_command_reports_standby_when_gui_lock_held(self) -> None:
        buf = io.StringIO()
        with (
            patch("slider.ctl.read_active_session", side_effect=ControlError("no session")),
            patch("slider.ctl._detect_standby_holder_pid", return_value=42424),
        ):
            rc = ctl_main(["status", "--json"], out=buf)
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["status"], "standby")
        self.assertEqual(payload["pid"], 42424)

        buf2 = io.StringIO()
        with (
            patch("slider.ctl.read_active_session", side_effect=ControlError("no session")),
            patch("slider.ctl._detect_standby_holder_pid", return_value=None),
        ):
            rc2 = ctl_main(["status", "--json"], out=buf2)
        self.assertEqual(rc2, 1)
        self.assertEqual(json.loads(buf2.getvalue())["status"], "stopped")

    def test_unfocused_presentation_discovery_for_sway_and_hyprland(self) -> None:
        sway_tree = {
            "type": "root",
            "nodes": [
                {
                    "type": "output",
                    "name": "eDP-1",
                    "nodes": [
                        {
                            "type": "con",
                            "focused": True,
                            "name": "Firefox - Notes",
                            "app_id": "firefox",
                            "pid": 100,
                            "id": 1,
                            "fullscreen_mode": 0,
                            "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                        }
                    ],
                },
                {
                    "type": "output",
                    "name": "HDMI-A-1",
                    "nodes": [
                        {
                            "type": "con",
                            "focused": False,
                            "name": "Keynote.odp - LibreOffice Impress",
                            "app_id": "libreoffice-impress",
                            "pid": 200,
                            "id": 2,
                            "fullscreen_mode": 1,
                            "rect": {"x": 1920, "y": 0, "width": 1920, "height": 1080},
                        }
                    ],
                },
            ],
        }
        win_sway = parse_sway_tree_presentation(json.dumps(sway_tree), target_monitor="HDMI-A-1")
        self.assertIsNotNone(win_sway)
        assert win_sway is not None
        self.assertEqual(win_sway.icon_key, "impress")
        self.assertTrue(win_sway.is_fullscreen)

        hypr_clients = [
            {
                "mapped": True,
                "hidden": False,
                "title": "Terminal",
                "class": "foot",
                "pid": 10,
                "address": "0x1",
                "at": [0, 0],
                "size": [1920, 1080],
                "fullscreen": 0,
                "monitor": 0,
            },
            {
                "mapped": True,
                "hidden": False,
                "title": "Talk.pdf - Okular",
                "class": "org.kde.okular",
                "pid": 20,
                "address": "0x2",
                "at": [1920, 0],
                "size": [1920, 1080],
                "fullscreen": 1,
                "monitor": 1,
            },
        ]
        win_hypr = parse_hyprctl_clients_presentation(
            json.dumps(hypr_clients),
            target_monitor="HDMI-A-1",
            monitor_map={0: "eDP-1", 1: "HDMI-A-1"},
        )
        self.assertIsNotNone(win_hypr)
        assert win_hypr is not None
        self.assertEqual(win_hypr.icon_key, "pdf")
        self.assertTrue(win_hypr.is_fullscreen)

    def test_rehearsal_replay_export_and_load_roundtrip(self) -> None:
        tr = RehearsalTracker(target_minutes=10.0)
        tr.start(current_slide=1, slide_title="Intro")
        tr.on_slide_change(2, title="Architecture")
        tr.record_slide_strokes(
            2, [{"id": "s1", "color": "#ef4444", "points": [[0.1, 0.1], [0.5, 0.5]]}]
        )
        tr.stop()
        exported = tr.export_replay_dict(deck_name="Demo.pptx", total_slides=5)
        self.assertEqual(exported["schema_version"], 1)
        self.assertEqual(exported["deck_name"], "Demo.pptx")
        self.assertIn("2", exported["slide_strokes"])

        tr2 = RehearsalTracker()
        snap = tr2.load_replay_dict(exported)
        self.assertTrue(snap["enabled"])
        self.assertEqual(snap["target_minutes"], 10.0)
        self.assertEqual(len(tr2.get_slide_strokes(2)), 1)


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 required for Qt GUI tests")
class V28QtGuiTests(unittest.TestCase):
    _app: QtWidgets.QApplication

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QtWidgets.QApplication.instance()
        cls._app = app if isinstance(app, QtWidgets.QApplication) else QtWidgets.QApplication([])

    def test_system_theme_default_frameless_toggle_and_press_scale_effect(self) -> None:
        from slider.qt_gui.animations import MotionConfig, SmoothHoverFilter, _PressScaleEffect
        from slider.qt_gui.theme import GuiPreferences, detect_system_theme, get_theme

        prefs = GuiPreferences()
        self.assertEqual(prefs.theme, "system")
        self.assertFalse(prefs.use_native_titlebar)
        self.assertTrue(prefs.palette_include_settings)
        self.assertIn(detect_system_theme(self._app), ("dark", "light"))

        btn = QtWidgets.QPushButton("Press Me")
        btn.resize(120, 36)
        flt = SmoothHoverFilter(MotionConfig(reduce_motion=False), get_theme("light"))
        btn.installEventFilter(flt)
        flt.eventFilter(btn, QtCore.QEvent(QtCore.QEvent.Type.Enter))
        flt.eventFilter(btn, QtCore.QEvent(QtCore.QEvent.Type.Leave))
        self.assertEqual(flt._press_progress.get(id(btn), 0.0), 0.0)
        self.assertIsNone(btn.graphicsEffect())

        dbl = QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseButtonDblClick,
            QtCore.QPointF(10, 10),
            QtCore.QPointF(10, 10),
            QtCore.Qt.MouseButton.LeftButton,
            QtCore.Qt.MouseButton.LeftButton,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
        flt.eventFilter(btn, dbl)
        self.assertIsInstance(btn.graphicsEffect(), _PressScaleEffect)
        flt.cancel_all()

    def test_palette_scopes_recents_ctrl_np_and_two_step_confirm(self) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.palette import CommandPaletteDialog, PaletteAction

        ran: list[str] = []
        actions = [
            PaletteAction(
                "Switch mode to Remote",
                "Mode",
                "",
                lambda: ran.append("remote"),
                action_id="mode:remote",
                scope="mode",
                badge="Active",
            ),
            PaletteAction(
                "Purge Session Data",
                "Room",
                "",
                lambda: ran.append("purge"),
                action_id="room:purge",
                scope="command",
                destructive=True,
            ),
            PaletteAction(
                "Mute Alice",
                "Client",
                "",
                lambda: ran.append("mute:alice"),
                action_id="client:mute:alice",
                scope="client",
            ),
        ]
        pal = CommandPaletteDialog(
            actions,
            motion=MotionConfig(reduce_motion=True),
            recent_ids=["client:mute:alice"],
        )
        self.assertEqual(pal._filtered[0].action_id, "client:mute:alice")

        pal._apply_filter("@alice")
        self.assertEqual(len(pal._filtered), 1)
        self.assertEqual(pal._filtered[0].scope, "client")

        pal._apply_filter(">purge")
        self.assertEqual(len(pal._filtered), 1)
        pal._execute_current()
        self.assertEqual(ran, [])
        self.assertEqual(pal._armed_row, 0)
        pal._execute_current()
        self.assertEqual(ran, ["purge"])
        pal.close()

    def test_one_use_invite_dialog_and_stage_drawing_moderation(self) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.dialogs import OneUseInviteDialog
        from slider.qt_gui.theme import get_theme
        from slider.qt_gui.window import SliderMainWindow
        from slider.server import create_server

        srv = create_server(
            RemoteConfig(
                port=0, mode="presentation", enable_preview=False, token="v28-gui-tok", ephemeral=True
            ),
            MockBackend(),
        )
        try:
            backend = InProcessBackend(srv, remote_url="http://127.0.0.1:1/v28-gui-tok/")
            dlg = OneUseInviteDialog(
                on_mint=lambda role, ttl: backend.mint_one_use_invite(role=role, ttl_seconds=float(ttl)),
                motion=MotionConfig(reduce_motion=True),
                tokens=get_theme("dark"),
            )
            self.assertIn("http://127.0.0.1:1/invite/", dlg._current_url)
            self.assertEqual(dlg.ttl_combo.count(), 5)
            dlg.close()

            win = SliderMainWindow(backend, app=self._app)
            try:
                self.assertFalse(win._applied_native_titlebar)
                self.assertFalse(win._win_ctrl_bar.isHidden())
                win._apply_titlebar_mode(True)
                self.assertTrue(win._applied_native_titlebar)
                self.assertTrue(win._win_ctrl_bar.isHidden())

                self.assertEqual(win.page_home.kick_chk.text(), "Disconnect clients on rotate")

                srv.state.access.authorize("v28-gui-tok", "198.51.100.50", user_agent="iPad/Safari")
                srv.state.set_client_paint_enabled(True)
                srv.state.handle_annotation_action(
                    {
                        "op": "begin",
                        "id": "st-1",
                        "slide_key": "0:1",
                        "tool": "pen",
                        "color": "#ef4444",
                        "width": 0.005,
                        "point": [0.1, 0.1],
                    },
                    client_ip="198.51.100.50",
                )
                srv.state.handle_annotation_action(
                    {
                        "op": "append",
                        "id": "st-1",
                        "slide_key": "0:1",
                        "points": [[0.4, 0.4]],
                    },
                    client_ip="198.51.100.50",
                )
                srv.state.handle_annotation_action(
                    {"op": "end", "id": "st-1", "slide_key": "0:1"},
                    client_ip="198.51.100.50",
                )
                snap = backend.snapshot()
                win.page_room.refresh(snap)
                self.assertFalse(win.page_room.draw_mod_toggle_btn.isHidden())
                win.page_room._set_draw_mod_drawer_open(True)
                self.assertFalse(win.page_room.draw_mod_card.isHidden())
                self.assertGreaterEqual(win.page_room._draw_mod_rows_lay.count(), 1)
            finally:
                win._force_quit = True
                win._poll_timer.stop()
                win._unsubscribe_event_bus()
        finally:
            srv.server_close()
            srv.state.close()

    def test_v281_single_monitor_privacy_and_same_display_overlap(self) -> None:
        from slider.window_info import WindowInfo, WindowInspector

        insp = WindowInspector(platform="linux")
        browser_edp = WindowInfo(
            title="Private Email - Firefox",
            app_id="firefox",
            icon_key="browser",
            output_name="eDP-1",
            rect=(0, 0, 1920, 1080),
        )
        pres_hdmi = WindowInfo(
            title="Keynote.odp - LibreOffice Impress",
            app_id="libreoffice-impress",
            icon_key="impress",
            output_name="HDMI-A-1",
            rect=(1920, 0, 1920, 1080),
            is_fullscreen=True,
        )
        pres_same_edp = WindowInfo(
            title="Keynote.odp - LibreOffice Impress",
            app_id="libreoffice-impress",
            icon_key="impress",
            output_name="eDP-1",
            rect=(0, 0, 1920, 1080),
            is_fullscreen=True,
        )

        insp.get_active_window = lambda force_refresh=False: browser_edp  # type: ignore[method-assign]
        insp._probe_presentation_uncached = lambda target_monitor: pres_hdmi  # type: ignore[method-assign]

        # Single monitor: unfocused presentation must NOT leak private focused screen
        single_res = insp.find_presentation_window(allow_unfocused=False, force_refresh=True)
        self.assertEqual(single_res.icon_key, "browser")

        # Multi-monitor on DIFFERENT output: keep presentation active on HDMI-A-1
        multi_res = insp.find_presentation_window(allow_unfocused=True, force_refresh=True)
        self.assertEqual(multi_res.icon_key, "impress")

        # Multi-monitor but private app focused on SAME output covering presentation: hide preview
        insp._probe_presentation_uncached = lambda target_monitor: pres_same_edp  # type: ignore[method-assign]
        same_mon_res = insp.find_presentation_window(allow_unfocused=True, force_refresh=True)
        self.assertEqual(same_mon_res.icon_key, "browser")

    def test_v281_deferred_font_sync_safety_zero_clipping_and_palette_settings(self) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.palette import CommandPaletteDialog, PaletteAction, _PaletteItemDelegate
        from slider.qt_gui.theme import GuiPreferences, get_theme
        from slider.qt_gui.widgets import SegmentedControl
        from slider.qt_gui.window import SliderMainWindow
        from slider.server import create_server

        # 1. SegmentedControl._deferred_font_sync must not crash if buttons were deleted
        seg = SegmentedControl(
            (("a", "Alpha"), ("b", "Beta")),
            MotionConfig(reduce_motion=True),
            get_theme("dark"),
            fit_content=True,
        )
        for btn in list(seg._buttons.values()):
            btn.setParent(None)
            btn.deleteLater()
        self._app.processEvents()
        seg._deferred_font_sync()  # must not raise RuntimeError

        # 2. Palette badge contrast uses ThemeTokens & regular vs fuzzy search mode works
        dark_tok = get_theme("dark")
        deleg = _PaletteItemDelegate(dark_tok)
        _bg, _bd, fg = deleg._badge_colors("accent")
        self.assertEqual(fg.name().lower(), dark_tok.accent_text.lower())

        acts = [
            PaletteAction("Rotate Session Token", "Security", "", lambda: None, action_id="rot"),
            PaletteAction("Toggle Room Lock", "Security", "", lambda: None, action_id="lock"),
        ]
        pal_reg = CommandPaletteDialog(
            acts,
            motion=MotionConfig(reduce_motion=True),
            tokens=dark_tok,
            search_mode="regular",
            include_moderation=False,
        )
        pal_reg._apply_filter("rotate token")
        self.assertEqual(len(pal_reg._filtered), 1)
        self.assertEqual(pal_reg._filtered[0].action_id, "rot")
        pal_reg._apply_filter("rttkn")  # fuzzy-only query does not match regular mode
        self.assertEqual(len(pal_reg._filtered), 0)
        pal_reg.close()

        # 3. Full window: zero clipped buttons at 15px & 18px, Client Drawing hidden in Single-Client
        prefs = GuiPreferences()
        self.assertTrue(prefs.palette_include_moderation)
        self.assertEqual(prefs.palette_search_mode, "fuzzy")

        srv = create_server(
            RemoteConfig(
                port=0, mode="presentation", enable_preview=False, token="v281-tok", ephemeral=True
            ),
            MockBackend(),
        )
        try:
            backend = InProcessBackend(srv, remote_url="http://127.0.0.1:1/v281-tok/")
            win = SliderMainWindow(backend, app=self._app)
            win.resize(1280, 780)
            win.show()
            self._app.processEvents()
            try:
                self.assertFalse(win.page_home._paint_cell.isVisible())
                srv.state.release_ip_lock()
                win.refresh_now()
                self._app.processEvents()
                self.assertTrue(win.page_home._paint_cell.isVisible())

                self.assertIn("command_palette", win.page_config._sections)
                win.page_home.session_actions_drawer.set_expanded(True, animate=False)
                self._app.processEvents()
                for fs in (15, 18):
                    win._prefs.ui_font_size = fs
                    win._apply_theme_tokens("dark")
                    self._app.processEvents()
                    for pkey in ("home", "room", "clients", "config", "dev"):
                        win.navigate_to(pkey)
                        self._app.processEvents()
                        page = win._pages[pkey]
                        for btn in page.findChildren(QtWidgets.QPushButton):
                            txt = btn.text().strip()
                            if not txt or not btn.isVisible():
                                continue
                            sh = btn.sizeHint()
                            self.assertGreaterEqual(
                                btn.height(),
                                sh.height(),
                                f"Button {txt!r} clipped vertically at {fs}px on {pkey}",
                            )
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
