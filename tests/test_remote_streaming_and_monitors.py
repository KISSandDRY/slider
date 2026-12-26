"""Tests for remote streaming performance, monitor selector, overlay DPI, and Service Worker / ETag caching."""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _server_helpers import ServerTestBase
from slider.backends.mock import MockBackend
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.overlay import ScreenOverlayController
from slider.overlay_linux import _apply_overlay_command
from slider.overlay_win32 import bind_win32_overlay_apis
from slider.presence import PresenceHub
from slider.preview import (
    PreviewCache,
    PreviewFrame,
    RemoteTileStreamEncoder,
    _capture_wayland_raw_rgb,
    capture_window_preview,
    decode_psf2_packet,
    parse_xrandr_monitor_geometries,
)
from slider.state import ServerState
from slider.window_info import WindowInfo


class RemoteStreamingAndMonitorTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("PIL") is not None, "Pillow not installed")
    def test_remote_tile_encoder_zero_decode_rgb_and_skip_keyframe_on_delta(self) -> None:
        from PIL import Image, ImageDraw

        img1 = Image.new("RGB", (640, 360), (20, 24, 32))
        img2 = img1.copy()
        ImageDraw.Draw(img2).rectangle([10, 10, 40, 40], fill=(250, 80, 80))

        enc = RemoteTileStreamEncoder()
        # First frame encodes keyframe directly from rgb_image (no JPEG input bytes required).
        kf_res = enc.encode_frame(
            PreviewFrame(b"", "image/jpeg", time.monotonic(), 1, rgb_image=img1),
            tile_quality=64,
            force_keyframe=True,
        )
        self.assertIsNotNone(kf_res)
        assert kf_res is not None
        self.assertTrue(kf_res[0])
        self.assertTrue(kf_res[1])
        dec_kf = decode_psf2_packet(kf_res[1])
        self.assertIsNotNone(dec_kf)
        assert dec_kf is not None
        self.assertTrue(dec_kf[3])  # keyframe=True

        # Second frame with tiny change and include_keyframe=False skips full-frame JPEG encode.
        delta_res = enc.encode_frame(
            PreviewFrame(b"", "image/jpeg", time.monotonic(), 2, rgb_image=img2),
            tile_quality=64,
            include_keyframe=False,
        )
        self.assertIsNotNone(delta_res)
        assert delta_res is not None
        delta_pkt, kf_pkt = delta_res
        self.assertIsNotNone(delta_pkt)
        self.assertEqual(kf_pkt, b"")
        assert delta_pkt is not None
        dec_delta = decode_psf2_packet(delta_pkt)
        self.assertIsNotNone(dec_delta)
        assert dec_delta is not None
        self.assertFalse(dec_delta[3])  # delta packet
        self.assertEqual(len(dec_delta[4]), 1)  # single merged dirty tile

        # Identical third frame produces no packet at all (0 bandwidth).
        same_res = enc.encode_frame(
            PreviewFrame(b"", "image/jpeg", time.monotonic(), 3, rgb_image=img2),
            tile_quality=64,
            include_keyframe=False,
        )
        self.assertEqual(same_res, (None, b""))

    @unittest.skipUnless(importlib.util.find_spec("PIL") is not None, "Pillow not installed")
    def test_capture_wayland_raw_rgb_skips_slow_grim_scale_and_resizes_in_pillow(self) -> None:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (800, 450), (30, 60, 90)).save(buf, format="PPM")
        ppm_bytes = buf.getvalue()
        seen_cmds: list[list[str]] = []

        def fake_run(cmd: list[str], **_kw: object) -> SimpleNamespace:
            seen_cmds.append(cmd)
            return SimpleNamespace(returncode=0, stdout=ppm_bytes, stderr=b"")

        win = WindowInfo(title="Desktop", app_id="sway", output_name="HDMI-A-1", source="sway")
        img = _capture_wayland_raw_rgb(
            "/usr/bin/grim",
            win,
            include_cursor=True,
            target_monitor="DP-1",
            scale=0.5,
            fast_resize=True,
            run=fake_run,
        )
        self.assertIsNotNone(img)
        self.assertEqual(img.size, (400, 225))
        self.assertNotIn("-s", seen_cmds[0])
        self.assertIn("ppm", seen_cmds[0])
        self.assertIn("DP-1", seen_cmds[0])

    def test_presence_hub_keyframe_and_queue_pressure_tracking(self) -> None:
        hub = PresenceHub(on_notify=lambda: None, on_client_offline=lambda _ip: None)
        sock = MagicMock()
        received: list[bytes] = []
        hub.register_ws(sock, "198.51.100.5", enqueue_preview=lambda pkt: received.append(pkt) or True)
        self.assertTrue(hub.needs_any_ws_keyframe())
        hub.broadcast_ws_preview(
            PreviewFrame(b"x", "image/jpeg", time.monotonic(), 1),
            delta_packet=b"delta",
            keyframe_packet=b"keyframe",
        )
        self.assertEqual(received, [b"keyframe"])
        self.assertFalse(hub.needs_any_ws_keyframe())
        max_q, dropped = hub.ws_queue_pressure()
        self.assertEqual((max_q, dropped), (0, 0))
        hub.close()

    def test_cross_platform_monitor_geometry_and_overlay_monitor_propagation(self) -> None:
        xr_out = (
            "Monitors: 2\n"
            " 0: +*eDP-1 1920/344x1080/194+0+0  eDP-1\n"
            " 1: +HDMI-1 2560/597x1440/336+1920+0  HDMI-1\n"
        )
        geoms = parse_xrandr_monitor_geometries(xr_out)
        self.assertEqual(geoms["eDP-1"], (0, 0, 1920, 1080))
        self.assertEqual(geoms["HDMI-1"], (1920, 0, 2560, 1440))

        # macOS screencapture uses -D <idx> for target monitor.
        mac_cmds: list[list[str]] = []

        def fake_mac_run(cmd: list[str], **_kw: object) -> SimpleNamespace:
            mac_cmds.append(cmd)
            Path(cmd[-1]).write_bytes(b"\xff\xd8\xffMAC")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        res_mac = capture_window_preview(
            WindowInfo(title="App"),
            full_screen=True,
            include_cursor=True,
            target_monitor="monitor:2",
            platform="darwin",
            which=lambda n: "/usr/sbin/screencapture" if n == "screencapture" else None,
            run=fake_mac_run,
        )
        self.assertEqual(res_mac, (b"\xff\xd8\xffMAC", "image/jpeg"))
        self.assertIn("-D", mac_cmds[0])
        self.assertIn("2", mac_cmds[0])

        # Overlay monitor command & Win32 SetWindowPos binding.
        st_dict: dict[str, object] = {}
        quit_flag, redraw = _apply_overlay_command(st_dict, '{"cmd":"monitor","monitor":"HDMI-1"}')
        self.assertFalse(quit_flag)
        self.assertTrue(redraw)
        self.assertEqual(st_dict["monitor"], "HDMI-1")
        self.assertTrue(st_dict["monitor_dirty"])

        user32, gdi32, gdiplus, kernel32 = MagicMock(), MagicMock(), MagicMock(), MagicMock()
        bind_win32_overlay_apis(user32, gdi32, gdiplus, kernel32)
        self.assertEqual(len(user32.SetWindowPos.argtypes), 7)

        # ServerState.set_target_monitor propagates to both preview_cache and overlay.
        cfg = RemoteConfig(mode="presentation", token="tok-mon-1234", lock_ip=False)
        fake_backend = MagicMock()
        overlay = ScreenOverlayController(enabled=True, backend_factory=lambda: (fake_backend, "mock"))
        state = ServerState(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=True),
            overlay=overlay,
        )
        try:
            state.set_target_monitor("HDMI-1")
            assert state.preview_cache is not None
            self.assertEqual(state.preview_cache.target_monitor, "HDMI-1")
            self.assertEqual(overlay.status_dict()["target_monitor"], "HDMI-1")
        finally:
            state.close()


class OfflineResilienceHttpTests(ServerTestBase):
    def test_token_scoped_service_worker_and_static_etag_304(self) -> None:
        st, hdrs, body = self._request("GET", f"/{self.token}/sw.js")
        self.assertEqual(st, 200)
        self.assertIn(b"slider-static-v6", body)
        self.assertIn("javascript", hdrs.get("content-type", ""))
        self.assertNotIn(self.token.encode(), body)

        st2, hdrs2, _ = self._request("GET", f"/{self.token}/app.js")
        self.assertEqual(st2, 200)
        etag = hdrs2.get("etag")
        self.assertTrue(etag)
        st3, _, body3 = self._request(
            "GET", f"/{self.token}/app.js", headers={"If-None-Match": str(etag)}
        )
        self.assertEqual(st3, 304)
        self.assertEqual(body3, b"")


if __name__ == "__main__":
    unittest.main()
