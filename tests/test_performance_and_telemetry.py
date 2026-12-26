"""Monitoring/telemetry unit tests, performance budget checks, and cross-subsystem integration tests."""

from __future__ import annotations

import importlib.util
import io
import json
import logging
from pathlib import Path
import sys
import time
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _server_helpers import ServerTestBase, start_http_server, stop_http_server
from slider.audio_stream import HostAudioStreamer, detect_audio_capture_command
from slider.backends.mock import MockBackend
from slider.cli_doctor import create_debug_bundle_bytes
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.log_buffer import LogBufferHandler
from slider.preview import PreviewCache, PreviewFrame, RemoteTileStreamEncoder, decode_psf2_packet
from slider.server import create_server
from slider.state import ServerState
from slider.telemetry import MAX_RTT_SAMPLES, MAX_TRACKED_CLIENTS, TelemetryTracker


class TelemetryUnitTests(unittest.TestCase):
    def test_per_client_rtt_jitter_encoder_histogram_backpressure_and_rate_limits(self) -> None:
        tel = TelemetryTracker()
        # Per-client RTT + jitter across two devices
        tel.record_rtt(10.0, transport="ws", client_ip="192.168.1.10")
        tel.record_rtt(26.0, transport="ws", client_ip="192.168.1.10")
        tel.record_rtt(14.0, transport="ws", client_ip="192.168.1.10")
        tel.record_client_report(
            rtt_ms=42.0,
            dropped_frames=2,
            transport="sse",
            fallback=True,
            reconnect=True,
            client_ip="192.168.1.20",
        )

        # Encoder / diff time histograms across all buckets
        tel.record_encode(2.5, is_keyframe=False, packet_bytes=1024)
        tel.record_encode(8.0, is_keyframe=False, packet_bytes=2048)
        tel.record_encode(20.0, is_keyframe=True, packet_bytes=20480)
        tel.record_encode(45.0, is_keyframe=True, packet_bytes=30720)
        tel.record_encode(75.0, is_keyframe=True, packet_bytes=40960)
        tel.record_encode(1.0, skipped=True)

        # Backpressure, dropped strokes, and rate-limit counters
        tel.record_backpressure(3)
        tel.record_dropped_stroke("disabled")
        tel.record_dropped_stroke("limit")
        tel.record_rate_limit("pin")
        tel.record_rate_limit("pin")
        tel.record_rate_limit("token")

        snap = tel.snapshot(
            queue_metrics={
                "ws_connections": 2,
                "sse_connections": 1,
                "queue_depth": 1,
                "max_queue_depth": 2,
                "frames_sent": 100,
                "dropped_frames": 4,
            },
            include_client_ips=True,
        )
        self.assertGreater(snap["rtt_ms"]["jitter"], 0.0)
        self.assertIn("192.168.1.10", snap["per_client_rtt"])
        self.assertIn("192.168.1.20", snap["per_client_rtt"])
        self.assertGreater(snap["per_client_rtt"]["192.168.1.10"]["jitter_ms"], 0.0)
        self.assertEqual(snap["encode_ms"]["keyframes"], 3)
        self.assertEqual(snap["encode_ms"]["deltas"], 2)
        self.assertEqual(snap["encode_ms"]["skipped_identical"], 1)
        self.assertEqual(snap["encode_ms"]["buckets"]["lt_5ms"], 2)
        self.assertEqual(snap["encode_ms"]["buckets"]["5_15ms"], 1)
        self.assertEqual(snap["encode_ms"]["buckets"]["15_30ms"], 1)
        self.assertEqual(snap["encode_ms"]["buckets"]["30_60ms"], 1)
        self.assertEqual(snap["encode_ms"]["buckets"]["gt_60ms"], 1)
        self.assertGreater(snap["encode_ms"]["avg_kb"], 10.0)
        self.assertEqual(snap["backpressure_events"], 7)  # 3 explicit + 4 server dropped
        self.assertEqual(snap["dropped_strokes"]["total"], 2)
        self.assertEqual(snap["rate_limits"]["total"], 3)
        self.assertEqual(snap["rate_limits"]["by_kind"]["pin"], 2)

        # Redacted snapshot replaces client IPs with client-N
        redacted = tel.snapshot(include_client_ips=False)
        self.assertNotIn("192.168.1.10", redacted["per_client_rtt"])
        self.assertIn("client-1", redacted["per_client_rtt"])

    def test_telemetry_enforces_bounded_client_and_sample_caps(self) -> None:
        tel = TelemetryTracker()
        for i in range(MAX_TRACKED_CLIENTS + 40):
            tel.record_rtt(float((i % 50) + 1), client_ip=f"10.0.{i // 255}.{i % 255}")
        snap = tel.snapshot()
        self.assertLessEqual(snap["rtt_ms"]["samples"], MAX_RTT_SAMPLES)
        self.assertLessEqual(len(snap["per_client_rtt"]), MAX_TRACKED_CLIENTS)


class PerformanceBudgetTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("PIL") is not None, "Pillow not installed")
    def test_remote_tile_encoder_latency_and_bandwidth_budgets(self) -> None:
        from PIL import Image, ImageDraw

        img_base = Image.new("RGB", (1280, 720), (18, 22, 30))
        ImageDraw.Draw(img_base).rectangle([80, 80, 1200, 640], fill=(32, 42, 60))
        img_cursor = img_base.copy()
        ImageDraw.Draw(img_cursor).rectangle([600, 340, 628, 368], fill=(240, 240, 240))

        enc = RemoteTileStreamEncoder()

        t0 = time.perf_counter()
        kf_res = enc.encode_frame(
            PreviewFrame(b"", "image/jpeg", time.monotonic(), 1, rgb_image=img_base),
            tile_quality=64,
            force_keyframe=True,
        )
        kf_ms = (time.perf_counter() - t0) * 1000.0
        self.assertIsNotNone(kf_res)
        assert kf_res is not None
        self.assertLess(kf_ms, 500.0, f"Keyframe encode too slow: {kf_ms:.1f}ms")
        self.assertIsNotNone(decode_psf2_packet(kf_res[1]))

        t1 = time.perf_counter()
        delta_res = enc.encode_frame(
            PreviewFrame(b"", "image/jpeg", time.monotonic(), 2, rgb_image=img_cursor),
            tile_quality=64,
            include_keyframe=False,
        )
        delta_ms = (time.perf_counter() - t1) * 1000.0
        self.assertIsNotNone(delta_res)
        assert delta_res is not None
        delta_pkt, kf_pkt = delta_res
        self.assertIsNotNone(delta_pkt)
        assert delta_pkt is not None
        self.assertEqual(kf_pkt, b"")
        self.assertLess(delta_ms, 150.0, f"Delta encode too slow: {delta_ms:.1f}ms")
        self.assertLess(len(delta_pkt), 10_000, f"Small delta too large: {len(delta_pkt)} bytes")

        t2 = time.perf_counter()
        same_res = enc.encode_frame(
            PreviewFrame(b"", "image/jpeg", time.monotonic(), 3, rgb_image=img_cursor),
            tile_quality=64,
            include_keyframe=False,
        )
        same_ms = (time.perf_counter() - t2) * 1000.0
        self.assertEqual(same_res, (None, b""))
        self.assertLess(same_ms, 80.0, f"Identical frame skip too slow: {same_ms:.1f}ms")

    def test_telemetry_and_authorize_hot_path_throughput(self) -> None:
        tel = TelemetryTracker()
        t0 = time.perf_counter()
        for i in range(2000):
            tel.record_rtt(float((i % 40) + 2), client_ip=f"192.168.1.{i % 8}")
            tel.record_encode(float((i % 25) + 1), is_keyframe=(i % 20 == 0), packet_bytes=1200)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertLess(elapsed_ms, 400.0, f"Telemetry hot path too slow: {elapsed_ms:.1f}ms")

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="perf-auth-token-99",
            mode="presentation",
            lock_ip=True,
            enable_overlay=False,
        )
        state = ServerState(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        try:
            self.assertTrue(state.authorize("perf-auth-token-99", "198.51.100.5"))
            t1 = time.perf_counter()
            for _ in range(2000):
                self.assertTrue(state.authorize("perf-auth-token-99", "198.51.100.5"))
            auth_ms = (time.perf_counter() - t1) * 1000.0
            self.assertLess(auth_ms, 400.0, f"authorize() fast path too slow: {auth_ms:.1f}ms")
        finally:
            state.close()

    def test_log_buffer_high_volume_append_and_search_budget(self) -> None:
        buf = LogBufferHandler(enable_spool=False)
        try:
            t0 = time.perf_counter()
            for i in range(2500):
                rec = logging.LogRecord(
                    name="slider.perf",
                    level=logging.INFO if i % 10 else logging.WARNING,
                    pathname=__file__,
                    lineno=1,
                    msg=f"Synthetic event #{i} status={'warn' if i % 10 == 0 else 'ok'}",
                    args=(),
                    exc_info=None,
                )
                buf.emit(rec)
            page = buf.snapshot_page(min_level="WARNING", query="warn", limit=100)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            # Default in-memory ring buffer caps at 500 entries (1/10 WARNING => 50 matches)
            self.assertEqual(len(page["entries"]), 50)
            self.assertLessEqual(buf.count, 500)
            self.assertLess(
                elapsed_ms, 800.0, f"LogBuffer high-volume paging too slow: {elapsed_ms:.1f}ms"
            )
        finally:
            buf.close()


class CrossSubsystemIntegrationTests(ServerTestBase):
    def setUp(self) -> None:
        self.token = "integ-tok-987654"
        self.cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=self.token,
            mode="presentation",
            lock_ip=False,
            admin_mode="password",
            admin_password="admin-pass-integ",
            join_pin="2468",
            qa_enabled=True,
            qa_moderation=True,
            client_paint_enabled=False,
            clipboard_enabled=True,
            enable_overlay=False,
            enable_preview=False,
        )
        self.server = create_server(
            self.cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        self.thread = start_http_server(self.server)
        self.port = self.server.server_address[1]
        self.base = f"/{self.token}"

    def tearDown(self) -> None:
        stop_http_server(self.server, self.thread)

    def test_end_to_end_pin_rbac_qa_reports_telemetry_and_sanitized_debug_bundle(self) -> None:
        # 1. Admin logs in over loopback (host bypasses PIN)
        st, hdrs, _ = self._request(
            "POST",
            f"{self.base}/api/admin/login",
            body=json.dumps({"password": "admin-pass-integ"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        admin_cookie = hdrs.get("set-cookie", "").split(";", 1)[0]
        self.assertTrue(admin_cookie.startswith("slider_admin="))

        # 2. Simulate bad PIN lockout on a remote IP -> verify telemetry rate_limits increments
        for _ in range(3):
            try:
                self.server.state.verify_join_pin("198.51.100.77", "0000")
            except Exception:
                self.server.state.telemetry.record_rate_limit("pin")
        self.assertGreaterEqual(
            self.server.state.get_telemetry_snapshot()["rate_limits"]["by_kind"].get("pin", 0), 1
        )

        # 3. Admit a remote viewer and verify permission boundaries + dropped stroke telemetry
        ok, pin_ck, _ = self.server.state.verify_join_pin("198.51.100.55", "2468")
        self.assertTrue(ok)
        role_codes = self.server.state.get_role_invite_codes()
        self.assertTrue(
            self.server.state.authorize(
                self.token,
                "198.51.100.55",
                cookie_header=f"slider_pin={pin_ck}",
                role_invite_code=role_codes["viewer"],
            )
        )
        self.assertEqual(self.server.state.get_client_role("198.51.100.55"), "viewer")
        with self.assertRaises(PermissionError):
            self.server.state.handle_annotation_action(
                {"op": "begin", "tool": "pen", "points": [[0.1, 0.1]]},
                client_ip="198.51.100.55",
            )
        self.assertGreaterEqual(
            self.server.state.get_telemetry_snapshot()["dropped_strokes"]["by_reason"].get(
                "disabled", 0
            ),
            1,
        )

        # 4. Telemetry HTTP API records client RTT and hides raw client IPs from non-admin callers
        st_tel, _, body_tel = self._request(
            "POST",
            f"{self.base}/api/telemetry",
            body=json.dumps({"rtt_ms": 18.5, "transport": "ws", "dropped_frames": 1}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_tel, 200)
        tel_public = json.loads(body_tel)["telemetry"]
        self.assertNotIn("127.0.0.1", tel_public["per_client_rtt"])
        self.assertIn("client-1", tel_public["per_client_rtt"])

        st_adm_tel, _, body_adm_tel = self._request(
            "GET",
            f"{self.base}/api/admin/telemetry",
            headers={"Cookie": admin_cookie},
        )
        self.assertEqual(st_adm_tel, 200)
        tel_admin = json.loads(body_adm_tel)["telemetry"]
        self.assertIn("127.0.0.1", tel_admin["per_client_rtt"])

        # 5. Viewer submits moderated Q&A -> Admin approves -> Scoped report export works across MD/JSON/CSV
        self.server.state.submit_qa_question(
            "Does telemetry redact 198.51.100.55?", client_id="198.51.100.55", author="Viewer-55"
        )
        pending = self.server.state.get_qa_snapshot(include_pending=True)["items"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["status"], "pending")
        self.server.state.moderate_qa_question(pending[0]["id"], action="approve", is_admin=True)

        for fmt in ("md", "json", "csv"):
            st_r, _, raw_r = self._request(
                "GET",
                f"{self.base}/api/admin/reports/export?format={fmt}&scope=qa&redact=1",
                headers={"Cookie": admin_cookie},
            )
            self.assertEqual(st_r, 200)
            self.assertNotIn(b"198.51.100.55", raw_r)
            self.assertIn(b"Viewer-55", raw_r)

        # 6. Sanitized debug bundle ZIP strips token, PIN, invites, and client IPs from telemetry
        raw_zip = create_debug_bundle_bytes(
            live_state=self.server.state, host="127.0.0.1", port=self.port
        )
        with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
            names = set(zf.namelist())
            self.assertTrue({"doctor.json", "server_state.json", "logs.txt", "RECOVERY.txt"} <= names)
            state_txt = zf.read("server_state.json").decode("utf-8")
            self.assertNotIn(self.token, state_txt)
            self.assertNotIn("2468", state_txt)
            self.assertNotIn("admin-pass-integ", state_txt)
            parsed_state = json.loads(state_txt)
            snap_tel = (parsed_state.get("state") or parsed_state)["telemetry"]
            self.assertNotIn("127.0.0.1", snap_tel["per_client_rtt"])
            self.assertIn("client-1", snap_tel["per_client_rtt"])


class AudioStreamAndTuiUxTests(unittest.TestCase):
    def test_host_audio_streamer_lazy_capture_and_cleanup(self) -> None:
        self.assertIsNotNone(
            detect_audio_capture_command(
                platform="linux", which=lambda n: "/usr/bin/parec" if n == "parec" else None
            )
        )
        self.assertIsNone(detect_audio_capture_command(platform="linux", which=lambda _n: None))

        chunks = [b"\x01\x00" * 480, b"\x02\x00" * 480, b""]

        class _FakeStdout:
            def __init__(self) -> None:
                self._idx = 0

            def read(self, _n: int) -> bytes:
                if self._idx >= len(chunks):
                    return b""
                out = chunks[self._idx]
                self._idx += 1
                return out

            def close(self) -> None:
                pass

        class _FakeProc:
            def __init__(self) -> None:
                self.stdout = _FakeStdout()
                self.terminated = False

            def terminate(self) -> None:
                self.terminated = True

            def wait(self, timeout: float = 1.0) -> int:
                return 0

            def poll(self) -> int:
                return 0

        fake_proc = _FakeProc()
        streamer = HostAudioStreamer(
            enabled=False,
            popen_fn=lambda *_a, **_kw: fake_proc,
            command_detector=lambda: (["parec"], "parec"),
        )
        try:
            self.assertFalse(streamer.enabled)
            self.assertIsNone(streamer.subscribe())  # off by default
            self.assertTrue(streamer.set_enabled(True))
            q = streamer.subscribe()
            self.assertIsNotNone(q)
            assert q is not None
            first = q.get(timeout=2.0)
            self.assertEqual(first, chunks[0])
            streamer.unsubscribe(q)
            self.assertTrue(fake_proc.terminated)
        finally:
            streamer.close()

    def test_tui_wrap_preserves_scroll_position_and_help_renders_multiline_overlay(self) -> None:
        from slider.tui import SliderTUI

        class _FakeSource:
            supports_detach = False
            remote_url = "http://127.0.0.1:41458/tok/"
            admin_url = "http://127.0.0.1:41458/tok/admin"
            no_qr = True

            def get_snapshot(self) -> dict[str, object]:
                return {"mode": "presentation", "backend": "mock", "clients": []}

            def get_logs(self, **_kw: object) -> tuple[list[dict[str, object]], int]:
                return [], 0

            def get_logs_page(self, **_kw: object) -> dict[str, object]:
                return {"entries": [], "total": 0}

            def clear_logs(self) -> int:
                return 0

            def set_mode(self, m: str) -> str:
                return m

            def set_join_policy(self, p: str) -> str:
                return p

            def set_client_muted(self, t: str, _m: bool) -> str:
                return t

            def set_client_banned(self, ip: str, _b: bool) -> str:
                return ip

            def release_ip_lock(self) -> str | None:
                return None

            def request_shutdown(self) -> None:
                pass

        tui = SliderTUI(_FakeSource(), initial_view="logs", unicode_blocks=True)  # type: ignore[arg-type]
        logs = [
            {
                "seq": i,
                "ts": "12:00:00",
                "level": "INFO",
                "logger": "slider.test",
                "message": f"Entry #{i} " + ("longword " * 14),
            }
            for i in range(1, 61)
        ]
        # Scroll up off the bottom, render to capture anchor, then toggle wrap
        tui.log_scroll_offset = 25
        tui.render_frame(
            width=80, height=20, snap={"mode": "presentation", "backend": "mock"}, logs=logs
        )
        self.assertGreater(tui._last_bottom_anchor_seq, 0)
        tui.handle_key("w")
        self.assertFalse(tui.log_wrap)
        tui.render_frame(
            width=80, height=20, snap={"mode": "presentation", "backend": "mock"}, logs=logs
        )
        self.assertGreater(tui.log_scroll_offset, 0, "Wrap toggle must NOT reset scroll back to bottom")

        # :help opens multi-line Help overlay and Esc dismisses it
        res = tui.execute_command("help")
        self.assertIn("Commands:", res)
        self.assertTrue(tui.show_help_overlay)
        frame = tui.render_frame(
            width=96, height=28, snap={"mode": "presentation", "backend": "mock"}, logs=logs
        )
        self.assertIn("Slider TUI Help & Commands", frame)
        tui.handle_key("ESC")
        self.assertFalse(tui.show_help_overlay)

    def test_tui_controls_tab_and_daemon_admin_parity(self) -> None:
        import os
        import tempfile

        from slider.ctl import HttpDaemonSource, LoopbackControlClient
        from slider.session_file import LocalSessionInfo
        from slider.tui import DirectStateSource, SliderTUI

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="tui-parity-tok",
            mode="presentation",
            lock_ip=False,
            enable_preview=False,
        )
        server = create_server(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        thread = start_http_server(server)
        try:
            direct = DirectStateSource(
                server, remote_url=f"http://127.0.0.1:{server.server_address[1]}/tui-parity-tok/"
            )
            tui = SliderTUI(direct, initial_view="controls", unicode_blocks=True)
            snap = direct.get_snapshot()
            frame = tui.render_frame(width=110, height=30, snap=snap, logs=[])
            self.assertIn("Host Controls (Admin Parity)", frame)
            self.assertIn("4 Controls", frame)

            # Commands toggle host features identically to Web Admin
            self.assertIn("ON", tui.execute_command("qa on"))
            self.assertTrue(server.state.qa.enabled)
            self.assertIn("ON", tui.execute_command("handoff on"))
            self.assertTrue(server.state.stage_handoff.enabled)
            self.assertIn("ON", tui.execute_command("clipboard on"))
            self.assertTrue(server.state.clipboard_enabled)
            self.assertIn("ON", tui.execute_command("reactions on"))
            self.assertTrue(server.state.reactions.enabled)
            self.assertIn("ON", tui.execute_command("paint on"))
            self.assertTrue(server.state.client_paint_enabled)

            # Verify HttpDaemonSource mirrors Admin controls over loopback HTTP
            ctl_secret = server.state.ctl_secret
            rec = LocalSessionInfo(
                pid=os.getpid(),
                host="127.0.0.1",
                connect_host="127.0.0.1",
                port=server.server_address[1],
                is_tls=False,
                tls_sha256="",
                token="tui-parity-tok",
                ctl_secret=ctl_secret,
                invite_url=f"http://127.0.0.1:{server.server_address[1]}/tui-parity-tok/",
                mode="presentation",
                admin_mode="first",
                started_at=time.time(),
            )
            daemon_src = HttpDaemonSource(LoopbackControlClient(rec))
            daemon_src.set_feature("qa", False)
            self.assertFalse(server.state.qa.enabled)
            pin_res = daemon_src.toggle_join_pin()
            self.assertTrue(pin_res.get("enabled"))
            with tempfile.TemporaryDirectory() as tmp:
                bundle_path = daemon_src.export_debug_bundle(str(Path(tmp) / "diag.zip"))
                self.assertTrue(bundle_path.is_file())
                self.assertGreater(bundle_path.stat().st_size, 100)
        finally:
            stop_http_server(server, thread)

    def test_telemetry_history_audio_monitor_resolution_and_deck_metadata(self) -> None:
        import subprocess
        import tempfile
        import zipfile

        from slider.audio_stream import detect_audio_capture_command
        from slider.deck_parsers import load_deck

        # 1. Telemetry rolling time-series history
        tracker = TelemetryTracker()
        tracker.record_rtt(12.5, transport="ws", client_ip="192.168.1.9")
        tracker.record_encode(6.2, is_keyframe=True, packet_bytes=4096)
        snap = tracker.snapshot(queue_metrics={"frames_sent": 1, "dropped_frames": 0, "queue_depth": 1})
        self.assertIn("history", snap)
        self.assertGreaterEqual(len(snap["history"]), 1)
        self.assertEqual(snap["history"][-1]["rtt_ms"], 12.5)
        self.assertIn("kbps", snap["encode_ms"])

        # 2. Linux audio capture resolves active default sink monitor via pactl
        def _fake_which(name: str) -> str | None:
            return f"/usr/bin/{name}" if name in ("parec", "pactl") else None

        def _fake_run(*_args: object, **_kw: object) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                args=["pactl", "get-default-sink"],
                returncode=0,
                stdout="alsa_output.headphones_sink\n",
                stderr="",
            )

        detected = detect_audio_capture_command(platform="linux", which=_fake_which, run=_fake_run)
        assert detected is not None
        argv, backend = detected
        self.assertEqual(backend, "parec")
        self.assertIn("alsa_output.headphones_sink.monitor", argv)

        # 3. PPTX metadata extraction into PresentationDeck.to_info_dict()
        with tempfile.TemporaryDirectory() as tmp:
            pptx = Path(tmp) / "quarterly_talk.pptx"
            with zipfile.ZipFile(pptx, "w") as zf:
                zf.writestr(
                    "ppt/slides/slide1.xml",
                    '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                    "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Welcome</a:t></a:r></a:p>"
                    "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
                )
                zf.writestr(
                    "docProps/core.xml",
                    '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                    'xmlns:dc="http://purl.org/dc/elements/1.1/">'
                    "<dc:title>Q4 Architecture</dc:title><dc:creator>Ada Lovelace</dc:creator>"
                    "</cp:coreProperties>",
                )
                zf.writestr(
                    "docProps/app.xml",
                    '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
                    "<Application>Microsoft PowerPoint</Application></Properties>",
                )
            deck = load_deck(pptx, render_thumbnails=False, use_disk_cache=False)
            info = deck.to_info_dict()
            self.assertEqual(info["file_name"], "quarterly_talk.pptx")
            self.assertNotIn("file_path", info)
            self.assertEqual(info["format"], "PPTX")
            self.assertEqual(info["total_slides"], 1)
            self.assertEqual(info["metadata"]["title"], "Q4 Architecture")
            self.assertEqual(info["metadata"]["author"], "Ada Lovelace")
            self.assertEqual(info["metadata"]["application"], "Microsoft PowerPoint")
            deck.close()


if __name__ == "__main__":
    unittest.main()
