"""Unit tests for session_file, detached background launcher, and CLI control commands."""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.backends.mock import MockBackend
from phone_slider.config import RemoteConfig
from phone_slider.ctl import (
    ControlError,
    HttpDaemonSource,
    LoopbackControlClient,
    build_daemon_child_argv,
    ctl_main,
    launch_background_server,
    read_active_session,
)
from phone_slider.server import PhoneSliderHTTPServer
from phone_slider.session_file import (
    LocalSessionInfo,
    default_state_dir,
    is_pid_alive,
    read_session_file,
    remove_session_if_pid,
    resolve_loopback_connect_host,
    terminate_pid,
    write_session_file,
)
from phone_slider.state import ServerState


def _make_sample_session(
    *, port: int = 41458, pid: int | None = None, is_tls: bool = False
) -> LocalSessionInfo:
    return LocalSessionInfo(
        pid=os.getpid() if pid is None else pid,
        host="0.0.0.0",
        port=port,
        connect_host="127.0.0.1",
        is_tls=is_tls,
        tls_sha256="",
        token="testtoken123456",
        ctl_secret="ctlsecret123456",
        invite_url=f"{'https' if is_tls else 'http'}://127.0.0.1:{port}/testtoken123456/",
        profile="presentation",
        admin_mode="password",
        started_at=1700000000.0,
        hotspot={"ssid": "SliderHotspot", "ap_ip": "10.42.0.1"},
    )


class SessionFileTests(unittest.TestCase):
    def test_state_dir_and_loopback_host_resolution(self) -> None:
        with patch.dict(os.environ, {"PHONE_SLIDER_STATE_DIR": "/tmp/ps_custom_state"}):
            self.assertEqual(default_state_dir(), Path("/tmp/ps_custom_state"))
        self.assertEqual(resolve_loopback_connect_host("0.0.0.0"), "127.0.0.1")
        self.assertEqual(resolve_loopback_connect_host("*"), "127.0.0.1")
        self.assertEqual(resolve_loopback_connect_host("::"), "::1")
        self.assertEqual(resolve_loopback_connect_host("192.168.1.9"), "192.168.1.9")

    def test_write_read_permissions_and_pid_conditional_remove(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess_path = Path(tmp) / "sub" / "session.json"
            info = _make_sample_session(port=45000, pid=12345)
            written = write_session_file(info, path=sess_path)
            self.assertEqual(written, sess_path)
            if sys.platform != "win32":
                mode = stat.S_IMODE(sess_path.stat().st_mode)
                self.assertEqual(mode, 0o600)

            loaded = read_session_file(path=sess_path)
            self.assertEqual(loaded, info)

            # Different PID must NOT delete another server's session file
            remove_session_if_pid(99999, path=sess_path)
            self.assertTrue(sess_path.exists())

            remove_session_if_pid(12345, path=sess_path)
            self.assertFalse(sess_path.exists())

    def test_is_pid_alive_posix_and_mocked_win32(self) -> None:
        # Native OS check (POSIX os.kill on Unix; OpenProcess/GetExitCodeProcess on Windows)
        self.assertTrue(is_pid_alive(os.getpid()))
        self.assertFalse(is_pid_alive(-1))

        # Test POSIX branch via mocked os.kill so Windows never executes CTRL_C_EVENT (signal 0)
        with patch("phone_slider.session_file.os.kill", return_value=None) as mk_kill:
            self.assertTrue(is_pid_alive(4242, platform="linux"))
            mk_kill.assert_called_once_with(4242, 0)
        with patch("phone_slider.session_file.os.kill", side_effect=ProcessLookupError):
            self.assertFalse(is_pid_alive(99999999, platform="linux"))
        with patch("phone_slider.session_file.os.kill", side_effect=PermissionError):
            self.assertTrue(is_pid_alive(1, platform="linux"))

        import ctypes

        fake_kernel32 = MagicMock()
        fake_kernel32.OpenProcess.return_value = 42

        def _exit_active(_handle: object, ptr: object) -> int:
            # ctypes.byref writes into underlying DWORD; cast to verify still_active=259
            obj = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32))
            obj[0] = 259
            return 1

        fake_kernel32.GetExitCodeProcess.side_effect = _exit_active
        fake_wintypes = types.SimpleNamespace(
            DWORD=ctypes.c_uint32,
            BOOL=ctypes.c_int,
            HANDLE=ctypes.c_void_p,
            UINT=ctypes.c_uint,
        )
        with (
            patch.object(ctypes, "WinDLL", create=True, return_value=fake_kernel32),
            patch.dict(sys.modules, {"ctypes.wintypes": fake_wintypes}),
        ):
            self.assertTrue(is_pid_alive(4444, platform="win32"))

        fake_kernel32.TerminateProcess.return_value = 1
        with (
            patch("phone_slider.session_file.sys.platform", "win32"),
            patch.object(ctypes, "WinDLL", create=True, return_value=fake_kernel32),
            patch.dict(sys.modules, {"ctypes.wintypes": fake_wintypes}),
        ):
            self.assertTrue(terminate_pid(4444))
            fake_kernel32.TerminateProcess.assert_called_once_with(42, 0)


class CtlUnitAndServerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.session_path = Path(self.tmp.name) / "session.json"
        self.cfg = RemoteConfig(
            profile="presentation",
            host="127.0.0.1",
            port=0,
            lock_ip=True,
            token="testtoken123456",
            admin_mode="password",
            admin_password="super-secret-password",
        )
        self.shutdown_called = threading.Event()
        self.state = ServerState(
            self.cfg,
            MockBackend(),
            ctl_secret="ctlsecret123456",
            on_shutdown_requested=self.shutdown_called.set,
        )
        self.server = PhoneSliderHTTPServer(("127.0.0.1", 0), self.state)
        self.port = int(self.server.server_address[1])
        self.state.invite_url = f"http://127.0.0.1:{self.port}/{self.cfg.token}/"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.session = LocalSessionInfo(
            pid=os.getpid(),
            host="127.0.0.1",
            port=self.port,
            connect_host="127.0.0.1",
            is_tls=False,
            tls_sha256="",
            token=self.cfg.token,
            ctl_secret="ctlsecret123456",
            invite_url=self.state.invite_url,
            profile="presentation",
            admin_mode="password",
            started_at=1700000000.0,
        )
        write_session_file(self.session, path=self.session_path)

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)
        self.state.close()
        self.tmp.cleanup()

    def test_build_daemon_child_argv_python_and_frozen(self) -> None:
        py_argv = build_daemon_child_argv(
            ["--profile", "media", "-d", "--tui", "--no-qr"],
            executable="/usr/bin/python3",
            frozen=False,
        )
        self.assertEqual(
            py_argv,
            [
                "/usr/bin/python3",
                "-m",
                "phone_slider",
                "--profile",
                "media",
                "--no-qr",
                "--plain",
                "--_daemon-child",
            ],
        )

        exe_argv = build_daemon_child_argv(
            ["--background", "--port", "8080"],
            executable="C:\\phone-slider.exe",
            frozen=True,
        )
        self.assertEqual(
            exe_argv,
            ["C:\\phone-slider.exe", "--port", "8080", "--plain", "--_daemon-child"],
        )

    def test_read_active_session_missing_and_stale_cleanup(self) -> None:
        missing = Path(self.tmp.name) / "absent.json"
        with self.assertRaises(ControlError):
            read_active_session(session_path=missing)

        stale = _make_sample_session(pid=99999998)
        write_session_file(stale, path=missing)
        with (
            patch("phone_slider.ctl.is_pid_alive", return_value=False),
            self.assertRaises(ControlError) as ctx,
        ):
            read_active_session(session_path=missing)
        self.assertIn("stale", str(ctx.exception))
        self.assertFalse(missing.exists())

    def test_loopback_client_auth_preserves_ip_lock_and_rejects_bad_secret(self) -> None:
        client = LoopbackControlClient(self.session)
        snap = client.get_state()
        self.assertEqual(snap["profile"], "presentation")
        # Loopback control must NOT consume the first-device IP lock
        self.assertIsNone(self.state.authorized_ip)

        self.assertEqual(client.set_profile("touchpad"), "remote")
        self.assertEqual(client.set_join_policy("muted"), "muted")
        self.assertIn("muted", client.set_client_muted("192.0.2.5", True))
        self.assertIn("unmuted", client.set_client_muted("all", False))
        self.assertIn("banned", client.set_client_banned("192.0.2.5", True))
        self.assertIsNone(client.release_ip_lock())
        invite = client.get_invite()
        self.assertIn("url", invite)
        logs, _ = client.get_logs()
        self.assertIsInstance(logs, list)
        self.assertGreaterEqual(client.clear_logs(), 0)
        # IP lock must still remain unconsumed after all RPC calls
        self.assertIsNone(self.state.authorized_ip)

        # Wrong ctl secret in password admin mode must be rejected (403 -> ControlError)
        bad_sess = LocalSessionInfo(**{**self.session.to_dict(), "ctl_secret": "wrong-secret"})
        with self.assertRaises(ControlError):
            LoopbackControlClient(bad_sess).get_state()

    def test_loopback_tls_pinning_match_and_mismatch(self) -> None:
        der = b"fake-certificate-der-bytes"
        digest = hashlib.sha256(der).hexdigest().upper()
        fp = ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))

        fake_conn = MagicMock()
        fake_conn.sock.getpeercert.return_value = der

        tls_sess = LocalSessionInfo(**{**self.session.to_dict(), "is_tls": True, "tls_sha256": fp})
        with patch("phone_slider.ctl.http.client.HTTPSConnection", return_value=fake_conn):
            conn = LoopbackControlClient(tls_sess)._open_connection()
            self.assertIs(conn, fake_conn)

        bad_sess = LocalSessionInfo(
            **{**self.session.to_dict(), "is_tls": True, "tls_sha256": "00:" * 31 + "00"}
        )
        with (
            patch("phone_slider.ctl.http.client.HTTPSConnection", return_value=fake_conn),
            self.assertRaises(ControlError) as ctx,
        ):
            LoopbackControlClient(bad_sess)._open_connection()
        self.assertIn("fingerprint mismatch", str(ctx.exception))

    def test_ctl_main_subcommands_and_stop(self) -> None:
        cases = [
            (["status"], "IP Lock=Waiting"),
            (["status", "--json"], '"profile": "presentation"'),
            (["qr"], "Remote URL:"),
            (["logs", "--tail", "10"], ""),
            (["clients", "--json"], "["),
            (["profile", "media"], "Profile switched to 'media'"),
            (["policy", "muted"], "Join policy set to 'muted'"),
            (["mute", "all"], "All clients muted"),
            (["unmute", "all"], "All clients unmuted"),
            (["ban", "192.0.2.99"], "192.0.2.99 banned"),
            (["unban", "192.0.2.99"], "192.0.2.99 unbanned"),
            (["unlock"], "Released IP lock"),
        ]
        for argv, expected in cases:
            out = io.StringIO()
            err = io.StringIO()
            rc = ctl_main(argv, session_path=self.session_path, out=out, err=err)
            self.assertEqual(rc, 0, f"{argv} failed with stderr: {err.getvalue()}")
            if expected:
                self.assertIn(expected, out.getvalue())

        # Verify stop triggers graceful shutdown and cleans up session.json safely (fake PID alive once)
        fake_pid = 551122
        stop_sess = LocalSessionInfo(**{**self.session.to_dict(), "pid": fake_pid})
        write_session_file(stop_sess, path=self.session_path)
        alive_checks = iter([True, True, False])
        out = io.StringIO()
        err = io.StringIO()
        with (
            patch("phone_slider.ctl.is_pid_alive", side_effect=lambda _pid: next(alive_checks, False)),
            patch("phone_slider.ctl.terminate_pid") as mock_term,
        ):
            rc = ctl_main(["stop"], session_path=self.session_path, out=out, err=err)
        self.assertEqual(rc, 0, err.getvalue())
        self.assertTrue(self.shutdown_called.is_set())
        self.assertFalse(self.session_path.exists())
        mock_term.assert_not_called()

    def test_http_daemon_source_adapter(self) -> None:
        src = HttpDaemonSource(LoopbackControlClient(self.session))
        self.assertTrue(src.supports_detach)
        self.assertTrue(src.remote_url.startswith("http://127.0.0.1:"))
        self.assertTrue(src.admin_url.endswith("/admin"))
        self.assertEqual(src.set_profile("navigation"), "navigation")
        snap = src.get_snapshot()
        self.assertEqual(snap["profile"], "navigation")
        src.request_shutdown()
        self.assertTrue(self.shutdown_called.wait(timeout=1.0))

    def test_launch_background_server_success_and_error_paths(self) -> None:
        log_path = Path(self.tmp.name) / "daemon.log"
        sess_path = Path(self.tmp.name) / "daemon_session.json"

        fake_proc = MagicMock()
        fake_proc.pid = 778899
        fake_proc.poll.return_value = None

        def _fake_popen(*_args: object, **_kwargs: object) -> MagicMock:
            write_session_file(
                _make_sample_session(port=41459, pid=fake_proc.pid),
                path=sess_path,
            )
            return fake_proc

        out = io.StringIO()
        with patch("phone_slider.ctl.subprocess.Popen", side_effect=_fake_popen):
            rc = launch_background_server(
                ["--profile", "presentation"],
                session_path=sess_path,
                log_path=log_path,
                no_qr=True,
                out=out,
            )
        self.assertEqual(rc, 0)
        self.assertIn("Phone Slider running in background", out.getvalue())

        # Attempting to launch a second instance while PID is alive fails cleanly
        err = io.StringIO()
        with (
            patch("phone_slider.ctl.is_pid_alive", return_value=True),
            patch.object(sys, "stderr", err),
        ):
            rc_dup = launch_background_server(
                [],
                session_path=sess_path,
                log_path=log_path,
                out=io.StringIO(),
            )
        self.assertEqual(rc_dup, 1)
        self.assertIn("already running", err.getvalue())

        # Exited child prints log tail and non-zero exit
        sess_path.unlink()
        dead_proc = MagicMock()
        dead_proc.pid = 778900
        dead_proc.poll.return_value = 3

        def _dead_popen(*_args: object, **kwargs: object) -> MagicMock:
            fp = kwargs.get("stdout")
            if fp is not None and hasattr(fp, "write"):
                fp.write("Address already in use\n")
                fp.flush()
            return dead_proc

        err2 = io.StringIO()
        with (
            patch("phone_slider.ctl.subprocess.Popen", side_effect=_dead_popen),
            patch.object(sys, "stderr", err2),
        ):
            rc_fail = launch_background_server(
                [],
                session_path=sess_path,
                log_path=log_path,
                wait_timeout_s=0.5,
                out=io.StringIO(),
            )
        self.assertEqual(rc_fail, 3)
        self.assertIn("Address already in use", err2.getvalue())


if __name__ == "__main__":
    unittest.main()
