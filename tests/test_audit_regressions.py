"""Regression tests for v1.3.0 security, concurrency, overlay, mDNS, preview, and HTTP hardening."""

from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _server_helpers import ServerTestBase, wait_until
from slider.annotations import (
    MAX_SLIDES_STORED,
    MAX_TOTAL_POINTS,
    AnnotationState,
)
from slider.backends.base import InputBackend
from slider.backends.mock import MockBackend
from slider.cli_doctor import _sanitize_debug_state, _scrub_debug_log_text, create_debug_bundle
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.deck_parsers import DeckError, load_deck
from slider.mdns import CLASS_IN, TYPE_A, MdnsResponder, encode_dns_name
from slider.overlay import ScreenOverlayController
from slider.overlay_linux import find_linux_overlay_python
from slider.presentation import PresentationState
from slider.preview import PreviewCache
from slider.qa import MAX_COOLDOWN_ENTRIES, MAX_UPVOTES_PER_ITEM, QaInbox
from slider.state import ServerState
from slider.tray_appindicator import _find_system_gi_python
from slider.window_info import WindowInfo


def _make_dns_query(qname: str, qtype: int = TYPE_A, *, txid: int = 0x1234, count: int = 1) -> bytes:
    header = struct.pack("!HHHHHH", txid, 0x0000, count, 0, 0, 0)
    q = encode_dns_name(qname) + struct.pack("!HH", qtype, CLASS_IN)
    return header + (q * count)


