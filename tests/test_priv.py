"""Tests for cross-platform privilege-elevation helpers."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider._priv import is_privileged, run_privileged_command, select_privilege_mode


class PrivilegeHelperTests(unittest.TestCase):
    def test_is_privileged_overrides_and_non_linux_fallback(self) -> None:
        self.assertTrue(is_privileged("linux", is_root_override=True))
        self.assertFalse(is_privileged("linux", is_root_override=False))
        self.assertFalse(is_privileged("darwin", is_root_override=None))
        with patch("phone_slider._priv.os.geteuid", return_value=0, create=True):
            self.assertTrue(is_privileged("linux"))

    def test_select_privilege_mode_paths(self) -> None:
        self.assertEqual(
            select_privilege_mode(
                platform="linux",
                which=lambda _n: None,
                is_root_override=True,
            ),
            "direct",
        )
        self.assertIsNone(
            select_privilege_mode(
                platform="win32",
                which=lambda _n: None,
                is_root_override=False,
            )
        )
        self.assertEqual(
            select_privilege_mode(
                platform="linux",
                which=lambda _n: None,
                uses_native_polkit=True,
                is_root_override=False,
                has_gui_override=True,
                has_tty_override=False,
            ),
            "native_polkit",
        )
        self.assertEqual(
            select_privilege_mode(
                platform="linux",
                which=lambda n: "/usr/bin/pkexec" if n == "pkexec" else None,
                is_root_override=False,
                has_gui_override=True,
                has_tty_override=False,
            ),
            "pkexec",
        )
        self.assertEqual(
            select_privilege_mode(
                platform="linux",
                which=lambda n: "/usr/bin/sudo" if n == "sudo" else None,
                is_root_override=False,
                has_gui_override=False,
                has_tty_override=True,
            ),
            "sudo",
        )
        self.assertIsNone(
            select_privilege_mode(
                platform="linux",
                which=lambda _n: None,
                is_root_override=False,
                has_gui_override=False,
                has_tty_override=False,
            )
        )

    def test_run_privileged_command_prefixes_and_kwargs(self) -> None:
        recorded: list[tuple[list[str], dict[str, object]]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            recorded.append((cmd, kwargs))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        run_privileged_command(
            ["firewall-cmd", "--version"],
            "pkexec",
            which=lambda n: "/usr/bin/pkexec" if n == "pkexec" else None,
            run=fake_run,
            gui_timeout=99.0,
        )
        self.assertEqual(recorded[-1][0], ["/usr/bin/pkexec", "firewall-cmd", "--version"])
        self.assertEqual(recorded[-1][1]["timeout"], 99.0)
        self.assertEqual(recorded[-1][1]["stdin"], subprocess.DEVNULL)

        run_privileged_command(
            ["ufw", "allow", "41458/tcp"],
            "sudo",
            which=lambda n: "/usr/bin/sudo" if n == "sudo" else None,
            run=fake_run,
        )
        self.assertEqual(recorded[-1][0], ["/usr/bin/sudo", "ufw", "allow", "41458/tcp"])
        self.assertIsNone(recorded[-1][1]["timeout"])
        self.assertNotIn("capture_output", recorded[-1][1])


if __name__ == "__main__":
    unittest.main()
