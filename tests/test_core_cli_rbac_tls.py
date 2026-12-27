"""Unit and integration tests for client naming, device classification, host RBAC, muted Q&A/reactions,
Linux desktop launch detection, CLI validation/subcommands, persistent Local CA TLS, and media sync.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.backends.mock import MockBackend
from slider.cli import main as cli_main
from slider.cli_args import build_parser
from slider.cli_completions import install_completion
from slider.client_info import ClientResolver, classify_device_type, generate_display_name
from slider.config import RemoteConfig, build_config
from slider.ctl import LoopbackControlClient, build_daemon_child_argv
from slider.launch_mode import detect_launch_mode
from slider.server import create_server
from slider.session_file import LocalSessionInfo
from slider.tls import inspect_pem_certificate, prepare_tls_config


def _start_srv(cfg: RemoteConfig) -> tuple[object, threading.Thread, int]:
    backend = MockBackend()
    srv = create_server(cfg, backend)
    t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    t.start()
    return srv, t, int(srv.server_address[1])


def _stop_srv(srv: object, t: threading.Thread) -> None:
    srv.state.close()  # type: ignore[attr-defined]
    srv.shutdown()  # type: ignore[attr-defined]
    srv.server_close()  # type: ignore[attr-defined]
    t.join(timeout=2.0)


class CoreCliRbacTlsTests(unittest.TestCase):
    def test_short_unique_client_names_and_device_type_classification(self) -> None:
        # Sequential names from default pool must all be distinct single-word animals (not 16 Foxes)
        first_16 = [generate_display_name(i) for i in range(1, 17)]
        self.assertEqual(len(set(first_16)), 16)
        self.assertTrue(all("-" not in n and len(n) <= 8 for n in first_16))

        # ClientResolver assigns unique short names per IP (and "Host" for loopback)
        resolver = ClientResolver(enable_dns=False, mac_lookup=lambda _ip: None)
        self.assertEqual(resolver.get_display_name("127.0.0.1"), "Host")
        assigned = [resolver.get_display_name(f"198.51.100.{i}") for i in range(1, 20)]
        self.assertEqual(len(set(assigned)), 19)

        # Device type detection covers mobile, tablet, laptop, desktop
        self.assertEqual(
            classify_device_type(
                "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"
            ),
            "mobile",
        )
        self.assertEqual(
            classify_device_type(
                "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Safari/604.1"
            ),
            "tablet",
        )
        self.assertEqual(
            classify_device_type(
                "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Mobile Safari/537.36"
            ),
            "mobile",
        )
        self.assertEqual(
            classify_device_type(
                "Mozilla/5.0 (Linux; Android 14; Tab S9) AppleWebKit/537.36 Safari/537.36"
            ),
            "tablet",
        )
        self.assertEqual(
            classify_device_type(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 Safari/605.1.15"
            ),
            "laptop",
        )
        self.assertEqual(
            classify_device_type(
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
            ),
            "desktop",
        )

    def test_host_can_mute_kick_ban_and_demote_active_admin(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="rbac-tok-12345",
            lock_ip=False,
            admin_mode="first",
            tls=False,
            ephemeral=True,
        )
        srv, t, _port = _start_srv(cfg)
        try:
            state = srv.state  # type: ignore[attr-defined]
            admin_ip = "198.51.100.10"
            self.assertTrue(state.authorize(cfg.token, admin_ip))
            self.assertEqual(state.admin_policy.get_admin_ip(), admin_ip)

            # Remote admin caller cannot mute/kick/ban itself
            with self.assertRaises(ValueError):
                state.set_client_muted(admin_ip, True, caller_is_host=False)
            with self.assertRaises(ValueError):
                state.kick_client(admin_ip, caller_is_host=False)
            with self.assertRaises(ValueError):
                state.set_client_banned(admin_ip, True, caller_is_host=False)

            # Host CAN mute active Admin and snapshot reports muted=True
            state.set_client_muted(admin_ip, True, caller_is_host=True)
            self.assertTrue(state.is_client_muted(admin_ip))
            snap = state.get_admin_snapshot()
            adm_entry = next(c for c in snap["clients"] if c["ip"] == admin_ip)
            self.assertTrue(adm_entry["muted"])
            state.set_client_muted(admin_ip, False, caller_is_host=True)

            # Host CAN demote active Admin (releases admin claim)
            state.set_client_role(admin_ip, "viewer", caller_is_host=True)
            self.assertIsNone(state.admin_policy.get_admin_ip())

            # Re-claim admin and verify Host CAN kick & ban active Admin (releasing claim)
            state.authorize(cfg.token, admin_ip)
            self.assertEqual(state.admin_policy.get_admin_ip(), admin_ip)
            state.kick_client(admin_ip, caller_is_host=True)
            self.assertIsNone(state.admin_policy.get_admin_ip())

            state.authorize(cfg.token, admin_ip)
            state.set_client_banned(admin_ip, True, caller_is_host=True)
            self.assertIsNone(state.admin_policy.get_admin_ip())
        finally:
            _stop_srv(srv, t)

    def test_explicitly_muted_client_blocked_from_qa_and_reactions_while_viewer_allowed(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="mute-qa-tok-99",
            lock_ip=False,
            admin_mode="password",
            admin_password="secret",
            qa_enabled=True,
            tls=False,
            ephemeral=True,
        )
        srv, t, port = _start_srv(cfg)
        try:
            state = srv.state  # type: ignore[attr-defined]
            state.set_reactions_enabled(True)

            # Assign 127.0.0.1 is host; simulate remote viewer vs muted client via client_access directly
            viewer_ip = "198.51.100.20"
            muted_ip = "198.51.100.21"
            state.authorize(cfg.token, viewer_ip)
            state.authorize(cfg.token, muted_ip)
            state.set_client_role(viewer_ip, "viewer", caller_is_host=True)
            state.set_client_muted(muted_ip, True, caller_is_host=True)

            # Viewer is NOT explicitly muted (can use Q&A and reactions)
            self.assertTrue(state.is_client_muted(viewer_ip))
            self.assertFalse(state.is_client_explicitly_muted(viewer_ip))

            # Explicitly muted client IS blocked from Q&A and reactions
            self.assertTrue(state.is_client_explicitly_muted(muted_ip))

            # Exercise HTTP POST /api/qa/submit and /api/reactions with explicit mute on client IP
            with patch.object(state, "is_client_explicitly_muted", return_value=True):
                for path, payload in (
                    (f"/{cfg.token}/api/qa/submit", {"text": "Muted question?"}),
                    (f"/{cfg.token}/api/reactions", {"kind": "thumbs_up"}),
                ):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
                    try:
                        conn.request(
                            "POST",
                            path,
                            body=json.dumps(payload),
                            headers={"Content-Type": "application/json", "Connection": "close"},
                        )
                        r = conn.getresponse()
                        r.read()
                        self.assertEqual(r.status, 423)
                    finally:
                        conn.close()
        finally:
            _stop_srv(srv, t)

    def test_linux_frozen_file_manager_launch_opens_gui_despite_piped_stdout(self) -> None:
        parser = build_parser()
        args = parser.parse_args([])
        fake_pipe = io.StringIO()
        # Launched from Thunar/desktop: frozen=True, no controlling tty, stdout redirected to session log pipe
        mode_desktop = detect_launch_mode(
            args,
            has_display=True,
            has_pyside6=True,
            is_tty=False,
            platform="linux",
            frozen=True,
            stdin_stream=fake_pipe,
            stdout_stream=fake_pipe,
            has_ctty=False,
        )
        self.assertEqual(mode_desktop, "gui")

        # Launched from Thunar inside a TTY-started Wayland session (Hyprland/Sway from tty1):
        # has_ctty=True, stdout piped to journald, but NOT in a foreground TTY pgrp -> opens GUI!
        mode_tty_wm = detect_launch_mode(
            args,
            has_display=True,
            has_pyside6=True,
            is_tty=False,
            platform="linux",
            frozen=True,
            stdin_stream=fake_pipe,
            stdout_stream=fake_pipe,
            has_ctty=True,
            fg_tty=False,
        )
        self.assertEqual(mode_tty_wm, "gui")

        # Launched from terminal pipeline (`slider | tee log.txt`): has_ctty=True & fg_tty=True -> stays CLI plain
        mode_pipe = detect_launch_mode(
            args,
            has_display=True,
            has_pyside6=True,
            is_tty=False,
            platform="linux",
            frozen=True,
            stdin_stream=fake_pipe,
            stdout_stream=fake_pipe,
            has_ctty=True,
            fg_tty=True,
        )
        self.assertEqual(mode_pipe, "plain")

    def test_cli_rejects_standalone_json_and_supports_config_show_and_completions_install(
        self,
    ) -> None:
        # `slider --json` without `--doctor` must exit with argparse error (code 2), NOT start server
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf), self.assertRaises(SystemExit) as cm:
            cli_main(["--json"])
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("--doctor", err_buf.getvalue())

        # `slider config show --json` prints valid redacted config JSON
        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf):
            rc = cli_main(["config", "show", "--json"])
        self.assertEqual(rc, 0)
        cfg_json = json.loads(out_buf.getvalue())
        self.assertEqual(cfg_json["mode"], "presentation")
        self.assertTrue(cfg_json["tls"])
        self.assertNotIn("token", cfg_json)

        # `slider config list` works as alias and prints TOML-like text
        out_toml = io.StringIO()
        with contextlib.redirect_stdout(out_toml):
            rc2 = cli_main(["config", "list"])
        self.assertEqual(rc2, 0)
        self.assertIn('mode = "presentation"', out_toml.getvalue())

        # `install_completion` writes completion scripts cleanly into user home
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for shell_name in ("bash", "zsh", "fish", "powershell"):
                sh, dest, hint = install_completion(shell_name, home=home)
                self.assertEqual(sh, shell_name)
                self.assertTrue(dest.is_file())
                self.assertTrue(bool(hint))
                self.assertIn("slider", dest.read_text(encoding="utf-8"))

    def test_persistent_local_ca_tls_reuse_inspect_and_ca_download_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tls_dir = Path(tmp) / "tls"
            c1 = prepare_tls_config(tls_enabled=True, lan_ip="127.0.0.1", tls_dir=tls_dir)
            assert c1 is not None
            self.assertTrue(c1.is_local_ca)
            self.assertIsNotNone(c1.ca_cert_path)
            assert c1.ca_cert_path is not None
            self.assertTrue(c1.ca_cert_path.is_file())
            self.assertTrue(c1.cert_info.get("ca_available"))
            self.assertIn("sha256", c1.cert_info)
            self.assertTrue(c1.cert_info.get("not_after"))

            # Second invocation reuses the same cached leaf certificate (no re-warning in browsers!)
            c2 = prepare_tls_config(tls_enabled=True, lan_ip="127.0.0.1", tls_dir=tls_dir)
            assert c2 is not None
            self.assertEqual(c1.sha256_fingerprint, c2.sha256_fingerprint)

            info = inspect_pem_certificate(
                c1.cert_path, is_self_signed=True, is_local_ca=True, ca_cert_path=c1.ca_cert_path
            )
            self.assertEqual(info["sha256"], c1.sha256_fingerprint)

            # Verify GET /<token>/api/tls/ca.crt serves the Local CA cert
            cfg = RemoteConfig(
                host="127.0.0.1",
                port=0,
                token="ca-dl-tok-1234",
                lock_ip=False,
                tls=False,
                ephemeral=True,
            )
            srv, t, port = _start_srv(cfg)
            try:
                srv.state.tls_ca_cert_path = c1.ca_cert_path  # type: ignore[attr-defined]
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4.0)
                try:
                    conn.request("GET", f"/{cfg.token}/api/tls/ca.crt")
                    r = conn.getresponse()
                    raw = r.read()
                    self.assertEqual(r.status, 200)
                    self.assertIn(b"BEGIN CERTIFICATE", raw)
                finally:
                    conn.close()
            finally:
                _stop_srv(srv, t)

    def test_gui_background_launches_quiet_daemon_and_attaches_gui(self) -> None:
        fake_sess = LocalSessionInfo(
            pid=12345,
            host="127.0.0.1",
            port=41458,
            connect_host="127.0.0.1",
            is_tls=True,
            tls_sha256="AA:BB",
            token="bg-gui-tok",
            ctl_secret="sec",
            invite_url="https://127.0.0.1:41458/bg-gui-tok/",
            mode="presentation",
            admin_mode="first",
            started_at=1.0,
        )
        with (
            patch("slider.cli.launch_background_server", return_value=0) as mock_bg,
            patch("slider.cli.read_active_session", return_value=fake_sess),
            patch("slider.cli.run_attached_qt_gui", return_value=True) as mock_attach,
        ):
            rc = cli_main(["--gui", "-d", "--backend", "mock"])
        self.assertEqual(rc, 0)
        mock_bg.assert_called_once()
        self.assertTrue(mock_bg.call_args.kwargs.get("quiet"))
        self.assertTrue(mock_bg.call_args.kwargs.get("no_qr"))
        mock_attach.assert_called_once_with(fake_sess)

        # `--gui` must be stripped from daemon child argv
        child_argv = build_daemon_child_argv(
            ["--gui", "-d", "--mode", "remote"], frozen=True, executable="/bin/slider"
        )
        self.assertNotIn("--gui", child_argv)
        self.assertIn("--_daemon-child", child_argv)

    def test_media_play_pause_sync_and_ctl_rotate_token_sync(self) -> None:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="media-sync-tok",
            mode="media",
            lock_ip=False,
            tls=False,
            ephemeral=True,
        )
        srv, t, port = _start_srv(cfg)
        try:
            state = srv.state  # type: ignore[attr-defined]
            with patch("slider.state.probe_media_playback_state", return_value="unknown"):
                self.assertFalse(state.get_media_playing())
                act = state.get_action("play_pause")
                assert act is not None
                state.trigger_action(act, client_ip="127.0.0.1")
                self.assertTrue(state.get_media_playing())
                state.trigger_action(act, client_ip="127.0.0.1")
                self.assertFalse(state.get_media_playing())

            # Verify LoopbackControlClient.rotate_token updates session.token from new_base_path
            sess = LocalSessionInfo(
                pid=1,
                host="127.0.0.1",
                port=port,
                connect_host="127.0.0.1",
                is_tls=False,
                tls_sha256="",
                token=cfg.token,
                ctl_secret=state.ctl_secret,
                invite_url=f"http://127.0.0.1:{port}/{cfg.token}/",
                mode="media",
                admin_mode="first",
                started_at=1.0,
            )
            client = LoopbackControlClient(sess)
            rot = client.rotate_token(kick_guests=False)
            self.assertNotEqual(client.session.token, "media-sync-tok")
            self.assertEqual(client.session.token, str(rot["new_base_path"]).strip("/"))
            # Subsequent RPC works immediately with rotated token!
            self.assertEqual(client.get_state()["mode"], "media")
        finally:
            _stop_srv(srv, t)

    def test_deprecated_config_keys_warn_without_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "legacy.toml"
            p.write_text(
                'mode = "presentation"\nretention_minutes = 10\nscroll_mode = "regular"\nephemeral = true\nauto_ydotoold = false\n',
                encoding="utf-8",
            )
            cfg = build_config(config_path=p)
            self.assertTrue(cfg.ephemeral)
            self.assertFalse(cfg.auto_start_daemon)


if __name__ == "__main__":
    unittest.main()
