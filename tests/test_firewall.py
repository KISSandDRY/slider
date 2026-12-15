"""Tests for cross-distro Linux and Windows firewall detection and temporary port management."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.firewall import TemporaryFirewallPort, detect_firewall_advice


def _make_systemd_runner(active_unit: str | None) -> object:
    def _status_lines(services: list[str]) -> str:
        return "\n".join("active" if s == active_unit else "inactive" for s in services) + "\n"

    return _status_lines


class FirewallTests(unittest.TestCase):
    def test_skipped_on_loopback(self) -> None:
        self.assertIsNone(detect_firewall_advice("127.0.0.1", 41458, platform="linux"))
        self.assertIsNone(detect_firewall_advice("localhost", 41458, platform="win32"))
        self.assertIsNone(detect_firewall_advice("0.0.0.0", 0, platform="linux"))
        self.assertIsNone(detect_firewall_advice("0.0.0.0", 70000, platform="linux"))

    def test_firewalld_active_gives_temp_tip_without_invoking_firewall_cmd(self) -> None:
        invoked: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            invoked.append(cmd)
            if cmd[0].endswith("systemctl"):
                lines = "\n".join("active" if s == "firewalld" else "inactive" for s in cmd[2:])
                return SimpleNamespace(returncode=1, stdout=lines + "\n", stderr="")
            if "GENERAL.CON-UUID" in cmd:
                return SimpleNamespace(returncode=0, stdout="uuid-123\n", stderr="")
            if "connection.zone" in cmd:
                return SimpleNamespace(returncode=0, stdout="home\n", stderr="")
            return SimpleNamespace(returncode=1, stdout="", stderr="")

        advice = detect_firewall_advice(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=fake_run,
            default_iface="wlan0",
        )
        self.assertIsNotNone(advice)
        assert advice is not None
        self.assertEqual(advice.manager, "firewalld")
        self.assertEqual(advice.state, "active")
        self.assertIn("(zone: home)", advice.message)
        self.assertIn("--zone=home --add-port=41458/tcp", advice.message)
        self.assertIn("--zone=home --remove-port=41458/tcp", advice.message)
        self.assertNotIn("--permanent", advice.message)
        self.assertTrue(all("firewall-cmd" not in cmd[0] for cmd in invoked))

    def test_firewalld_without_nm_zone_mentions_zone_flag(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            lines = "\n".join("active" if s == "firewalld" else "inactive" for s in cmd[2:])
            return SimpleNamespace(returncode=1, stdout=lines + "\n", stderr="")

        advice = detect_firewall_advice(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}" if name != "nmcli" else None,
            run=fake_run,
            default_iface="wlan0",
        )
        self.assertIsNotNone(advice)
        assert advice is not None
        self.assertIn("sudo firewall-cmd --add-port=41458/tcp", advice.message)
        self.assertIn("--zone=<zone>", advice.message)

    def test_ufw_active_and_already_allowed_when_root(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            if cmd[0].endswith("systemctl"):
                lines = "\n".join("active" if s == "ufw" else "inactive" for s in cmd[2:])
                return SimpleNamespace(returncode=1, stdout=lines + "\n", stderr="")
            return SimpleNamespace(
                returncode=0,
                stdout="Status: active\n\nTo Action From\n-- ------ ----\n41458/tcp ALLOW Anywhere\n",
                stderr="",
            )

        with patch("phone_slider.firewall.os.geteuid", return_value=0, create=True):
            advice = detect_firewall_advice(
                "0.0.0.0",
                41458,
                platform="linux",
                which=lambda name: f"/usr/bin/{name}",
                run=fake_run,
            )
        self.assertIsNone(advice)

    def test_ufw_active_non_root_gives_temp_tip_without_running_ufw(self) -> None:
        invoked: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            invoked.append(cmd)
            lines = "\n".join("active" if s == "ufw" else "inactive" for s in cmd[2:])
            return SimpleNamespace(returncode=1, stdout=lines + "\n", stderr="")

        with patch("phone_slider.firewall.os.geteuid", return_value=1000, create=True):
            advice = detect_firewall_advice(
                "0.0.0.0",
                41458,
                platform="linux",
                which=lambda name: f"/usr/bin/{name}",
                run=fake_run,
            )
        self.assertIsNotNone(advice)
        assert advice is not None
        self.assertEqual(advice.manager, "ufw")
        self.assertIn("sudo ufw allow 41458/tcp", advice.message)
        self.assertIn("sudo ufw delete allow 41458/tcp", advice.message)
        self.assertTrue(all("ufw" not in cmd[0] for cmd in invoked))

    def test_nftables_and_iptables_detection(self) -> None:
        for svc in ("nftables", "iptables"):

            def fake_run(cmd: list[str], target: str = svc, **kwargs: object) -> SimpleNamespace:
                lines = "\n".join("active" if s == target else "inactive" for s in cmd[2:])
                return SimpleNamespace(returncode=1, stdout=lines + "\n", stderr="")

            advice = detect_firewall_advice(
                "0.0.0.0",
                41458,
                platform="linux",
                which=lambda name: f"/usr/bin/{name}",
                run=fake_run,
            )
            self.assertIsNotNone(advice)
            assert advice is not None
            self.assertEqual(advice.manager, svc)

    def test_windows_firewall_advice_includes_cleanup(self) -> None:
        advice = detect_firewall_advice("0.0.0.0", 41458, platform="win32")
        self.assertIsNotNone(advice)
        assert advice is not None
        self.assertEqual(advice.manager, "windows")
        self.assertIn("New-NetFirewallRule", advice.message)
        self.assertIn("Remove-NetFirewallRule", advice.message)

        mac_advice = detect_firewall_advice("0.0.0.0", 41458, platform="darwin")
        self.assertIsNotNone(mac_advice)
        assert mac_advice is not None
        self.assertEqual(mac_advice.manager, "macos-alf")


class TemporaryFirewallPortTests(unittest.TestCase):
    def test_firewalld_auto_open_and_close_via_native_polkit(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            calls.append(cmd)
            if cmd[0].endswith("systemctl"):
                lines = "\n".join("active" if s == "firewalld" else "inactive" for s in cmd[2:])
                return SimpleNamespace(returncode=1, stdout=lines + "\n", stderr="")
            if "GENERAL.CON-UUID" in cmd:
                return SimpleNamespace(returncode=0, stdout="uuid-1\n", stderr="")
            if "connection.zone" in cmd:
                return SimpleNamespace(returncode=0, stdout="home\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="success\n", stderr="")

        session = TemporaryFirewallPort(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=fake_run,
            default_iface="wlan0",
            is_root=False,
            has_gui=True,
            has_tty=False,
        )
        res = session.open()
        self.assertTrue(res.opened)
        self.assertEqual(res.manager, "firewalld")
        self.assertIn(["/usr/bin/firewall-cmd", "--zone=home", "--add-port=41458/tcp"], calls)

        self.assertTrue(session.close())
        self.assertIn(["/usr/bin/firewall-cmd", "--zone=home", "--remove-port=41458/tcp"], calls)

    def test_cancelled_polkit_falls_back_to_cli_commands(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            if cmd[0].endswith("systemctl"):
                lines = "\n".join("active" if s == "firewalld" else "inactive" for s in cmd[2:])
                return SimpleNamespace(returncode=1, stdout=lines + "\n", stderr="")
            if "GENERAL.CON-UUID" in cmd:
                return SimpleNamespace(returncode=0, stdout="uuid-1\n", stderr="")
            if "connection.zone" in cmd:
                return SimpleNamespace(returncode=0, stdout="home\n", stderr="")
            return SimpleNamespace(returncode=126, stdout="", stderr="Authorization failed")

        session = TemporaryFirewallPort(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=fake_run,
            default_iface="wlan0",
            is_root=False,
            has_gui=True,
            has_tty=False,
        )
        res = session.open()
        self.assertFalse(res.opened)
        self.assertEqual(res.manager, "firewalld")
        self.assertIn("Authorization failed", res.reason)
        self.assertIn("--zone=home --add-port=41458/tcp", res.fallback_message)
        self.assertTrue(session.close())

    def test_non_interactive_ufw_returns_fallback_advice(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            lines = "\n".join("active" if s == "ufw" else "inactive" for s in cmd[2:])
            return SimpleNamespace(returncode=1, stdout=lines + "\n", stderr="")

        with patch("phone_slider.firewall.os.geteuid", return_value=1000, create=True):
            session = TemporaryFirewallPort(
                "0.0.0.0",
                41458,
                platform="linux",
                which=lambda name: f"/usr/bin/{name}",
                run=fake_run,
                is_root=False,
                has_gui=False,
                has_tty=False,
            )
            res = session.open()
        self.assertFalse(res.opened)
        self.assertEqual(res.manager, "ufw")
        self.assertIn("sudo ufw allow 41458/tcp", res.fallback_message)

    def test_open_timeout_oserror_and_unsupported_managers(self) -> None:
        def timeout_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            if cmd[0].endswith("systemctl"):
                lines = "\n".join("active" if s == "firewalld" else "inactive" for s in cmd[2:])
                return SimpleNamespace(returncode=1, stdout=lines + "\n", stderr="")
            if "GENERAL.CON-UUID" in cmd:
                return SimpleNamespace(returncode=0, stdout="uuid-1\n", stderr="")
            if "connection.zone" in cmd:
                return SimpleNamespace(returncode=0, stdout="bad zone!!\n", stderr="")
            raise subprocess.TimeoutExpired(cmd, 120)

        s_timeout = TemporaryFirewallPort(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=timeout_run,
            default_iface="wlan0",
            is_root=False,
            has_gui=True,
        )
        res_t = s_timeout.open()
        self.assertFalse(res_t.opened)
        self.assertIn("timed out", res_t.reason)

        s_mac = TemporaryFirewallPort("0.0.0.0", 41458, platform="darwin")
        res_mac = s_mac.open()
        self.assertFalse(res_mac.opened)
        self.assertEqual(res_mac.manager, "macos-alf")
        self.assertIn("not supported", res_mac.reason)

        s_close_err = TemporaryFirewallPort(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=lambda cmd, **_kw: (
                SimpleNamespace(
                    returncode=1,
                    stdout="\n".join("active" if s == "iptables" else "inactive" for s in cmd[2:])
                    + "\n",
                    stderr="",
                )
                if cmd[0].endswith("systemctl")
                else (_ for _ in ()).throw(OSError("boom"))
                if "-D" in cmd
                else SimpleNamespace(returncode=0, stdout="", stderr="")
            ),
            is_root=True,
        )
        self.assertTrue(s_close_err.open().opened)
        self.assertFalse(s_close_err.close())


if __name__ == "__main__":
    unittest.main()
