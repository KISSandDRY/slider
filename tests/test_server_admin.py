"""Admin Console endpoints: auth modes, moderation, transfers, live modes, and log paging."""

from __future__ import annotations

import http.client
import json
import logging
from pathlib import Path
import unittest

from _server_helpers import ServerTestBase, http_request, start_http_server, stop_http_server
from slider.backends.mock import MockBackend
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.log_buffer import LogBufferHandler
from slider.preview import PreviewCache
from slider.server import ServerState, create_server
from slider.window_info import WindowInfo


class ServerAdminTests(ServerTestBase):
    def test_admin_first_join_ban_mute_and_transfer(self) -> None:
        self.assertEqual(self.config.admin_mode, "first")
        self.assertTrue(self.server.state.is_admin_request("127.0.0.1"))
        self.assertIsNone(self.server.state.admin_ip)

        multi_cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=self.token,
            mode="remote",
            lock_ip=False,
        )
        state = ServerState(
            config=multi_cfg,
            backend=MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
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

            for fn in (
                lambda ip: state.set_client_banned(ip, True),
                lambda ip: state.set_client_muted(ip, True),
            ):
                with self.assertRaises(ValueError):
                    fn("127.0.0.1")
                with self.assertRaises(ValueError):
                    fn("203.0.113.10")

            state.set_client_muted("203.0.113.11", True)
            self.assertTrue(state.is_client_muted("203.0.113.11"))
            state.set_client_muted("203.0.113.11", False)
            self.assertFalse(state.is_client_muted("203.0.113.11"))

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
        pw_srv = create_server(pw_cfg, MockBackend(), client_resolver=ClientResolver(enable_dns=False))
        pw_port = pw_srv.server_address[1]
        pw_thread = start_http_server(pw_srv)

        def req(
            method: str,
            path: str,
            *,
            body: bytes | None = None,
            headers: dict[str, str] | None = None,
        ) -> tuple[int, dict[str, str], bytes]:
            return http_request(pw_port, method, path, body=body, headers=headers)

        try:
            st, _, html = req("GET", "/pw-tok/admin")
            self.assertEqual(st, 200)
            self.assertIn(b"admin-login-card", html)
            st, _, admin_js = req("GET", "/pw-tok/admin/admin.js")
            self.assertEqual(st, 200)
            self.assertIn(b"/api/admin/", admin_js)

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

            st, _, _ = req("POST", "/pw-tok/api/admin/logout", headers={"Cookie": cookie_pair})
            self.assertEqual(st, 200)
            st, _, _ = req("GET", "/pw-tok/api/admin/state", headers={"Cookie": cookie_pair})
            self.assertEqual(st, 403)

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

            with pw_srv.state._admin_lock:
                pw_srv.state._admin_failures.clear()
                pw_srv.state._admin_sessions["expired-tok"] = 0.0
            self.assertFalse(pw_srv.state.is_admin_request("127.0.0.1", "ps_admin=expired-tok"))
        finally:
            stop_http_server(pw_srv, pw_thread)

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
        state = ServerState(
            config=cfg,
            backend=MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
        try:
            state.authorize("xf-tok", "203.0.113.10", user_agent="Android")
            state.authorize("xf-tok", "203.0.113.20", user_agent="iPhone")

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

            accepted, _ = state.respond_admin_transfer("203.0.113.20", accept=False)
            self.assertFalse(accepted)
            self.assertEqual(state.admin_ip, "203.0.113.10")
            self.assertIsNone(state.get_pending_transfer_public())

            state.request_admin_transfer("203.0.113.20", from_ip="203.0.113.10")
            assert state._pending_transfer is not None
            state._pending_transfer.expires_at = 0.0
            with self.assertRaises(ValueError):
                state.respond_admin_transfer("203.0.113.20", accept=True, password="let-me-in")
            self.assertEqual(state.admin_ip, "203.0.113.10")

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
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=True, capturer=lambda _w: (b"JPG", "image/jpeg")),
        )
        srv.state.window_inspector.get_active_window = lambda force_refresh=False: WindowInfo(
            title="Presenting: Deck.pptx — Impress",
            icon_key="impress",
            is_fullscreen=True,
            source="test",
            window_role="audience_slideshow",
        )
        srv.state.window_inspector._probe_presentation_uncached = lambda _mon: None
        port = srv.server_address[1]
        thread = start_http_server(srv)

        def req(
            method: str,
            path: str,
            *,
            body: bytes | None = None,
            headers: dict[str, str] | None = None,
        ) -> tuple[int, dict[str, str], bytes]:
            return http_request(port, method, path, body=body, headers=headers)

        try:
            st, hdrs, _ = req(
                "POST",
                "/mute-tok/api/admin/login",
                body=json.dumps({"password": "pass"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200)
            cookie = hdrs["set-cookie"].split(";", 1)[0]

            st, _, _ = req(
                "POST",
                "/mute-tok/api/admin/clients/mute-all",
                body=json.dumps({"muted": "yes"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Cookie": cookie},
            )
            self.assertEqual(st, 400)

            st, _, raw = req(
                "POST",
                "/mute-tok/api/admin/clients/mute-all",
                body=json.dumps({"muted": True}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Cookie": cookie},
            )
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw)["state"]["clients_muted"])

            st, _, cfg_raw = req("GET", "/mute-tok/api/config")
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(cfg_raw)["client_muted"])

            st, _, state_raw = req("GET", "/mute-tok/api/state")
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(state_raw)["client_muted"])

            st, _, preview_raw = req("GET", "/mute-tok/api/preview")
            self.assertEqual(st, 200)
            self.assertEqual(preview_raw, b"JPG")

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

            st, _, _ = req("POST", "/mute-tok/api/trigger/next", headers={"Cookie": cookie})
            self.assertEqual(st, 200)
            self.assertEqual(backend.history, [["right"]])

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
            stop_http_server(srv, thread)

    def test_live_mode_switching_endpoint_and_sse_sync(self) -> None:
        sse_conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            sse_conn.request("GET", f"/{self.token}/api/events")
            sse_resp = sse_conn.getresponse()
            self.assertEqual(sse_resp.status, 200)
            while True:
                line = sse_resp.readline().decode("utf-8")
                if line == "\n" or line == "\r\n" or not line:
                    break

            st, _, bad = self._request(
                "POST",
                f"/{self.token}/api/admin/mode",
                body=json.dumps({"mode": "nonexistent"}).encode(),
            )
            self.assertEqual(st, 400)
            self.assertIn("Unknown mode", json.loads(bad)["error"])

            st, _, body = self._request(
                "POST",
                f"/{self.token}/api/admin/mode",
                body=json.dumps({"mode": "remote"}).encode(),
            )
            self.assertEqual(st, 200)
            res = json.loads(body)
            self.assertEqual(res["mode"], "remote")
            self.assertIn("media", res["state"]["available_modes"])

            seen_config = False
            for _ in range(10):
                line = sse_resp.readline().decode("utf-8").strip()
                if line == "event: config":
                    data_line = sse_resp.readline().decode("utf-8").strip()
                    self.assertEqual(json.loads(data_line.removeprefix("data: "))["mode"], "remote")
                    seen_config = True
                    break
            self.assertTrue(seen_config)

            _, _, cfg_raw = self._request("GET", f"/{self.token}/api/config")
            cfg = json.loads(cfg_raw)
            self.assertEqual(cfg["mode"], "remote")
            self.assertTrue(cfg["pointer_mode"])
            self.assertFalse(cfg["presentation_hud"])

            st, _, body = self._request(
                "POST",
                f"/{self.token}/api/admin/mode",
                body=json.dumps({"mode": "media"}).encode(),
            )
            self.assertEqual(st, 200)
            st_trig, _, _ = self._request("POST", f"/{self.token}/api/trigger/play_pause")
            self.assertEqual(st_trig, 200)
            self.assertEqual(self.backend.history[-1], ["media_play_pause"])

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

    def test_log_buffer_spool_pagination_search_rotation_and_export(self) -> None:
        buf = LogBufferHandler(maxlen=15, spool_max_bytes=4096)
        try:
            for idx in range(1, 101):
                lvl = logging.ERROR if idx == 22 else logging.INFO
                msg = f"Event #{idx} payload={'SPECIAL_NEEDLE' if idx == 22 else 'ok'}"
                rec = logging.LogRecord("slider.test", lvl, __file__, idx, msg, (), None)
                buf.emit(rec)

            self.assertEqual(len(buf._entries), 15)
            self.assertGreater(buf.count, 15)
            self.assertLessEqual(buf.spool_bytes, 4096)
            self.assertIsNotNone(buf._temp_dir)
            spool_path = Path(buf._temp_dir.name)
            self.assertTrue(spool_path.is_dir())

            p1 = buf.snapshot_page(limit=10)
            self.assertEqual([e["seq"] for e in p1["entries"]], list(range(91, 101)))
            self.assertTrue(p1["has_older"])
            self.assertFalse(p1["has_newer"])

            p2 = buf.snapshot_page(before=p1["oldest_seq"], limit=10)
            self.assertEqual([e["seq"] for e in p2["entries"]], list(range(81, 91)))
            self.assertTrue(p2["has_newer"])

            oldest = buf.snapshot_page(from_start=True, limit=5)
            self.assertEqual(len(oldest["entries"]), 5)
            self.assertFalse(oldest["has_older"])
            self.assertTrue(oldest["has_newer"])
            first_seq = oldest["entries"][0]["seq"]
            self.assertGreaterEqual(first_seq, 1)

            page_needle = buf.snapshot_page(query="SPECIAL_NEEDLE", min_level="ERROR", limit=5)
            if first_seq <= 22:
                self.assertEqual(len(page_needle["entries"]), 1)
                self.assertEqual(page_needle["entries"][0]["seq"], 22)

            lagged, latest_seq = buf.snapshot(since=80, limit=50)
            self.assertEqual(latest_seq, 100)
            self.assertEqual([e["seq"] for e in lagged], list(range(81, 101)))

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

    def test_admin_page_contains_paginated_log_controls(self) -> None:
        st, _h, html_raw = self._request("GET", f"/{self.token}/admin")
        self.assertEqual(st, 200)
        html = html_raw.decode("utf-8")
        for elem_id in (
            "admin-logs-count",
            "admin-logs-top-btn",
            "admin-logs-live-btn",
        ):
            self.assertIn(f'id="{elem_id}"', html)
        self.assertNotIn('id="admin-logs-older-btn"', html)
        self.assertNotIn('id="admin-logs-newer-btn"', html)


if __name__ == "__main__":
    unittest.main()
