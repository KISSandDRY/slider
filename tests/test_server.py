"""Integration tests for the HTTP server, authorization, and API endpoints."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.backends.base import BackendError
from phone_slider.backends.mock import MockBackend
from phone_slider.config import RemoteConfig
from phone_slider.presentation import PresentationDeck, PresentationState, SlideInfo
from phone_slider.preview import PreviewCache
from phone_slider.server import create_server
from phone_slider.window_info import WindowInfo


class _FailingBackend(MockBackend):
    def press_keys(self, keys: list[str]) -> None:  # type: ignore[override]
        raise BackendError("Simulated failure")


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.token = "test-secret-token"
        self.backend = MockBackend()
        self.config = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=self.token,
            profile="presentation",
            lock_ip=True,
        )
        self.server = create_server(
            self.config,
            self.backend,
            preview_cache=PreviewCache(enabled=True, capturer=lambda _w: (b"JPGDATA", "image/jpeg")),
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.state.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            resp_body = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, resp_body
        finally:
            conn.close()

    def test_unauthorized_requests_are_rejected(self) -> None:
        for path in ("/", "/wrong", f"/prefix{self.token}", f"/{self.token}extra"):
            status, _, _ = self._request("GET", path)
            self.assertEqual(status, 403, f"Expected 403 for {path}")

    def test_ui_redirect_and_assets(self) -> None:
        status, headers, _ = self._request("GET", f"/{self.token}")
        self.assertEqual(status, 302)
        self.assertEqual(headers["location"], f"/{self.token}/")

        status, headers, body = self._request("GET", f"/{self.token}/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        self.assertEqual(headers["referrer-policy"], "no-referrer")
        self.assertIn("default-src 'self'", headers["content-security-policy"])
        self.assertIn(b"app.js", body)

        status, headers, head_body = self._request("HEAD", f"/{self.token}/")
        self.assertEqual(status, 200)
        self.assertEqual(head_body, b"")
        self.assertEqual(headers["content-length"], str(len(body)))

        status, _, css = self._request("GET", f"/{self.token}/style.css")
        self.assertEqual(status, 200)
        self.assertIn(b".btn", css)

        status, _, js = self._request("GET", f"/{self.token}/app.js")
        self.assertEqual(status, 200)
        self.assertIn(b"/api/trigger/", js)

        status, headers, svg = self._request("GET", f"/{self.token}/favicon.svg")
        self.assertEqual(status, 200)
        self.assertIn("image/svg+xml", headers["content-type"])
        self.assertIn(b"<svg", svg)

        status, _, ico = self._request("GET", "/favicon.ico")
        self.assertEqual(status, 204)
        self.assertEqual(ico, b"")

    def test_api_config_health_and_trigger(self) -> None:
        status, _, raw = self._request("GET", f"/{self.token}/api/config")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["profile"], "presentation")
        self.assertNotIn(self.token, raw.decode())

        status, _, raw = self._request("GET", f"/{self.token}/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), {"ok": True, "backend": "mock"})

        status, _, raw = self._request("POST", f"/{self.token}/api/trigger/next")
        self.assertEqual(status, 200)
        trigger_data = json.loads(raw)
        self.assertTrue(trigger_data["ok"])
        self.assertEqual(trigger_data["action"], "next")
        self.assertEqual(trigger_data["current_slide"], 2)

        status, _, raw = self._request("GET", f"/{self.token}/api/state")
        self.assertEqual(status, 200)
        state_data = json.loads(raw)
        self.assertEqual(state_data["current_slide"], 2)
        self.assertIsNone(state_data["total_slides"])

        status, headers, preview_bytes = self._request("GET", f"/{self.token}/api/preview")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "image/jpeg")
        self.assertEqual(preview_bytes, b"JPGDATA")
        etag = headers["etag"]

        status, _, cached_body = self._request(
            "GET",
            f"/{self.token}/api/preview",
            headers={"If-None-Match": etag},
        )
        self.assertEqual(status, 304)
        self.assertEqual(cached_body, b"")

        # SSE stream delivers initial snapshot and exits cleanly on state.close()
        sse_conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            sse_conn.request("GET", f"/{self.token}/api/events")
            sse_resp = sse_conn.getresponse()
            self.assertEqual(sse_resp.status, 200)
            self.assertIn("text/event-stream", sse_resp.getheader("Content-Type") or "")
            first_chunk = sse_resp.readline().decode()
            self.assertEqual(first_chunk.strip(), "event: state")
        finally:
            sse_conn.close()

        status, _, raw = self._request(
            "POST",
            f"/{self.token}/api/mouse/move",
            body=json.dumps({"dx": 12, "dy": -8}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        status, _, _ = self._request(
            "POST",
            f"/{self.token}/api/mouse/click",
            body=json.dumps({"button": "right"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        status, _, _ = self._request(
            "POST",
            f"/{self.token}/api/mouse/scroll",
            body=json.dumps({"dy": -3}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(self.backend.mouse_moves, [(12, -8)])
        self.assertEqual(self.backend.mouse_clicks, ["right"])
        self.assertEqual(self.backend.mouse_scrolls, [-3])

        status, _, raw = self._request(
            "POST",
            f"/{self.token}/api/jump",
            body=json.dumps({"slide": 12}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["current_slide"], 12)

        status, _, raw = self._request("GET", f"/{self.token}/api/debug")
        self.assertEqual(status, 200)
        debug_data = json.loads(raw)
        self.assertEqual(debug_data["profile"], "presentation")
        self.assertNotIn(self.token, raw.decode())
        self.assertGreaterEqual(len(debug_data["clients"]), 1)

        status, _, _ = self._request("POST", f"/{self.token}/prev")
        self.assertEqual(status, 204)

        self.assertEqual(
            self.backend.history,
            [["right"], ["1"], ["2"], ["enter"], ["left"]],
        )

    def test_unknown_action_returns_404(self) -> None:
        status, _, _ = self._request("POST", f"/{self.token}/api/trigger/nonexistent")
        self.assertEqual(status, 404)

    def test_ip_lock_blocks_second_ip(self) -> None:
        self.assertTrue(self.server.state.authorize(self.token, "192.168.1.10"))
        self.assertTrue(self.server.state.authorize(self.token, "192.168.1.10"))
        self.assertFalse(self.server.state.authorize(self.token, "192.168.1.20"))

    def test_debug_restricted_for_non_loopback_unless_allowed(self) -> None:
        self.assertTrue(self.server.state.is_debug_allowed("127.0.0.1"))
        self.assertFalse(self.server.state.is_debug_allowed("192.168.1.50"))
        self.assertFalse(self.config.to_public_dict(client_ip="192.168.1.50")["show_debug_button"])
        self.assertTrue(self.config.to_public_dict(client_ip="127.0.0.1")["show_debug_button"])

        self.config.allow_client_debug = True
        self.assertTrue(self.server.state.is_debug_allowed("192.168.1.50"))
        self.assertTrue(self.config.to_public_dict(client_ip="192.168.1.50")["show_debug_button"])

    def test_backend_error_returns_500(self) -> None:
        self.server.state.backend = _FailingBackend()
        status, _, raw = self._request("POST", f"/{self.token}/api/trigger/next")
        self.assertEqual(status, 500)
        self.assertIn("Simulated failure", json.loads(raw)["error"])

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

            status, _, _ = self._request("POST", f"/{self.token}/api/trigger/next")
            self.assertEqual(status, 200)
            self.assertEqual(self.backend.history, [["right"]])
            # Counter must NOT increment while terminal is focused
            self.assertEqual(self.server.state.presentation.current_slide, 1)

            status, _, raw = self._request("GET", f"/{self.token}/api/state")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["preview_source"], "live")

            current_win = WindowInfo(
                title="Talk.pptx — LibreOffice Impress", icon_key="impress", source="sway"
            )
            status, _, _ = self._request("POST", f"/{self.token}/api/trigger/next")
            self.assertEqual(status, 200)
            self.assertEqual(self.server.state.presentation.current_slide, 2)
            status, _, raw = self._request("GET", f"/{self.token}/api/state")
            self.assertEqual(json.loads(raw)["preview_source"], "deck")

    def test_keyboard_type_and_key_endpoints(self) -> None:
        status, _, raw = self._request(
            "POST",
            f"/{self.token}/api/keyboard/type",
            body=json.dumps({"text": "Hello world!"}).encode("utf-8"),
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), {"ok": True, "length": 12})
        self.assertEqual(self.backend.typed_texts, ["Hello world!"])

        # Empty or oversized text returns 400.
        status, _, _ = self._request(
            "POST",
            f"/{self.token}/api/keyboard/type",
            body=json.dumps({"text": ""}).encode("utf-8"),
        )
        self.assertEqual(status, 400)
        status, _, _ = self._request(
            "POST",
            f"/{self.token}/api/keyboard/type",
            body=json.dumps({"text": "x" * 1001}).encode("utf-8"),
        )
        self.assertEqual(status, 400)

        status, _, raw = self._request(
            "POST",
            f"/{self.token}/api/keyboard/key",
            body=json.dumps({"keys": ["Ctrl", "C"]}).encode("utf-8"),
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), {"ok": True})
        self.assertEqual(self.backend.history[-1], ["ctrl", "c"])

        status, _, _ = self._request(
            "POST",
            f"/{self.token}/api/keyboard/key",
            body=json.dumps({"keys": ["a", "b", "c", "d", "e"]}).encode("utf-8"),
        )
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
