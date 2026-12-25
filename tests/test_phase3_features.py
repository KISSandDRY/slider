"""Phase 3 & Section 2 QR-switcher regression and integration tests."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.backends.mock import MockBackend
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.deck_parsers import _convert_deck_to_pdf_via_soffice
from slider.presentation import PresentationDeck, PresentationState, SlideInfo
from slider.preview import PreviewCache
from slider.state import ServerState
from slider.tui import SliderTUI
from slider.tui_source import DirectStateSource
from slider.tui_views import build_session_info_lines
from slider.window_info import WindowInfo, infer_icon_key


class Phase3PresentationAndHostTests(unittest.TestCase):
    def test_soffice_uses_isolated_user_installation_and_cleans_up(self) -> None:
        captured_cmd: list[str] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> MagicMock:
            captured_cmd.extend(cmd)
            out_dir = Path(cmd[cmd.index("--outdir") + 1])
            (out_dir / "slides.pdf").write_bytes(b"%PDF-1.4")
            return MagicMock(returncode=0)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "slides.pptx"
            src.write_bytes(b"PK")
            thumb_td = tempfile.TemporaryDirectory()
            thumb_root = Path(thumb_td.name)
            deck = PresentationDeck(
                source_path=src,
                deck_type="pptx",
                slides=[SlideInfo(number=1, title="One")],
                _thumb_dir=thumb_td,
            )
            try:
                pdf_path = _convert_deck_to_pdf_via_soffice(
                    src,
                    deck,
                    plat="linux",
                    which=lambda name: (
                        "/usr/bin/soffice" if name in ("soffice", "libreoffice") else None
                    ),
                    run=fake_run,
                )

                self.assertIsNotNone(pdf_path)
                self.assertTrue(
                    any(arg.startswith("-env:UserInstallation=file://") for arg in captured_cmd),
                    f"Expected isolated UserInstallation flag in {captured_cmd}",
                )
                self.assertIn("--norestore", captured_cmd)
                self.assertIn("--nolockcheck", captured_cmd)
                self.assertFalse((thumb_root / "_lo_profile").exists())
            finally:
                deck.close()

    def test_browser_focus_does_not_misclassify_slider_ui_or_generic_tabs(self) -> None:
        # Slider's own web UI and generic tabs must stay "browser", never "slides".
        self.assertEqual(infer_icon_key("firefox", "Presentation Remote — Mozilla Firefox"), "browser")
        self.assertEqual(infer_icon_key("chrome", "Desktop Remote - Google Chrome"), "browser")
        self.assertEqual(infer_icon_key("firefox", "Slider Admin Console — Mozilla Firefox"), "browser")
        self.assertEqual(
            infer_icon_key("chrome", "Canva Pricing & Templates - Google Chrome"), "browser"
        )
        self.assertEqual(infer_icon_key("firefox", "Pitch deck tips — Mozilla Firefox"), "browser")
        # Genuine Google Slides / PDF presentation tabs still classify correctly.
        self.assertEqual(
            infer_icon_key("chrome", "Q4 Roadmap - Google Slides - Google Chrome"), "slides"
        )
        self.assertEqual(infer_icon_key("firefox", "Lecture.pdf — Mozilla Firefox"), "pdf")

        ps = PresentationState(auto_discover=False)
        try:
            slider_tab = WindowInfo(
                title="Presentation Remote — Mozilla Firefox",
                app_id="firefox",
                icon_key="browser",
                parsed_slide=1,
                parsed_total=10,
                source="sway",
            )
            self.assertFalse(ps.is_active_presentation(slider_tab))

            generic_issue_tab = WindowInfo(
                title="Issue 2/5 — GitHub — Mozilla Firefox",
                app_id="firefox",
                icon_key="browser",
                parsed_slide=2,
                parsed_total=5,
                source="sway",
            )
            self.assertFalse(ps.is_active_presentation(generic_issue_tab))

            google_slides = WindowInfo(
                title="Q4 Roadmap - Google Slides - Google Chrome",
                app_id="chrome",
                icon_key="slides",
                source="sway",
            )
            self.assertTrue(ps.is_active_presentation(google_slides))
        finally:
            ps.close()

    def test_rapid_next_prev_grace_window_prevents_visual_rollback(self) -> None:
        ps = PresentationState(auto_discover=False)
        try:
            ps.total_slides = 10
            ps.current_slide = 2
            # Advance to slide 3; immediately observing slide 2 inside grace must NOT roll back.
            self.assertEqual(ps.apply_action("next"), 3)
            self.assertTrue(ps.is_in_advance_grace())
            win = WindowInfo(
                title="Talk.pptx — LibreOffice Impress",
                app_id="impress",
                icon_key="impress",
                is_fullscreen=True,
                parsed_slide=2,
                parsed_total=10,
                source="test",
            )
            ps.sync_from_window(win)
            self.assertEqual(ps.current_slide, 3)
        finally:
            ps.close()

    def test_deck_reload_pruning_all_strokes_pushes_overlay_and_keeps_monitor(self) -> None:
        cfg = RemoteConfig(mode="presentation", token="tok-reload-1234", lock_ip=False)
        state = ServerState(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        try:
            state.set_target_monitor("HDMI-A-1")
            assert state.preview_cache is not None
            self.assertEqual(state.preview_cache.target_monitor, "HDMI-A-1")

            # Draw a stroke on slide 5 of deck 1, then reload deck 2 with only 2 slides (all strokes pruned -> migrated == 0).
            state.annotations.set_active_slide("1:5")
            state.annotations.begin_stroke(
                slide_key="1:5",
                stroke_id="s1",
                tool="pen",
                color="#ff0000",
                width=0.01,
                points=[(0.2, 0.2), (0.4, 0.4)],
            )
            sub = state.event_bus.subscribe()
            try:
                state._on_deck_reloaded(1, 2, 2)
                self.assertEqual(len(state.annotations.snapshot()["strokes"]), 0)
                self.assertEqual(state.preview_cache.target_monitor, "HDMI-A-1")
                evt = sub.get(timeout=0.5)
                self.assertIsNotNone(evt)
                assert evt is not None
                self.assertEqual(evt.event, "annotation")
                self.assertEqual(len(evt.data["strokes"]), 0)
            finally:
                state.event_bus.unsubscribe(sub)
        finally:
            state.close()

    def test_check_deck_reload_if_needed_schedules_reload_when_file_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            deck_file = Path(tmp) / "talk.pptx"
            deck_file.write_bytes(b"v1")
            deck = PresentationDeck(
                source_path=deck_file,
                deck_type="pptx",
                slides=[SlideInfo(number=1, title="One")],
                thumbs_ready=True,
            )
            ps = PresentationState(deck=deck, auto_discover=False)
            try:
                ps._last_stamp_check_at = 0.0
                self.assertFalse(ps.check_deck_reload_if_needed())
                # Modify file size so signature definitely changes.
                deck_file.write_bytes(b"v2-updated-content")
                ps._last_stamp_check_at = 0.0
                with patch.object(ps, "_schedule_debounced_reload") as sched:
                    self.assertTrue(ps.check_deck_reload_if_needed())
                    sched.assert_called_once()
            finally:
                ps.close()

    def test_host_excluded_from_handoff_and_client_counts_and_flagged_in_public_config(self) -> None:
        cfg = RemoteConfig(mode="presentation", token="tok-host-1234", lock_ip=False)
        state = ServerState(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        state.invite_url = f"http://192.168.1.50:41458/{cfg.token}/"
        try:
            # Public config marks loopback as host client and LAN IP as non-host.
            self.assertTrue(state.get_public_config(client_ip="127.0.0.1")["is_host_client"])
            self.assertFalse(state.get_public_config(client_ip="198.51.100.10")["is_host_client"])

            # Admit host + two remote clients.
            state.authorize(cfg.token, "127.0.0.1")
            state.authorize(cfg.token, "198.51.100.10")
            state.authorize(cfg.token, "198.51.100.20")

            snap = state.get_admin_snapshot()
            self.assertEqual(snap["remote_client_count"], 2)
            self.assertIn("role_links", snap)
            self.assertIn("moderator", snap["role_links"])

            # Host cannot request or receive stage control.
            with self.assertRaises(ValueError):
                state.request_stage_control("127.0.0.1", note="Host")
            with self.assertRaises(ValueError):
                state.pass_stage_control("127.0.0.1", "127.0.0.1", is_admin=True)
            with self.assertRaises(ValueError):
                state.set_next_speaker("127.0.0.1")

            # Remote clients CAN request and host Admin CAN pass control between them.
            q_snap = state.request_stage_control("198.51.100.20", note="Demo")
            self.assertEqual(len(q_snap["queue"]), 1)
            passed = state.pass_stage_control("127.0.0.1", "198.51.100.20", is_admin=True)
            self.assertEqual(passed["active_ip"], "198.51.100.20")
        finally:
            state.close()

    def test_tui_qr_switcher_pin_rotate_and_host_count_exclusion(self) -> None:
        cfg = RemoteConfig(mode="presentation", token="tok-tui-qr-1234", lock_ip=False)
        state = ServerState(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        state.invite_url = f"http://192.168.1.50:41458/{cfg.token}/"
        try:
            state.authorize(cfg.token, "127.0.0.1")
            state.authorize(cfg.token, "198.51.100.11")
            fake_server = MagicMock()
            fake_server.state = state
            src = DirectStateSource(
                fake_server,
                remote_url=state.invite_url,
                no_qr=True,
            )
            tui = SliderTUI(src, unicode_blocks=False, browser_opener=lambda _: True)

            # Cycle QR mode via 'r' hotkey and explicit ':qr' command.
            self.assertTrue(tui.handle_key("r"))
            self.assertIn("Co-Presenter", tui.status_message)
            msg = tui.execute_command("qr moderator")
            self.assertIn("moderator", msg.lower())
            title, url = tui._resolve_active_qr(src.get_snapshot())
            self.assertEqual(title, "QR: Moderator")
            self.assertIn("/join/", url)

            msg_once = tui.execute_command("qr once")
            self.assertIn("one_use", msg_once.lower())
            title_once, url_once = tui._resolve_active_qr(src.get_snapshot())
            self.assertEqual(title_once, "QR: 1-Use Invite")
            self.assertIn("/invite/", url_once)

            # Toggle PIN via 'p' hotkey and verify info lines include Join PIN.
            self.assertTrue(tui.handle_key("p"))
            self.assertIn("Join PIN enabled", tui.status_message)
            info_lines = "\n".join(build_session_info_lines(src, src.get_snapshot(), unicode_box=False))
            self.assertIn("Join PIN:", info_lines)

            # Rotate token with kick option.
            rot_msg = tui.execute_command("rotate kick")
            self.assertIn("kicked", rot_msg.lower())

            # Header tab count excludes host (only 1 remote client was admitted).
            frame = tui.render_frame(width=100, height=30, snap=src.get_snapshot(), logs=[])
            self.assertIn("3 Clients (1)", frame)
            _ = time.monotonic()
        finally:
            state.close()


if __name__ == "__main__":
    unittest.main()
