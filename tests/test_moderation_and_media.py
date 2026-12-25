"""Unit and integration tests for client moderation, Q&A, media controls, TLS, and display names."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _server_helpers import ServerTestBase, start_http_server, stop_http_server
from slider.annotations import AnnotationState
from slider.backends.mock import MockBackend
from slider.client_info import MAX_DISPLAY_NAME_LEN, ClientResolver, generate_display_name
from slider.config import RemoteConfig
from slider.deck_discovery import AppSlideProbe, probe_windows_powerpoint
from slider.overlay import ScreenOverlayController
from slider.presentation import PresentationState
from slider.preview import PreviewCache, list_available_monitors
from slider.qa import MAX_QUESTION_LEN, QaInbox
from slider.server import create_server
from slider.state import PROTOCOL_VERSION
from slider.tls import TlsError, _san_entries, format_windows_trust_instructions, prepare_tls_config
from slider.window_info import WindowInfo


class ModerationAndMediaUnitTests(unittest.TestCase):
    def test_tls_san_entries_certutil_and_missing_backend_error(self) -> None:
        san = _san_entries("192.168.1.50", extra_dns_names=("slider.local",))
        self.assertIn("IP:192.168.1.50", san)
        self.assertIn("IP:127.0.0.1", san)
        self.assertIn("IP:::1", san)
        self.assertIn("DNS:localhost", san)
        self.assertIn("DNS:slider.local", san)

        tip = format_windows_trust_instructions(Path("C:/Temp/cert.pem"))
        self.assertIn("certutil -user -addstore Root", tip)
        self.assertIn("certutil -user -delstore Root", tip)

        with (
            patch("slider.tls.has_cryptography_backend", return_value=False),
            patch.dict(sys.modules, {"cryptography": None}),
            self.assertRaises(TlsError),
        ):
            prepare_tls_config(tls_enabled=True, which=lambda _name: None)

    def test_presentation_phase_slideshow_vs_deck_open_and_win32_boundary_guard(self) -> None:
        pres = PresentationState(total_slides=10, current_slide=1)

        ppt_editor = WindowInfo(
            title="Talk.pptx - PowerPoint",
            app_id="POWERPNT.EXE",
            icon_key="powerpoint",
            window_class="PPTFrameClass",
            source="win32",
            is_fullscreen=False,
        )
        ppt_show = WindowInfo(
            title="PowerPoint Slide Show - [Talk.pptx]",
            app_id="POWERPNT.EXE",
            icon_key="powerpoint",
            window_class="screenClass",
            source="win32",
            is_fullscreen=True,
            parsed_slide=1,
            parsed_total=10,
        )
        impress_editor = WindowInfo(
            title="Lecture.odp - LibreOffice Impress",
            app_id="soffice.bin",
            icon_key="impress",
            source="sway",
            is_fullscreen=False,
        )
        impress_show = WindowInfo(
            title="Lecture.odp - LibreOffice Impress",
            app_id="soffice.bin",
            icon_key="impress",
            source="sway",
            is_fullscreen=True,
        )

        self.assertEqual(pres.presentation_phase(ppt_editor), "deck_open")
        self.assertFalse(pres.is_in_slideshow(ppt_editor))
        self.assertEqual(pres.presentation_phase(ppt_show), "presenting")
        self.assertTrue(pres.is_in_slideshow(ppt_show))
        self.assertEqual(pres.presentation_phase(impress_editor), "deck_open")
        self.assertEqual(pres.presentation_phase(impress_show), "presenting")

        # Windows slide-1 Prev ding guard
        self.assertTrue(pres.should_suppress_boundary_key("prev", ppt_show, platform="win32"))
        self.assertFalse(pres.should_suppress_boundary_key("next", ppt_show, platform="win32"))
        self.assertFalse(pres.should_suppress_boundary_key("prev", ppt_show, platform="linux"))
        self.assertFalse(pres.should_suppress_boundary_key("prev", ppt_editor, platform="win32"))

        # PowerPoint COM SHOW=0 / SHOW=1 parsing
        fake_res = MagicMock(returncode=0, stdout="CUR=3\nTOTAL=12\nSHOW=1\nPATH=\n")
        probe = probe_windows_powerpoint(
            which=lambda _n: "powershell.exe", run=lambda *_a, **_kw: fake_res
        )
        self.assertIsNotNone(probe)
        assert probe is not None
        self.assertEqual(probe.current_slide, 3)
        self.assertTrue(probe.in_slideshow)

    def test_slide_advance_grace_window_prevents_animation_rollback_bounce(self) -> None:
        pres = PresentationState(total_slides=10, current_slide=2)
        pres.apply_action("next")
        self.assertEqual(pres.current_slide, 3)

        # Within transition/animation grace window, seeing slide 2 does NOT roll back
        pres._apply_probe(AppSlideProbe(current_slide=2, total_slides=10, in_slideshow=True))
        self.assertEqual(pres.current_slide, 3)
        self.assertTrue(pres._is_animating)

        # Confirming target slide 3 clears animating state
        pres._apply_probe(AppSlideProbe(current_slide=3, total_slides=10, in_slideshow=True))
        self.assertEqual(pres.current_slide, 3)
        self.assertFalse(pres._is_animating)

    def test_qa_moderation_queue_and_1024_char_limit(self) -> None:
        self.assertEqual(MAX_QUESTION_LEN, 1024)
        inbox = QaInbox(enabled=True, moderation_required=True)
        long_q = "A" * 900
        item = inbox.submit(long_q, client_id="c1", author="Swift-Fox")
        self.assertEqual(item["status"], "pending")
        self.assertEqual(len(item["text"]), 900)

        # Other participants do NOT see pending questions before approval
        pub = inbox.snapshot(client_id="other_client", include_pending=False)
        self.assertEqual(pub["items"], [])
        self.assertEqual(pub["pending_count"], 1)

        # Admin sees pending queue and approves it
        adm = inbox.snapshot(include_client_ids=True, include_pending=True)
        self.assertEqual(len(adm["items"]), 1)
        inbox.moderate(item["id"], action="approve")

        pub_after = inbox.snapshot(client_id="other_client", include_pending=False)
        self.assertEqual(len(pub_after["items"]), 1)
        self.assertEqual(pub_after["items"][0]["status"], "approved")
        self.assertIn("Swift-Fox", pub_after["participants"])

    def test_display_names_capped_at_20_and_action_rate_tracked(self) -> None:
        for seq in (1, 5, 100, 999):
            name = generate_display_name(seq)
            self.assertLessEqual(len(name), MAX_DISPLAY_NAME_LEN)
            self.assertTrue(name)

        resolver = ClientResolver(
            enable_dns=False, mac_lookup=lambda _ip: None, lease_lookup=lambda _ip: None
        )
        ident = resolver.observe("192.168.1.77", user_agent="Android Chrome", action_id="next")
        self.assertTrue(ident.display_name)
        self.assertLessEqual(len(ident.display_name), MAX_DISPLAY_NAME_LEN)
        resolver.touch_fast("192.168.1.77", action_id="prev")
        snap = resolver.snapshot_all()[0]
        self.assertEqual(snap["action_rate"], 2)

    def test_annotation_client_attribution_wipe_and_deck_migration(self) -> None:
        ann = AnnotationState()
        ann.set_active_slide("10:1")
        ann.begin_stroke(
            stroke_id="s1", points=[[0.1, 0.1]], client_id="10.0.0.2", client_name="Swift-Fox"
        )
        ann.begin_stroke(
            stroke_id="s2", points=[[0.2, 0.2]], client_id="10.0.0.3", client_name="Calm-Owl"
        )
        ann.begin_stroke(slide_key="10:5", stroke_id="s3", points=[[0.3, 0.3]], client_id="10.0.0.2")

        counts = ann.stroke_counts_by_client()
        self.assertEqual(counts["10.0.0.2"], 2)
        self.assertEqual(counts["10.0.0.3"], 1)

        # Hot-reload deck 10 -> 11 with only 3 slides: slide 1 survives, slide 5 is pruned
        migrated = ann.migrate_deck_strokes(10, 11, max_slides=3)
        self.assertEqual(migrated, 2)
        self.assertEqual(ann.active_slide_key, "11:1")
        self.assertEqual(len(ann.snapshot("11:1")["strokes"]), 2)
        self.assertEqual(ann.snapshot("11:5")["strokes"], [])

        # Per-client wipe removes only 10.0.0.2 strokes
        removed = ann.clear_client("10.0.0.2")
        self.assertEqual(removed, 1)
        remaining = ann.snapshot("11:1")["strokes"]
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["client_name"], "Calm-Owl")

    def test_overlay_failure_invokes_status_callback_and_monitor_enumeration(self) -> None:
        notified = threading.Event()
        ctrl = ScreenOverlayController(
            enabled=True,
            backend_factory=lambda: (None, "none"),
            on_status_change=notified.set,
        )
        ctrl.push_snapshot({"strokes": [], "laser": {"active": True, "x": 0.5, "y": 0.5}})
        self.assertTrue(notified.wait(timeout=2.0))
        ctrl.stop()
        self.assertTrue(ctrl.status_dict()["failed"])

        fake_sway = MagicMock(
            returncode=0,
            stdout=json.dumps(
                [
                    {
                        "name": "DP-1",
                        "active": True,
                        "make": "Dell",
                        "rect": {"width": 1920, "height": 1080},
                    }
                ]
            ),
        )
        with patch.dict("os.environ", {"SWAYSOCK": "/tmp/sway.sock"}):
            mons = list_available_monitors(
                platform="linux",
                which=lambda n: "/usr/bin/swaymsg" if n == "swaymsg" else None,
                run=lambda *_a, **_kw: fake_sway,
            )
        self.assertEqual(mons[0]["id"], "auto")
        self.assertEqual(mons[1]["id"], "DP-1")


class ModerationAndMediaHttpTests(ServerTestBase):
    def setUp(self) -> None:
        self.token = "modmediatoken1234"
        self.backend = MockBackend()
        self.config = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=self.token,
            mode="presentation",
            lock_ip=False,
            qa_enabled=True,
            trusted_proxies=("127.0.0.1",),
        )
        self.server = create_server(
            self.config,
            self.backend,
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        self.port = self.server.server_address[1]
        self.thread = start_http_server(self.server)

    def tearDown(self) -> None:
        stop_http_server(self.server, self.thread)

    def test_media_static_etag_sw_monitors_clipboard_and_proxy_origin(self) -> None:
        # 1. Static asset ETag + 304 + Service Worker header
        st, hdrs, body = self._request("GET", f"/{self.token}/sw.js")
        self.assertEqual(st, 200)
        self.assertIn("etag", hdrs)
        self.assertEqual(hdrs.get("service-worker-allowed"), f"/{self.token}/")
        self.assertIn(b"CACHE_PREFIX", body)

        st304, hdrs304, _ = self._request(
            "GET", f"/{self.token}/sw.js", headers={"If-None-Match": hdrs["etag"]}
        )
        self.assertEqual(st304, 304)
        self.assertIn("content-security-policy", hdrs304)

        # 2. Protocol version & epoch in /api/config
        st, _, raw = self._request("GET", f"/{self.token}/api/config")
        self.assertEqual(st, 200)
        cfg = json.loads(raw)
        self.assertEqual(cfg["protocol_version"], PROTOCOL_VERSION)
        self.assertIsInstance(cfg["epoch"], int)

        # 3. Media endpoint
        st, _, _ = self._request(
            "POST",
            f"/{self.token}/api/media",
            body=json.dumps({"action": "play_pause"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(self.backend.history[-1], ["media_play_pause"])

        # 4. Monitors GET/POST
        st, _, raw = self._request("GET", f"/{self.token}/api/monitors")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["selected"], "auto")
        st, _, raw = self._request(
            "POST",
            f"/{self.token}/api/monitor",
            body=json.dumps({"monitor": "DP-2"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["selected"], "DP-2")

        # 5. Clipboard disabled by default (403), then enabled via Admin API
        st, _, _ = self._request("GET", f"/{self.token}/api/clipboard")
        self.assertEqual(st, 403)
        st, _, _ = self._request(
            "POST",
            f"/{self.token}/api/admin/clipboard/toggle",
            body=json.dumps({"enabled": True}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        with patch("slider.state.copy_text_to_clipboard", return_value=True):
            st, _, _ = self._request(
                "POST",
                f"/{self.token}/api/clipboard",
                body=json.dumps({"text": "hello host"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200)

        # 6. Admin Invite includes tls_sha256 field
        self.server.state.tls_sha256 = "AA:BB:CC"
        st, _, raw = self._request("GET", f"/{self.token}/api/admin/invite")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["tls_sha256"], "AA:BB:CC")

        # 7. Trusted proxy X-Forwarded-Proto/Host allows HTTPS origin through loopback proxy
        st, _, _ = self._request(
            "POST",
            f"/{self.token}/api/media",
            body=json.dumps({"action": "mute"}).encode(),
            headers={
                "Content-Type": "application/json",
                "Origin": "https://slides.example.com",
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "slides.example.com",
            },
        )
        self.assertEqual(st, 200)

    def test_viewer_role_paint_disable_by_default_and_server_stamped_qa_name(self) -> None:
        # Remote client joins under viewer policy
        self.server.state.set_auto_viewer(True)
        self.assertTrue(self.server.state.authorize(self.token, "198.51.100.10", user_agent="iPhone"))
        self.assertTrue(self.server.state.authorize(self.token, "198.51.100.20", user_agent="Android"))
        # First remote client claimed admin; second became viewer!
        self.assertEqual(self.server.state.get_client_role("198.51.100.20"), "viewer")
        self.assertTrue(self.server.state.is_client_muted("198.51.100.20"))
        self.assertFalse(self.server.state.can_client_paint("198.51.100.20"))

        # Promote second client to presenter: still cannot paint while client_paint_enabled=False
        self.server.state.set_client_viewer("198.51.100.20", False)
        self.assertEqual(self.server.state.get_client_role("198.51.100.20"), "presenter")
        self.assertFalse(self.server.state.can_client_paint("198.51.100.20"))
        with self.assertRaises(PermissionError):
            self.server.state.handle_annotation_action(
                {"op": "begin", "points": [[0.2, 0.2]]}, client_ip="198.51.100.20"
            )

        # Admin enables client painting -> member can paint, attributed with display name
        self.server.state.set_client_paint_enabled(True)
        self.assertTrue(self.server.state.can_client_paint("198.51.100.20"))
        snap = self.server.state.handle_annotation_action(
            {"op": "begin", "points": [[0.2, 0.2]]}, client_ip="198.51.100.20"
        )
        self.assertEqual(snap["strokes"][0]["client_id"], "198.51.100.20")
        self.assertTrue(snap["strokes"][0]["client_name"])

        # Q&A submit ignores client-supplied author and stamps server display name ("Host" on loopback)
        st, _, raw = self._request(
            "POST",
            f"/{self.token}/api/qa/submit",
            body=json.dumps({"text": "Server name test", "author": "SpoofedName"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        item = json.loads(raw)["item"]
        self.assertEqual(item["author"], "Host")


if __name__ == "__main__":
    unittest.main()
