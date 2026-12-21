"""HTTP server core routing, static assets, gzip, keep-alive, and random port tests."""

from __future__ import annotations

import errno
import gzip
import http.client
import json
import socket
import struct
import threading
import unittest
from unittest.mock import patch

from _server_helpers import FailingBackend, ServerTestBase
from slider.backends.mock import MockBackend
from slider.config import RANDOM_PORT_MAX, RANDOM_PORT_MIN, RemoteConfig
from slider.server import STATIC_MIME_TYPES, RemoteRequestHandler, SliderHTTPServer, create_server
from slider.state import WEB_ASSET_FILES


class ServerHttpTests(ServerTestBase):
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
        self.assertEqual(payload["mode"], "presentation")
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

        status, _, raw = self._request("GET", f"/{self.token}/api/admin/state")
        self.assertEqual(status, 200)
        admin_data = json.loads(raw)
        self.assertEqual(admin_data["mode"], "presentation")
        self.assertNotIn(self.token, raw.decode())
        self.assertGreaterEqual(len(admin_data["clients"]), 1)

        # Legacy /api/debug route removed cleanly in favor of /api/admin/state.
        status_legacy, _, _ = self._request("GET", f"/{self.token}/api/debug")
        self.assertEqual(status_legacy, 404)

        status, _, _ = self._request("POST", f"/{self.token}/prev")
        self.assertEqual(status, 204)

        self.assertEqual(
            self.backend.history,
            [["right"], ["1"], ["2"], ["enter"], ["left"]],
        )

    def test_unknown_action_returns_404(self) -> None:
        status, _, _ = self._request("POST", f"/{self.token}/api/trigger/nonexistent")
        self.assertEqual(status, 404)

    def test_backend_error_returns_500(self) -> None:
        self.server.state.backend = FailingBackend()
        status, _, raw = self._request("POST", f"/{self.token}/api/trigger/next")
        self.assertEqual(status, 500)
        self.assertIn("Simulated failure", json.loads(raw)["error"])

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

    def test_keepalive_reset_and_log_token_redaction(self) -> None:
        with self.assertLogs("slider.server", level="DEBUG") as cm:
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=2)
            try:
                sock.sendall(
                    f"GET /{self.token}/api/health HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode(
                        "ascii"
                    )
                )
                resp = sock.recv(4096)
                self.assertIn(b"200 OK", resp)
                # Force TCP RST on idle keep-alive socket just like a mobile browser aborting
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            finally:
                sock.close()
            threading.Event().wait(0.03)

        joined = "\n".join(cm.output)
        self.assertIn("/<token>/api/health", joined)
        self.assertNotIn(self.token, joined)
        self.assertNotIn("Unhandled socket error", joined)

    def test_keepalive_idle_timeout_suppresses_error_spam(self) -> None:
        orig_timeout = RemoteRequestHandler.timeout
        RemoteRequestHandler.timeout = 0.05
        try:
            with self.assertLogs("slider.server", level="DEBUG") as cm:
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
                try:
                    conn.request("GET", f"/{self.token}/api/health")
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    resp.read()
                    threading.Event().wait(0.11)
                finally:
                    conn.close()
        finally:
            RemoteRequestHandler.timeout = orig_timeout

        joined = "\n".join(cm.output)
        self.assertNotIn("TimeoutError", joined)
        self.assertNotIn("Request timed out", joined)

    def test_http_gzip_negotiation_for_assets_and_images(self) -> None:
        status, headers, raw_js = self._request("GET", f"/{self.token}/app.js")
        self.assertEqual(status, 200)
        self.assertNotIn("content-encoding", headers)
        self.assertEqual(headers.get("vary"), "Accept-Encoding")

        status, gz_headers, gz_js = self._request(
            "GET",
            f"/{self.token}/app.js",
            headers={"Accept-Encoding": "deflate, gzip, br"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(gz_headers.get("content-encoding"), "gzip")
        self.assertEqual(gz_headers.get("vary"), "Accept-Encoding")
        self.assertLess(len(gz_js), len(raw_js))
        self.assertEqual(gzip.decompress(gz_js), raw_js)

        status, q0_headers, q0_js = self._request(
            "GET",
            f"/{self.token}/app.js",
            headers={"Accept-Encoding": "gzip;q=0"},
        )
        self.assertEqual(status, 200)
        self.assertNotIn("content-encoding", q0_headers)
        self.assertEqual(q0_js, raw_js)

        status, img_headers, img_body = self._request(
            "GET",
            f"/{self.token}/api/preview",
            headers={"Accept-Encoding": "gzip"},
        )
        self.assertEqual(status, 200)
        self.assertNotIn("content-encoding", img_headers)
        self.assertEqual(img_body, b"JPGDATA")

    def test_modular_web_assets_and_automatic_tablet_stage_elements(self) -> None:
        st, hdrs, raw_html = self._request("GET", f"/{self.token}/")
        self.assertEqual(st, 200)
        html = raw_html.decode("utf-8")
        self.assertIn("text/html", hdrs.get("content-type", ""))
        for elem_id in (
            "presenter-stage",
            "next-preview-card",
            "next-preview-img",
            "stage-notes-card",
            "stage-notes-body",
        ):
            self.assertIn(f'id="{elem_id}"', html)
        self.assertNotIn("tablet-toggle", html.lower())

        # Every non-HTML asset in WEB_ASSET_FILES must be served via STATIC_MIME_TYPES
        expected_static = {name for name in WEB_ASSET_FILES if name != "index.html"}
        self.assertEqual(set(STATIC_MIME_TYPES.keys()), expected_static)

        for asset, expected_mime in STATIC_MIME_TYPES.items():
            ast, ahdrs, abody = self._request(
                "GET",
                f"/{self.token}/{asset}",
                headers={"Accept-Encoding": "gzip"},
            )
            self.assertEqual(ast, 200, f"Asset {asset} failed")
            self.assertIn(expected_mime.split(";")[0], ahdrs.get("content-type", ""))
            self.assertGreater(len(abody), 10)

    def test_random_port_binds_unused_high_port_and_retries_busy(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", random_port=True, token="rand-tok")
        real_srv = create_server(cfg, MockBackend())
        try:
            real_port = real_srv.server_address[1]
            self.assertGreaterEqual(real_port, RANDOM_PORT_MIN)
            self.assertLessEqual(real_port, RANDOM_PORT_MAX)
            self.assertFalse(real_srv.state._stop_event.is_set())
        finally:
            real_srv.server_close()

        orig_bind = SliderHTTPServer.server_bind
        attempts = 0

        def _flaky_bind(srv_self: SliderHTTPServer) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError(errno.EADDRINUSE, "port busy")
            if attempts == 2:
                raise PermissionError("excluded port range")
            srv_self.server_address = (srv_self.server_address[0], 0)
            orig_bind(srv_self)

        with patch.object(SliderHTTPServer, "server_bind", _flaky_bind):
            retried_srv = create_server(cfg, MockBackend())
        try:
            self.assertEqual(attempts, 3)
            self.assertGreater(retried_srv.server_address[1], 0)
            self.assertFalse(retried_srv.state._stop_event.is_set())
        finally:
            retried_srv.server_close()

        always_busy_addrs: list[tuple[str, int]] = []

        def _always_busy_non_zero(srv_self: SliderHTTPServer) -> None:
            addr = (str(srv_self.server_address[0]), int(srv_self.server_address[1]))
            always_busy_addrs.append(addr)
            if addr[1] != 0:
                raise OSError(errno.EADDRINUSE, "all candidates busy")
            orig_bind(srv_self)

        with patch.object(SliderHTTPServer, "server_bind", _always_busy_non_zero):
            fallback_srv = create_server(cfg, MockBackend())
        try:
            self.assertEqual(len(always_busy_addrs), 33)
            self.assertEqual(always_busy_addrs[-1][1], 0)
            self.assertGreater(fallback_srv.server_address[1], 0)
            self.assertFalse(fallback_srv.state._stop_event.is_set())
        finally:
            fallback_srv.server_close()

    def test_stopping_state_blocks_keepalive_requests_and_closes_sockets(self) -> None:
        import http.client

        # Open a persistent HTTP/1.1 keep-alive connection and verify normal action works first
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2.0)
        try:
            conn.request("GET", f"/{self.token}/api/health")
            r1 = conn.getresponse()
            self.assertEqual(r1.status, 200)
            r1.read()

            # Simulate TUI pressing 'y' (sets stop_event before Polkit firewall cleanup blocks)
            self.server.state._stop_event.set()
            conn.request("POST", f"/{self.token}/api/trigger/next")
            r2 = conn.getresponse()
            self.assertEqual(r2.status, 503)
            r2.read()
            self.assertEqual(self.backend.history, [])

            # Direct BackendError guard on ServerState while stopping
            from slider.backends.base import BackendError

            action = self.server.state.get_action("next")
            assert action is not None
            with self.assertRaises(BackendError):
                self.server.state.trigger_action(action, client_ip="127.0.0.1")
            self.assertEqual(self.backend.history, [])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
