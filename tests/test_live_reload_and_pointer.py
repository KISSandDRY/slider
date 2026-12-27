"""Tests for live hot-reload, DEBUG log capture, IP lock release, abs pointer, shortcuts, pressure, and Qt polish."""

from __future__ import annotations

import argparse
import http.client
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from slider.annotations import sanitize_points
from slider.backends.mock import MockBackend
from slider.cli import _configure_logging, _LiveRuntimeController, _try_attach_to_running_server
from slider.config import (
    DEFAULT_KEYBOARD_SHORTCUTS,
    RemoteConfig,
    build_config,
)
from slider.config_lint import lint_config_file
from slider.log_buffer import LogBufferHandler
from slider.qt_gui.bridge import DaemonBackend, InProcessBackend
from slider.server import create_server
from slider.session_file import LocalSessionInfo
from slider.state import ServerState

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _server_helpers import start_http_server, stop_http_server

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

_HAS_PYSIDE6 = importlib.util.find_spec("PySide6") is not None


def _ensure_qapp() -> object:
    from PySide6 import QtWidgets

    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication([])
    return app


def _make_fake_session() -> LocalSessionInfo:
    return LocalSessionInfo(
        pid=os.getpid(),
        host="127.0.0.1",
        port=41458,
        connect_host="127.0.0.1",
        is_tls=False,
        tls_sha256="",
        token="tok",
        ctl_secret="sec",
        invite_url="http://127.0.0.1:41458/tok/",
        mode="presentation",
        admin_mode="first",
        started_at=0.0,
    )


