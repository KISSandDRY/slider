"""Comprehensive unit & integration tests for single-admin recovery, strict Q&A moderator,
custom PIN exemption, explainable errors, instance lock, standby lifecycle, PSF2 keyframe
self-healing, and Qt 6 cockpit rework.
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from slider.admin_policy import AdminAuthPolicy
from slider.backends.mock import MockBackend
from slider.cli import _LiveRuntimeController
from slider.client_access import ADMIN_OFFLINE_RECLAIM_S, ClientAccessManager
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.instance_lock import SingleInstanceLock
from slider.presence import PresenceHub
from slider.preview import RemoteTileStreamEncoder
from slider.server import create_server

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _server_helpers import start_http_server, stop_http_server

_HAS_PYSIDE6 = importlib.util.find_spec("PySide6") is not None


class SystemReworkBackendTests(unittest.TestCase):
    def test_single_admin_1use_qr_and_5min_offline_auto_release(self) -> None:
        now = [1000.0]
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="adm-tok-12345678", lock_ip=False)
        ap = AdminAuthPolicy(config=cfg, stop_event=threading.Event(), notify_change=lambda: None)
        pres = PresenceHub(on_notify=lambda: None, on_client_offline=lambda _ip: None)
        mgr = ClientAccessManager(
            config=cfg,
            admin_policy=ap,
            client_resolver=ClientResolver(enable_dns=False),
            presence=pres,
            get_trust_store=lambda: None,
            ctl_secret="",
            on_client_locked=None,
            on_notify=lambda: None,
            clock=lambda: now[0],
        )
        codes = mgr.get_role_invite_codes()
        self.assertIn("admin", codes)

        # First scan of Admin QR claims Admin
        self.assertTrue(
            mgr.authorize("adm-tok-12345678", "198.51.100.10", role_invite_code=codes["admin"])
        )
        self.assertEqual(ap.get_admin_ip(), "198.51.100.10")

        # Second device scanning Admin QR is rejected while Admin is active
        self.assertFalse(
            mgr.authorize("adm-tok-12345678", "198.51.100.20", role_invite_code=codes["admin"])
        )
        err_code, err_msg = mgr.diagnose_rejection_reason(
            "adm-tok-12345678", "198.51.100.20", role_invite_code=codes["admin"]
        )
        self.assertEqual(err_code, "admin_already_claimed")
        self.assertIn("claimed", err_msg.lower())

        # Admin disconnects: stays claimed before 5 minutes (300s)
        pres._http_last_seen.pop("198.51.100.10", None)
        mgr.note_client_offline("198.51.100.10")
        now[0] += ADMIN_OFFLINE_RECLAIM_S - 10.0
        self.assertGreater(mgr.admin_offline_seconds() or 0, 0)
        self.assertFalse(
            mgr.authorize("adm-tok-12345678", "198.51.100.20", role_invite_code=codes["admin"])
        )

        # After >= 5 minutes continuous offline, Admin auto-releases and new device can claim
        now[0] += 20.0
        self.assertTrue(
            mgr.authorize("adm-tok-12345678", "198.51.100.20", role_invite_code=codes["admin"])
        )
        self.assertEqual(ap.get_admin_ip(), "198.51.100.20")

        # Explicit Host Reset Admin clears claim immediately
        prev = mgr.reset_admin_claim()
        self.assertEqual(prev, "198.51.100.20")
        self.assertIsNone(ap.get_admin_ip())

    def test_custom_pin_exempts_admin_and_moderator_strictly_qa_only(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="sec-tok-12345678",
            lock_ip=False,
            qa_enabled=True,
        )
        srv = create_server(cfg, MockBackend())
        thread = start_http_server(srv)
        port = srv.server_address[1]
        try:
            # First remote device becomes Admin; second becomes Moderator
            self.assertTrue(srv.state.authorize("sec-tok-12345678", "198.51.100.1"))
            self.assertTrue(srv.state.authorize("sec-tok-12345678", "198.51.100.2"))
            srv.state.set_client_role("198.51.100.2", "moderator")

            # Admin enables a custom 4-digit PIN via HTTP (simulated as host admin)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                "/sec-tok-12345678/api/admin/security/pin",
                body=json.dumps({"enabled": True, "pin": "2468"}),
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertTrue(body["pin"]["enabled"])
            self.assertEqual(body["pin"]["pin"], "2468")
            # Admin IP & caller remain verified — NEVER kicked when setting PIN
            self.assertTrue(srv.state.is_pin_verified("198.51.100.1", ""))
            self.assertTrue(srv.state.is_pin_verified("127.0.0.1", ""))
            # Non-admin guest must verify PIN
            self.assertFalse(srv.state.is_pin_verified("198.51.100.2", ""))
            conn.close()

            # Reset Admin via HTTP endpoint
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request(
                "POST",
                "/sec-tok-12345678/api/admin/reset-admin",
                body="{}",
                headers={"Content-Type": "application/json"},
            )
            resp2 = conn.getresponse()
            data2 = json.loads(resp2.read().decode("utf-8"))
            self.assertEqual(resp2.status, 200)
            self.assertEqual(data2["previous_admin"], "198.51.100.1")
            conn.close()

            # Moderator cannot moderate clients even if legacy setter called
            self.assertFalse(srv.state.set_moderator_delegation(True))
            self.assertFalse(srv.state.can_moderate_clients_request("198.51.100.2", "", ""))
            self.assertTrue(srv.state.is_moderator_or_admin_request("198.51.100.2", "", ""))
        finally:
            stop_http_server(srv, thread)

    def test_explainable_rejection_error_codes(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="err-tok-12345678", lock_ip=True)
        srv = create_server(cfg, MockBackend())
        try:
            self.assertTrue(srv.state.authorize("err-tok-12345678", "198.51.100.1"))
            # Second IP in Single-Client mode gets explicit single_client_locked
            code, msg = srv.state.diagnose_rejection_reason("err-tok-12345678", "198.51.100.9")
            self.assertEqual(code, "single_client_locked")
            self.assertIn("Single-Client", msg)

            # Wrong token gets explicit token_expired
            code_tok, _ = srv.state.diagnose_rejection_reason("wrong-token", "198.51.100.9")
            self.assertEqual(code_tok, "token_expired")

            # Banned IP gets client_banned
            srv.state.set_lock_ip(False)
            srv.state.set_client_banned("198.51.100.9", True)
            code_ban, _ = srv.state.diagnose_rejection_reason("err-tok-12345678", "198.51.100.9")
            self.assertEqual(code_ban, "client_banned")

            # Reject join policy gets join_rejected
            srv.state.set_client_banned("198.51.100.9", False)
            srv.state.set_join_policy("reject")
            code_rej, _ = srv.state.diagnose_rejection_reason("err-tok-12345678", "198.51.100.9")
            self.assertEqual(code_rej, "join_rejected")
        finally:
            srv.state.close()
            srv.server_close()

    def test_single_instance_lock_exclusivity_and_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "slider.lock"
            lock1 = SingleInstanceLock(lock_path)
            lock2 = SingleInstanceLock(lock_path)
            try:
                self.assertTrue(lock1.acquire())
                self.assertTrue(lock1.is_held)
                self.assertEqual(lock1.holder_pid(), os.getpid())
                self.assertEqual(lock2.holder_pid(), os.getpid())
                self.assertFalse(lock2.acquire())
                lock1.release()
                self.assertFalse(lock1.is_held)
                with lock2:
                    self.assertTrue(lock2.acquired)
                self.assertFalse(lock2.acquired)
            finally:
                lock1.release()
                lock2.release()

    def test_ws_keyframe_request_marks_sender_and_wakes_watcher(self) -> None:
        from unittest.mock import MagicMock

        from slider.ws_handler import _process_ws_text_payload

        cfg = RemoteConfig(host="127.0.0.1", port=0, token="kf-tok-123456789", mode="remote")
        srv = create_server(cfg, MockBackend())
        try:
            fake_sock = MagicMock()
            srv.state.register_ws(fake_sock, "198.51.100.33", send_frame=lambda _op, _payload: None)
            with patch.object(srv.state.watcher, "request_keyframe_pulse") as mock_pulse:
                res = _process_ws_text_payload(
                    srv.state,
                    b'{"t":"kf"}',
                    client_ip="198.51.100.33",
                    user_agent="UA",
                    cookie_header="",
                    last_mute_warn=12.5,
                    send_json=lambda _m: None,
                    sock=fake_sock,
                )
                self.assertEqual(res, 12.5)
                mock_pulse.assert_called_once()
            srv.state.unregister_ws(fake_sock)
        finally:
            srv.state.close()
            srv.server_close()

    def test_live_runtime_standby_stop_and_start_cycle(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="stby-tok-1234567",
            backend="mock",
            tls=False,
            enable_mdns=False,
            ephemeral=True,
            qa_enabled=True,
        )
        backend = MockBackend()
        backend.start()
        srv = create_server(cfg, backend)
        thread = start_http_server(srv)
        port = srv.server_address[1]
        rt = _LiveRuntimeController(
            server=srv,
            config=cfg,
            backend=backend,
            actual_port=port,
            display_ip="127.0.0.1",
            pid=os.getpid(),
            no_firewall_check=True,
        )
        try:
            # Record Q&A item before Standby so we verify post-talk data survives stop/start
            srv.state.submit_qa_question("Will Q&A survive Standby?", client_id="198.51.100.5")

            res_stop = rt.stop_standby()
            self.assertTrue(res_stop["ok"])
            self.assertTrue(res_stop["standby"])
            self.assertTrue(rt.is_standby)
            thread.join(timeout=2.0)

            # State Q&A remains readable during Standby
            snap_stby = rt.server.state.get_admin_snapshot()
            self.assertEqual(snap_stby["qa"]["total"], 1)

            # Resume from Standby cleanly onto a fresh listener
            res_start = rt.start_from_standby()
            self.assertTrue(res_start["ok"])
            self.assertFalse(res_start["standby"])
            self.assertFalse(rt.is_standby)
            new_port = rt.actual_port

            conn = http.client.HTTPConnection("127.0.0.1", new_port, timeout=5)
            conn.request("GET", "/stby-tok-1234567/api/health")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            conn.close()
        finally:
            rt.stop_standby()
            rt.server.state.close()

    def test_remote_tile_encoder_sensitivity_and_monitor_ttl_cache(self) -> None:
        enc = RemoteTileStreamEncoder()
        self.assertLessEqual(enc._pixel_threshold, 6)

        cfg = RemoteConfig(host="127.0.0.1", port=0, token="mon-tok-12345678")
        srv = create_server(cfg, MockBackend())
        try:
            with patch(
                "slider.state.list_available_monitors",
                return_value=[{"id": "auto", "label": "Auto"}],
            ) as mock_list:
                srv.state.list_monitors()
                srv.state.list_monitors()
                self.assertEqual(mock_list.call_count, 1)
                srv.state.set_target_monitor("auto")
                srv.state.list_monitors()
                self.assertEqual(mock_list.call_count, 2)
        finally:
            srv.state.close()
            srv.server_close()


@unittest.skipUnless(_HAS_PYSIDE6, "PySide6 not installed")
class SystemReworkQtCockpitTests(unittest.TestCase):
    def setUp(self) -> None:
        from PySide6 import QtWidgets

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_streamlined_nav_palette_auto_apply_and_standby_ui(self) -> None:
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.palette import CommandPaletteDialog, PaletteAction
        from slider.qt_gui.window import NAV_ITEMS, SliderMainWindow

        cfg = RemoteConfig(
            host="127.0.0.1", port=0, token="qt-rework-123456", ephemeral=True, lock_ip=True
        )
        srv = create_server(cfg, MockBackend())
        standby_flag = [False]
        backend = InProcessBackend(
            srv,
            remote_url="http://127.0.0.1:41458/qt-rework-123456/",
            standby_fns=(
                lambda: (standby_flag.__setitem__(0, True), {"ok": True, "standby": True})[1],
                lambda: (standby_flag.__setitem__(0, False), {"ok": True, "standby": False})[1],
                lambda: standby_flag[0],
            ),
        )
        win = SliderMainWindow(backend, app=self._app)  # type: ignore[arg-type]
        try:
            # 4 default tabs + 1 Dev-only tab (Logs & Telemetry moved inside Dev Mode; CLI Runner & Completions removed)
            self.assertEqual(
                [k for k, _l, _i in NAV_ITEMS], ["home", "room", "clients", "config", "dev"]
            )
            self.assertFalse(win.nav_rail._buttons["dev"].isVisible())
            self.assertEqual(win.page_dev.tabs.count(), 4)
            self.assertEqual(win.page_reports.tabs.count(), 4)

            # Home has animated segmented controls for Mode & Room Access and larger vertical-rail QR
            self.assertEqual(win.page_home.room_mode_seg.current_key(), "single")
            self.assertGreaterEqual(win.page_home._qr_px, 224)

            # Settings always auto-applies & auto-saves (no redundant Auto-Apply checkbox)
            self.assertTrue(win._prefs.auto_apply_settings)
            self.assertFalse(hasattr(win.page_config, "auto_apply_chk"))

            # VS Code Command Palette docks cleanly at top of parent, renders custom delegate & handles keys
            from PySide6 import QtCore, QtGui

            executed: list[str] = []
            pal = CommandPaletteDialog(
                [
                    PaletteAction(
                        "Go to Home & QR", "Navigate", "Ctrl+1", lambda: executed.append("home")
                    ),
                    PaletteAction(
                        "Increase Font", "Appearance", "Ctrl++", lambda: executed.append("font")
                    ),
                    PaletteAction(
                        "Switch mode to remote", "Mode", "", lambda: executed.append("remote")
                    ),
                ],
                parent=win,
            )
            pal.show()
            self._app.processEvents()  # type: ignore[attr-defined]
            self.assertFalse(pal.grab().isNull())
            self.assertEqual(pal.list_widget.count(), 3)
            pal.keyPressEvent(
                QtGui.QKeyEvent(
                    QtCore.QEvent.Type.KeyPress,
                    QtCore.Qt.Key.Key_Down,
                    QtCore.Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertEqual(pal.list_widget.currentRow(), 1)
            pal.query_edit.setText("> remote")
            self.assertEqual(pal.list_widget.count(), 1)
            pal._execute_current()
            self.assertEqual(executed, ["remote"])
            pal.close()

            # Home quick controls, layout reflow, custom PIN, and painted widgets
            win.show()
            self._app.processEvents()  # type: ignore[attr-defined]
            win.page_home.set_layout_mode("compact")
            win.page_home.set_layout_mode("tiled")
            win.page_home.set_layout_mode("wide")
            self.assertFalse(win.grab().isNull())

            # Settings live hot-reload triggers automatically on checkbox/segmented edits
            win.navigate_to("config")
            win.page_config.qa_chk.setChecked(True)
            self.assertTrue(srv.state.qa.enabled)

            # Standby state reflects cleanly in header status badge + amber status dot + Start Server button (no duplicate Home banner)
            standby_flag[0] = True
            win.refresh_now()
            self.assertEqual(win.hdr_status.text(), "Standby")
            self.assertTrue(win.hdr_status.isVisible())
            self.assertEqual(win.status_dot._state, "standby")
            self.assertEqual(win.stop_btn.objectName(), "PrimaryBtn")
            self.assertFalse(hasattr(win.page_home, "standby_banner"))

            # Verify new Qt polish widgets: TogglePillButton, Stage SegmentedControl, single Rehearsal toggle,
            # single Clients Mute All toggle, and Settings dropdown combos (no wrapped 2x2 segments)
            from slider.qt_gui.widgets import StyledComboBox, TogglePillButton

            self.assertIsInstance(win.page_home.quick_tls_chk, TogglePillButton)
            self.assertIsInstance(win.page_home.quick_mdns_chk, TogglePillButton)
            self.assertFalse(hasattr(win.page_room, "slide_spin"))
            self.assertFalse(hasattr(win.page_room, "jump_btn"))
            self.assertFalse(hasattr(win.page_room, "rehearsal_toggle_btn"))
            self.assertEqual(win.page_room.play_btn.text(), "Play")
            self.assertEqual(win.page_clients.mute_all_btn.text(), "Mute All")
            self.assertIsInstance(win.page_config.join_policy_combo, StyledComboBox)
            self.assertIsInstance(win.page_config.log_level_combo, StyledComboBox)
            self.assertFalse(win.grab().isNull())

            # Context-aware Quit dialog in Standby asks "Quit Slider?" instead of "Stop Slider Server?"
            captured_dialogs: list[tuple[str, str]] = []
            with patch(
                "slider.qt_gui.window.confirm_danger",
                side_effect=lambda _p, title, _msg, confirm_label="": (
                    captured_dialogs.append((title, confirm_label)) or False
                ),
            ):
                win.request_stop_and_quit()
            self.assertEqual(captured_dialogs, [("Quit Slider?", "Quit")])
        finally:
            win.detach_and_close()
            srv.state.close()
            srv.server_close()

    def test_overlay_auto_recovery_paint_block_stroke_delete_preview_quality_and_ping_rate_limit(
        self,
    ) -> None:
        import time

        from slider.overlay import ScreenOverlayController
        from slider.server import create_server

        # 1. ScreenOverlayController bounded auto-recovery

        ctrl = ScreenOverlayController(enabled=True)
        ctrl._failed = True
        ctrl._available = True
        ctrl._retry_count = 1
        ctrl._last_failure_at = time.monotonic()
        self.assertTrue(ctrl._can_retry_locked())
        ctrl._retry_count = ctrl._max_retries
        self.assertFalse(ctrl._can_retry_locked())
        ctrl._last_failure_at = time.monotonic() - (ctrl._retry_cooldown_s + 1.0)
        self.assertTrue(ctrl._can_retry_locked())

        # 2. Backend endpoints: paint-block, delete-stroke, preview-quality, host_health, /api/ping 429
        cfg = RemoteConfig(
            mode="presentation",
            backend="mock",
            host="127.0.0.1",
            port=0,
            token="polish_tok_1234",
            lock_ip=False,
            admin_mode="first",
            enable_overlay=False,
            enable_preview=False,
            use_trust_store=False,
        )
        srv = create_server(cfg, MockBackend())
        try:
            state = srv.state
            state.authorize(cfg.token, "127.0.0.1")
            state.authorize(cfg.token, "198.51.100.10")  # Admin (first non-loopback)
            state.authorize(cfg.token, "198.51.100.77")  # Guest presenter
            state.set_client_paint_enabled(True)

            # Begin stroke as remote client -> active_drawer tracked -> delete stroke -> block paint
            snap = state.handle_annotation_action(
                {
                    "op": "begin",
                    "id": "st_demo_1",
                    "slide_key": "0:1",
                    "tool": "pen",
                    "color": "#ef4444",
                    "width": 0.006,
                    "points": [[0.2, 0.3], [0.4, 0.5]],
                },
                client_ip="198.51.100.77",
            )
            self.assertEqual(len(snap["strokes"]), 1)
            self.assertEqual(snap["active_drawer"]["client_id"], "198.51.100.77")
            self.assertTrue(snap["active_drawer"]["client_name"])
            self.assertTrue(state.delete_annotation_stroke("st_demo_1", slide_key="0:1"))
            self.assertEqual(len(state.annotations.snapshot("0:1")["strokes"]), 0)

            self.assertTrue(state.set_client_paint_blocked("198.51.100.77", True))
            with self.assertRaises(PermissionError):
                state.handle_annotation_action(
                    {
                        "op": "begin",
                        "id": "st_blocked",
                        "slide_key": "0:1",
                        "tool": "pen",
                        "points": [[0.1, 0.1]],
                    },
                    client_ip="198.51.100.77",
                )

            # Smart Auto + manual preview quality + host health telemetry
            pq = state.set_preview_quality(mode="manual", quality=90)
            self.assertEqual(pq["auto"], False)
            self.assertEqual(pq["quality"], 90)
            self.assertEqual(state.effective_preview_params(congested=False, motion=False)[0], 90)
            pq_auto = state.set_preview_quality(mode="auto")
            self.assertEqual(pq_auto["auto"], True)
            adm_snap = state.get_admin_snapshot()
            self.assertIn("preview_quality", adm_snap)
            self.assertIn("host_health", adm_snap)

            # /api/ping per-IP rate limit blocks burst abuse
            allowed_count = sum(1 for _ in range(15) if state.allow_ping_probe("198.51.100.77")[0])
            self.assertEqual(allowed_count, 10)
        finally:
            srv.state.close()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