class AuditSecurityAndLogicTests(unittest.TestCase):
    def test_presentation_slide_bounds_oom_guard_and_negative_probe_cache(self) -> None:
        pres = PresentationState(auto_discover=False)
        with self.assertRaises(DeckError):
            pres.update_bounds(current_slide=100_000)
        with self.assertRaises(DeckError):
            pres.update_bounds(current_slide=0)
        with self.assertRaises(DeckError):
            pres.update_bounds(total_slides=10_000)

        # Even if current_slide is mutated directly, display_count stays capped at 9999.
        pres.current_slide = 250_000
        win = WindowInfo(title="Slide Show - Deck.odp", icon_key="impress")
        pub = pres.to_public_dict(window=win)
        self.assertLessEqual(len(pub["slides"]), 9999)

        # Negative probe cache avoids hammering discovery on unmatched web presentation tabs.
        probe_calls = 0

        def fake_browser_find(*_args: object, **_kwargs: object) -> None:
            nonlocal probe_calls
            probe_calls += 1

        pres2 = PresentationState(auto_discover=True)
        browser_win = WindowInfo(title="Quarterly Talk - Google Slides", icon_key="browser", pid=99)
        with patch("slider.presentation.find_open_deck_for_browser", side_effect=fake_browser_find):
            pres2.sync_from_window(browser_win, platform="linux")
            self.assertTrue(wait_until(lambda: not pres2._probing and probe_calls == 1, timeout=1.5))
            pres2._last_probe_at = 0.0
            pres2.sync_from_window(browser_win, platform="linux")
            self.assertEqual(probe_calls, 1)
        pres2.close()

    def test_annotations_non_iterable_points_and_global_caps_and_strokes_version(self) -> None:
        ann = AnnotationState()
        # Non-iterable points must sanitize cleanly to empty list (never crash with TypeError).
        sanitized_stroke = ann.begin_stroke(stroke_id="badpts", points=12345)  # type: ignore[arg-type]
        self.assertEqual(sanitized_stroke["points"], [])
        ann.clear_all()

        v0 = ann.strokes_version
        ann.set_laser(active=True, x=0.4, y=0.6)
        # Laser updates must NOT bump strokes_version.
        self.assertEqual(ann.strokes_version, v0)
        ann.begin_stroke(stroke_id="s1", points=[[0.1, 0.2]])
        self.assertGreater(ann.strokes_version, v0)

        # Global slide cap evicts oldest slide keys cleanly.
        for idx in range(MAX_SLIDES_STORED + 5):
            ann.begin_stroke(slide_key=f"1:{idx}", stroke_id=f"id{idx}", points=[[0.1, 0.1]])
        with ann._lock:
            self.assertLessEqual(len(ann._slides), MAX_SLIDES_STORED)

        # Global point budget caps runaway memory across slides.
        ann.clear_all()
        chunk = [[0.2, 0.3]] * 400
        for idx in range(40):
            ann.begin_stroke(slide_key=f"2:{idx}", stroke_id=f"k{idx}", points=chunk)
            for _ in range(4):
                ann.append_points(slide_key=f"2:{idx}", stroke_id=f"k{idx}", points=chunk)
        with ann._lock:
            total_pts = sum(len(s["points"]) for lst in ann._slides.values() for s in lst)
            self.assertLessEqual(total_pts, MAX_TOTAL_POINTS)

    def test_qa_upvote_and_cooldown_bounds(self) -> None:
        now = {"t": 100.0}
        qa = QaInbox(enabled=True, clock=lambda: now["t"])
        item = qa.submit("First question?", client_id="c0")
        qid = item["id"]
        with qa._lock:
            qa._items[qid].upvotes = {f"u{i}" for i in range(MAX_UPVOTES_PER_ITEM)}
        res = qa.upvote(qid, client_id="overflow-user")
        self.assertEqual(res["upvotes"], MAX_UPVOTES_PER_ITEM)

        # Cooldown map stays bounded even under many distinct client IDs.
        for i in range(MAX_COOLDOWN_ENTRIES + 40):
            now["t"] += 0.01
            created = qa.submit(f"Q {i}", client_id=f"client-{i}")
            qa.moderate(created["id"], action="dismiss")
        with qa._lock:
            self.assertLessEqual(len(qa._last_submit_by_client), MAX_COOLDOWN_ENTRIES)
        qa.clear(answered_only=False)
        with qa._lock:
            self.assertEqual(len(qa._last_submit_by_client), 0)

    def test_unban_restores_cookie_and_lock_ip_rejects_without_mutating_muted_set(self) -> None:
        resolver = ClientResolver(enable_dns=False)
        state = ServerState(
            RemoteConfig(port=0, token="sec-tok", lock_ip=True, admin_mode="first", join_policy="muted"),
            MockBackend(),
            client_resolver=resolver,
        )
        try:
            self.assertTrue(state.authorize("sec-tok", "198.51.100.1"))
            # Rejected under IP lock must NOT pollute _muted_ips.
            self.assertFalse(state.authorize("sec-tok", "198.51.100.2"))
            self.assertNotIn("198.51.100.2", state._muted_ips)

            # Unlock IP lock, admit client 2, ban and then unban -> cookie becomes valid again.
            state.set_lock_ip(False)
            self.assertTrue(state.authorize("sec-tok", "198.51.100.2"))
            c2 = state.get_client_cookie_for_ip("198.51.100.2")
            state.set_client_banned("198.51.100.2", True)
            self.assertFalse(
                state.authorize("sec-tok", "198.51.100.2", cookie_header=f"slider_client={c2}")
            )
            state.set_client_banned("198.51.100.2", False)
            self.assertTrue(
                state.authorize("sec-tok", "198.51.100.2", cookie_header=f"slider_client={c2}")
            )

            # Re-enabling IP lock evicts non-authorized remote WS sockets.
            fake_ws = MagicMock()
            state.register_ws(fake_ws, "198.51.100.2")
            state.set_lock_ip(True)
            fake_ws.shutdown.assert_called_once()
        finally:
            state.close()

    def test_laser_ownership_and_overlay_push_laser_and_frozen_python_guards(self) -> None:
        state = ServerState(
            RemoteConfig(port=0, token="lz-tok", lock_ip=False, enable_overlay=False),
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
        try:
            state.set_visual_laser(active=True, x=0.3, y=0.4, client_ip="198.51.100.10")
            # Another client cannot turn off owner's laser.
            state.set_visual_laser(active=False, client_ip="198.51.100.20")
            self.assertTrue(state.annotations.snapshot()["laser"]["active"])
            # Owner can turn it off cleanly.
            state.set_visual_laser(active=False, client_ip="198.51.100.10")
            self.assertFalse(state.annotations.snapshot()["laser"]["active"])
        finally:
            state.close()

        # Lightweight push_laser path on ScreenOverlayController
        lasers_pushed: list[dict[str, object]] = []

        class _LaserCapableBackend:
            backend_mode = "fast_laser"

            def start(self) -> None:
                pass

            def push_state(self, _snapshot: dict[str, object]) -> None:
                pass

            def push_laser(self, laser: dict[str, object]) -> None:
                lasers_pushed.append(laser)

            def stop(self) -> None:
                pass

        ctrl = ScreenOverlayController(
            enabled=True,
            backend_factory=lambda: (_LaserCapableBackend(), "fast_laser"),
        )
        try:
            ctrl.push_laser({"active": True, "x": 0.5, "y": 0.5}, strokes_version=0)
            self.assertTrue(wait_until(lambda: len(lasers_pushed) == 1, timeout=1.5))
            self.assertEqual(lasers_pushed[0]["x"], 0.5)
        finally:
            ctrl.stop()

        # Frozen binary guards: overlay_linux must skip sys.executable, tray_appindicator must allow frozen lookup.
        probed_bins: list[str] = []

        def fake_probe(py_bin: str, _script: Path) -> str | None:
            probed_bins.append(py_bin)
            return "wayland"

        with (
            patch("slider.overlay_linux.sys.platform", "linux"),
            patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-0"}, clear=False),
            patch("slider.overlay_linux.sys.frozen", True, create=True),
            patch("slider.overlay_linux.sys.executable", "/opt/slider-bin"),
            patch("slider.overlay_linux._probe_python_for_overlay", side_effect=fake_probe),
            patch("slider.overlay_linux.Path.is_file", return_value=True),
        ):
            found = find_linux_overlay_python()
            self.assertIsNotNone(found)
            self.assertNotIn("/opt/slider-bin", probed_bins)

        with (
            patch("slider.tray_appindicator.sys.platform", "linux"),
            patch("slider.tray_appindicator.sys.prefix", "/usr"),
            patch("slider.tray_appindicator.sys.base_prefix", "/usr"),
            patch("slider.tray_appindicator.sys.frozen", True, create=True),
            patch("slider.tray_appindicator.sys.executable", "/opt/slider-bin"),
            patch("slider.tray_appindicator.Path.is_file", return_value=True),
            patch(
                "slider.tray_appindicator.subprocess.run",
                return_value=MagicMock(returncode=0),
            ),
        ):
            self.assertEqual(_find_system_gi_python(), "/usr/bin/python3")

    def test_mdns_rate_limits_and_legacy_unicast_guards(self) -> None:
        resp = MdnsResponder(name="slider", ipv4="192.168.1.50", port=41458, use_avahi=False)
        # Single-question legacy unicast for A returns compact host-only response (no PTR/SRV/TXT).
        q1 = _make_dns_query("slider.local.", TYPE_A, count=1)
        res_legacy = resp.response_for_packet(q1, src_port=54321)
        self.assertIsNotNone(res_legacy)
        assert res_legacy is not None
        pkt, unicast = res_legacy
        self.assertTrue(unicast)
        # Multi-question legacy unicast query is rejected to limit amplification.
        q2 = _make_dns_query("slider.local.", TYPE_A, count=2)
        self.assertIsNone(resp.response_for_packet(q2, src_port=54321))
        # Compact host-only reply is smaller than full multicast announcement.
        self.assertLess(len(pkt), len(resp.build_announcement()))

        # Per-second multicast throttle and per-source unicast cap
        self.assertTrue(resp._allow_multicast_reply(10.0))
        self.assertFalse(resp._allow_multicast_reply(10.5))
        self.assertTrue(resp._allow_multicast_reply(11.1))
        for _ in range(5):
            self.assertTrue(resp._allow_unicast_reply("192.168.1.99", 20.0))
        self.assertFalse(resp._allow_unicast_reply("192.168.1.99", 20.1))

    def test_debug_bundle_scrubs_secrets_when_server_stopped_and_strips_qa_client_id(self) -> None:
        raw_log = (
            "Open this URL on your phone:\n"
            "  https://192.168.1.5:41458/SuperSecretToken99/\n"
            "Hotspot active SSID: 'Slider-1' | Password: 'MyWifiPassword123' | AP IP: 10.42.0.1\n"
            "██████████████████████████\n"
            "█▀▄█▀▄█▀▄█▀▄█▀▄█▀▄█▀▄█▀▄█▀\n"
            "Normal log line\n"
        )
        scrubbed = _scrub_debug_log_text(raw_log, "")
        self.assertNotIn("SuperSecretToken99", scrubbed)
        self.assertNotIn("MyWifiPassword123", scrubbed)
        self.assertIn("<token>", scrubbed)
        self.assertIn("<redacted>", scrubbed)
        self.assertIn("<qr-redacted>", scrubbed)
        self.assertIn("Normal log line", scrubbed)

        sanitized = _sanitize_debug_state(
            {
                "invite_url": "http://192.168.1.5:41458/MyTok1234/",
                "ctl_secret": "hidden",
                "qa": {"items": [{"id": "q1", "text": "Hi", "client_id": "secret-cookie-hash"}]},
            },
            "MyTok1234",
        )
        self.assertNotIn("MyTok1234", sanitized["invite_url"])
        self.assertNotIn("ctl_secret", sanitized)
        self.assertNotIn("client_id", sanitized["qa"]["items"][0])

        with tempfile.TemporaryDirectory() as tmp:
            fake_daemon_log = Path(tmp) / "daemon.log"
            fake_daemon_log.write_text(raw_log, encoding="utf-8")
            out_zip = Path(tmp) / "bundle.zip"
            with (
                patch("slider.cli_doctor.default_daemon_log_path", return_value=fake_daemon_log),
                patch("slider.cli_doctor.collect_doctor_report", return_value={"version": "1.3.0"}),
            ):
                create_debug_bundle(out_zip, session_path=Path(tmp) / "missing.json")
            with zipfile.ZipFile(out_zip, "r") as zf:
                dlog = zf.read("daemon_server.log").decode("utf-8")
                self.assertNotIn("SuperSecretToken99", dlog)
                self.assertNotIn("MyWifiPassword123", dlog)

    def test_pptx_notes_respect_cumulative_xml_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pptx = Path(tmp) / "bomb.pptx"
            slide_xml = b'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:t>Slide 1</a:t></p:sld>'
            rels_xml = b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide1.xml"/></Relationships>'
            huge_note = (
                b'<p:notes xmlns:p="p" xmlns:a="a"><a:p><a:t>'
                + (b"A" * 5000)
                + b"</a:t></a:p></p:notes>"
            )
            with zipfile.ZipFile(pptx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ppt/slides/slide1.xml", slide_xml)
                zf.writestr("ppt/slides/_rels/slide1.xml.rels", rels_xml)
                zf.writestr("ppt/notesSlides/notesSlide1.xml", huge_note)

            with patch("slider.deck_parsers._MAX_ARCHIVE_XML_BYTES", 2000):
                deck = load_deck(pptx, render_thumbnails=False, use_disk_cache=False)
                # Notes exceeded cumulative archive budget so extraction safely aborted to "".
                self.assertEqual(deck.slides[0].notes, "")
                deck.close()

    def test_preview_force_cooldown_and_version_bump_and_base_pinch_fallback(self) -> None:
        calls = 0

        def fake_cap(_win: WindowInfo) -> tuple[bytes, str]:
            nonlocal calls
            calls += 1
            return f"img-{calls}".encode(), "image/jpeg"

        cache = PreviewCache(
            enabled=True,
            min_interval_seconds=60.0,
            force_cooldown_seconds=5.0,
            capturer=fake_cap,
        )
        win = WindowInfo(title="Slides")
        f1, _ = cache.get_preview(win)
        assert f1 is not None
        f2, _ = cache.get_preview(win, force=True)
        assert f2 is not None
        self.assertGreater(f2.version, f1.version)
        self.assertEqual(calls, 2)
        # Immediate second force=True within cooldown returns cached frame without re-capturing.
        f3, _ = cache.get_preview(win, force=True)
        assert f3 is not None
        self.assertEqual(calls, 2)
        self.assertEqual(f3.data, f2.data)

        # Base InputBackend.pinch_zoom discrete zoom fallback
        zooms: list[int] = []

        class _DummyBackend(InputBackend):
            name = "dummy"

            def press_keys(self, keys: object) -> None:
                pass

            def zoom(self, delta: int) -> None:
                zooms.append(delta)

        be = _DummyBackend()
        be.pinch_zoom("begin", 1.0)
        be.pinch_zoom("update", 1.45)
        be.pinch_zoom("end", 1.45)
        self.assertTrue(any(d > 0 for d in zooms))


class AuditHttpIntegrationTests(ServerTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.server.state.set_qa_enabled(True)
        self.server.state.overlay = ScreenOverlayController(enabled=False)

    def test_state_oom_rejection_and_qa_cookie_forgery_resistance_and_muted_notes_redaction(
        self,
    ) -> None:
        # 1. POST /api/state rejects huge current_slide with HTTP 400.
        status, _, _ = self._request(
            "POST",
            f"/{self.token}/api/state",
            body=json.dumps({"current_slide": 50_000}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)

        # 2. Forging different slider_client cookies on Q&A submit/upvote cannot bypass server identity.
        status, _, raw = self._request(
            "POST",
            f"/{self.token}/api/qa/submit",
            body=json.dumps({"text": "Real question"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Cookie": "slider_client=forged-cookie-1",
            },
        )
        self.assertEqual(status, 200)
        qid = json.loads(raw)["item"]["id"]

        # Immediate second submit with a DIFFERENT forged cookie is still rate-limited (429).
        status2, _, _ = self._request(
            "POST",
            f"/{self.token}/api/qa/submit",
            body=json.dumps({"text": "Spam question"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Cookie": "slider_client=forged-cookie-2",
            },
        )
        self.assertEqual(status2, 429)

        # Submitter auto-upvotes (1). Upvoting with forged-1 toggles off (0), forged-2 toggles back (1).
        s_up1, _, r_up1 = self._request(
            "POST",
            f"/{self.token}/api/qa/upvote",
            body=json.dumps({"id": qid}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Cookie": "slider_client=forged-1"},
        )
        self.assertEqual(s_up1, 200)
        self.assertEqual(json.loads(r_up1)["item"]["upvotes"], 0)
        s_up2, _, r_up2 = self._request(
            "POST",
            f"/{self.token}/api/qa/upvote",
            body=json.dumps({"id": qid}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Cookie": "slider_client=forged-2"},
        )
        self.assertEqual(s_up2, 200)
        self.assertEqual(json.loads(r_up2)["item"]["upvotes"], 1)

        # 3. Private speaker notes are redacted for muted clients on /api/state.
        with tempfile.TemporaryDirectory() as tmp:
            pptx = Path(tmp) / "notes.pptx"
            with zipfile.ZipFile(pptx, "w") as zf:
                zf.writestr(
                    "ppt/slides/slide1.xml",
                    b'<p:sld xmlns:p="p" xmlns:a="a"><a:t>Intro</a:t></p:sld>',
                )
                zf.writestr(
                    "ppt/slides/_rels/slide1.xml.rels",
                    b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide1.xml"/></Relationships>',
                )
                zf.writestr(
                    "ppt/notesSlides/notesSlide1.xml",
                    b'<p:notes xmlns:p="p" xmlns:a="a"><a:p><a:t>Secret speaker note</a:t></a:p></p:notes>',
                )
            deck = load_deck(pptx, render_thumbnails=False, use_disk_cache=False)
            assert self.server.state.presentation is not None
            self.server.state.presentation.deck = deck
            self.server.state.window_inspector.get_active_window = (  # type: ignore[method-assign]
                lambda force_refresh=False: WindowInfo(title="notes.pptx - Impress", icon_key="impress")
            )
            st_ok, _, raw_ok = self._request("GET", f"/{self.token}/api/state")
            self.assertEqual(st_ok, 200)
            self.assertIn("Secret speaker note", json.loads(raw_ok)["current_notes"])

            with self.server.state._ip_lock:
                self.server.state._muted_ips.add("127.0.0.1")
            st_m, _, raw_m = self._request("GET", f"/{self.token}/api/state")
            self.assertEqual(st_m, 200)
            muted_data = json.loads(raw_m)
            self.assertEqual(muted_data["current_notes"], "")
            self.assertEqual(muted_data["slides"][0]["notes"], "")
            deck.close()

    def test_http_mouse_drag_zoom_pinch_and_nan_rejection_and_shutdown_503(self) -> None:
        # Valid HTTP mouse down/up/zoom/pinch endpoints
        for ep, payload in (
            ("down", {"button": "left"}),
            ("up", {"button": "left"}),
            ("zoom", {"delta": 2}),
            ("pinch", {"phase": "begin", "scale": 1.0}),
            ("pinch", {"phase": "update", "scale": 1.25}),
            ("pinch", {"phase": "end", "scale": 1.25}),
        ):
            st, _, _ = self._request(
                "POST",
                f"/{self.token}/api/mouse/{ep}",
                body=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200, f"Endpoint {ep} failed")

        # Non-finite JSON pinch scale rejected cleanly (HTTP 400)
        st_nan, _, _ = self._request(
            "POST",
            f"/{self.token}/api/mouse/pinch",
            body=b'{"phase":"update","scale":NaN}',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_nan, 400)

        # Once stopping, an already-open keep-alive connection receives HTTP 503 immediately,
        # and brand-new connections are rejected at process_request.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3.0)
        try:
            conn.request("GET", f"/{self.token}/api/health")
            r1 = conn.getresponse()
            r1.read()
            self.assertEqual(r1.status, 200)
            self.server.state.stop_event.set()
            conn.request("GET", f"/{self.token}/api/health")
            r2 = conn.getresponse()
            r2.read()
            self.assertEqual(r2.status, 503)
        finally:
            conn.close()
        with self.assertRaises((http.client.HTTPException, ConnectionError, OSError)):
            self._request("GET", f"/{self.token}/api/health")


if __name__ == "__main__":
    unittest.main()
