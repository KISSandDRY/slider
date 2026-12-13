"""Tests for cross-distro Linux and Windows firewall detection."""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.firewall import detect_firewall_advice  # noqa: E402


class FirewallTests(unittest.TestCase):
    def test_skipped_on_loopback(self) -> None:
        self.assertIsNone(detect_firewall_advice("127.0.0.1", 41458, platform="linux"))
        self.assertIsNone(detect_firewall_advice("localhost", 41458, platform="win32"))

    def test_firewalld_active_gives_temp_tip_without_invoking_firewall_cmd(self) -> None:
        invoked: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            invoked.append(cmd)
            if cmd[0].endswith("systemctl"):
                return SimpleNamespace(
                    returncode=0 if cmd[-1] == "firewalld" else 3,
                    stdout="",
                    stderr="",
                )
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
        # Must never run `firewall-cmd` (which could trigger a Polkit password prompt).
        self.assertTrue(all("firewall-cmd" not in cmd[0] for cmd in invoked))

    def test_firewalld_without_nm_zone_mentions_zone_flag(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(
                returncode=0 if cmd[-1] == "firewalld" else 3,
                stdout="",
                stderr="",
            )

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
            if "is-active" in cmd:
                return SimpleNamespace(returncode=0 if cmd[-1] == "ufw" else 3, stdout="", stderr="")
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
            return SimpleNamespace(returncode=0 if cmd[-1] == "ufw" else 3, stdout="", stderr="")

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
                return SimpleNamespace(
                    returncode=0 if cmd[-1] == target else 3,
                    stdout="",
                    stderr="",
                )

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


if __name__ == "__main__":
    unittest.main()
