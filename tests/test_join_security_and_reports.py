"""Unit and integration tests for Join PIN backoff, token rotation, short-lived QR invites, redacted reports, and PySide6 Qt GUI."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _server_helpers import ServerTestBase, start_http_server, stop_http_server
from slider.backends.mock import MockBackend
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.gui_qt import (
    build_qt_tray_icon,
    detect_qt_capability,
    render_qr_matrix_to_pixmap,
    run_server_with_qt_gui,
)
from slider.join_security import (
    InviteTokenError,
    JoinSecurityManager,
    PinRateLimitError,
    generate_join_pin,
)
from slider.preview import PreviewCache
from slider.qr import encode_qr_matrix
from slider.reports import (
    build_session_report,
    export_report_csv,
    export_report_json,
    export_report_markdown,
    redact_pii_in_text,
)
from slider.server import create_server


class JoinSecurityAndReportsUnitTests(unittest.TestCase):
    def test_join_pin_verification_and_exponential_per_ip_backoff(self) -> None:
        now = [100.0]
        mgr = JoinSecurityManager(
            initial_token="tok_initial_1234",
            initial_pin="482910",
            clock=lambda: now[0],
        )
        self.assertTrue(mgr.pin_required)
        self.assertFalse(mgr.is_pin_verified("198.51.100.10"))
        self.assertTrue(mgr.is_pin_verified("127.0.0.1", is_host=True))

        # First 2 bad attempts -> False (no lockout yet)
        ok1, _msg1, rem1 = mgr.verify_pin("198.51.100.10", "000000")
        self.assertFalse(ok1)
        self.assertEqual(rem1, 2)
        ok2, _msg2, rem2 = mgr.verify_pin("198.51.100.10", "111111")
        self.assertFalse(ok2)
        self.assertEqual(rem2, 1)

        # 3rd bad attempt triggers 15s backoff lockout
        with self.assertRaises(PinRateLimitError) as ctx1:
            mgr.verify_pin("198.51.100.10", "222222")
        self.assertEqual(ctx1.exception.retry_after_s, 15)

        # Other IPs are unaffected by per-IP backoff
        ok_other, cookie_other, _ = mgr.verify_pin("198.51.100.11", "482910")
        self.assertTrue(ok_other)
        self.assertTrue(cookie_other)
        self.assertTrue(mgr.is_pin_verified("198.51.100.11"))

        # Advance past 15s -> 4th bad attempt triggers 30s exponential backoff
        now[0] += 16.0
        with self.assertRaises(PinRateLimitError) as ctx2:
            mgr.verify_pin("198.51.100.10", "333333")
        self.assertEqual(ctx2.exception.retry_after_s, 30)

        # Advance past 30s -> valid PIN succeeds and resets failures
        now[0] += 31.0
        ok_final, pin_cookie, _ = mgr.verify_pin("198.51.100.10", "482910")
        self.assertTrue(ok_final)
        self.assertTrue(mgr.is_pin_verified("198.51.100.99", f"slider_pin={pin_cookie}"))

        # Generated PIN format
        gen = generate_join_pin(6)
        self.assertEqual(len(gen), 6)
        self.assertTrue(gen.isdigit())

    def test_token_rotation_grace_window_and_short_lived_single_use_invites(self) -> None:
        now = [500.0]
        mgr = JoinSecurityManager(
            initial_token="talk1_token_abcd",
            initial_pin="1234",
            clock=lambda: now[0],
            wall_clock=lambda: 1700000000.0 + now[0],
        )
        old_tok, new_tok, grace = mgr.rotate_token(grace_seconds=60.0)
        self.assertEqual(old_tok, "talk1_token_abcd")
        self.assertNotEqual(old_tok, new_tok)
        self.assertEqual(grace, 60.0)
        self.assertEqual(mgr.validate_url_token(new_tok), ("current", 0))
        st_grace, rem = mgr.validate_url_token(old_tok)
        self.assertEqual(st_grace, "grace")
        self.assertGreaterEqual(rem, 59)

        # After grace window expires, old token is rejected
        now[0] += 61.0
        self.assertEqual(mgr.validate_url_token(old_tok), ("invalid", 0))

        # Single-use short-lived invite
        inv = mgr.create_invite(
            ttl_seconds=120, max_uses=1, role="moderator", view="qa", bypass_pin=True
        )
        redeemed, pin_cookie = mgr.redeem_invite(inv.token, "198.51.100.40")
        self.assertEqual(redeemed.role, "moderator")
        self.assertEqual(redeemed.view, "qa")
        self.assertTrue(pin_cookie)
        self.assertTrue(mgr.is_pin_verified("198.51.100.40"))

        # Second use of single-use invite fails as expired/exhausted
        with self.assertRaises(InviteTokenError) as ctx_used:
            mgr.redeem_invite(inv.token, "198.51.100.41")
        self.assertTrue(ctx_used.exception.expired)

        # TTL expiry + revocation
        inv2 = mgr.create_invite(ttl_seconds=30, max_uses=5, role="viewer")
        now[0] += 31.0
        with self.assertRaises(InviteTokenError) as ctx_exp:
            mgr.redeem_invite(inv2.token, "198.51.100.42")
        self.assertTrue(ctx_exp.exception.expired)

        inv3 = mgr.create_invite(ttl_seconds=300, max_uses=5)
        self.assertEqual(mgr.revoke_invite(inv3.id), 1)
        with self.assertRaises(InviteTokenError):
            mgr.redeem_invite(inv3.token, "198.51.100.43")

    def test_exportable_reports_md_json_csv_and_pii_redaction(self) -> None:
        self.assertEqual(
            redact_pii_in_text("From 192.168.1.42 mac aa:bb:cc:dd:ee:ff"),
            "From [redacted-ip] mac [redacted-mac]",
        )
        qa_snap = {
            "enabled": True,
            "open_count": 1,
            "pending_count": 0,
            "starred_count": 1,
            "items": [
                {
                    "id": "q1",
                    "text": "=SUM(1,2) Question from 10.0.0.55",
                    "author": "Alice 10.0.0.55",
                    "client_id": "10.0.0.55",
                    "status": "approved",
                    "starred": True,
                    "answered": False,
                    "upvotes": 4,
                    "tags": ["security"],
                    "slide_num": 2,
                    "merged_count": 0,
                }
            ],
        }
        reh_snap = {
            "enabled": True,
            "elapsed_s": 125.0,
            "target_minutes": 2.0,
            "overtime_s": 5.0,
            "pace_status": "behind",
            "visited_slides": 2,
            "avg_seconds_per_slide": 62.5,
            "slides": [
                {"slide": 1, "title": "Intro", "seconds": 45.0, "visits": 1, "share_pct": 36.0},
                {"slide": 2, "title": "+Risk", "seconds": 80.0, "visits": 2, "share_pct": 64.0},
            ],
        }
        clients = [
            {
                "display_name": "Calm-Owl",
                "role": "presenter",
                "device": "iPhone",
                "ip": "10.0.0.55",
                "mac": "aa:bb:cc:dd:ee:ff",
                "requests": 12,
                "paint_strokes": 1,
            }
        ]
        rep_redacted = build_session_report(
            qa_snapshot=qa_snap,
            rehearsal_snapshot=reh_snap,
            clients=clients,
            redact_pii=True,
            session_meta={"title": "Keynote", "mode": "presentation", "deck": "talk.pptx"},
        )
        md = export_report_markdown(rep_redacted)
        self.assertNotIn("10.0.0.55", md)
        self.assertNotIn("aa:bb:cc:dd:ee:ff", md)
        self.assertIn("[redacted-ip]", md)
        self.assertIn("# Keynote", md)
        self.assertIn("| 2 | +Risk |", md)

        js = json.loads(export_report_json(rep_redacted))
        self.assertTrue(js["redacted"])
        self.assertEqual(js["participants"][0]["ip"], "[redacted]")
        self.assertNotIn("client_id", js["qa"]["items"][0])

        csv_qa = export_report_csv(rep_redacted, scope="qa")
        self.assertIn("'=SUM(1,2)", csv_qa)
        self.assertNotIn("10.0.0.55", csv_qa)

        rep_full = build_session_report(
            qa_snapshot=qa_snap,
            rehearsal_snapshot=reh_snap,
            clients=clients,
            redact_pii=False,
        )
        self.assertEqual(rep_full["participants"][0]["ip"], "10.0.0.55")
        self.assertEqual(rep_full["qa"]["items"][0]["client_id"], "10.0.0.55")

    def test_qt_gui_helpers_and_graceful_fallback_without_pyside6(self) -> None:
        cap = detect_qt_capability()
        self.assertIsInstance(cap.has_pyside6, bool)

        # Mocked QtGui verifies pure-Qt QR pixmap and tray icon drawing without requiring PySide6
        fake_qt_gui = MagicMock()
        mat = encode_qr_matrix("http://127.0.0.1:41458/tok/")
        render_qr_matrix_to_pixmap(mat, fake_qt_gui, size_px=200)
        self.assertTrue(fake_qt_gui.QPainter.called)

        build_qt_tray_icon(fake_qt_gui, size_px=64)
        self.assertTrue(fake_qt_gui.QIcon.called)

        with patch("slider.gui_qt._load_pyside6", return_value=None):
            ok = run_server_with_qt_gui(MagicMock(), remote_url="http://127.0.0.1:41458/tok/")
            self.assertFalse(ok)

    def test_qt_gui_full_lifecycle_with_mocked_pyside6_and_handoff_edges(self) -> None:
        from slider.stage_handoff import StageHandoffManager

        hm = StageHandoffManager(enabled=True)
        hm.request_control("10.0.0.2", "Alice")
        hm.request_control("10.0.0.2", "Alice", note="Updated")
        hm.update_display_name("10.0.0.2", "Alice-Renamed")
        self.assertEqual(hm.snapshot()["next_name"], "Alice-Renamed")
        hm.cancel_request("10.0.0.2")
        self.assertEqual(hm.snapshot()["queue"], [])
        hm.claim_control("10.0.0.5", name="Host")
        hm.set_next_speaker("10.0.0.6", target_name="Bob")
        self.assertEqual(hm.snapshot()["next_name"], "Bob")
        hm.set_next_speaker("")
        self.assertIsNone(hm.snapshot()["next_ip"])
        self.assertTrue(hm.clear_client("10.0.0.5"))

        # Exercise run_server_with_qt_gui with a lightweight mocked PySide6 suite
        class _FakeSignal:
            def __init__(self) -> None:
                self._cbs: list[object] = []

            def connect(self, fn: object) -> None:
                self._cbs.append(fn)

            def emit(self, *a: object) -> None:
                for fn in list(self._cbs):
                    if callable(fn):
                        fn(*a)

        class _FakeWidget:
            def __init__(self, *_a: object, **_kw: object) -> None:
                self._visible = False
                self._text = ""
                self._checked = True
                self.clicked = _FakeSignal()
                self.currentTextChanged = _FakeSignal()
                self.timeout = _FakeSignal()
                self.activated = _FakeSignal()

            def setText(self, t: str) -> None:
                self._text = t

            def text(self) -> str:
                return self._text

            def isChecked(self) -> bool:
                return self._checked

            def setChecked(self, v: bool) -> None:
                self._checked = v

            def isVisible(self) -> bool:
                return self._visible

            def show(self) -> None:
                self._visible = True

            def hide(self) -> None:
                self._visible = False

            def currentRow(self) -> int:
                return -1

            def item(self, *_a: object) -> None:
                return None

            def __getattr__(self, _name: str) -> MagicMock:
                return MagicMock()

        fake_core = MagicMock()
        fake_core.QTimer = _FakeWidget
        fake_gui = MagicMock()
        fake_widgets = MagicMock()
        for name in (
            "QWidget",
            "QVBoxLayout",
            "QHBoxLayout",
            "QLabel",
            "QLineEdit",
            "QComboBox",
            "QPushButton",
            "QTableWidget",
            "QTableWidgetItem",
            "QCheckBox",
            "QPlainTextEdit",
            "QMainWindow",
            "QTabWidget",
            "QMenu",
        ):
            setattr(fake_widgets, name, _FakeWidget)
        fake_tray_inst = _FakeWidget()
        fake_widgets.QSystemTrayIcon = MagicMock(return_value=fake_tray_inst)
        fake_widgets.QSystemTrayIcon.isSystemTrayAvailable = MagicMock(return_value=True)
        fake_app = MagicMock()
        fake_app.exec = MagicMock(side_effect=lambda: fake_app.quit())
        fake_widgets.QApplication = MagicMock(return_value=fake_app)
        fake_widgets.QApplication.instance = MagicMock(return_value=None)
        fake_widgets.QApplication.clipboard = MagicMock(return_value=MagicMock())

        cfg = RemoteConfig(
            host="127.0.0.1", port=0, token="qttok12345678", lock_ip=False, qa_enabled=True
        )
        srv = create_server(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        srv.state.authorize(cfg.token, "198.51.100.33")
        srv.state.submit_qa_question("Qt GUI test question", client_id="198.51.100.33", author="Alice")
        try:
            with patch("slider.gui_qt._load_pyside6", return_value=(fake_core, fake_gui, fake_widgets)):
                ok = run_server_with_qt_gui(
                    srv, remote_url=f"http://127.0.0.1:{srv.server_address[1]}/{cfg.token}/"
                )
            self.assertTrue(ok)
        finally:
            srv.state.close()
            srv.server_close()


class JoinSecurityAndReportsHttpTests(ServerTestBase):
    def setUp(self) -> None:
        self.token = "p2token123456789"
        self.backend = MockBackend()
        self.config = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=self.token,
            mode="presentation",
            lock_ip=False,
            qa_enabled=True,
            join_pin="7744",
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

    def test_pin_gate_token_rotation_short_lived_invite_and_report_exports(self) -> None:
        # 1. Host (127.0.0.1) bypasses Join PIN automatically, while remote IP requires PIN
        self.assertTrue(self.server.state.is_pin_verified("127.0.0.1"))
        self.assertFalse(self.server.state.is_pin_verified("198.51.100.20"))

        # Verify PIN via HTTP endpoint
        st_bad, _, _ = self._request(
            "POST",
            f"/{self.token}/api/pin/verify",
            body=json.dumps({"pin": "0000"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_bad, 403)
        st_ok, hdrs_ok, raw_ok = self._request(
            "POST",
            f"/{self.token}/api/pin/verify",
            body=json.dumps({"pin": "7744"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_ok, 200)
        self.assertIn("slider_pin=", hdrs_ok.get("set-cookie", ""))
        self.assertTrue(json.loads(raw_ok)["pin_verified"])

        # 2. Mint 1-use QR invite and redeem via /invite/<token>
        st_inv, _, raw_inv = self._request(
            "POST",
            f"/{self.token}/api/admin/invites",
            body=json.dumps(
                {"ttl_seconds": 120, "max_uses": 1, "role": "viewer", "view": "qa"}
            ).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_inv, 200)
        inv_data = json.loads(raw_inv)
        self.assertIn("/invite/", inv_data["url"])
        self.assertIn("<svg", inv_data["qr_svg"])
        inv_path = "/invite/" + inv_data["url"].split("/invite/", 1)[1]

        st_red, hdrs_red, _ = self._request("GET", inv_path)
        self.assertEqual(st_red, 302)
        self.assertEqual(hdrs_red.get("location"), f"/{self.token}/qa")

        # Redeeming same 1-use invite again returns 410 Gone
        st_again, _, _ = self._request("GET", inv_path)
        self.assertEqual(st_again, 410)

        # 3. Rotate session token with 60s grace window
        st_rot, _, raw_rot = self._request(
            "POST",
            f"/{self.token}/api/admin/security/rotate-token",
            body=json.dumps({"grace_seconds": 60}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_rot, 200)
        new_base = json.loads(raw_rot)["new_base_path"]
        self.assertNotEqual(new_base, f"/{self.token}")

        # Old token still works during grace window and includes X-Slider-Token-Grace header
        st_old, hdrs_old, _ = self._request("GET", f"/{self.token}/api/health")
        self.assertEqual(st_old, 200)
        self.assertIn("x-slider-token-grace", hdrs_old)

        # New token works immediately without grace header
        st_new, hdrs_new, _ = self._request("GET", f"{new_base}/api/health")
        self.assertEqual(st_new, 200)
        self.assertNotIn("x-slider-token-grace", hdrs_new)

        # 4. Export Q&A + Rehearsal reports in Markdown, JSON, and CSV with redaction toggle
        self.server.state.submit_qa_question(
            "Question from 192.168.5.5", client_id="192.168.5.5", author="Alice"
        )
        st_md, hdrs_md, body_md = self._request(
            "GET", f"{new_base}/api/admin/reports/export?format=md&redact=1"
        )
        self.assertEqual(st_md, 200)
        self.assertIn("text/markdown", hdrs_md.get("content-type", ""))
        self.assertNotIn(b"192.168.5.5", body_md)
        self.assertIn(b"[redacted-ip]", body_md)

        st_js, _, body_js = self._request(
            "GET", f"{new_base}/api/admin/reports/export?format=json&redact=0"
        )
        self.assertEqual(st_js, 200)
        self.assertIn(b"192.168.5.5", body_js)

        st_csv, hdrs_csv, body_csv = self._request(
            "GET", f"{new_base}/api/admin/reports/export?format=csv&scope=qa&redact=1"
        )
        self.assertEqual(st_csv, 200)
        self.assertIn("text/csv", hdrs_csv.get("content-type", ""))
        self.assertIn(b"Alice", body_csv)

    def test_first_join_admin_and_ip_lock_require_pin_before_admission(self) -> None:
        from slider.state import ServerState

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="pin-first-tok-99",
            mode="presentation",
            lock_ip=True,
            admin_mode="first",
            join_pin="5511",
            enable_overlay=False,
        )
        state = ServerState(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        try:
            # Attacker loads URL without PIN -> allowed to see PIN gate, NOT admitted / NOT admin / NOT IP-locked
            self.assertTrue(state.authorize("pin-first-tok-99", "198.51.100.77"))
            self.assertIsNone(state.authorized_ip)
            self.assertIsNone(state.admin_policy.get_admin_ip())

            # Presenter enters valid PIN, then authorizes -> becomes first-join Admin & locks IP
            ok, pin_cookie, _ = state.verify_join_pin("198.51.100.88", "5511")
            self.assertTrue(ok)
            self.assertTrue(
                state.authorize(
                    "pin-first-tok-99",
                    "198.51.100.88",
                    cookie_header=f"slider_pin={pin_cookie}",
                )
            )
            self.assertEqual(state.authorized_ip, "198.51.100.88")
            self.assertEqual(state.admin_policy.get_admin_ip(), "198.51.100.88")
        finally:
            state.close()

    def test_rotate_token_kick_guests_clears_grace_and_preserves_calling_admin(self) -> None:
        from slider.state import ServerState

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="rot-kick-tok-01",
            mode="presentation",
            lock_ip=False,
            admin_mode="password",
            admin_password="secret",
            join_pin="9988",
            enable_overlay=False,
        )
        state = ServerState(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        try:
            # Admit calling admin (on phone IP) and two guests
            for ip in ("198.51.100.10", "198.51.100.20", "198.51.100.30"):
                ok, ck, _ = state.verify_join_pin(ip, "9988")
                self.assertTrue(ok)
                self.assertTrue(state.authorize("rot-kick-tok-01", ip, cookie_header=f"slider_pin={ck}"))
            state.set_stage_handoff_enabled(True)
            state.stage_handoff.request_control("198.51.100.20", "Guest-20")

            # First rotation with grace window -> old token still in grace
            first_res = state.rotate_session_token(grace_seconds=60.0)
            self.assertTrue(first_res["token_status"]["grace_active"])

            # Second rotation with kick_guests=True -> grace cleared, guests kicked, calling admin preserved
            res = state.rotate_session_token(
                grace_seconds=60.0, kick_guests=True, caller_ip="198.51.100.10"
            )
            self.assertEqual(res["grace_seconds"], 0)
            self.assertEqual(res["kicked_guests"], 2)
            self.assertFalse(res["token_status"]["grace_active"])
            self.assertEqual(state.validate_url_token("rot-kick-tok-01"), ("invalid", 0))
            self.assertEqual(state.stage_handoff.snapshot()["queue"], [])
            # Calling admin stayed PIN-verified; kicked guests had PIN verification revoked
            self.assertTrue(state.is_pin_verified("198.51.100.10"))
            self.assertFalse(state.is_pin_verified("198.51.100.20"))
            self.assertFalse(state.is_pin_verified("198.51.100.30"))
        finally:
            state.close()

    def test_mac_oui_vendor_decoding_and_randomized_mac_detection(self) -> None:
        from slider.mac_oui import is_randomized_mac, lookup_mac_vendor

        self.assertEqual(lookup_mac_vendor("00:03:93:11:22:33"), "Apple")
        self.assertEqual(lookup_mac_vendor("3c-22-fb-aa-bb-cc"), "Apple")
        self.assertEqual(lookup_mac_vendor("00:1b:21:44:55:66"), "Intel")
        self.assertEqual(lookup_mac_vendor("f0:25:b7:01:02:03"), "Samsung")
        self.assertEqual(lookup_mac_vendor("3c:5a:b4:aa:bb:cc"), "Google")
        self.assertEqual(lookup_mac_vendor("dc:a6:32:12:34:56"), "Raspberry Pi")
        # Locally-administered (bit 1 of first octet set, e.g. 0x02/0x06/0x0a/0x0e/0xda)
        self.assertTrue(is_randomized_mac("da:a1:19:11:22:33"))
        self.assertEqual(lookup_mac_vendor("da:a1:19:11:22:33"), "Private / Randomized MAC")
        self.assertFalse(is_randomized_mac("00:03:93:11:22:33"))
        self.assertEqual(lookup_mac_vendor(""), "")
        self.assertEqual(lookup_mac_vendor("not-a-mac"), "")

        resolver = ClientResolver(enable_dns=False, mac_lookup=lambda _ip: "3c:22:fb:01:02:03")
        resolver.observe("192.168.1.40", user_agent="Mozilla/5.0 (iPhone)")
        snap = resolver.snapshot_all()
        self.assertEqual(snap[0]["vendor"], "Apple")

    def test_admin_only_clipboard_and_monitor_rbac_and_moderation_report_log(self) -> None:
        from slider.state import ServerState

        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="rbac-tok-1234",
            mode="remote",
            lock_ip=False,
            admin_mode="password",
            admin_password="secret",
            clipboard_enabled=True,
            enable_overlay=False,
        )
        state = ServerState(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        try:
            # Non-admin presenter IP cannot read or write host clipboard even when enabled
            self.assertTrue(state.authorize("rbac-tok-1234", "198.51.100.55"))
            with self.assertRaises(PermissionError):
                state.read_host_clipboard("198.51.100.55")
            with self.assertRaises(PermissionError):
                state.write_host_clipboard("hello", "198.51.100.55")

            # Admin mutations populate ModerationAuditLog and export with redaction
            state.set_client_muted("198.51.100.55", True, duration_s=120)
            state.set_client_role("198.51.100.55", "viewer")
            state.kick_client("198.51.100.55")

            md_redacted, _, _ = state.export_session_report(fmt="md", redact_pii=True)
            self.assertIn(b"## Moderation Log", md_redacted)
            self.assertIn(b"`mute`", md_redacted)
            self.assertIn(b"`role_changed`", md_redacted)
            self.assertIn(b"`kick`", md_redacted)
            self.assertNotIn(b"198.51.100.55", md_redacted)

            csv_mod, _, _ = state.export_session_report(fmt="csv", scope="moderation", redact_pii=False)
            self.assertIn(b"198.51.100.55", csv_mod)
            self.assertIn(b"role_changed", csv_mod)

            # Purge clears moderation audit log too
            state.purge_session_data(reason="test")
            self.assertEqual(state.moderation_log.snapshot(), [])
        finally:
            state.close()

    def test_http_monitor_and_clipboard_forbid_non_admin_clients(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="http-rbac-tok",
            mode="remote",
            lock_ip=False,
            admin_mode="password",
            admin_password="pw123",
            clipboard_enabled=True,
            enable_overlay=False,
        )
        srv = create_server(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        th = start_http_server(srv)
        old_srv, old_port, old_tok = self.server, self.port, self.token
        try:
            self.server, self.port, self.token = srv, srv.server_address[1], "http-rbac-tok"
            # Without admin cookie in password mode, even loopback is non-admin -> 403
            st_mget, _, _ = self._request("GET", f"/{self.token}/api/monitors")
            st_mpost, _, _ = self._request(
                "POST",
                f"/{self.token}/api/monitor",
                body=json.dumps({"monitor": "DP-1"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            st_cget, _, _ = self._request("GET", f"/{self.token}/api/clipboard")
            st_cpost, _, _ = self._request(
                "POST",
                f"/{self.token}/api/clipboard",
                body=json.dumps({"text": "hi"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_mget, 403)
            self.assertEqual(st_mpost, 403)
            self.assertEqual(st_cget, 403)
            self.assertEqual(st_cpost, 403)

            # Log in as admin -> monitor endpoint succeeds (200)
            st_login, hdrs_login, _ = self._request(
                "POST",
                f"/{self.token}/api/admin/login",
                body=json.dumps({"password": "pw123"}).encode(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st_login, 200)
            admin_cookie = hdrs_login.get("set-cookie", "").split(";", 1)[0]
            st_mget_ok, _, _ = self._request(
                "GET", f"/{self.token}/api/monitors", headers={"Cookie": admin_cookie}
            )
            self.assertEqual(st_mget_ok, 200)
        finally:
            self.server, self.port, self.token = old_srv, old_port, old_tok
            stop_http_server(srv, th)


if __name__ == "__main__":
    unittest.main()