class LiveReloadAndPointerTests(unittest.TestCase):
    def test_configure_logging_captures_debug_in_buffer_while_console_stays_info(self) -> None:
        buf = LogBufferHandler()
        _configure_logging(level_name="info", verbose=False, log_file=None, log_buffer=buf)
        pkg_logger = logging.getLogger("slider")
        try:
            self.assertEqual(pkg_logger.level, logging.DEBUG)
            self.assertEqual(buf.level, logging.DEBUG)
            root_stream = [
                h
                for h in logging.getLogger().handlers
                if isinstance(h, logging.StreamHandler) and not isinstance(h, LogBufferHandler)
            ]
            self.assertTrue(root_stream)
            self.assertEqual(root_stream[0].level, logging.INFO)

            logging.getLogger("slider.test_debug_capture").debug("hidden-from-stdout-visible-in-web")
            entries, _seq = buf.snapshot(min_level="ALL")
            self.assertTrue(any("hidden-from-stdout-visible-in-web" in e["message"] for e in entries))
        finally:
            buf.close()

    def test_release_ip_lock_disables_lock_so_next_poll_does_not_relock(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="lock-tok", lock_ip=True)
        state = ServerState(cfg, MockBackend())
        try:
            self.assertTrue(state.authorize(cfg.token, "192.168.1.10", user_agent="Phone1"))
            self.assertEqual(state.authorized_ip, "192.168.1.10")

            self.assertFalse(state.authorize(cfg.token, "192.168.1.20", user_agent="Phone2"))

            released = state.release_ip_lock()
            self.assertEqual(released, "192.168.1.10")
            self.assertFalse(state.config.lock_ip)
            self.assertIsNone(state.authorized_ip)

            # Subsequent poll from Phone1 must NOT silently re-lock IP
            self.assertTrue(state.authorize(cfg.token, "192.168.1.10", user_agent="Phone1"))
            self.assertIsNone(state.authorized_ip)
            # Phone2 is now admitted freely
            self.assertTrue(state.authorize(cfg.token, "192.168.1.20", user_agent="Phone2"))

            # Re-enabling IP lock re-locks to the admin (Phone1) and blocks guests
            self.assertTrue(state.set_lock_ip(True))
            self.assertEqual(state.authorized_ip, "192.168.1.10")
            self.assertTrue(state.authorize(cfg.token, "192.168.1.10", user_agent="Phone1"))
            self.assertFalse(state.authorize(cfg.token, "192.168.1.30", user_agent="Phone3"))
        finally:
            state.close()

    def test_single_host_attach_for_tui_and_gui_skips_duplicate_backend(self) -> None:
        fake_session = _make_fake_session()
        args = argparse.Namespace(
            daemon_child=False,
            no_qr=True,
            view="info",
            gui=False,
            host=None,
            port=None,
            random_port=False,
            token=None,
            config=None,
            deck=None,
            tls=False,
            tls_cert=None,
            tls_key=None,
            ephemeral=False,
        )
        with (
            patch("slider.cli._detect_external_running_session", return_value=fake_session),
            patch("slider.cli.run_tui_loop") as mock_tui,
            patch("slider.cli.create_backend") as mock_backend,
        ):
            self.assertTrue(_try_attach_to_running_server(args, "tui"))
            mock_tui.assert_called_once()
            mock_backend.assert_not_called()

        with (
            patch("slider.cli._detect_external_running_session", return_value=fake_session),
            patch("slider.cli.run_attached_qt_gui", return_value=True) as mock_gui,
            patch("slider.cli.create_backend") as mock_backend,
        ):
            self.assertTrue(_try_attach_to_running_server(args, "gui"))
            mock_gui.assert_called_once_with(fake_session)
            mock_backend.assert_not_called()

    def test_absolute_pointer_and_tap_click_http_and_coalescer(self) -> None:
        backend = MockBackend()
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="abs-tok",
            mode="remote",
            pointer_mode=True,
            lock_ip=False,
        )
        srv = create_server(cfg, backend)
        thread = start_http_server(srv)
        try:
            port = srv.server_address[1]
            # Direct coalescer check via state.pointer
            srv.state.pointer.move_abs(0.25, 0.75, bounds=(0, 0, 1920, 1080))
            srv.state.pointer.tap_click(0.5, 0.5, "right", bounds=(0, 0, 1920, 1080))
            self.assertIn((0.25, 0.75), backend.abs_moves)
            self.assertIn((0.5, 0.5), backend.abs_moves)
            self.assertIn("right", backend.mouse_clicks)

            # HTTP /api/mouse/move_abs and /api/mouse/tap_click
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
            try:
                conn.request(
                    "POST",
                    f"/{cfg.token}/api/mouse/move_abs",
                    body=json.dumps({"x": 0.4, "y": 0.6}),
                    headers={"Content-Type": "application/json"},
                )
                r1 = conn.getresponse()
                self.assertEqual(r1.status, 200)
                r1.read()

                conn.request(
                    "POST",
                    f"/{cfg.token}/api/mouse/tap_click",
                    body=json.dumps({"x": 0.8, "y": 0.2, "button": "left"}),
                    headers={"Content-Type": "application/json"},
                )
                r2 = conn.getresponse()
                self.assertEqual(r2.status, 200)
                r2.read()

                # Invalid bool rejected with 400
                conn.request(
                    "POST",
                    f"/{cfg.token}/api/mouse/tap_click",
                    body=json.dumps({"x": True, "y": 0.5}),
                    headers={"Content-Type": "application/json"},
                )
                r3 = conn.getresponse()
                self.assertEqual(r3.status, 400)
                r3.read()
            finally:
                conn.close()
            self.assertTrue(
                any(abs(x - 0.8) < 1e-6 and abs(y - 0.2) < 1e-6 for x, y in backend.abs_moves)
            )
        finally:
            stop_http_server(srv, thread)

    def test_keyboard_shortcuts_config_lint_and_api_exposure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "slider.toml"
            cfg_path.write_text(
                "schema_version = 2\n"
                'mode = "remote"\n'
                "[[keyboard_shortcuts]]\n"
                'label = "Save"\n'
                'keys = ["ctrl", "s"]\n'
                "[[keyboard_shortcuts]]\n"
                'label = "Undo"\n'
                'keys = ["ctrl", "z"]\n',
                encoding="utf-8",
            )
            lint = lint_config_file(cfg_path)
            self.assertTrue(lint.ok, [d.format_line() for d in lint.diagnostics])
            loaded = build_config(config_path=cfg_path)
            self.assertEqual(
                loaded.keyboard_shortcuts,
                ({"label": "Save", "keys": ("ctrl", "s")}, {"label": "Undo", "keys": ("ctrl", "z")}),
            )

        # Default shortcuts exposed on /api/config
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="kbd-tok", mode="remote", lock_ip=False)
        srv = create_server(cfg, MockBackend())
        thread = start_http_server(srv)
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=4.0)
            try:
                conn.request("GET", f"/{cfg.token}/api/config")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(data["keyboard_shortcuts"]), len(DEFAULT_KEYBOARD_SHORTCUTS))
                self.assertEqual(data["keyboard_shortcuts"][0]["keys"], ["ctrl", "c"])
            finally:
                conn.close()
        finally:
            stop_http_server(srv, thread)

    def test_annotations_sanitize_points_preserves_clamped_stylus_pressure(self) -> None:
        pts = sanitize_points([[0.1, 0.2, 0.75], [0.3, 0.4, 9.9], [0.5, 0.6, 0.01], [0.7, 0.8]])
        self.assertEqual(len(pts), 4)
        self.assertEqual(len(pts[0]), 3)
        self.assertAlmostEqual(pts[0][2], 0.75, places=3)
        self.assertAlmostEqual(pts[1][2], 2.0, places=3)
        self.assertAlmostEqual(pts[2][2], 0.15, places=3)
        self.assertEqual(len(pts[3]), 2)

    def test_live_hot_reload_swaps_backend_options_and_rebinds_port_without_restart(self) -> None:
        b1 = MockBackend()
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="reload-tok",
            mode="presentation",
            admin_mode="first",
            lock_ip=False,
            tls=False,
            ephemeral=True,
            enable_mdns=False,
        )
        srv = create_server(cfg, b1)
        thread = start_http_server(srv)
        old_port = srv.server_address[1]
        rt = _LiveRuntimeController(
            server=srv,
            config=cfg,
            backend=b1,
            actual_port=old_port,
            display_ip="127.0.0.1",
            pid=os.getpid(),
        )
        srv.state.on_hot_reload_requested = rt.hot_reload
        try:
            # 1) Swap backend live
            b2 = MockBackend()
            self.assertEqual(srv.state.swap_backend(b2), "mock")
            self.assertIs(srv.state.backend, b2)
            self.assertIs(srv.state.pointer._backend, b2)

            # 2) Live runtime options via /api/admin/config/live (rebind to a new ephemeral port)
            conn = http.client.HTTPConnection("127.0.0.1", old_port, timeout=4.0)
            try:
                conn.request("GET", f"/{cfg.token}/api/config", headers={"Connection": "close"})
                r0 = conn.getresponse()
                r0.read()
                cookie = r0.getheader("Set-Cookie") or ""
            finally:
                conn.close()

            conn1 = http.client.HTTPConnection("127.0.0.1", old_port, timeout=4.0)
            try:
                headers = {"Content-Type": "application/json", "Connection": "close"}
                if cookie:
                    headers["Cookie"] = cookie.split(";", 1)[0]
                conn1.request(
                    "POST",
                    f"/{cfg.token}/api/admin/config/live",
                    body=json.dumps(
                        {
                            "mode": "remote",
                            "title": "Live Reloaded",
                            "join_policy": "viewer",
                            "log_level": "debug",
                            "trace_events": True,
                            "random_port": True,
                        }
                    ),
                    headers=headers,
                )
                r1 = conn1.getresponse()
                self.assertEqual(r1.status, 200)
                payload = json.loads(r1.read().decode("utf-8"))
                self.assertTrue(payload["ok"])
                self.assertTrue(payload["result"]["rebound"])
                self.assertEqual(srv.state.config.mode, "remote")
                self.assertEqual(srv.state.config.title, "Live Reloaded")
                self.assertEqual(srv.state.access.join_policy, "viewer")
            finally:
                conn1.close()

            # Verify new rebound listener responds with the SAME ServerState!
            new_port = rt.actual_port
            self.assertNotEqual(new_port, old_port)
            conn2 = http.client.HTTPConnection("127.0.0.1", new_port, timeout=4.0)
            try:
                conn2.request("GET", f"/{cfg.token}/api/health", headers={"Connection": "close"})
                r2 = conn2.getresponse()
                self.assertEqual(r2.status, 200)
                r2.read()
            finally:
                conn2.close()
        finally:
            logging.getLogger("slider.trace").setLevel(logging.WARNING)
            rt.server.state.close()
            rt.server.shutdown()
            rt.server.server_close()
            thread.join(timeout=2.0)

    @unittest.skipUnless(_HAS_PYSIDE6, "PySide6 not installed")
    def test_qt_spinbox_clean_labels_stateful_ip_lock_and_daemon_lock_key(self) -> None:
        _ensure_qapp()
        from PySide6 import QtWidgets

        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.page_config import ConfigStudioPage
        from slider.qt_gui.page_session import SessionHomePage
        from slider.qt_gui.theme import get_theme
        from slider.qt_gui.widgets import StyledDoubleSpinBox, StyledSpinBox

        # 1) StyledSpinBox & StyledDoubleSpinBox render cleanly offscreen
        s1 = StyledSpinBox()
        s2 = StyledDoubleSpinBox()
        s1.resize(120, 32)
        s2.resize(120, 32)
        self.assertFalse(s1.grab().isNull())
        self.assertFalse(s2.grab().isNull())

        # 2) ConfigStudioPage form labels & checkboxes contain no raw CLI --flag syntax
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="qt-tok", ephemeral=True)
        srv = create_server(cfg, MockBackend())
        try:
            backend = InProcessBackend(srv, remote_url="http://127.0.0.1:41458/qt-tok/")
            tokens = get_theme("dark")
            page_cfg = ConfigStudioPage(
                lambda: backend,
                tokens,
                lambda _m, _t: None,
                lambda: None,
                motion=MotionConfig(reduce_motion=True),
            )
            for lbl in page_cfg.findChildren(QtWidgets.QLabel):
                self.assertNotIn("--", lbl.text(), f"Unexpected CLI flag in label: {lbl.text()!r}")
            for chk in page_cfg.findChildren(QtWidgets.QCheckBox):
                self.assertNotIn("--", chk.text(), f"Unexpected CLI flag in checkbox: {chk.text()!r}")

            # 3) SessionHomePage unlock_btn flips cleanly between Release IP Lock and Enable IP Lock
            class _SyncRunner:
                def submit(self, fn, on_done=None, on_error=None):
                    res = fn()
                    if on_done:
                        on_done(res)

            home = SessionHomePage(
                lambda: backend,
                MotionConfig(reduce_motion=True),
                tokens,
                _SyncRunner(),
                lambda _m, _t: None,
                lambda: None,
                lambda: None,
                lambda: None,
            )
            home.refresh({"lock_ip": True}, {"remote": "http://127.0.0.1:41458/qt-tok/"})
            self.assertEqual(home.room_mode_seg.current_key(), "single")
            self.assertTrue(home._policy_container.isHidden())
            home.refresh({"lock_ip": False}, {"remote": "http://127.0.0.1:41458/qt-tok/"})
            self.assertEqual(home.room_mode_seg.current_key(), "multi")
            self.assertFalse(home._policy_container.isHidden())
        finally:
            srv.state.close()
            srv.server_close()

        # 4) DaemonBackend.set_lock_ip sends {"lock_ip": ...} (regression for fixed "locked" typo)
        fake_client = MagicMock()
        fake_client._request_json.return_value = {"lock_ip": False}
        db = DaemonBackend(_make_fake_session())
        db.client = fake_client
        db.set_lock_ip(False)
        fake_client._request_json.assert_called_with(
            "POST", "api/admin/ip-lock", body={"lock_ip": False}
        )


if __name__ == "__main__":
    unittest.main()
