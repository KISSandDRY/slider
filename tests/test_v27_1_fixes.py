"""Regression tests for presentation/console detection, focus-independent control, QR sizing, Stage Live empty state & drawing undo."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _qt_test_helpers import close_qt_window
from slider.backends.mock import MockBackend
from slider.config import ActionConfig, RemoteConfig
from slider.presentation import PresentationState
from slider.preview import PreviewCache
from slider.state import ServerState
from slider.window_info import (
    WindowInfo,
    WindowInspector,
    classify_presentation_window_role,
    is_presenter_console_window,
    parse_hyprctl_clients_presentation,
    parse_sway_tree_presentation,
)

_HAS_PYSIDE6 = importlib.util.find_spec("PySide6") is not None


class PresentationConsoleAndFocusTests(unittest.TestCase):
    """Verify Presenter Console vs Audience Slideshow classification & unfocused slide delivery."""

    def test_console_vs_audience_slideshow_classification(self) -> None:
        self.assertTrue(
            is_presenter_console_window("Console: ElectroHub — захист проєкту", "soffice.bin")
        )
        self.assertTrue(
            is_presenter_console_window("PowerPoint Presenter View - Talk.pptx", "POWERPNT.EXE")
        )
        self.assertTrue(is_presenter_console_window("Keynote Presenter Display", "Keynote"))
        self.assertTrue(is_presenter_console_window("pdfpc - presenter", "pdfpc"))
        self.assertFalse(
            is_presenter_console_window("Presenting: ElectroHub — захист проєкту", "soffice.bin")
        )
        self.assertFalse(
            is_presenter_console_window(
                "PowerPoint Slide Show - [Talk.pptx]", "POWERPNT.EXE", "screenClass"
            )
        )

        console_win = WindowInfo(
            title="Console: ElectroHub — захист проєкту",
            app_id="soffice.bin",
            icon_key="impress",
            source="sway",
            is_fullscreen=True,
            output_name="eDP-1",
            con_id="435",
        )
        audience_win = WindowInfo(
            title="Presenting: ElectroHub — захист проєкту",
            app_id="soffice.bin",
            icon_key="impress",
            source="sway",
            is_fullscreen=True,
            output_name="HDMI-A-1",
            con_id="434",
        )
        editor_win = WindowInfo(
            title="ElectroHub — LibreOffice Impress",
            app_id="soffice.bin",
            icon_key="impress",
            source="sway",
            is_fullscreen=False,
            output_name="eDP-1",
            con_id="428",
        )
        self.assertEqual(classify_presentation_window_role(console_win), "presenter_console")
        self.assertEqual(classify_presentation_window_role(audience_win), "audience_slideshow")
        self.assertEqual(classify_presentation_window_role(editor_win), "deck_editor")

        pres = PresentationState()
        self.assertFalse(pres.is_active_presentation(console_win))
        self.assertEqual(pres.presentation_phase(console_win), "idle")
        self.assertEqual(pres.presentation_phase(audience_win), "presenting")
        self.assertEqual(pres.presentation_phase(editor_win), "deck_open")

    def test_sway_and_hyprland_pick_audience_slideshow_over_console(self) -> None:
        sway_tree = {
            "type": "root",
            "nodes": [
                {
                    "type": "output",
                    "name": "eDP-1",
                    "nodes": [
                        {
                            "type": "con",
                            "id": 435,
                            "name": "Console: ElectroHub — захист проєкту",
                            "app_id": "libreoffice-impress",
                            "fullscreen_mode": 1,
                            "focused": True,
                            "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                            "nodes": [],
                        },
                        {
                            "type": "con",
                            "id": 428,
                            "name": "ElectroHub — LibreOffice Impress",
                            "app_id": "libreoffice-impress",
                            "fullscreen_mode": 0,
                            "focused": False,
                            "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                            "nodes": [],
                        },
                    ],
                },
                {
                    "type": "output",
                    "name": "HDMI-A-1",
                    "nodes": [
                        {
                            "type": "con",
                            "id": 434,
                            "name": "Presenting: ElectroHub — захист проєкту",
                            "app_id": "libreoffice-impress",
                            "fullscreen_mode": 1,
                            "focused": False,
                            "rect": {"x": 1920, "y": 0, "width": 1920, "height": 1080},
                            "nodes": [],
                        }
                    ],
                },
            ],
        }
        picked = parse_sway_tree_presentation(json.dumps(sway_tree), target_monitor="auto")
        assert picked is not None
        self.assertEqual(picked.con_id, "434")
        self.assertEqual(picked.output_name, "HDMI-A-1")
        self.assertEqual(picked.window_role, "audience_slideshow")

        hypr_clients = [
            {
                "address": "0xaaa",
                "title": "Console: Talk.odp",
                "class": "libreoffice-impress",
                "fullscreen": True,
                "monitor": 0,
                "at": [0, 0],
                "size": [1920, 1080],
            },
            {
                "address": "0xbbb",
                "title": "Presenting: Talk.odp",
                "class": "libreoffice-impress",
                "fullscreen": True,
                "monitor": 1,
                "at": [1920, 0],
                "size": [1920, 1080],
            },
        ]
        hp = parse_hyprctl_clients_presentation(
            json.dumps(hypr_clients), target_monitor="auto", monitor_map={0: "eDP-1", 1: "HDMI-A-1"}
        )
        assert hp is not None
        self.assertEqual(hp.con_id, "0xbbb")
        self.assertEqual(hp.output_name, "HDMI-A-1")
        self.assertEqual(hp.window_role, "audience_slideshow")

    def test_find_presentation_window_scans_past_focused_console(self) -> None:
        inspector = WindowInspector(platform="linux")
        console_win = WindowInfo(
            title="Console: Demo Deck",
            app_id="libreoffice-impress",
            icon_key="impress",
            is_fullscreen=True,
            output_name="eDP-1",
            con_id="435",
            window_role="presenter_console",
        )
        audience_win = WindowInfo(
            title="Presenting: Demo Deck",
            app_id="libreoffice-impress",
            icon_key="impress",
            is_fullscreen=True,
            output_name="HDMI-A-1",
            con_id="434",
            window_role="audience_slideshow",
        )
        inspector.get_active_window = lambda force_refresh=False: console_win  # type: ignore[method-assign]
        inspector._probe_presentation_uncached = lambda mon: audience_win  # type: ignore[method-assign]
        # Even with allow_unfocused=False, focused Console must resolve to paired audience slideshow
        found = inspector.find_presentation_window(target_monitor="auto", allow_unfocused=False)
        self.assertEqual(found.con_id, "434")
        self.assertEqual(found.output_name, "HDMI-A-1")

    def test_unfocused_slide_trigger_focuses_slideshow_and_restores_slider_gui(self) -> None:
        cfg = RemoteConfig(mode="presentation", token="focus-tok", enable_preview=False, ephemeral=True)
        backend = MockBackend()
        state = ServerState(cfg, backend)
        try:
            slider_win = WindowInfo(
                title="Slider 2.7.0",
                app_id="slider",
                source="sway",
                output_name="eDP-1",
                con_id="410",
            )
            audience_win = WindowInfo(
                title="Presenting: ElectroHub",
                app_id="libreoffice-impress",
                icon_key="impress",
                source="sway",
                output_name="HDMI-A-1",
                con_id="434",
                is_fullscreen=True,
                window_role="audience_slideshow",
            )
            focus_calls: list[str] = []
            state.window_inspector.get_active_window = lambda force_refresh=False: slider_win  # type: ignore[method-assign]
            state.window_inspector.find_presentation_window = (  # type: ignore[method-assign]
                lambda target_monitor="auto", force_refresh=False, allow_unfocused=True: audience_win
            )
            state.window_inspector.focus_window = (  # type: ignore[method-assign]
                lambda w: (focus_calls.append(w.con_id if w else ""), True)[1]
            )
            state.overlay = MagicMock()
            state.overlay.can_render = True

            next_action = ActionConfig(id="next", label="Next", keys=("right",))
            state.trigger_action(next_action, client_ip="192.168.1.50")

            # Must focus slideshow (434), inject right key, and restore Slider Qt GUI (410)
            self.assertEqual(focus_calls, ["434", "410"])
            self.assertIn(["right"], backend.history)
            # Auto overlay monitor automatically locked onto HDMI-A-1 (audience slideshow output)
            state.overlay.set_target_monitor.assert_called_with("HDMI-A-1")
        finally:
            state.close()

    def test_sway_and_hyprland_focus_pulse_suppresses_and_restores_cursor_warp(self) -> None:
        cmds: list[list[str]] = []

        def fake_run(cmd: list[str], **_kw: object) -> MagicMock:
            cmds.append(list(cmd))
            res = MagicMock(returncode=0)
            if "-t" in cmd and "get_config" in cmd:
                res.stdout = json.dumps({"config": "mouse_warping container\n"})
            elif "getoption" in cmd:
                res.stdout = json.dumps({"int": 0})
            else:
                res.stdout = "[]"
            return res

        insp = WindowInspector(platform="linux", which=lambda n: f"/usr/bin/{n}", run=fake_run)
        slide_sway = WindowInfo(title="Presenting: Talk", source="sway", con_id="434")
        slider_sway = WindowInfo(title="Slider", source="sway", con_id="410")
        self.assertTrue(insp.focus_window(slide_sway, suppress_warp=True))
        self.assertTrue(insp.restore_window_focus(slider_sway, target_win=slide_sway))
        self.assertIn(["/usr/bin/swaymsg", "mouse_warping none; [con_id=434] focus"], cmds)
        self.assertIn(["/usr/bin/swaymsg", "[con_id=410] focus; mouse_warping container"], cmds)

        cmds.clear()
        slide_hypr = WindowInfo(title="Presenting: Talk", source="hyprland", con_id="0xbbb")
        slider_hypr = WindowInfo(title="Slider", source="hyprland", con_id="0xaaa")
        self.assertTrue(insp.focus_window(slide_hypr, suppress_warp=True))
        self.assertTrue(insp.restore_window_focus(slider_hypr, target_win=slide_hypr))
        self.assertIn(
            [
                "/usr/bin/hyprctl",
                "--batch",
                "keyword cursor:no_warps 1; dispatch focuswindow address:0xbbb",
            ],
            cmds,
        )
        self.assertIn(
            [
                "/usr/bin/hyprctl",
                "--batch",
                "dispatch focuswindow address:0xaaa; keyword cursor:no_warps 0",
            ],
            cmds,
        )

    def test_public_config_state_include_self_client_ip_and_undo_invalidates_preview(self) -> None:
        cfg = RemoteConfig(mode="presentation", token="self-ip-tok", enable_preview=True, ephemeral=True)
        cache = PreviewCache(enabled=True, capturer=lambda _w: (b"\xff\xd8\xff\xd9", "image/jpeg"))
        state = ServerState(cfg, MockBackend(), preview_cache=cache)
        try:
            pub_cfg = state.get_public_config(client_ip="192.168.1.44")
            pub_st = state.get_presentation_snapshot(client_ip="192.168.1.44")
            self.assertEqual(pub_cfg.get("client_ip"), "192.168.1.44")
            self.assertEqual(pub_st.get("client_ip"), "192.168.1.44")

            state.set_client_paint_enabled(True)
            state.handle_annotation_action(
                {
                    "op": "begin",
                    "id": "s-undo-1",
                    "slide_key": "slide:1",
                    "tool": "pen",
                    "color": "#ef4444",
                    "width": 0.006,
                    "points": [[0.2, 0.2], [0.4, 0.4]],
                },
                client_ip="192.168.1.44",
            )
            v_before = cache.version
            state.handle_annotation_action(
                {"op": "undo", "slide_key": "slide:1"},
                client_ip="192.168.1.44",
            )
            self.assertGreater(cache.version, v_before)
        finally:
            state.close()

    def test_deck_open_hides_preview_and_suppresses_presentation_keys_while_simple_mode_passes_through(
        self,
    ) -> None:
        editor_win = WindowInfo(
            title="ElectroHub — LibreOffice Impress",
            app_id="libreoffice-impress",
            icon_key="impress",
            source="sway",
            is_fullscreen=False,
            window_role="deck_editor",
        )
        pres_cfg = RemoteConfig(
            mode="presentation", token="deck-open-tok", enable_preview=True, ephemeral=True
        )
        pres_backend = MockBackend()
        pres_state = ServerState(pres_cfg, pres_backend)
        try:
            pres_state.window_inspector.get_active_window = lambda force_refresh=False: editor_win  # type: ignore[method-assign]
            pres_state.window_inspector.find_presentation_window = (  # type: ignore[method-assign]
                lambda target_monitor="auto", force_refresh=False, allow_unfocused=True: editor_win
            )
            snap = pres_state.get_presentation_snapshot()
            self.assertEqual(snap["presentation_phase"], "deck_open")
            self.assertFalse(snap["in_slideshow"])
            self.assertFalse(snap["preview_available"])

            next_action = ActionConfig(id="next", label="Next", keys=("right",))
            prev_action = ActionConfig(id="prev", label="Prev", keys=("left",))
            pres_state.trigger_action(next_action, client_ip="192.168.1.50")
            pres_state.trigger_action(prev_action, client_ip="192.168.1.50")
            self.assertEqual(pres_backend.history, [])
            assert pres_state.presentation is not None
            self.assertEqual(pres_state.presentation.current_slide, 1)
            self.assertEqual(pres_state.jump_to_slide(4, client_ip="192.168.1.50"), 1)
            self.assertEqual(pres_backend.history, [])

            # Switching to Simple mode sends raw Left/Right arrow keys unconditionally!
            pres_state.set_mode("simple")
            pres_state.trigger_action(next_action, client_ip="192.168.1.50")
            pres_state.trigger_action(prev_action, client_ip="192.168.1.50")
            self.assertEqual(pres_backend.history, [["right"], ["left"]])
        finally:
            pres_state.close()


@unittest.skipUnless(_HAS_PYSIDE6, "PySide6 is not installed")
class QtGuiQrAndStageLiveEmptyTests(unittest.TestCase):
    """Verify larger responsive Home QR sizing and Stage -> Live hiding preview when idle."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets

        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_home_qr_scales_large_and_stage_live_hides_preview_when_presentation_closed(self) -> None:
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.window import SliderMainWindow
        from slider.server import create_server

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="qt-v271-tok",
            lock_ip=True,
            enable_preview=False,
            ephemeral=True,
        )
        srv = create_server(cfg, MockBackend())
        try:
            backend = InProcessBackend(srv, remote_url="https://192.168.1.42:41458/qt-v271-tok/")
            win = SliderMainWindow(backend, app=self._app, owned_server=True)
            try:
                win.resize(1360, 860)
                win.show()
                self._app.processEvents()
                win.page_home._recompute_responsive_qr_size()
                self._app.processEvents()
                self.assertGreaterEqual(win.page_home._qr_px, 344)

                # When presentation software is closed (idle, no deck), Stage -> Live hides preview canvas
                live_page = win.page_live
                live_page.refresh(
                    {
                        "mode": "presentation",
                        "lock_ip": False,
                        "presentation": {
                            "presentation_phase": "idle",
                            "is_presenting": False,
                            "in_slideshow": False,
                            "current_slide": 1,
                            "total_slides": 0,
                            "deck_name": "",
                        },
                    }
                )
                self.assertTrue(live_page.preview_canvas.isHidden())
                self.assertFalse(live_page.live_empty_card.isHidden())

                # When presentation opens, Stage -> Live shows preview canvas again
                live_page.refresh(
                    {
                        "mode": "presentation",
                        "lock_ip": False,
                        "presentation": {
                            "presentation_phase": "presenting",
                            "is_presenting": True,
                            "in_slideshow": True,
                            "current_slide": 2,
                            "total_slides": 12,
                            "deck_name": "Talk.pptx",
                        },
                    }
                )
                self.assertFalse(live_page.preview_canvas.isHidden())
                self.assertTrue(live_page.live_empty_card.isHidden())
            finally:
                close_qt_window(win, self._app)
        finally:
            srv.server_close()
            srv.state.close()


if __name__ == "__main__":
    unittest.main()
