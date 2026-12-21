"""Tests for Wi-Fi hotspot capability detection, lifecycle, and Wi-Fi QR formatting."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.hotspot import (
    _LINUX_CONCURRENT_START_SCRIPT,
    _LINUX_CONCURRENT_STOP_SCRIPT,
    _LINUX_HOTSPOT_STOP_SCRIPT,
    _LINUX_NM_HOTSPOT_START_SCRIPT,
    HotspotSession,
    detect_hotspot_capability,
    format_wifi_qr_payload,
    parse_iw_channel_info,
    parse_iw_concurrency,
)

_IW_LIST_CONCURRENT = """
Wiphy phy0
\tvalid interface combinations:
\t\t * #{ managed } <= 1, #{ AP, P2P-client, P2P-GO } <= 1,
\t\t   total <= 3, #channels <= 1
\tHT Capability overrides:
"""

_IW_LIST_NO_CONCURRENT = """
Wiphy phy0
\tvalid interface combinations:
\t\t * #{ managed } <= 1, #{ P2P-client } <= 1, total <= 2, #channels <= 1
"""


class HotspotTests(unittest.TestCase):
    def test_wifi_qr_payload_escapes_special_chars(self) -> None:
        payload = format_wifi_qr_payload("My;Net:1", "p@ss,w\\d")
        self.assertEqual(payload, r"WIFI:T:WPA;S:My\;Net\:1;P:p@ss\,w\\d;;")
        self.assertEqual(format_wifi_qr_payload("OpenNet", ""), "WIFI:T:nopass;S:OpenNet;;")

    def test_parse_iw_concurrency_and_channel(self) -> None:
        self.assertEqual(parse_iw_concurrency(_IW_LIST_CONCURRENT), (True, True, 1))
        self.assertEqual(parse_iw_concurrency(_IW_LIST_NO_CONCURRENT), (False, False, 1))
        self.assertEqual(
            parse_iw_channel_info("\tchannel 6 (2437 MHz), width: 40 MHz"),
            ("bg", 6),
        )
        self.assertEqual(
            parse_iw_channel_info("\tchannel 36 (5180 MHz), width: 80 MHz"),
            ("a", 36),
        )

    def test_detect_capability_ethernet_to_wifi(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(
                returncode=0, stdout="wlan0:wifi:disconnected\neth0:ethernet:connected\n", stderr=""
            )

        cap = detect_hotspot_capability(
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=fake_run,
            default_iface="eth0",
        )
        self.assertTrue(cap.supported)
        self.assertEqual(cap.mode, "ethernet_to_wifi")
        self.assertEqual(cap.wifi_iface, "wlan0")
        self.assertEqual(cap.uplink_iface, "eth0")

    def test_detect_capability_ap_sta_concurrent_vs_standalone(self) -> None:
        def make_run(iw_out: str):
            def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
                if "nmcli" in cmd[0]:
                    return SimpleNamespace(returncode=0, stdout="wlan0:wifi:connected\n", stderr="")
                return SimpleNamespace(returncode=0, stdout=iw_out, stderr="")

            return fake_run

        cap_ok = detect_hotspot_capability(
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=make_run(_IW_LIST_CONCURRENT),
            default_iface="wlan0",
        )
        self.assertTrue(cap_ok.supported)
        self.assertEqual(cap_ok.mode, "ap_sta_concurrent")

        cap_no = detect_hotspot_capability(
            platform="linux",
            which=lambda name: f"/usr/bin/{name}",
            run=make_run(_IW_LIST_NO_CONCURRENT),
            default_iface="wlan0",
        )
        self.assertFalse(cap_no.supported)
        self.assertEqual(cap_no.mode, "standalone_only")

    def test_linux_concurrent_hotspot_session_start_and_stop(self) -> None:
        calls: list[tuple[list[str], str | None]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            raw_input = kwargs.get("input")
            calls.append((cmd, raw_input if isinstance(raw_input, str) else None))
            if "nmcli" in cmd[0] and "device" in cmd:
                return SimpleNamespace(returncode=0, stdout="wlan0:wifi:connected\n", stderr="")
            if "iw" in cmd[0] and "list" in cmd:
                return SimpleNamespace(returncode=0, stdout=_IW_LIST_CONCURRENT, stderr="")
            if "iw" in cmd[0] and "info" in cmd:
                return SimpleNamespace(returncode=0, stdout="\tchannel 6 (2437 MHz)\n", stderr="")
            if "ip" in cmd[0]:
                return SimpleNamespace(
                    returncode=0, stdout="9: slider-ap0 inet 10.42.0.1/24 scope global\n", stderr=""
                )
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("slider.hotspot.detect_linux_default_interface", return_value="wlan0"):
            session = HotspotSession(
                ssid="TestSlides",
                password="secretpassword",
                platform="linux",
                which=lambda name: f"/usr/bin/{name}",
                run=fake_run,
                is_root=False,
                has_gui=True,
                has_tty=False,
            )
            res = session.start()
        self.assertTrue(res.started)
        self.assertEqual(res.ap_iface, "slider-ap0")
        self.assertEqual(res.ap_ip, "10.42.0.1")
        self.assertTrue(res.passthrough)

        start_calls = [(c, inp) for c, inp in calls if c[0].endswith("pkexec") and c[1].endswith("sh")]
        self.assertEqual(len(start_calls), 1)
        start_cmd, start_stdin = start_calls[0]
        # Passphrase must NEVER appear in process argv; it must travel via stdin only
        self.assertNotIn("secretpassword", " ".join(start_cmd))
        self.assertEqual(start_stdin, "secretpassword\n")
        self.assertEqual(start_cmd[-4:-2], ["bg", "6"])
        self.assertEqual(start_cmd[-2:], ["/usr/bin/iw", "/usr/bin/nmcli"])

        self.assertTrue(session.stop())
        stop_cmds = [
            c
            for c, _inp in calls
            if c[0].endswith("pkexec") and any("connection down" in arg for arg in c)
        ]
        self.assertEqual(len(stop_cmds), 1)

    def test_windows_hotspot_start_and_stop(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            calls.append(cmd)
            return SimpleNamespace(
                returncode=0,
                stdout="SSID=WinHotspot\nPASS=winpass123\nIP=192.168.137.1\n",
                stderr="",
            )

        session = HotspotSession(
            platform="win32",
            which=lambda name: "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
            run=fake_run,
        )
        res = session.start()
        self.assertTrue(res.started)
        self.assertEqual(res.ssid, "WinHotspot")
        self.assertEqual(res.password, "winpass123")
        self.assertEqual(res.ap_ip, "192.168.137.1")
        self.assertTrue(session.stop())
        self.assertEqual(len(calls), 2)

    def test_short_password_rejected_on_linux(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(returncode=0, stdout="wlan0:wifi:disconnected\n", stderr="")

        with patch("slider.hotspot.detect_linux_default_interface", return_value="eth0"):
            session = HotspotSession(
                password="short",
                platform="linux",
                which=lambda name: f"/usr/bin/{name}",
                run=fake_run,
            )
            res = session.start()
        self.assertFalse(res.started)
        self.assertIn("8 characters", res.reason)

    def test_ssid_validation_and_posix_concurrent_cleanup_on_sh_failure(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(returncode=0, stdout="wlan0:wifi:disconnected\n", stderr="")

        with patch("slider.hotspot.detect_linux_default_interface", return_value="eth0"):
            bad_long = HotspotSession(
                ssid="A" * 33,
                password="secretpassword",
                platform="linux",
                which=lambda name: f"/usr/bin/{name}",
                run=fake_run,
            ).start()
            bad_ctrl = HotspotSession(
                ssid="Bad\nSSID",
                password="secretpassword",
                platform="linux",
                which=lambda name: f"/usr/bin/{name}",
                run=fake_run,
            ).start()
        self.assertFalse(bad_long.started)
        self.assertIn("1-32", bad_long.reason)
        self.assertFalse(bad_ctrl.started)

        sh_bin = shutil.which("sh")
        if sys.platform != "win32" and sh_bin:
            for script in (
                _LINUX_NM_HOTSPOT_START_SCRIPT,
                _LINUX_CONCURRENT_START_SCRIPT,
                _LINUX_CONCURRENT_STOP_SCRIPT,
                _LINUX_HOTSPOT_STOP_SCRIPT,
            ):
                chk = subprocess.run(
                    [sh_bin, "-n", "-c", script], capture_output=True, text=True, check=False
                )
                self.assertEqual(chk.returncode, 0, chk.stderr)

            # Simulate `nmcli connection up` failure under POSIX /bin/sh and verify cleanup + stdin PSK.
            with tempfile.TemporaryDirectory() as tmp:
                log_file = Path(tmp) / "calls.log"
                stdin_file = Path(tmp) / "nmcli_stdin.log"
                bin_dir = Path(tmp) / "bin"
                bin_dir.mkdir()
                (bin_dir / "iw").write_text(
                    f"#!/bin/sh\necho \"iw $*\" >> '{log_file}'\nexit 0\n",
                    encoding="utf-8",
                )
                (bin_dir / "nmcli").write_text(
                    f"#!/bin/sh\necho \"nmcli $*\" >> '{log_file}'\n"
                    f'if [ "$1" = "connection" ] && [ "$2" = "edit" ]; then cat >> \'{stdin_file}\'; exit 0; fi\n'
                    f'if [ "$1" = "connection" ] && [ "$2" = "up" ]; then exit 1; fi\nexit 0\n',
                    encoding="utf-8",
                )
                (bin_dir / "iw").chmod(0o755)
                (bin_dir / "nmcli").chmod(0o755)
                env = os.environ.copy()
                env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
                res = subprocess.run(
                    [
                        sh_bin,
                        "-c",
                        _LINUX_CONCURRENT_START_SCRIPT,
                        "_",
                        "wlan0",
                        "slider-ap0",
                        "slider-ap-test",
                        "DemoSSID",
                        "",
                        "",
                    ],
                    input="secretpass\n",
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(res.returncode, 0)
                logged = log_file.read_text(encoding="utf-8")
                self.assertNotIn("secretpass", logged)
                self.assertIn("nmcli connection delete slider-ap-test", logged)
                self.assertIn("iw dev slider-ap0 del", logged)
                self.assertIn(
                    "set 802-11-wireless-security.psk secretpass", stdin_file.read_text(encoding="utf-8")
                )

    def test_hotspot_capability_platforms_and_nm_hotspot_lifecycle(self) -> None:
        self.assertFalse(detect_hotspot_capability(platform="win32", which=lambda _n: None).supported)
        self.assertTrue(
            detect_hotspot_capability(
                platform="win32",
                which=lambda n: "powershell.exe" if "powershell" in n else None,
            ).supported
        )
        self.assertEqual(detect_hotspot_capability(platform="darwin").mode, "macos_internet_sharing")
        self.assertEqual(detect_hotspot_capability(platform="freebsd").mode, "unavailable")
        self.assertEqual(
            detect_hotspot_capability(platform="linux", which=lambda _n: None).mode,
            "unavailable",
        )

        calls: list[tuple[list[str], str | None]] = []

        def fake_nm_run(cmd: list[str], **kw: object) -> SimpleNamespace:
            raw_in = kw.get("input")
            calls.append((cmd, raw_in if isinstance(raw_in, str) else None))
            if "nmcli" in cmd[0] and "device" in cmd:
                return SimpleNamespace(returncode=0, stdout="wlan0:wifi:disconnected\n", stderr="")
            if "ip" in cmd[0]:
                return SimpleNamespace(returncode=0, stdout="7: wlan0 inet 10.42.0.1/24\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("slider.hotspot.detect_linux_default_interface", return_value="eth0"):
            session = HotspotSession(
                ssid="HallSlides",
                password="secretpassword",
                platform="linux",
                which=lambda n: f"/usr/bin/{n}",
                run=fake_nm_run,
                is_root=False,
                has_gui=True,
            )
            res = session.start()
            self.assertTrue(res.started)
            self.assertEqual(res.ap_ip, "10.42.0.1")
            sh_starts = [(c, inp) for c, inp in calls if c[0].endswith("sh") and inp is not None]
            self.assertEqual(len(sh_starts), 1)
            self.assertNotIn("secretpassword", " ".join(sh_starts[0][0]))
            self.assertEqual(sh_starts[0][1], "secretpassword\n")
            self.assertTrue(session.stop())

    def test_hotspot_error_paths_and_logging_helper(self) -> None:
        from slider.hotspot import start_hotspot_with_logging

        # Unsupported platforms & password edge cases
        mac_res = HotspotSession(platform="darwin", password="secretpassword").start()
        self.assertFalse(mac_res.started)
        self.assertIn("darwin", mac_res.reason)

        bsd_res = HotspotSession(platform="freebsd", password="secretpassword").start()
        self.assertFalse(bsd_res.started)

        with patch("slider.hotspot.detect_linux_default_interface", return_value="eth0"):
            long_pw = HotspotSession(
                platform="linux",
                password="x" * 64,
                which=lambda n: f"/usr/bin/{n}",
                run=lambda *_a, **_kw: SimpleNamespace(
                    returncode=0, stdout="wlan0:wifi:disconnected\n", stderr=""
                ),
            ).start()
            self.assertFalse(long_pw.started)
            self.assertIn("8-63", long_pw.reason)

            ctrl_pw = HotspotSession(
                platform="linux",
                password="valid\npass123",
                which=lambda n: f"/usr/bin/{n}",
                run=lambda *_a, **_kw: SimpleNamespace(
                    returncode=0, stdout="wlan0:wifi:disconnected\n", stderr=""
                ),
            ).start()
            self.assertFalse(ctrl_pw.started)

        # Linux missing nmcli, missing wifi interface, missing privilege helper
        no_nm = HotspotSession(
            platform="linux", password="secretpassword", which=lambda _n: None
        ).start()
        self.assertFalse(no_nm.started)
        self.assertIn("nmcli", no_nm.reason)

        no_wifi = HotspotSession(
            platform="linux",
            password="secretpassword",
            which=lambda n: f"/usr/bin/{n}",
            run=lambda *_a, **_kw: SimpleNamespace(
                returncode=0, stdout="eth0:ethernet:connected\n", stderr=""
            ),
        ).start()
        self.assertFalse(no_wifi.started)
        self.assertIn("No Wi-Fi adapter", no_wifi.reason)

        with patch("slider.hotspot.detect_linux_default_interface", return_value="eth0"):
            no_priv = HotspotSession(
                platform="linux",
                password="secretpassword",
                which=lambda n: "/usr/bin/nmcli" if n == "nmcli" else ("/bin/sh" if n == "sh" else None),
                run=lambda *_a, **_kw: SimpleNamespace(
                    returncode=0, stdout="wlan0:wifi:disconnected\n", stderr=""
                ),
                is_root=False,
                has_gui=False,
            ).start()
        self.assertFalse(no_priv.started)
        self.assertIn("Polkit", no_priv.reason)

        # Windows missing PowerShell, ERROR output, and stop failure
        win_missing = HotspotSession(
            platform="win32", password="secretpassword", which=lambda _n: None
        ).start()
        self.assertFalse(win_missing.started)

        win_err = HotspotSession(
            platform="win32",
            password="secretpassword",
            which=lambda n: "powershell.exe" if "powershell" in n else None,
            run=lambda *_a, **_kw: SimpleNamespace(
                returncode=1, stdout="ERROR:No active Wi-Fi\n", stderr=""
            ),
        ).start()
        self.assertFalse(win_err.started)
        self.assertIn("No active Wi-Fi", win_err.reason)

        # start_hotspot_with_logging logs both failure and success cleanly
        failed_res = start_hotspot_with_logging(HotspotSession(platform="freebsd"))
        self.assertFalse(failed_res.started)

        from slider.hotspot import HotspotStartResult

        ok_session = HotspotSession(platform="linux", ssid="Demo", password="secretpassword")
        with patch.object(
            ok_session,
            "start",
            return_value=HotspotStartResult(
                started=True,
                ssid="Demo",
                password="secretpassword",
                ap_iface="slider-ap0",
                ap_ip="10.42.0.1",
                passthrough=True,
                reason="ok",
            ),
        ):
            ok_res = start_hotspot_with_logging(ok_session)
            self.assertTrue(ok_res.started)


if __name__ == "__main__":
    unittest.main()
