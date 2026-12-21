"""Authorization, IP lock, CSRF, join policies, trust store, and presence tests."""

from __future__ import annotations

import http.client
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from _server_helpers import ServerTestBase, start_http_server, stop_http_server, wait_until
from slider import state as state_mod
from slider.backends.mock import MockBackend
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.server import ServerState, create_server
from slider.state import MAX_ADMIN_FAILURES, TransferRateLimitError, _record_window_failure
from slider.trust_store import TrustStore


class ServerAuthTests(ServerTestBase):
    def test_ip_lock_blocks_second_ip(self) -> None:
        self.assertTrue(self.server.state.authorize(self.token, "192.168.1.10"))
        self.assertTrue(self.server.state.authorize(self.token, "192.168.1.10"))
        self.assertFalse(self.server.state.authorize(self.token, "192.168.1.20"))

    def test_host_connect_first_never_locks_out_phone_qr(self) -> None:
        with patch(
            "slider.state.is_local_host_ip",
            side_effect=lambda ip: ip in ("127.0.0.1", "192.168.0.111"),
        ):
            self.assertTrue(self.server.state.authorize(self.token, "127.0.0.1"))
            self.assertTrue(self.server.state.authorize(self.token, "192.168.0.111"))
            self.assertIsNone(self.server.state.authorized_ip)
            self.assertIsNone(self.server.state.admin_ip)

            self.assertTrue(
                self.server.state.authorize(self.token, "192.168.0.112", user_agent="Android")
            )
            self.assertEqual(self.server.state.authorized_ip, "192.168.0.112")
            self.assertEqual(self.server.state.admin_ip, "192.168.0.112")

            self.assertFalse(self.server.state.authorize(self.token, "192.168.0.113"))
            self.assertTrue(self.server.state.authorize(self.token, "192.168.0.111"))
            self.assertTrue(self.server.state.authorize(self.token, "127.0.0.1"))

    def test_token_brute_force_429_and_admin_http_client_controls(self) -> None:
        for _ in range(20):
            self.server.state.record_token_failure("127.0.0.1")
        st, _, _ = self._request("GET", f"/{self.token}/api/health")
        self.assertEqual(st, 429)
        with self.server.state._admin_lock:
            self.server.state._token_failures.clear()

        with self.server.state._ip_lock:
            self.server.state._muted_ips.add("127.0.0.1")
        st, _, raw = self._request("POST", f"/{self.token}/api/trigger/next")
        self.assertEqual(st, 423)
        self.assertIn("muted", json.loads(raw)["error"].lower())
        with self.server.state._ip_lock:
            self.server.state._muted_ips.clear()

        self.server.state.authorize(self.token, "127.0.0.1")
        with self.server.state._ip_lock:
            self.server.state.authorized_ip = None
        self.server.state.config.lock_ip = False
        self.server.state.authorize(self.token, "198.51.100.5", user_agent="Android")
        self.server.state.authorize(self.token, "198.51.100.6", user_agent="iPhone")

        for endpoint, body, expected_status in (
            ("clients/mute", {"ip": "198.51.100.6", "muted": True}, 200),
            ("clients/viewer", {"ip": "198.51.100.6", "viewer": True}, 200),
            ("clients/viewer", {"ip": "198.51.100.6", "viewer": False}, 200),
            ("clients/kick", {"ip": "198.51.100.6"}, 200),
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
            _record_window_failure(store, "1.1.1.1", 10.0)
            _record_window_failure(store, "2.2.2.2", 11.0)
            _record_window_failure(store, "3.3.3.3", 12.0)
            self.assertEqual(len(store), 2)

    def test_security_csrf_transfer_rate_limit_and_mode_guards(self) -> None:
        for hdrs in (
            {"Origin": "https://evil.example"},
            {"Origin": f"https://127.0.0.1:{self.port}"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            st, _, _ = self._request("POST", f"/{self.token}/api/trigger/next", headers=hdrs)
            self.assertEqual(st, 403)
        self.assertEqual(self.backend.history, [])

        st_ok, _, _ = self._request(
            "POST",
            f"/{self.token}/api/trigger/next",
            headers={"Origin": f"http://127.0.0.1:{self.port}"},
        )
        self.assertEqual(st_ok, 200)

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="sec-tok",
            mode="presentation",
            lock_ip=False,
            transfer_password="correct-horse",
        )
        st_obj = ServerState(
            config=cfg,
            backend=MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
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

        remote_srv = create_server(
            RemoteConfig(host="127.0.0.1", port=0, token="rem-tok", mode="remote"),
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
        remote_thread = start_http_server(remote_srv)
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
            self.assertTrue(
                wait_until(
                    lambda: (
                        remote_srv.state.backend.mouse_moves == [(5, -3)]
                        and remote_srv.state.backend.mouse_scrolls == [2]
                    )
                )
            )
        finally:
            stop_http_server(remote_srv, remote_thread)

    def test_join_policy_trust_store_ip_lock_and_invite_qr(self) -> None:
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
                cfg,
                MockBackend(),
                client_resolver=ClientResolver(enable_dns=False),
                trust_store=store,
                invite_url="https://10.0.0.5:41458/policy-tok/",
            )
            state = srv.state
            state.client_resolver._mac_lookup = {
                "203.0.113.10": "aa:11:22:33:44:10",
                "203.0.113.20": "aa:11:22:33:44:20",
                "203.0.113.30": "aa:11:22:33:44:30",
                "203.0.113.40": "aa:11:22:33:44:40",
            }.get

            thread = start_http_server(srv)
            try:
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=3)
                try:
                    conn.request("GET", "/policy-tok/api/config")
                    cfg_r = conn.getresponse()
                    self.assertEqual(cfg_r.status, 200)
                    self.assertNotIn("policy-tok", cfg_r.read().decode())
                    self.assertIsNone(state.authorized_ip)

                    conn.request(
                        "POST",
                        "/policy-tok/api/admin/ip-lock",
                        body=json.dumps({"lock_ip": False}).encode(),
                        headers={"Content-Type": "application/json"},
                    )
                    r = conn.getresponse()
                    self.assertEqual(r.status, 200)
                    self.assertFalse(json.loads(r.read().decode())["lock_ip"])

                    conn.request("GET", "/policy-tok/api/admin/invite")
                    inv_r = conn.getresponse()
                    self.assertEqual(inv_r.status, 200)
                    inv = json.loads(inv_r.read().decode())
                    self.assertEqual(inv["url"], "https://10.0.0.5:41458/policy-tok/")
                    self.assertIn("<svg", inv["qr_svg"])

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

                self.assertTrue(state.authorize("policy-tok", "203.0.113.10", user_agent="Chrome"))
                self.assertEqual(state.admin_ip, "203.0.113.10")
                self.assertFalse(state.is_client_muted("203.0.113.10"))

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

                self.assertTrue(state.authorize("policy-tok", "203.0.113.20", user_agent="Safari"))
                self.assertTrue(state.is_client_muted("203.0.113.20"))

                state.trust_client(ip="203.0.113.20", trusted=True)
                self.assertFalse(state.is_client_muted("203.0.113.20"))
                self.assertTrue(TrustStore(trust_path).is_trusted("aa:11:22:33:44:20"))

                state.set_join_policy("reject")
                self.assertFalse(state.authorize("policy-tok", "203.0.113.30"))
                self.assertTrue(state.authorize("policy-tok", "203.0.113.20"))

                store.trust("aa:11:22:33:44:40", label="Co-presenter")
                self.assertTrue(state.authorize("policy-tok", "203.0.113.40"))
                self.assertFalse(state.is_client_muted("203.0.113.40"))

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
                stop_http_server(srv, thread)

    def test_manual_trust_mac_with_custom_label(self) -> None:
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

    def test_http_presence_and_admin_navigation_do_not_mark_left(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="pres-tok",
            mode="presentation",
            lock_ip=False,
        )
        state = ServerState(
            config=cfg,
            backend=MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
        try:
            self.assertTrue(state.authorize("pres-tok", "203.0.113.55", user_agent="Android"))
            sub1 = state.event_bus.subscribe()
            state.register_sse(sub1, "203.0.113.55")

            self.assertTrue(state.authorize("pres-tok", "203.0.113.55", user_agent="Android"))
            state.unregister_sse(sub1)
            sub1.close()

            snap = state.get_admin_snapshot()
            entry = next(c for c in snap["clients"] if c["ip"] == "203.0.113.55")
            self.assertTrue(entry["online"])
            self.assertFalse(entry["left"])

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

            self.assertTrue(state.authorize("pres-tok", "203.0.113.55", user_agent="Android"))
            snap_back = state.get_admin_snapshot()
            entry_back = next(c for c in snap_back["clients"] if c["ip"] == "203.0.113.55")
            self.assertTrue(entry_back["online"])
            self.assertFalse(entry_back["left"])
        finally:
            state.close()

    def test_authorize_uses_touch_fast_after_enrichment(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="fast-tok",
            mode="presentation",
            lock_ip=False,
        )
        state = ServerState(
            config=cfg,
            backend=MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
        )
        try:
            self.assertTrue(state.authorize("fast-tok", "198.51.100.12", user_agent="Android/Chrome"))
            self.assertTrue(
                wait_until(
                    lambda: state.client_resolver.is_enriched(
                        "198.51.100.12", user_agent="Android/Chrome"
                    )
                )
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


if __name__ == "__main__":
    unittest.main()
