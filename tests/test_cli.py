"""Tests for CLI argument parsing, diagnostics, and logging."""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.cli import build_parser, main


class CliTests(unittest.TestCase):
    def test_doctor_mode_runs_cleanly(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["--doctor", "--host", "127.0.0.1"])
        self.assertEqual(rc, 0)
        output = buf.getvalue()
        self.assertIn("Diagnostics", output)
        self.assertIn("LAN IP:", output)
        self.assertIn("Auto backend:", output)

    def test_log_file_and_invalid_config_return_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "slider.log"
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc = main(["--config", str(Path(tmp) / "missing.toml"), "--log-file", str(log_path)])
            self.assertEqual(rc, 2)
            self.assertTrue(log_path.exists())
            self.assertIn("Configuration error", log_path.read_text(encoding="utf-8"))

    def test_cli_invalid_tls_pair_returns_code_2(self) -> None:
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = main(["--tls-cert", "/tmp/only-cert.pem"])
        self.assertEqual(rc, 2)
        self.assertIn("tls_cert", err_buf.getvalue())

    def test_cli_main_startup_with_tls_and_password_admin(self) -> None:
        from unittest.mock import MagicMock, patch

        fake_srv = MagicMock()
        fake_srv.server_address = ("127.0.0.1", 41458)
        fake_srv.is_tls = False
        fake_srv.serve_forever.side_effect = KeyboardInterrupt

        fake_tls = MagicMock()
        fake_tls.is_self_signed = True
        fake_tls.sha256_fingerprint = "AA:BB:CC"
        fake_tls.create_ssl_context.return_value = MagicMock()

        out_buf = io.StringIO()
        with (
            patch("slider.cli.create_backend") as mk_backend,
            patch("slider.cli.create_server", return_value=fake_srv),
            patch("slider.cli.prepare_tls_config", return_value=fake_tls),
            contextlib.redirect_stdout(out_buf),
        ):
            mk_backend.return_value.name = "mock"
            rc = main(
                [
                    "--host",
                    "127.0.0.1",
                    "--no-qr",
                    "--no-firewall-check",
                    "--tls",
                    "--admin-password",
                    "cli-pass",
                ]
            )
        self.assertEqual(rc, 0)
        text = out_buf.getvalue()
        self.assertIn("https://127.0.0.1:41458/", text)
        self.assertIn("protected by preset admin password", text)
        self.assertIn("SHA-256 AA:BB:CC", text)
        fake_tls.cleanup.assert_called_once()

    def test_early_firewall_and_startup_logs_captured_in_log_buffer(self) -> None:
        import logging
        from types import SimpleNamespace
        from unittest.mock import patch

        from slider.firewall import FirewallAdvice, FirewallOpenResult
        from slider.server import create_server

        captured_buffers = []

        def _wrapping_create_server(*args: object, **kwargs: object) -> object:
            srv = create_server(*args, **kwargs)  # type: ignore[arg-type]
            captured_buffers.append(srv.state.log_buffer)
            srv.serve_forever = lambda: (_ for _ in ()).throw(KeyboardInterrupt())  # type: ignore[method-assign]
            return srv

        fake_fw = SimpleNamespace(
            detect=lambda: FirewallAdvice(manager="firewalld", state="active", message="msg"),
            open=lambda _adv: FirewallOpenResult(
                opened=False,
                manager="firewalld",
                reason="polkit dismissed",
                fallback_message="sudo firewall-cmd --zone=home --add-port=0/tcp",
            ),
            close=lambda: True,
        )
        out_buf = io.StringIO()
        pkg_logger = logging.getLogger("slider")
        handlers_before = list(pkg_logger.handlers)
        with (
            tempfile.TemporaryDirectory() as tmp_state,
            patch.dict("os.environ", {"SLIDER_STATE_DIR": tmp_state, "SLIDER_LAUNCH_MODE": "plain"}),
            patch("slider.cli.create_server", side_effect=_wrapping_create_server),
            patch("slider.cli.TemporaryFirewallPort", return_value=fake_fw),
            contextlib.redirect_stdout(out_buf),
        ):
            rc = main(["--backend", "mock", "--host", "127.0.0.1", "--port", "0", "--no-qr", "--no-tls"])
        self.assertEqual(rc, 0)
        self.assertEqual(len(captured_buffers), 1)
        entries, _ = captured_buffers[0].snapshot(since=0, min_level="ALL", limit=200)
        joined = "\n".join(str(e["message"]) for e in entries)
        self.assertIn("Detected firewalld", joined)
        self.assertIn("sudo firewall-cmd --zone=home --add-port=0/tcp", joined)
        self.assertIn("Server listening on http://127.0.0.1:", joined)
        self.assertIn("/<token>/", joined)
        fw_entries = [e for e in entries if e.get("logger") == "firewall"]
        self.assertGreaterEqual(len(fw_entries), 3)
        self.assertEqual(len(pkg_logger.handlers), len(handlers_before))

    def test_cli_mode_flag_replaces_profile_flag(self) -> None:
        parser = build_parser()
        parsed_short = parser.parse_args(["-m", "remote"])
        self.assertEqual(parsed_short.mode, "remote")
        parsed_long = parser.parse_args(["--mode", "media"])
        self.assertEqual(parsed_long.mode, "media")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            parser.parse_args(["-p", "remote"])
        self.assertEqual(ctx.exception.code, 2)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx2:
            parser.parse_args(["--profile", "remote"])
        self.assertEqual(ctx2.exception.code, 2)

        parsed_rand = parser.parse_args(["--random-port"])
        self.assertTrue(parsed_rand.random_port)
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc = main(["--port", "8080", "--random-port"])
        self.assertEqual(rc, 2)
        self.assertIn("--random-port", err_buf.getvalue())

    def test_doctor_json_debug_bundle_and_trace_events(self) -> None:
        import json
        import logging
        import threading
        from unittest.mock import patch
        import zipfile

        from slider.backends.mock import MockBackend
        from slider.cli import create_debug_bundle
        from slider.config import RemoteConfig
        from slider.events import EventBus
        from slider.server import create_server
        from slider.session_file import LocalSessionInfo, write_session_file

        # 1) --doctor --json emits valid structured JSON
        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf):
            rc = main(["--doctor", "--json", "--host", "127.0.0.1"])
        self.assertEqual(rc, 0)
        doc = json.loads(out_buf.getvalue())
        self.assertIn("version_full", doc)
        self.assertIn("auto_backend", doc)
        self.assertIn("lan_ip", doc)
        self.assertIn("tray", doc)

        # 2) --trace-events toggles slider.trace logger cleanly
        parser = build_parser()
        self.assertTrue(parser.parse_args(["--trace-events"]).trace_events)
        trace_logger = logging.getLogger("slider.trace")
        records: list[str] = []

        class _CapHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record.getMessage())

        cap = _CapHandler()
        prev_level = trace_logger.level
        trace_logger.addHandler(cap)
        try:
            trace_logger.setLevel(logging.INFO)
            bus = EventBus()
            bus.publish("state", {"mode": "presentation"})
            bus.close()
            self.assertTrue(any("SSE event=state" in r for r in records))
        finally:
            trace_logger.removeHandler(cap)
            trace_logger.setLevel(prev_level)

        # 3) debug-bundle creates sanitized ZIP (both offline via CLI and live with token redaction)
        with tempfile.TemporaryDirectory() as tmp:
            offline_zip = Path(tmp) / "offline.zip"
            out_bundle = io.StringIO()
            with (
                patch.dict("os.environ", {"SLIDER_STATE_DIR": tmp}),
                contextlib.redirect_stdout(out_bundle),
            ):
                rc2 = main(["debug-bundle", "-o", str(offline_zip)])
            self.assertEqual(rc2, 0)
            self.assertTrue(offline_zip.is_file())
            with zipfile.ZipFile(offline_zip, "r") as zf:
                names = set(zf.namelist())
                self.assertTrue({"doctor.json", "server_state.json", "logs.txt"} <= names)
                st = json.loads(zf.read("server_state.json").decode("utf-8"))
                self.assertFalse(st["running"])

            # Live server debug bundle must redact the secret URL token everywhere
            cfg = RemoteConfig(
                host="127.0.0.1",
                port=0,
                token="SuperSecretBundleTok",
                lock_ip=False,
                enable_preview=False,
            )
            srv = create_server(cfg, MockBackend())
            port = srv.server_address[1]
            srv.state.invite_url = f"http://127.0.0.1:{port}/{cfg.token}/"
            t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            t.start()
            try:
                sess_path = Path(tmp) / "session.json"
                write_session_file(
                    LocalSessionInfo(
                        pid=123456,
                        host="127.0.0.1",
                        port=port,
                        connect_host="127.0.0.1",
                        is_tls=False,
                        tls_sha256="",
                        token=cfg.token,
                        ctl_secret=srv.state.ctl_secret,
                        invite_url=srv.state.invite_url,
                        mode="presentation",
                        admin_mode="first",
                        started_at=0.0,
                    ),
                    path=sess_path,
                )
                live_zip = Path(tmp) / "live.zip"
                with patch("slider.ctl.is_pid_alive", return_value=True):
                    bundle_path = create_debug_bundle(live_zip, session_path=sess_path)
                self.assertEqual(bundle_path, live_zip)
                with zipfile.ZipFile(live_zip, "r") as zf:
                    state_txt = zf.read("server_state.json").decode("utf-8")
                    logs_txt = zf.read("logs.txt").decode("utf-8")
                    self.assertNotIn("SuperSecretBundleTok", state_txt)
                    self.assertNotIn("SuperSecretBundleTok", logs_txt)
                    self.assertNotIn(srv.state.ctl_secret, state_txt)
                    parsed = json.loads(state_txt)
                    self.assertTrue(parsed["running"])
                    self.assertIn("/<token>/", parsed["state"]["invite_url"])
            finally:
                srv.shutdown()
                srv.server_close()
                srv.state.close()
                t.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
