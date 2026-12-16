"""Integration tests for the HTTP server, authorization, and API endpoints."""

from __future__ import annotations

import gzip
import http.client
import json
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.backends.base import BackendError
from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.presentation import PresentationDeck, PresentationState, SlideInfo
from slider.preview import PreviewCache
from slider.server import create_server
from slider.window_info import WindowInfo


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
            mode="presentation",
            lock_ip=True,
        )
        self.capture_calls = 0

        def _fake_capture(_win: WindowInfo) -> tuple[bytes, str]:
            self.capture_calls += 1
            return (b"JPGDATA", "image/jpeg")

        self.server = create_server(
            self.config,
            self.backend,
            preview_cache=PreviewCache(enabled=True, capturer=_fake_capture),
        )
        self.server.state.window_inspector.get_active_window = lambda force_refresh=False: WindowInfo(
            title="Demo.pptx — LibreOffice Impress",
            app_id="impress",
            icon_key="impress",
            source="test",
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

    def test_ip_lock_blocks_second_ip(self) -> None:
        self.assertTrue(self.server.state.authorize(self.token, "192.168.1.10"))
        self.assertTrue(self.server.state.authorize(self.token, "192.168.1.10"))
        self.assertFalse(self.server.state.authorize(self.token, "192.168.1.20"))

    def test_host_connect_first_never_locks_out_phone_qr(self) -> None:
        from unittest.mock import patch

        with patch(
            "slider.state.is_local_host_ip",
            side_effect=lambda ip: ip in ("127.0.0.1", "192.168.0.111"),
        ):
            # Host opens UI/Admin via loopback and LAN IP before scanning on phone
            self.assertTrue(self.server.state.authorize(self.token, "127.0.0.1"))
            self.assertTrue(self.server.state.authorize(self.token, "192.168.0.111"))
            self.assertIsNone(self.server.state.authorized_ip)
            self.assertIsNone(self.server.state.admin_ip)

            # Phone scanning QR succeeds and locks onto the phone IP cleanly
            self.assertTrue(
                self.server.state.authorize(self.token, "192.168.0.112", user_agent="Android")
            )
            self.assertEqual(self.server.state.authorized_ip, "192.168.0.112")
            self.assertEqual(self.server.state.admin_ip, "192.168.0.112")

            # Another phone is still rejected by IP lock, while host retains full access
            self.assertFalse(self.server.state.authorize(self.token, "192.168.0.113"))
            self.assertTrue(self.server.state.authorize(self.token, "192.168.0.111"))
            self.assertTrue(self.server.state.authorize(self.token, "127.0.0.1"))

    def test_admin_first_join_ban_mute_and_transfer(self) -> None:
        self.assertEqual(self.config.admin_mode, "first")
        # Host loopback has admin access without claiming the first remote phone slot.
        self.assertTrue(self.server.state.is_admin_request("127.0.0.1"))
        self.assertIsNone(self.server.state.admin_ip)

        multi_cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=self.token,
            mode="remote",
            lock_ip=False,
        )
        from slider.server import ServerState

        state = ServerState(config=multi_cfg, backend=MockBackend())
        try:
            self.assertTrue(state.authorize(self.token, "127.0.0.1"))
            self.assertIsNone(state.admin_ip)
            self.assertTrue(state.authorize(self.token, "203.0.113.10", user_agent="Android"))
            self.assertEqual(state.admin_ip, "203.0.113.10")
            self.assertTrue(state.authorize(self.token, "203.0.113.11", user_agent="iPhone"))

            self.assertTrue(state.is_admin_request("203.0.113.10"))
            self.assertFalse(state.is_admin_request("203.0.113.11"))
            self.assertTrue(multi_cfg.to_public_dict(is_admin=True)["is_admin"])
            self.assertFalse(multi_cfg.to_public_dict(is_admin=False)["is_admin"])

            # Cannot ban or mute host loopback or active admin
            for fn in (
                lambda ip: state.set_client_banned(ip, True),
                lambda ip: state.set_client_muted(ip, True),
            ):
                with self.assertRaises(ValueError):
                    fn("127.0.0.1")
                with self.assertRaises(ValueError):
                    fn("203.0.113.10")

            # Mute/unmute tracks state cleanly
            state.set_client_muted("203.0.113.11", True)
            self.assertTrue(state.is_client_muted("203.0.113.11"))
            state.set_client_muted("203.0.113.11", False)
            self.assertFalse(state.is_client_muted("203.0.113.11"))

            # Global mute-all locks non-admin clients to view-only, and allows selective per-client unmute
            state.authorize(self.token, "203.0.113.12", user_agent="iPhone")
            state.set_all_clients_muted(True)
            self.assertTrue(state.is_client_muted("203.0.113.11"))
            self.assertTrue(state.is_client_muted("203.0.113.12"))
            self.assertFalse(state.is_client_muted("203.0.113.10"))
            self.assertFalse(state.is_client_muted("127.0.0.1"))

            state.set_client_muted("203.0.113.11", False)
            self.assertFalse(state.is_client_muted("203.0.113.11"))
            self.assertTrue(state.is_client_muted("203.0.113.12"))
            state.authorize(self.token, "203.0.113.2", user_agent="Android")
            mute_snap = state.get_admin_snapshot()
            self.assertEqual(
                [c["ip"] for c in mute_snap["clients"]],
                ["127.0.0.1", "203.0.113.2", "203.0.113.10", "203.0.113.11", "203.0.113.12"],
            )
            self.assertTrue(mute_snap["clients_muted"])
            by_ip_muted = {c["ip"]: c for c in mute_snap["clients"]}
            self.assertFalse(by_ip_muted["203.0.113.11"]["muted"])
            self.assertTrue(by_ip_muted["203.0.113.12"]["muted"])
            self.assertFalse(by_ip_muted["203.0.113.10"]["muted"])
            state.set_client_muted("203.0.113.11", True)
            self.assertTrue(state.is_client_muted("203.0.113.11"))

            state.set_all_clients_muted(False)
            self.assertFalse(state.is_client_muted("203.0.113.11"))
            self.assertFalse(state.is_client_muted("203.0.113.12"))

            # Ban second client, verify denied, then unban and transfer admin
            state.set_client_banned("203.0.113.11", True)
            self.assertFalse(state.authorize(self.token, "203.0.113.11"))
            snapshot = state.get_admin_snapshot()
            by_ip = {c["ip"]: c for c in snapshot["clients"]}
            self.assertEqual(by_ip["203.0.113.10"]["role"], "admin")
            self.assertTrue(by_ip["203.0.113.11"]["banned"])

            state.set_client_banned("203.0.113.11", False)
            self.assertTrue(state.authorize(self.token, "203.0.113.11"))
            state.transfer_admin("203.0.113.11")
            self.assertEqual(state.admin_ip, "203.0.113.11")
            self.assertTrue(state.is_admin_request("203.0.113.11"))
            self.assertFalse(state.is_admin_request("203.0.113.10"))

            state.authorized_ip = "203.0.113.11"
            self.assertEqual(state.release_ip_lock(), "203.0.113.11")
            self.assertIsNone(state.authorized_ip)
        finally:
            state.close()

    def test_admin_password_mode_login_logs_and_logout(self) -> None:
        pw_cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="pw-tok",
            mode="presentation",
            lock_ip=False,
            admin_password="my-admin-pass",
        )
        pw_srv = create_server(pw_cfg, MockBackend())
        pw_port = pw_srv.server_address[1]
        pw_thread = threading.Thread(target=pw_srv.serve_forever, daemon=True)
        pw_thread.start()

        def req(
            method: str,
            path: str,
            *,
            body: bytes | None = None,
            headers: dict[str, str] | None = None,
        ) -> tuple[int, dict[str, str], bytes]:
            conn = http.client.HTTPConnection("127.0.0.1", pw_port, timeout=3)
            try:
                conn.request(method, path, body=body, headers=headers or {})
                resp = conn.getresponse()
                return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
            finally:
                conn.close()

        try:
            # /admin page & trailing asset routes serve cleanly
            st, _, html = req("GET", "/pw-tok/admin")
            self.assertEqual(st, 200)
            self.assertIn(b"admin-login-card", html)
            st, _, admin_js = req("GET", "/pw-tok/admin/admin.js")
            self.assertEqual(st, 200)
            self.assertIn(b"/api/admin/", admin_js)

            # Admin endpoints require cookie session even on loopback in password mode
            st, _, raw_cfg = req("GET", "/pw-tok/api/config")
            self.assertEqual(st, 200)
            cfg_data = json.loads(raw_cfg)
            self.assertFalse(cfg_data["is_admin"])
            self.assertTrue(cfg_data["requires_admin_login"])
            self.assertNotIn("my-admin-pass", raw_cfg.decode())

            st, _, _ = req("GET", "/pw-tok/api/admin/state")
            self.assertEqual(st, 403)
            st, _, _ = req("GET", "/pw-tok/api/admin/logs")
            self.assertEqual(st, 403)

            # Wrong password fails with 403, then login succeeds with Set-Cookie
            st, _, _ = req(
                "POST",
                "/pw-tok/api/admin/login",
                body=json.dumps({"password": "wrong"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 403)

            st, hdrs, _ = req(
                "POST",
                "/pw-tok/api/admin/login",
                body=json.dumps({"password": "my-admin-pass"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200)
            set_cookie = hdrs["set-cookie"]
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("SameSite=Strict", set_cookie)
            cookie_pair = set_cookie.split(";", 1)[0]

            # Authorized admin fetches state, logs (including the login/failed warning), and clears logs
            st, _, raw_state = req("GET", "/pw-tok/api/admin/state", headers={"Cookie": cookie_pair})
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(raw_state)["admin_mode"], "password")

            st, _, raw_logs = req(
                "GET", "/pw-tok/api/admin/logs?level=ALL", headers={"Cookie": cookie_pair}
            )
            self.assertEqual(st, 200)
            logs_data = json.loads(raw_logs)
            self.assertTrue(logs_data["ok"])
            self.assertGreaterEqual(len(logs_data["entries"]), 1)

            st, _, _ = req("POST", "/pw-tok/api/admin/logs/clear", headers={"Cookie": cookie_pair})
            self.assertEqual(st, 200)

            # Logout revokes session cookie
            st, _, _ = req("POST", "/pw-tok/api/admin/logout", headers={"Cookie": cookie_pair})
            self.assertEqual(st, 200)
            st, _, _ = req("GET", "/pw-tok/api/admin/state", headers={"Cookie": cookie_pair})
            self.assertEqual(st, 403)

            # Admin login rate limit (5 failures -> 6th attempt returns 429) + session TTL expiry
            for _ in range(5):
                st_fail, _, _ = req(
                    "POST",
                    "/pw-tok/api/admin/login",
                    body=json.dumps({"password": "bad"}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st_fail, 403)
            st_429, _, _ = req(
                "POST",
                "/pw-tok/api/admin/login",
                body=json.dumps({"password": "bad"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_429, 429)

            # Session TTL expiry invalidates existing sessions
            with pw_srv.state._admin_lock:
                pw_srv.state._admin_failures.clear()
                pw_srv.state._admin_sessions["expired-tok"] = 0.0
            self.assertFalse(pw_srv.state.is_admin_request("127.0.0.1", "ps_admin=expired-tok"))
        finally:
            pw_srv.shutdown()
            pw_srv.server_close()
            pw_thread.join(timeout=2)

    def test_token_brute_force_429_and_admin_http_client_controls(self) -> None:
        # Simulate token failures reaching cooldown threshold
        for _ in range(20):
            self.server.state.record_token_failure("127.0.0.1")
        st, _, _ = self._request("GET", f"/{self.token}/api/health")
        self.assertEqual(st, 429)
        with self.server.state._admin_lock:
            self.server.state._token_failures.clear()

        # Mute/unmute HTTP returns 423 Locked for input endpoints
        with self.server.state._ip_lock:
            self.server.state._muted_ips.add("127.0.0.1")
        st, _, raw = self._request("POST", f"/{self.token}/api/trigger/next")
        self.assertEqual(st, 423)
        self.assertIn("muted", json.loads(raw)["error"].lower())
        with self.server.state._ip_lock:
            self.server.state._muted_ips.clear()

        # Observe a simulated remote IP and control via HTTP admin endpoints
        self.server.state.authorize(self.token, "127.0.0.1")
        with self.server.state._ip_lock:
            self.server.state.authorized_ip = None
        self.server.state.config.lock_ip = False
        self.server.state.authorize(self.token, "198.51.100.5", user_agent="Android")
        self.server.state.authorize(self.token, "198.51.100.6", user_agent="iPhone")

        for endpoint, body, expected_status in (
            ("clients/mute", {"ip": "198.51.100.6", "muted": True}, 200),
            ("clients/kick", {"ip": "198.51.100.6"}, 404),
            ("clients/ban", {"ip": "198.51.100.6", "banned": True}, 200),
            ("clients/ban", {"ip": "198.51.100.6", "banned": False}, 200),
            ("transfer", {"ip": "198.51.100.6"}, 200),
            ("ip-lock/release", {}, 200),
        ):
            st, _, _ = self._request(
                "POST",
                f"/{self.token}/api/admin/{endpoint}",
                body=json.dumps(body).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, expected_status, f"Unexpected status for {endpoint}")
        self.assertEqual(self.server.state.admin_ip, "198.51.100.6")

        with patch("slider.admin_policy.MAX_FAILURE_IPS", 2):
            store: dict[str, list[float]] = {}
            from slider.state import _record_window_failure

            _record_window_failure(store, "1.1.1.1", 10.0)
            _record_window_failure(store, "2.2.2.2", 11.0)
            _record_window_failure(store, "3.3.3.3", 12.0)
            self.assertEqual(len(store), 2)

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
            out_state = json.loads(raw)
            self.assertEqual(out_state["preview_source"], "live")
            self.assertFalse(out_state["is_presenting"])

            current_win = WindowInfo(
                title="Talk.pptx — LibreOffice Impress", icon_key="impress", source="sway"
            )
            status, _, _ = self._request("POST", f"/{self.token}/api/trigger/next")
            self.assertEqual(status, 200)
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

        status, _, _ = self._request("POST", f"/{self.token}/api/trigger/next")
        self.assertEqual(status, 200)
        self.assertEqual(self.backend.history, [["right"]])
        assert self.server.state.presentation is not None
        self.assertEqual(self.server.state.presentation.current_slide, 1)
        self.assertEqual(self.capture_calls, 0)

        # Switch to a genuine presentation tab in Chrome
        current_win = WindowInfo(
            title="Q4 Roadmap - Google Slides — Google Chrome",
            app_id="google-chrome",
            icon_key="browser",
            source="sway",
        )
        status, _, raw = self._request("GET", f"/{self.token}/api/state")
        self.assertEqual(status, 200)
        active_state = json.loads(raw)
        self.assertTrue(active_state["is_presenting"])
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
            preview_cache=PreviewCache(enabled=True, capturer=_cap),
        )
        # Focus a presentation window to verify remote mode never collects slides
        srv.state.window_inspector.get_active_window = lambda force_refresh=False: WindowInfo(
            title="Talk.pptx (4 / 12) — LibreOffice Impress",
            app_id="impress",
            icon_key="impress",
            parsed_slide=4,
            parsed_total=12,
            source="sway",
        )
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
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
            srv.state.close()
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=2)

    def test_black_screen_state_syncs_across_clients_and_resets_on_exit(self) -> None:
        status, _, _ = self._request("POST", f"/{self.token}/api/trigger/blank")
        self.assertEqual(status, 200)
        status, _, raw = self._request("GET", f"/{self.token}/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["is_blacked"])

        status, _, _ = self._request("POST", f"/{self.token}/api/trigger/exit")
        self.assertEqual(status, 200)
        status, _, raw = self._request("GET", f"/{self.token}/api/state")
        self.assertFalse(json.loads(raw)["is_blacked"])

    def test_admin_transfer_confirmation_password_decline_timeout_and_offline(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="xf-tok",
            mode="presentation",
            lock_ip=False,
            transfer_password="let-me-in",
            transfer_timeout=15,
        )
        from slider.client_info import ClientResolver
        from slider.server import ServerState

        state = ServerState(
            config=cfg,
            backend=MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
        try:
            state.authorize("xf-tok", "203.0.113.10", user_agent="Android")
            state.authorize("xf-tok", "203.0.113.20", user_agent="iPhone")

            # Simulate client .20 connecting via SSE then disconnecting -> marked offline/left
            sub = state.event_bus.subscribe()
            state.register_sse(sub, "203.0.113.20")
            snap_online = state.get_admin_snapshot()
            by_ip = {c["ip"]: c for c in snap_online["clients"]}
            self.assertTrue(by_ip["203.0.113.20"]["online"])
            self.assertFalse(by_ip["203.0.113.20"]["left"])

            state.unregister_sse(sub)
            sub.close()
            snap_left = state.get_admin_snapshot()
            by_ip_left = {c["ip"]: c for c in snap_left["clients"]}
            self.assertFalse(by_ip_left["203.0.113.20"]["online"])
            self.assertTrue(by_ip_left["203.0.113.20"]["left"])
            with self.assertRaises(ValueError):
                state.request_admin_transfer("203.0.113.20", from_ip="203.0.113.10")

            # Reconnect SSE -> online again, request transfer, verify wrong IP & wrong password blocked
            sub2 = state.event_bus.subscribe()
            state.register_sse(sub2, "203.0.113.20")
            pending = state.request_admin_transfer("203.0.113.20", from_ip="203.0.113.10")
            self.assertTrue(pending["requires_password"])
            self.assertEqual(pending["target_ip"], "203.0.113.20")
            self.assertNotIn("let-me-in", repr(pending))

            with self.assertRaises(PermissionError):
                state.respond_admin_transfer("203.0.113.99", accept=True, password="let-me-in")
            with self.assertRaises(PermissionError):
                state.respond_admin_transfer("203.0.113.20", accept=True, password="wrong")
            self.assertEqual(state.admin_ip, "203.0.113.10")

            # Decline resets pending cleanly without changing admin
            accepted, _ = state.respond_admin_transfer("203.0.113.20", accept=False)
            self.assertFalse(accepted)
            self.assertEqual(state.admin_ip, "203.0.113.10")
            self.assertIsNone(state.get_pending_transfer_public())

            # Expired timeout cannot be accepted
            state.request_admin_transfer("203.0.113.20", from_ip="203.0.113.10")
            assert state._pending_transfer is not None
            state._pending_transfer.expires_at = 0.0
            with self.assertRaises(ValueError):
                state.respond_admin_transfer("203.0.113.20", accept=True, password="let-me-in")
            self.assertEqual(state.admin_ip, "203.0.113.10")

            # Valid accept transfers admin
            state.request_admin_transfer("203.0.113.20", from_ip="203.0.113.10")
            accepted2, _ = state.respond_admin_transfer(
                "203.0.113.20", accept=True, password="let-me-in"
            )
            self.assertTrue(accepted2)
            self.assertEqual(state.admin_ip, "203.0.113.20")
            state.unregister_sse(sub2)
            sub2.close()
        finally:
            state.close()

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
        import socket
        import struct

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
            # Brief yield so server thread processes the RST before asserting logs
            threading.Event().wait(0.05)

        joined = "\n".join(cm.output)
        self.assertIn("/<token>/api/health", joined)
        self.assertNotIn(self.token, joined)
        self.assertNotIn("Unhandled socket error", joined)

    def test_keepalive_idle_timeout_suppresses_error_spam(self) -> None:
        from slider.server import RemoteRequestHandler

        orig_timeout = RemoteRequestHandler.timeout
        RemoteRequestHandler.timeout = 0.08
        try:
            with self.assertLogs("slider.server", level="DEBUG") as cm:
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2)
                try:
                    conn.request("GET", f"/{self.token}/api/health")
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    resp.read()
                    # Hold the keep-alive socket idle until server keep-alive timeout fires
                    threading.Event().wait(0.18)
                finally:
                    conn.close()
        finally:
            RemoteRequestHandler.timeout = orig_timeout

        joined = "\n".join(cm.output)
        self.assertNotIn("TimeoutError", joined)
        self.assertNotIn("Request timed out", joined)

    def test_admin_mute_all_endpoint_and_view_only_enforcement(self) -> None:
        pw_cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="mute-tok",
            mode="presentation",
            lock_ip=False,
            admin_password="pass",
        )
        backend = MockBackend()
        srv = create_server(
            pw_cfg,
            backend,
            preview_cache=PreviewCache(enabled=True, capturer=lambda _w: (b"JPG", "image/jpeg")),
        )
        srv.state.window_inspector.get_active_window = lambda force_refresh=False: WindowInfo(
            title="Deck.pptx — Impress", icon_key="impress", source="test"
        )
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()

        def req(
            method: str,
            path: str,
            *,
            body: bytes | None = None,
            headers: dict[str, str] | None = None,
        ) -> tuple[int, dict[str, str], bytes]:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request(method, path, body=body, headers=headers or {})
                resp = conn.getresponse()
                return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
            finally:
                conn.close()

        try:
            st, hdrs, _ = req(
                "POST",
                "/mute-tok/api/admin/login",
                body=json.dumps({"password": "pass"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200)
            cookie = hdrs["set-cookie"].split(";", 1)[0]

            # Invalid payload returns 400
            st, _, _ = req(
                "POST",
                "/mute-tok/api/admin/clients/mute-all",
                body=json.dumps({"muted": "yes"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Cookie": cookie},
            )
            self.assertEqual(st, 400)

            # Admin enables global view-only mute
            st, _, raw = req(
                "POST",
                "/mute-tok/api/admin/clients/mute-all",
                body=json.dumps({"muted": True}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Cookie": cookie},
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw)["state"]["clients_muted"])

            # Non-admin client can read config, state, and preview
            st, _, cfg_raw = req("GET", "/mute-tok/api/config")
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(cfg_raw)["client_muted"])

            st, _, state_raw = req("GET", "/mute-tok/api/state")
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(state_raw)["client_muted"])

            st, _, preview_raw = req("GET", "/mute-tok/api/preview")
            self.assertEqual(st, 200)
            self.assertEqual(preview_raw, b"JPG")

            # Non-admin client cannot execute any mutating/control POST actions
            for path, payload in (
                ("/mute-tok/api/trigger/next", None),
                ("/mute-tok/api/jump", {"slide": 2}),
                ("/mute-tok/api/state", {"total_slides": 99}),
                ("/mute-tok/api/mouse/click", {"button": "left"}),
                ("/mute-tok/api/keyboard/type", {"text": "hi"}),
            ):
                st, _, err_raw = req(
                    "POST",
                    path,
                    body=json.dumps(payload).encode("utf-8") if payload is not None else None,
                    headers={"Content-Type": "application/json"} if payload is not None else {},
                )
                self.assertEqual(st, 423, f"Expected 423 for {path}, got {st}")
                self.assertIn("muted", json.loads(err_raw)["error"].lower())
            self.assertEqual(backend.history, [])

            # Admin session remains able to control normally
            st, _, _ = req("POST", "/mute-tok/api/trigger/next", headers={"Cookie": cookie})
            self.assertEqual(st, 200)
            self.assertEqual(backend.history, [["right"]])

            # Admin unmutes everyone -> member returns to normal
            st, _, raw = req(
                "POST",
                "/mute-tok/api/admin/clients/mute-all",
                body=json.dumps({"muted": False}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Cookie": cookie},
            )
            self.assertEqual(st, 200)
            self.assertFalse(json.loads(raw)["state"]["clients_muted"])

            st, _, cfg_raw = req("GET", "/mute-tok/api/config")
            self.assertFalse(json.loads(cfg_raw)["client_muted"])
            st, _, _ = req("POST", "/mute-tok/api/trigger/next")
            self.assertEqual(st, 200)
            self.assertEqual(backend.history, [["right"], ["right"]])
        finally:
            srv.state.close()
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=2)

    def test_libreoffice_nonfirst_start_syncs_and_host_changes_stream_sse(self) -> None:
        from slider.preview import PreviewCache, encode_rgb24_bmp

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
            # Host starts already on Slide 2 (NOT slide 1!) without parsed title slide info
            screen_slide = [2]
            preview = PreviewCache(
                enabled=True,
                min_interval_seconds=0.0,
                capturer=lambda _w: (make_slide_bmp(screen_slide[0]), "image/bmp"),
            )
            backend = MockBackend()
            cfg = RemoteConfig(
                host="127.0.0.1",
                port=0,
                token="lo-tok",
                mode="presentation",
                lock_ip=False,
            )
            srv = create_server(cfg, backend, preview_cache=preview)
            pres = PresentationState(deck=deck, auto_discover=False, current_slide=1)
            pres.mark_visual_sync_needed()
            srv.state.presentation = pres
            win = WindowInfo(title="Talk.odp — LibreOffice Impress", icon_key="impress", source="sway")
            srv.state.window_inspector.get_active_window = lambda force_refresh=False: win

            sub = srv.state.event_bus.subscribe()
            try:
                # Before visual sync resolves, preview_source stays "live" instead of false Slide 1
                st_before = srv.state.get_presentation_snapshot()
                self.assertEqual(st_before["preview_source"], "live")

                # Async thumb readiness fires -> visually syncs to Slide 2
                srv.state._on_presentation_async_update()
                st_synced = srv.state.get_presentation_snapshot()
                self.assertEqual(st_synced["current_slide"], 2)
                self.assertEqual(st_synced["preview_source"], "deck")

                # Drain initial SSE messages, then host presses Next on laptop -> Slide 3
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

                # Simulate unverified state + phone Next moving screen 2 -> 3
                pres.update_bounds(current_slide=1)
                pres.mark_visual_sync_needed()
                srv.state.notify_state_changed(
                    invalidate_preview=False, verify_slide_on_timer=True, delay_preview_s=0.05
                )
                time.sleep(0.15)
                self.assertEqual(pres.current_slide, 3)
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

            # Stale deck id query param is rejected even if cached by another client
            st_stale, _, _ = self._request("GET", f"/{self.token}/api/slides/1/thumb?d={deck2.deck_id}")
            self.assertEqual(st_stale, 404)

            # Focusing a different presentation hides deck1 from /api/state and /api/slides/*/thumb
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

    def test_security_csrf_transfer_rate_limit_and_mode_guards(self) -> None:
        from slider.state import MAX_ADMIN_FAILURES, ServerState, TransferRateLimitError

        # 1. Cross-origin / scheme-mismatched POSTs must be rejected (403) without invoking backend
        for hdrs in (
            {"Origin": "https://evil.example"},
            {"Origin": f"https://127.0.0.1:{self.port}"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            st, _, _ = self._request("POST", f"/{self.token}/api/trigger/next", headers=hdrs)
            self.assertEqual(st, 403)
        self.assertEqual(self.backend.history, [])

        # Same-origin POST succeeds cleanly
        st_ok, _, _ = self._request(
            "POST",
            f"/{self.token}/api/trigger/next",
            headers={"Origin": f"http://127.0.0.1:{self.port}"},
        )
        self.assertEqual(st_ok, 200)

        # 2. Transfer password rate limit + unknown phantom target rejection
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="sec-tok",
            mode="presentation",
            lock_ip=False,
            transfer_password="correct-horse",
        )
        st_obj = ServerState(config=cfg, backend=MockBackend())
        try:
            st_obj.authorize("sec-tok", "203.0.113.10")
            with self.assertRaises(ValueError):
                st_obj.request_admin_transfer("198.51.100.77", from_ip="203.0.113.10")

            st_obj.authorize("sec-tok", "203.0.113.20")
            sub = st_obj.event_bus.subscribe()
            st_obj.register_sse(sub, "203.0.113.20")
            st_obj.request_admin_transfer("203.0.113.20", from_ip="203.0.113.10")
            for _ in range(MAX_ADMIN_FAILURES):
                with self.assertRaises(PermissionError):
                    st_obj.respond_admin_transfer("203.0.113.20", accept=True, password="bad")
            with self.assertRaises(TransferRateLimitError):
                st_obj.respond_admin_transfer("203.0.113.20", accept=True, password="correct-horse")
            st_obj.unregister_sse(sub)
            sub.close()
        finally:
            st_obj.close()

        # 3. Non-presentation mode blocks POST /api/jump and POST /api/state
        remote_srv = create_server(
            RemoteConfig(host="127.0.0.1", port=0, token="rem-tok", mode="remote"),
            MockBackend(),
        )
        remote_thread = threading.Thread(target=remote_srv.serve_forever, daemon=True)
        remote_thread.start()
        try:
            for endpoint, payload in (
                ("/rem-tok/api/jump", {"slide": 2}),
                ("/rem-tok/api/state", {"total_slides": 10}),
            ):
                conn = http.client.HTTPConnection("127.0.0.1", remote_srv.server_address[1], timeout=3)
                try:
                    conn.request(
                        "POST",
                        endpoint,
                        body=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 400)
                finally:
                    conn.close()

            # Coalesced HTTP mouse move/scroll fallback (q=True) queues through mouse worker
            conn = http.client.HTTPConnection("127.0.0.1", remote_srv.server_address[1], timeout=3)
            try:
                conn.request(
                    "POST",
                    "/rem-tok/api/mouse/move",
                    body=json.dumps({"dx": 5, "dy": -3, "q": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                resp_m = conn.getresponse()
                self.assertEqual(resp_m.status, 200)
                resp_m.read()
                conn.request(
                    "POST",
                    "/rem-tok/api/mouse/scroll",
                    body=json.dumps({"dy": 2, "q": True}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                resp_s = conn.getresponse()
                self.assertEqual(resp_s.status, 200)
                resp_s.read()
            finally:
                conn.close()
            time.sleep(0.08)
            self.assertEqual(remote_srv.state.backend.mouse_moves, [(5, -3)])
            self.assertEqual(remote_srv.state.backend.mouse_scrolls, [2])
        finally:
            remote_srv.state.close()
            remote_srv.shutdown()
            remote_srv.server_close()
            remote_thread.join(timeout=2)

    def test_join_policy_trust_store_ip_lock_and_invite_qr(self) -> None:
        from slider.trust_store import TrustStore

        with tempfile.TemporaryDirectory() as tmp:
            trust_path = Path(tmp) / "trust.json"
            store = TrustStore(trust_path)
            cfg = RemoteConfig(
                host="127.0.0.1",
                port=0,
                token="policy-tok",
                mode="remote",
                lock_ip=True,
                admin_mode="first",
                join_policy="allow",
            )
            srv = create_server(
                cfg, MockBackend(), trust_store=store, invite_url="https://10.0.0.5:41458/policy-tok/"
            )
            state = srv.state
            state.client_resolver._mac_lookup = {
                "203.0.113.10": "aa:11:22:33:44:10",
                "203.0.113.20": "aa:11:22:33:44:20",
                "203.0.113.30": "aa:11:22:33:44:30",
                "203.0.113.40": "aa:11:22:33:44:40",
            }.get

            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                # 1. Host (127.0.0.1) connects under lock_ip=True; token never leaks in /api/config
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=3)
                try:
                    conn.request("GET", "/policy-tok/api/config")
                    cfg_r = conn.getresponse()
                    self.assertEqual(cfg_r.status, 200)
                    cfg_raw = cfg_r.read().decode()
                    self.assertNotIn("policy-tok", cfg_raw)

                    # Host loopback never claims the phone IP lock slot
                    self.assertIsNone(state.authorized_ip)

                    # Admin POST /api/admin/ip-lock disables lock_ip at runtime
                    conn.request(
                        "POST",
                        "/policy-tok/api/admin/ip-lock",
                        body=json.dumps({"lock_ip": False}).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    r = conn.getresponse()
                    self.assertEqual(r.status, 200)
                    data = json.loads(r.read().decode())
                    self.assertFalse(data["lock_ip"])

                    # GET /api/admin/invite returns full invite URL & crisp QR SVG
                    conn.request("GET", "/policy-tok/api/admin/invite")
                    inv_r = conn.getresponse()
                    self.assertEqual(inv_r.status, 200)
                    inv = json.loads(inv_r.read().decode())
                    self.assertEqual(inv["url"], "https://10.0.0.5:41458/policy-tok/")
                    self.assertIn("<svg", inv["qr_svg"])

                    # Switch default join policy -> "muted"
                    conn.request(
                        "POST",
                        "/policy-tok/api/admin/policy",
                        body=json.dumps({"policy": "muted"}).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    pr = conn.getresponse()
                    self.assertEqual(pr.status, 200)
                    self.assertEqual(json.loads(pr.read().decode())["join_policy"], "muted")
                finally:
                    conn.close()

                # First LAN client (.10) claims automatic admin role and stays unmuted
                self.assertTrue(state.authorize("policy-tok", "203.0.113.10", user_agent="Chrome"))
                self.assertEqual(state.admin_ip, "203.0.113.10")
                self.assertFalse(state.is_client_muted("203.0.113.10"))

                # Non-admin check: in password mode unauthenticated caller gets 403 on invite/policy
                prev_mode = cfg.admin_mode
                cfg.admin_mode = "password"
                try:
                    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=3)
                    try:
                        conn.request("GET", "/policy-tok/api/admin/invite")
                        self.assertEqual(conn.getresponse().status, 403)
                    finally:
                        conn.close()
                finally:
                    cfg.admin_mode = prev_mode

                # Second LAN client (.20) joins muted by policy=muted
                self.assertTrue(state.authorize("policy-tok", "203.0.113.20", user_agent="Safari"))
                self.assertTrue(state.is_client_muted("203.0.113.20"))

                # Trusting .20 unmutes immediately & persists to JSON
                state.trust_client(ip="203.0.113.20", trusted=True)
                self.assertFalse(state.is_client_muted("203.0.113.20"))
                self.assertTrue(TrustStore(trust_path).is_trusted("aa:11:22:33:44:20"))

                # 3. Switch policy -> "reject": blocks newcomer .30, allows existing .20 and pre-trusted MAC .40
                state.set_join_policy("reject")
                self.assertFalse(state.authorize("policy-tok", "203.0.113.30"))
                self.assertTrue(state.authorize("policy-tok", "203.0.113.20"))

                store.trust("aa:11:22:33:44:40", label="Co-presenter")
                self.assertTrue(state.authorize("policy-tok", "203.0.113.40"))
                self.assertFalse(state.is_client_muted("203.0.113.40"))

                # Fast HTTP 204 mouse fallback endpoint returns 204 with empty body
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=3)
                try:
                    conn.request(
                        "POST",
                        "/policy-tok/api/mouse/move",
                        body=json.dumps({"dx": 4, "dy": -2, "q": True, "fast": True}).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    fr = conn.getresponse()
                    self.assertEqual(fr.status, 204)
                    self.assertEqual(fr.read(), b"")
                finally:
                    conn.close()
            finally:
                state.close()
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=2)

    def test_http_presence_and_admin_navigation_do_not_mark_left(self) -> None:
        from slider import state as state_mod
        from slider.server import ServerState

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="pres-tok",
            mode="presentation",
            lock_ip=False,
        )
        from slider.client_info import ClientResolver

        state = ServerState(
            config=cfg,
            backend=MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
        try:
            # 1. Client opens Remote UI and establishes SSE stream sub1
            self.assertTrue(state.authorize("pres-tok", "203.0.113.55", user_agent="Android"))
            sub1 = state.event_bus.subscribe()
            state.register_sse(sub1, "203.0.113.55")

            # 2. Client navigates to /admin (new authorized HTTP request arrives before old sub1 finishes closing)
            self.assertTrue(state.authorize("pres-tok", "203.0.113.55", user_agent="Android"))
            state.unregister_sse(sub1)
            sub1.close()

            snap = state.get_admin_snapshot()
            entry = next(c for c in snap["clients"] if c["ip"] == "203.0.113.55")
            self.assertTrue(entry["online"])
            self.assertFalse(entry["left"])

            # 3. Once HTTP presence ages past HTTP_PRESENCE_TTL_S with no requests, client becomes Left
            with state._ws_lock:
                ts, seq = state._http_last_seen["203.0.113.55"]
                state._http_last_seen["203.0.113.55"] = (
                    ts - (state_mod.HTTP_PRESENCE_TTL_S + 2.0),
                    seq,
                )
            snap_expired = state.get_admin_snapshot()
            entry_exp = next(c for c in snap_expired["clients"] if c["ip"] == "203.0.113.55")
            self.assertFalse(entry_exp["online"])
            self.assertTrue(entry_exp["left"])

            # 4. Next /admin poll immediately restores Online status
            self.assertTrue(state.authorize("pres-tok", "203.0.113.55", user_agent="Android"))
            snap_back = state.get_admin_snapshot()
            entry_back = next(c for c in snap_back["clients"] if c["ip"] == "203.0.113.55")
            self.assertTrue(entry_back["online"])
            self.assertFalse(entry_back["left"])
        finally:
            state.close()

    def test_http_gzip_negotiation_for_assets_and_images(self) -> None:
        status, headers, raw_js = self._request("GET", f"/{self.token}/app.js")
        self.assertEqual(status, 200)
        self.assertNotIn("content-encoding", headers)
        self.assertEqual(headers.get("vary"), "Accept-Encoding")

        # Client accepting gzip gets smaller pre-compressed payload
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

        # Explicitly rejecting gzip with q=0 serves uncompressed bytes
        status, q0_headers, q0_js = self._request(
            "GET",
            f"/{self.token}/app.js",
            headers={"Accept-Encoding": "gzip;q=0"},
        )
        self.assertEqual(status, 200)
        self.assertNotIn("content-encoding", q0_headers)
        self.assertEqual(q0_js, raw_js)

        # JPEG preview images are already compressed and must not be re-gzipped
        status, img_headers, img_body = self._request(
            "GET",
            f"/{self.token}/api/preview",
            headers={"Accept-Encoding": "gzip"},
        )
        self.assertEqual(status, 200)
        self.assertNotIn("content-encoding", img_headers)
        self.assertEqual(img_body, b"JPGDATA")

    def test_authorize_uses_touch_fast_after_enrichment(self) -> None:
        from slider.server import ServerState

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="fast-tok",
            mode="presentation",
            lock_ip=False,
        )
        from slider.client_info import ClientResolver

        state = ServerState(
            config=cfg,
            backend=MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
        try:
            self.assertTrue(state.authorize("fast-tok", "198.51.100.12", user_agent="Android/Chrome"))
            for _ in range(40):
                if state.client_resolver.is_enriched("198.51.100.12", user_agent="Android/Chrome"):
                    break
                time.sleep(0.01)
            self.assertTrue(
                state.client_resolver.is_enriched("198.51.100.12", user_agent="Android/Chrome")
            )

            with (
                patch.object(
                    state.client_resolver, "observe", wraps=state.client_resolver.observe
                ) as obs_spy,
                patch.object(
                    state.client_resolver, "touch_fast", wraps=state.client_resolver.touch_fast
                ) as fast_spy,
            ):
                for _ in range(5):
                    self.assertTrue(
                        state.authorize("fast-tok", "198.51.100.12", user_agent="Android/Chrome")
                    )
                self.assertEqual(obs_spy.call_count, 0)
                self.assertEqual(fast_spy.call_count, 5)
        finally:
            state.close()

    def test_live_mode_switching_endpoint_and_sse_sync(self) -> None:
        # Subscribe to SSE stream to observe real-time "config" broadcast
        sse_conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            sse_conn.request("GET", f"/{self.token}/api/events")
            sse_resp = sse_conn.getresponse()
            self.assertEqual(sse_resp.status, 200)
            # Drain initial state event
            while True:
                line = sse_resp.readline().decode("utf-8")
                if line == "\n" or line == "\r\n" or not line:
                    break

            # Invalid mode name fails with 400
            st, _, bad = self._request(
                "POST",
                f"/{self.token}/api/admin/mode",
                body=json.dumps({"mode": "nonexistent"}).encode(),
            )
            self.assertEqual(st, 400)
            self.assertIn("Unknown mode", json.loads(bad)["error"])

            # Switch presentation -> remote live
            st, _, body = self._request(
                "POST",
                f"/{self.token}/api/admin/mode",
                body=json.dumps({"mode": "remote"}).encode(),
            )
            self.assertEqual(st, 200)
            res = json.loads(body)
            self.assertEqual(res["mode"], "remote")
            self.assertIn("media", res["state"]["available_modes"])

            # SSE delivers config event with new mode
            seen_config = False
            for _ in range(10):
                line = sse_resp.readline().decode("utf-8").strip()
                if line == "event: config":
                    data_line = sse_resp.readline().decode("utf-8").strip()
                    self.assertEqual(json.loads(data_line.removeprefix("data: "))["mode"], "remote")
                    seen_config = True
                    break
            self.assertTrue(seen_config)

            # /api/config reflects new mode & actions
            _, _, cfg_raw = self._request("GET", f"/{self.token}/api/config")
            cfg = json.loads(cfg_raw)
            self.assertEqual(cfg["mode"], "remote")
            self.assertTrue(cfg["pointer_mode"])
            self.assertFalse(cfg["presentation_hud"])

            # Switch remote -> media live and verify media trigger works
            st, _, body = self._request(
                "POST",
                f"/{self.token}/api/admin/mode",
                body=json.dumps({"mode": "media"}).encode(),
            )
            self.assertEqual(st, 200)
            st_trig, _, _ = self._request("POST", f"/{self.token}/api/trigger/play_pause")
            self.assertEqual(st_trig, 200)
            self.assertEqual(self.backend.history[-1], ["media_play_pause"])

            # Switch back to presentation
            st, _, _ = self._request(
                "POST",
                f"/{self.token}/api/admin/mode",
                body=json.dumps({"mode": "presentation"}).encode(),
            )
            self.assertEqual(st, 200)
            _, _, cfg_back = self._request("GET", f"/{self.token}/api/config")
            self.assertEqual(json.loads(cfg_back)["mode"], "presentation")
            self.assertTrue(json.loads(cfg_back)["presentation_hud"])
        finally:
            sse_conn.close()

    def test_manual_trust_mac_with_custom_label(self) -> None:
        from slider.trust_store import TrustStore

        with tempfile.TemporaryDirectory() as tmp:
            self.server.state.trust_store = TrustStore(Path(tmp) / "trust.json")
            st, _, raw = self._request(
                "POST",
                f"/{self.token}/api/admin/trust",
                body=json.dumps(
                    {"mac": "AA-BB-CC-11-22-33", "label": "Stage Tablet", "trusted": True}
                ).encode(),
            )
            self.assertEqual(st, 200)
            devices = json.loads(raw)["state"]["trusted_devices"]
            self.assertEqual(len(devices), 1)
            self.assertEqual(devices[0]["mac"], "aa:bb:cc:11:22:33")
            self.assertEqual(devices[0]["label"], "Stage Tablet")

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
        # User explicitly requested automatic tablet detection with NO manual toggle button
        self.assertNotIn("tablet-toggle", html.lower())

        for asset, expected_mime in (
            ("tokens.css", "text/css"),
            ("presenter.css", "text/css"),
            ("admin_status.js", "application/javascript"),
            ("admin_clients.js", "application/javascript"),
            ("admin_logs.js", "application/javascript"),
        ):
            ast, ahdrs, abody = self._request(
                "GET",
                f"/{self.token}/{asset}",
                headers={"Accept-Encoding": "gzip"},
            )
            self.assertEqual(ast, 200, f"Asset {asset} failed")
            self.assertIn(expected_mime, ahdrs.get("content-type", ""))
            self.assertGreater(len(abody), 10)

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

    def test_random_port_binds_unused_high_port_and_retries_busy(self) -> None:
        import errno

        from slider.config import RANDOM_PORT_MAX, RANDOM_PORT_MIN
        from slider.server import SliderHTTPServer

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
            # Bind ephemeral port 0 so test never collides with another host process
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

        # Exhausting all 32 candidates falls back cleanly to ephemeral port 0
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

    def test_remote_touchpad_hidden_on_desktop_and_visible_on_mobile(self) -> None:
        import shutil
        import subprocess

        st, _hdrs, app_js = self._request("GET", f"/{self.token}/app.js")
        self.assertEqual(st, 200)
        app_src = app_js.decode("utf-8")
        self.assertIn("isTouchDevice: isMobileTouchDevice", app_src)
        self.assertIn("presenterCtrl.isPointerMode()", app_src)

        node_bin = shutil.which("node")
        if node_bin is None:
            return

        web_dir = Path(__file__).resolve().parents[1] / "src" / "slider" / "web"
        mod_uri = (web_dir / "remote_pad.js").as_uri()
        js_harness = f"""
const elements = new Map();
function makeEl(id) {{
  const el = {{
    id,
    hidden: false,
    value: "",
    textContent: "",
    style: {{}},
    attrs: {{}},
    classList: {{ toggle() {{}}, add() {{}}, remove() {{}} }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    addEventListener() {{}},
    focus() {{}},
    blur() {{}},
    querySelector() {{ return null; }},
    querySelectorAll() {{ return []; }},
  }};
  elements.set(id, el);
  return el;
}}
globalThis.document = {{
  getElementById(id) {{
    return elements.get(id) || makeEl(id);
  }},
}};
globalThis.window = {{ addEventListener() {{}} }};
globalThis.localStorage = {{ getItem() {{ return null; }}, setItem() {{}} }};
const {{ createPointerController }} = await import({json.dumps(mod_uri)});

let isTouch = false;
let openedModal = null;
const ctrl = createPointerController({{
  sendWs: () => false,
  isWsOpen: () => false,
  postJson: async () => ({{}}),
  postFastMouse: async () => true,
  setStatus: () => {{}},
  haptic: () => {{}},
  openModal: (m) => {{ openedModal = m; m.hidden = false; }},
  closeModal: (m) => {{ m.hidden = true; }},
  isTouchDevice: () => isTouch,
}});

const panel = elements.get("pointer-panel");
const kbdBtn = elements.get("kbd-toggle-btn");
const kbdDrawer = elements.get("kbd-drawer");
const laserModal = elements.get("laser-modal");
laserModal.hidden = true;

// Desktop browser in remote mode: touchpad & keyboard drawer stay hidden
ctrl.applyConfig({{ pointer_mode: true, scroll_mode: "natural" }});
if (!panel.hidden || !kbdBtn.hidden || !kbdDrawer.hidden || ctrl.isEnabled()) {{
  throw new Error("Expected touchpad UI hidden on desktop browser");
}}

// Desktop browser in presentation mode: laser modal must not open
ctrl.applyConfig({{ pointer_mode: false, scroll_mode: "natural" }});
ctrl.openLaserModal(null);
if (openedModal !== null || !laserModal.hidden) {{
  throw new Error("Expected laser modal blocked on desktop browser");
}}

// Mobile touch device in remote mode: touchpad & keyboard toggle appear
isTouch = true;
ctrl.applyConfig({{ pointer_mode: true, scroll_mode: "natural" }});
if (panel.hidden || kbdBtn.hidden || !ctrl.isEnabled()) {{
  throw new Error("Expected touchpad UI visible on mobile touch device");
}}

// Mobile touch device in presentation mode: laser modal allowed
ctrl.applyConfig({{ pointer_mode: false, scroll_mode: "natural" }});
ctrl.openLaserModal(null);
if (laserModal.hidden || !ctrl.isEnabled()) {{
  throw new Error("Expected laser modal open on mobile touch device");
}}
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", js_harness],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node harness failed: {proc.stderr or proc.stdout}")

    def test_log_buffer_spool_pagination_search_rotation_and_export(self) -> None:
        import logging

        from slider.log_buffer import LogBufferHandler

        buf = LogBufferHandler(maxlen=15, spool_max_bytes=4096)
        try:
            for idx in range(1, 101):
                lvl = logging.ERROR if idx == 22 else logging.INFO
                msg = f"Event #{idx} payload={'SPECIAL_NEEDLE' if idx == 22 else 'ok'}"
                rec = logging.LogRecord("slider.test", lvl, __file__, idx, msg, (), None)
                buf.emit(rec)

            # In-memory hot deque stays strictly capped at 15 while older entries spill to disk
            self.assertEqual(len(buf._entries), 15)
            self.assertGreater(buf.count, 15)
            self.assertLessEqual(buf.spool_bytes, 4096)
            self.assertIsNotNone(buf._temp_dir)
            spool_path = Path(buf._temp_dir.name)
            self.assertTrue(spool_path.is_dir())

            # Latest page + backward cursor pagination walks seamlessly from RAM into disk spool
            p1 = buf.snapshot_page(limit=10)
            self.assertEqual([e["seq"] for e in p1["entries"]], list(range(91, 101)))
            self.assertTrue(p1["has_older"])
            self.assertFalse(p1["has_newer"])

            p2 = buf.snapshot_page(before=p1["oldest_seq"], limit=10)
            self.assertEqual([e["seq"] for e in p2["entries"]], list(range(81, 91)))
            self.assertTrue(p2["has_newer"])

            # Forward from_start jumps to oldest retained log without intermediate pages
            oldest = buf.snapshot_page(from_start=True, limit=5)
            self.assertEqual(len(oldest["entries"]), 5)
            self.assertFalse(oldest["has_older"])
            self.assertTrue(oldest["has_newer"])
            first_seq = oldest["entries"][0]["seq"]
            self.assertGreaterEqual(first_seq, 1)

            # Query search finds ERROR/needle that may be outside hot RAM if retained in spool
            page_needle = buf.snapshot_page(query="SPECIAL_NEEDLE", min_level="ERROR", limit=5)
            if first_seq <= 22:
                self.assertEqual(len(page_needle["entries"]), 1)
                self.assertEqual(page_needle["entries"][0]["seq"], 22)

            # Lagged since fallback and incremental hot path both behave identically
            lagged, latest_seq = buf.snapshot(since=80, limit=50)
            self.assertEqual(latest_seq, 100)
            self.assertEqual([e["seq"] for e in lagged], list(range(81, 101)))

            # Clear removes both hot and spooled entries and bumps generation
            prev_gen = p1["generation"]
            cleared = buf.clear()
            self.assertEqual(cleared, p1["total_count"])
            self.assertEqual(buf.count, 0)
            after_clear = buf.snapshot_page(limit=10)
            self.assertEqual(after_clear["entries"], [])
            self.assertGreater(after_clear["generation"], prev_gen)
        finally:
            buf.close()
        self.assertFalse(spool_path.exists())

        # Verify HTTP /api/admin/logs pagination and chunked /api/admin/logs/export
        buf2 = self.server.state.log_buffer
        old_hot = buf2._hot_maxlen
        old_entries = buf2._entries
        try:
            buf2._hot_maxlen = 5
            buf2._entries = old_entries.__class__(old_entries, maxlen=5)
            for idx in range(1, 26):
                buf2.emit(
                    logging.LogRecord(
                        "slider.http_test", logging.INFO, __file__, idx, f"line-{idx}", (), None
                    )
                )

            st, _h, raw = self._request("GET", f"/{self.token}/api/admin/logs?limit=4")
            self.assertEqual(st, 200)
            body = json.loads(raw)
            self.assertTrue(body["ok"])
            self.assertEqual(len(body["entries"]), 4)
            self.assertTrue(body["has_older"])
            self.assertGreaterEqual(body["total_count"], 25)

            st_b, _hb, raw_b = self._request(
                "GET",
                f"/{self.token}/api/admin/logs?before={body['oldest_seq']}&limit=4",
            )
            self.assertEqual(st_b, 200)
            body_b = json.loads(raw_b)
            self.assertEqual(len(body_b["entries"]), 4)
            self.assertLess(body_b["newest_seq"], body["oldest_seq"])

            st_exp, hdrs_exp, raw_exp = self._request(
                "GET", f"/{self.token}/api/admin/logs/export?level=INFO&q=line-1"
            )
            self.assertEqual(st_exp, 200)
            self.assertIn("text/plain", hdrs_exp.get("content-type", ""))
            self.assertIn("attachment; filename=", hdrs_exp.get("content-disposition", ""))
            exported_text = raw_exp.decode("utf-8")
            self.assertIn("line-1", exported_text)
            self.assertNotIn("line-20", exported_text)
        finally:
            buf2.clear()
            buf2._hot_maxlen = old_hot
            buf2._entries = old_entries.__class__(maxlen=old_hot)

    def test_admin_logs_incremental_and_anchored_prepend(self) -> None:
        import shutil
        import subprocess

        st, _h, html_raw = self._request("GET", f"/{self.token}/admin")
        self.assertEqual(st, 200)
        html = html_raw.decode("utf-8")
        for elem_id in (
            "admin-logs-count",
            "admin-logs-older-btn",
            "admin-logs-top-btn",
            "admin-logs-live-btn",
        ):
            self.assertIn(f'id="{elem_id}"', html)

        node_bin = shutil.which("node")
        if node_bin is None:
            return

        web_dir = Path(__file__).resolve().parents[1] / "src" / "slider" / "web"
        mod_uri = (web_dir / "admin_logs.js").as_uri()
        js_harness = f"""
function makeNode(tag) {{
  return {{
    tag,
    className: "",
    textContent: "",
    dataset: {{}},
    children: [],
    parent: null,
    appendChild(child) {{
      if (child.tag === "#frag") {{
        child.children.forEach((c) => this.appendChild(c));
        child.children = [];
        return;
      }}
      child.parent = this;
      this.children.push(child);
    }},
    remove() {{
      if (this.parent) {{
        this.parent.children = this.parent.children.filter((c) => c !== this);
        this.parent = null;
      }}
    }},
    get firstElementChild() {{ return this.children[0] || null; }},
    get lastElementChild() {{ return this.children[this.children.length - 1] || null; }},
    get scrollHeight() {{ return this.children.length * 20; }},
    querySelector(sel) {{
      return sel === ".log-line" ? (this.children.find((c) => c.className === "log-line") || null) : null;
    }},
    replaceChildren(node) {{
      this.children = [];
      this.appendChild(node);
    }},
    prepend(node) {{
      const items = node.tag === "#frag" ? node.children : [node];
      items.forEach((c) => {{ c.parent = this; }});
      this.children = [...items, ...this.children];
    }},
  }};
}}
globalThis.document = {{
  createElement: (tag) => makeNode(tag),
  createDocumentFragment: () => makeNode("#frag"),
}};
const {{ appendLogsIncremental, prependLogsWithAnchor }} = await import({json.dumps(mod_uri)});
const feedEl = makeNode("div");
feedEl.clientHeight = 100;
feedEl.scrollTop = 0;

appendLogsIncremental({{
  feedEl,
  newEntries: [4, 5, 6].map((seq) => ({{ seq, ts: "12:00:00", level: "INFO", logger: "srv", message: `m${{seq}}` }})),
  maxDomNodes: 4,
}});
if (feedEl.children.length !== 3) throw new Error("Expected 3 initial appended rows");

appendLogsIncremental({{
  feedEl,
  newEntries: [7, 8].map((seq) => ({{ seq, ts: "12:00:01", level: "INFO", logger: "srv", message: `m${{seq}}` }})),
  maxDomNodes: 4,
}});
if (feedEl.children.length !== 4 || feedEl.children[0].dataset.seq !== "5") {{
  throw new Error("Expected sliding DOM cap at 4 keeping seqs 5..8");
}}

feedEl.scrollTop = 10;
const trimmed = prependLogsWithAnchor({{
  feedEl,
  olderEntries: [2, 3].map((seq) => ({{ seq, ts: "11:59:59", level: "INFO", logger: "srv", message: `m${{seq}}` }})),
  maxDomNodes: 4,
}});
if (trimmed !== 2 || feedEl.children.length !== 4 || feedEl.children[0].dataset.seq !== "2") {{
  throw new Error("Expected anchored prepend trimming bottom to keep DOM <= 4");
}}
if (feedEl.scrollTop !== 50) {{
  throw new Error(`Expected anchored scrollTop preservation (+40px prepended), got ${{feedEl.scrollTop}}`);
}}
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", js_harness],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node harness failed: {proc.stderr or proc.stdout}")


if __name__ == "__main__":
    unittest.main()
