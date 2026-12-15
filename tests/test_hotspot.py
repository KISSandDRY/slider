"""Tests for Wi-Fi hotspot capability detection, lifecycle, and Wi-Fi QR formatting."""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.hotspot import (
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
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            calls.append(cmd)
            if "nmcli" in cmd[0] and "device" in cmd:
                return SimpleNamespace(returncode=0, stdout="wlan0:wifi:connected\n", stderr="")
            if "iw" in cmd[0] and "list" in cmd:
                return SimpleNamespace(returncode=0, stdout=_IW_LIST_CONCURRENT, stderr="")
            if "iw" in cmd[0] and "info" in cmd:
                return SimpleNamespace(returncode=0, stdout="\tchannel 6 (2437 MHz)\n", stderr="")
            if "ip" in cmd[0]:
                return SimpleNamespace(
                    returncode=0, stdout="9: ps-ap0 inet 10.42.0.1/24 scope global\n", stderr=""
                )
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch("phone_slider.hotspot.detect_linux_default_interface", return_value="wlan0"):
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
        self.assertEqual(res.ap_iface, "ps-ap0")
        self.assertEqual(res.ap_ip, "10.42.0.1")
        self.assertTrue(res.passthrough)

        start_cmds = [c for c in calls if c[0].endswith("pkexec") and "sh" in c]
        self.assertEqual(len(start_cmds), 1)
        self.assertEqual(start_cmds[0][-2:], ["bg", "6"])

        self.assertTrue(session.stop())
        stop_cmds = [
            c
            for c in calls
            if c[0].endswith("pkexec") and any("nmcli connection down" in arg for arg in c)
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

        with patch("phone_slider.hotspot.detect_linux_default_interface", return_value="eth0"):
            session = HotspotSession(
                password="short",
                platform="linux",
                which=lambda name: f"/usr/bin/{name}",
                run=fake_run,
            )
            res = session.start()
        self.assertFalse(res.started)
        self.assertIn("8 characters", res.reason)


if __name__ == "__main__":
    unittest.main()
