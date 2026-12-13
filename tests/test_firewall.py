"""Tests for cross-distro Linux and Windows firewall detection."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.firewall import detect_firewall_advice  # noqa: E402


class FirewallTests(unittest.TestCase):
    def test_skipped_on_loopback(self) -> None:
        self.assertIsNone(detect_firewall_advice("127.0.0.1", 41458, platform="linux"))
        self.assertIsNone(detect_firewall_advice("localhost", 41458, platform="win32"))

    def test_firewalld_blocked_warns_without_permanent_flag(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            if "is-active" in cmd:
                return SimpleNamespace(returncode=0 if cmd[-1] == "firewalld" else 3, stdout="", stderr="")
            return SimpleNamespace(returncode=1, stdout="no\n", stderr="")

        advice = detect_firewall_advice(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=fake_run,
        )
        self.assertIsNotNone(advice)
        assert advice is not None
        self.assertEqual(advice.manager, "firewalld")
        self.assertEqual(advice.state, "blocked")
        self.assertIn("--add-port=41458/tcp", advice.message)
        self.assertIn("--remove-port=41458/tcp", advice.message)
        self.assertNotIn("--permanent", advice.message)

    def test_firewalld_open_returns_none(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            if "is-active" in cmd:
                return SimpleNamespace(returncode=0 if cmd[-1] == "firewalld" else 3, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout="yes\n", stderr="")

        advice = detect_firewall_advice(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=fake_run,
        )
        self.assertIsNone(advice)

    def test_firewalld_query_timeout_still_gives_active_tip(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            if "is-active" in cmd:
                return SimpleNamespace(returncode=0 if cmd[-1] == "firewalld" else 3, stdout="", stderr="")
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=2.5)

        advice = detect_firewall_advice(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=fake_run,
        )
        self.assertIsNotNone(advice)
        assert advice is not None
        self.assertEqual(advice.manager, "firewalld")
        self.assertEqual(advice.state, "active")
        self.assertIn("--add-port=41458/tcp", advice.message)
        self.assertNotIn("--permanent", advice.message)

    def test_ufw_active_and_already_allowed(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            if "is-active" in cmd:
                return SimpleNamespace(returncode=0 if cmd[-1] == "ufw" else 3, stdout="", stderr="")
            return SimpleNamespace(
                returncode=0,
                stdout="Status: active\n\nTo Action From\n-- ------ ----\n41458/tcp ALLOW Anywhere\n",
                stderr="",
            )

        advice = detect_firewall_advice(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=fake_run,
        )
        self.assertIsNone(advice)

    def test_firewalld_query_timeout_still_gives_active_tip(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            if "is-active" in cmd:
                return SimpleNamespace(returncode=0 if cmd[-1] == "firewalld" else 3, stdout="", stderr="")
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=2.5)

        advice = detect_firewall_advice(
            "0.0.0.0",
            41458,
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=fake_run,
        )
        self.assertIsNotNone(advice)
        assert advice is not None
        self.assertEqual(advice.manager, "firewalld")
        self.assertEqual(advice.state, "active")
        self.assertIn("--add-port=41458/tcp", advice.message)
        self.assertNotIn("--permanent", advice.message)

    def test_ufw_active_unreadable_status_gives_temp_tip(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            if "is-active" in cmd:
                return SimpleNamespace(returncode=0 if cmd[-1] == "ufw" else 3, stdout="", stderr="")
            return SimpleNamespace(returncode=1, stdout="", stderr="ERROR: You need to be root")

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
