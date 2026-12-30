"""Presentation HUD, thumbnails, visual sync, remote preview, and desktop watcher tests."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import patch

from _server_helpers import ServerTestBase, start_http_server, stop_http_server, wait_until
from slider.backends.mock import MockBackend
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.presentation import PresentationDeck, PresentationState, SlideInfo
from slider.preview import PreviewCache, encode_rgb24_bmp
from slider.server import create_server
from slider.window_info import WindowInfo


class ServerPresentationTests(ServerTestBase):
    def test_slide_thumbnail_with_unicode_deck_filename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            thumb = Path(tmp) / "slide-01.jpg"
            thumb.write_bytes(b"\xff\xd8\xff\xe0JPEGDATA")
            deck = PresentationDeck(
                source_path=Path(tmp) / "Презентація — ElectroHub.pptx",
                deck_type="pptx",
                slides=[SlideInfo(number=1, title="Титульний слайд", thumbnail_path=thumb)],
                thumbs_ready=True,
            )
            self.server.state.presentation = PresentationState(deck=deck, auto_discover=False)
            status, headers, body = self._request("GET", f"/{self.token}/api/slides/1/thumb")
            self.assertEqual(status, 200)
            self.assertEqual(body, b"\xff\xd8\xff\xe0JPEGDATA")
            self.assertEqual(headers.get("content-type"), "image/jpeg")
            etag = headers.get("etag")
            self.assertIsNotNone(etag)
            assert etag is not None
            etag.encode("ascii")

            status2, _, _ = self._request(
                "GET",
                f"/{self.token}/api/slides/1/thumb",
                headers={"If-None-Match": etag},
            )
            self.assertEqual(status2, 304)

    def test_trigger_outside_presentation_preserves_slide_counter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            thumb = Path(tmp) / "slide-01.jpg"
            thumb.write_bytes(b"JPG")
            deck = PresentationDeck(
                source_path=Path(tmp) / "Talk.pptx",
                deck_type="pptx",
                slides=[
                    SlideInfo(number=1, title="One", thumbnail_path=thumb),
                    SlideInfo(number=2, title="Two", thumbnail_path=thumb),
                ],
                thumbs_ready=True,
            )
            self.server.state.presentation = PresentationState(deck=deck, auto_discover=False)

            current_win = WindowInfo(title="bash", icon_key="terminal", source="sway")
            self.server.state.window_inspector.get_active_window = lambda force_refresh=False: (
                current_win
            )

            status, _, raw_out = self._request("POST", f"/{self.token}/api/trigger/next")
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(raw_out).get("suppressed"))
            self.assertEqual(self.backend.history, [])
            self.assertEqual(self.server.state.presentation.current_slide, 1)

            status, _, raw = self._request("GET", f"/{self.token}/api/state")
            self.assertEqual(status, 200)
            out_state = json.loads(raw)
            self.assertEqual(out_state["preview_source"], "live")
            self.assertFalse(out_state["is_presenting"])

            current_win = WindowInfo(
                title="Presenting: Talk.pptx — LibreOffice Impress",
                icon_key="impress",
                is_fullscreen=True,
                source="sway",
                window_role="audience_slideshow",
            )
            status, _, _ = self._request("POST", f"/{self.token}/api/trigger/next")
            self.assertEqual(status, 200)
            self.assertEqual(self.backend.history, [["right"]])
            self.assertEqual(self.server.state.presentation.current_slide, 2)
            status, _, raw = self._request("GET", f"/{self.token}/api/state")
            in_state = json.loads(raw)
            self.assertEqual(in_state["preview_source"], "deck")
            self.assertTrue(in_state["is_presenting"])

    def test_non_presentation_window_skips_preview_and_slides(self) -> None:
        current_win = WindowInfo(
            title="foot",
            app_id="foot",
            icon_key="terminal",
            source="sway",
        )
        self.server.state.window_inspector.get_active_window = lambda force_refresh=False: current_win

        status, _, raw = self._request("GET", f"/{self.token}/api/state")
        self.assertEqual(status, 200)
        state_data = json.loads(raw)
        self.assertFalse(state_data["is_presenting"])
        self.assertFalse(state_data["preview_available"])
        self.assertEqual(state_data["slides"], [])

        status, _, _ = self._request("GET", f"/{self.token}/api/preview")
        self.assertEqual(status, 404)
        self.assertEqual(self.capture_calls, 0)

        status, _, raw_trig = self._request("POST", f"/{self.token}/api/trigger/next")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw_trig).get("suppressed"))
        self.assertEqual(self.backend.history, [])
        assert self.server.state.presentation is not None
        self.assertEqual(self.server.state.presentation.current_slide, 1)
        self.assertEqual(self.capture_calls, 0)

        current_win = WindowInfo(
            title="Q4 Roadmap - Google Slides — Google Chrome",
            app_id="google-chrome",
            icon_key="browser",
            is_fullscreen=True,
            source="sway",
        )
        status, _, raw = self._request("GET", f"/{self.token}/api/state")
        self.assertEqual(status, 200)
        active_state = json.loads(raw)
        self.assertTrue(active_state["is_presenting"])
        self.assertTrue(active_state["in_slideshow"])
        self.assertTrue(active_state["preview_available"])
        self.assertGreater(len(active_state["slides"]), 0)

        status, _, preview_bytes = self._request("GET", f"/{self.token}/api/preview")
        self.assertEqual(status, 200)
        self.assertEqual(preview_bytes, b"JPGDATA")
        self.assertEqual(self.capture_calls, 1)

    def test_remote_mode_always_enables_live_preview(self) -> None:
        remote_cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="rem-tok",
            mode="remote",
            lock_ip=False,
        )
        captures = 0

        def _cap(_win: WindowInfo) -> tuple[bytes, str]:
            nonlocal captures
            captures += 1
            return (b"REMOTEJPG", "image/jpeg")

        srv = create_server(
            remote_cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=True, capturer=_cap),
        )
        srv.state.window_inspector.get_active_window = lambda force_refresh=False: WindowInfo(
            title="Talk.pptx (4 / 12) — LibreOffice Impress",
            app_id="impress",
            icon_key="impress",
            parsed_slide=4,
            parsed_total=12,
            source="sway",
        )
        port = srv.server_address[1]
        thread = start_http_server(srv)
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request("GET", "/rem-tok/api/state")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                st_data = json.loads(resp.read())
                self.assertTrue(st_data["preview_available"])
                self.assertEqual(st_data["preview_source"], "live")
                self.assertEqual(st_data["slides"], [])
                self.assertIsNone(st_data["total_slides"])
                self.assertFalse(st_data["is_presenting"])

                conn.request("GET", "/rem-tok/api/preview")
                prev_resp = conn.getresponse()
                self.assertEqual(prev_resp.status, 200)
                self.assertEqual(prev_resp.read(), b"REMOTEJPG")
                self.assertEqual(captures, 1)
            finally:
                conn.close()
        finally:
            stop_http_server(srv, thread)

    def test_black_screen_state_syncs_across_clients_and_resets_on_exit(self) -> None:
        # In editor mode (is_fullscreen=False), blank is suppressed so 'b' is not typed into slides.
        self.server.state.window_inspector.get_active_window = lambda force_refresh=False: WindowInfo(
            title="Demo.pptx — LibreOffice Impress",
            app_id="impress",
            icon_key="impress",
            source="test",
            is_fullscreen=False,
        )
        status, _, raw = self._request("POST", f"/{self.token}/api/trigger/blank")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertFalse(payload["is_blacked"])
        self.assertTrue(payload.get("suppressed"))
        self.assertEqual(self.backend.history, [])

        # In active fullscreen slideshow mode, blank toggles and exit resets.
        self.server.state.window_inspector.get_active_window = lambda force_refresh=False: WindowInfo(
            title="Demo.pptx — LibreOffice Impress",
            app_id="impress",
            icon_key="impress",
            source="test",
            is_fullscreen=True,
        )
        status, _, _ = self._request("POST", f"/{self.token}/api/trigger/blank")
        self.assertEqual(status, 200)
        status, _, raw = self._request("GET", f"/{self.token}/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["is_blacked"])

        status, _, _ = self._request("POST", f"/{self.token}/api/trigger/exit")
        self.assertEqual(status, 200)
        status, _, raw = self._request("GET", f"/{self.token}/api/state")
        self.assertFalse(json.loads(raw)["is_blacked"])

    def test_libreoffice_nonfirst_start_syncs_and_host_changes_stream_sse(self) -> None:
        def make_slide_bmp(slide_idx: int) -> bytes:
            w, h = 32, 18
            buf = bytearray(w * h * 3)
            for y in range(h):
                for x in range(w):
                    bright = (
                        (slide_idx == 1 and y < 6)
                        or (slide_idx == 2 and y >= h - 6)
                        or (slide_idx == 3 and x >= w - 10)
                    )
                    v = 240 if bright else 25
                    i = (y * w + x) * 3
                    buf[i] = buf[i + 1] = buf[i + 2] = v
            return encode_rgb24_bmp(w, h, bytes(buf))

        with tempfile.TemporaryDirectory() as tmp:
            slides = []
            for idx in (1, 2, 3):
                p = Path(tmp) / f"slide-0{idx}.bmp"
                p.write_bytes(make_slide_bmp(idx))
                slides.append(SlideInfo(number=idx, title=f"Slide {idx}", thumbnail_path=p))
            deck = PresentationDeck(
                source_path=Path(tmp) / "Talk.odp",
                deck_type="odp",
                slides=slides,
                thumbs_ready=True,
            )
            screen_slide = [2]
            preview = PreviewCache(
                enabled=True,
                min_interval_seconds=0.0,
                capturer=lambda _w: (make_slide_bmp(screen_slide[0]), "image/bmp"),
            )
            cfg = RemoteConfig(
                host="127.0.0.1",
                port=0,
                token="lo-tok",
                mode="presentation",
                lock_ip=False,
            )
            srv = create_server(
                cfg,
                MockBackend(),
                client_resolver=ClientResolver(enable_dns=False),
                preview_cache=preview,
            )
            pres = PresentationState(deck=deck, auto_discover=False, current_slide=1)
            pres.mark_visual_sync_needed()
            srv.state.presentation = pres
            win = WindowInfo(title="Talk.odp — LibreOffice Impress", icon_key="impress", source="sway")
            srv.state.window_inspector.get_active_window = lambda force_refresh=False: win

            sub = srv.state.event_bus.subscribe()
            try:
                st_before = srv.state.get_presentation_snapshot()
                self.assertEqual(st_before["preview_source"], "live")

                srv.state._on_presentation_async_update()
                st_synced = srv.state.get_presentation_snapshot()
                self.assertEqual(st_synced["current_slide"], 2)
                self.assertEqual(st_synced["preview_source"], "deck")

                while True:
                    try:
                        sub.get(timeout=0.01)
                    except queue.Empty:
                        break
                screen_slide[0] = 3
                srv.state._poll_host_visual_update(win, now_presenting=True)

                ev = sub.get(timeout=0.5)
                self.assertIsNotNone(ev)
                assert ev is not None
                self.assertEqual(ev.event, "state")
                self.assertEqual(ev.data["current_slide"], 3)

                pres.update_bounds(current_slide=1)
                pres.mark_visual_sync_needed()
                srv.state.notify_state_changed(
                    invalidate_preview=False, verify_slide_on_timer=True, delay_preview_s=0.02
                )
                self.assertTrue(wait_until(lambda: pres.current_slide == 3, timeout=1.0))
            finally:
                sub.close()
                srv.state.close()
                srv.server_close()

    def test_multi_deck_thumb_cache_isolation_and_window_mismatch_404(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            t1 = root / "d1.jpg"
            t2 = root / "d2.jpg"
            t1.write_bytes(b"DECK1_JPG")
            t2.write_bytes(b"DECK2_JPG")
            deck1 = PresentationDeck(
                source_path=root / "First.odp",
                deck_type="odp",
                slides=[SlideInfo(number=1, title="First", thumbnail_path=t1)],
                thumbs_ready=True,
            )
            deck2 = PresentationDeck(
                source_path=root / "Second.odp",
                deck_type="odp",
                slides=[SlideInfo(number=1, title="Second", thumbnail_path=t2)],
                thumbs_ready=True,
            )
            pres = PresentationState(deck=deck1, auto_discover=False)
            pres._auto_deck_path = deck1.source_path
            self.server.state.presentation = pres
            current_win = WindowInfo(
                title="First.odp — LibreOffice Impress", icon_key="impress", source="sway"
            )
            self.server.state.window_inspector.get_active_window = lambda force_refresh=False: (
                current_win
            )

            st, hdrs, body = self._request("GET", f"/{self.token}/api/slides/1/thumb?d={deck1.deck_id}")
            self.assertEqual(st, 200)
            self.assertEqual(body, b"DECK1_JPG")
            self.assertIn(f"-{deck1.deck_id}-1", hdrs.get("etag", ""))

            st_stale, _, _ = self._request("GET", f"/{self.token}/api/slides/1/thumb?d={deck2.deck_id}")
            self.assertEqual(st_stale, 404)

            current_win = WindowInfo(
                title="Second.odp — LibreOffice Impress", icon_key="impress", source="sway"
            )
            st_state, _, raw_state = self._request("GET", f"/{self.token}/api/state")
            self.assertEqual(st_state, 200)
            st_json = json.loads(raw_state)
            self.assertEqual(st_json["deck_id"], 0)
            self.assertFalse(st_json["thumbs_ready"])
            self.assertEqual(st_json["preview_source"], "live")

            st_mismatch, _, _ = self._request(
                "GET", f"/{self.token}/api/slides/1/thumb?d={deck1.deck_id}"
            )
            self.assertEqual(st_mismatch, 404)

    def test_desktop_watcher_sleeps_when_zero_subscribers(self) -> None:
        bus_calls = 0
        orig_wait = self.server.state.event_bus.wait_for_subscribers

        def tracked_wait(*, timeout: float | None = None) -> bool:
            nonlocal bus_calls
            bus_calls += 1
            self.server.state._stop_event.set()
            return orig_wait(timeout=0.01)

        with (
            patch.object(self.server.state, "_stop_event", threading.Event()),
            patch.object(self.server.state.event_bus, "wait_for_subscribers", side_effect=tracked_wait),
        ):
            self.server.state._desktop_watcher_loop()
        self.assertGreaterEqual(bus_calls, 1)

    def test_app_js_wires_touch_device_check_for_pointer_ui(self) -> None:
        st, _hdrs, app_js = self._request("GET", f"/{self.token}/app.js")
        self.assertEqual(st, 200)
        app_src = app_js.decode("utf-8")
        self.assertIn("isTouchDevice: isMobileTouchDevice", app_src)
        self.assertIn("presenterCtrl.isPointerMode()", app_src)


if __name__ == "__main__":
    unittest.main()
