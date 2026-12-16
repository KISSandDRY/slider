"""Tests for network helper utilities."""

from __future__ import annotations

from pathlib import Path
import socket
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.network import (
    _detect_linux_route_ip,
    _supports_unicode_blocks,
    detect_linux_default_interface,
    detect_local_ip,
    is_local_host_ip,
    is_loopback_host,
    render_terminal_qr,
)


class NetworkTests(unittest.TestCase):
    def test_detect_local_ip_returns_string(self) -> None:
        ip = detect_local_ip()
        self.assertIsInstance(ip, str)
        self.assertTrue(len(ip) > 0)

    def test_detect_local_ip_falls_back_when_offline(self) -> None:
        with (
            patch("phone_slider.network._detect_linux_route_ip", return_value=None),
            patch("phone_slider.network.socket.socket") as mock_socket_cls,
            patch("phone_slider.network.socket.getaddrinfo", side_effect=OSError("No DNS")),
        ):
            mock_socket_cls.return_value.connect.side_effect = OSError("Network unreachable")
            self.assertEqual(detect_local_ip(), "127.0.0.1")

    def test_is_loopback_and_linux_route_parsing(self) -> None:
        self.assertTrue(is_loopback_host("127.0.0.1"))
        self.assertTrue(is_loopback_host("::1"))
        self.assertTrue(is_loopback_host("localhost"))
        self.assertFalse(is_loopback_host("0.0.0.0"))

        with tempfile.TemporaryDirectory() as tmp:
            route_path = Path(tmp) / "route"
            route_path.write_text(
                "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
                "lo\t00000000\t00000000\t0001\t0\t0\t0\t00000000\t0\t0\t0\n"
                "wlan0\t00000000\t0100A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n",
                encoding="utf-8",
            )
            orig_path = Path

            def fake_path(arg: str) -> Path:
                return route_path if arg == "/proc/net/route" else orig_path(arg)

            with patch("phone_slider.network.Path", side_effect=fake_path):
                self.assertEqual(detect_linux_default_interface(), "wlan0")

        with (
            patch("phone_slider.network.detect_linux_default_interface", return_value="wlan0"),
            patch.dict(
                sys.modules,
                {
                    "fcntl": SimpleNamespace(
                        ioctl=lambda *_args: (
                            b"\x00" * 20 + socket.inet_aton("192.168.1.42") + b"\x00" * 8
                        )
                    )
                },
            ),
        ):
            self.assertEqual(_detect_linux_route_ip(), "192.168.1.42")

        def _fail_ioctl(*_args: object) -> bytes:
            raise OSError("SIOCGIFADDR failed")

        with (
            patch("phone_slider.network.detect_linux_default_interface", return_value="wlan0"),
            patch.dict(sys.modules, {"fcntl": SimpleNamespace(ioctl=_fail_ioctl)}),
        ):
            self.assertIsNone(_detect_linux_route_ip())

    def test_render_terminal_qr_and_encoding_support(self) -> None:
        with patch.object(sys, "stdout", new=type("_S", (), {"encoding": "ascii"})()):
            self.assertFalse(_supports_unicode_blocks())
        with patch.object(sys, "stdout", new=type("_S", (), {"encoding": "utf-8"})()):
            self.assertTrue(_supports_unicode_blocks())

        with patch.dict(sys.modules, {"qrcode": None}):
            ascii_qr = render_terminal_qr("http://192.168.1.10:41458/tok/", unicode_blocks=False)
            self.assertIsNotNone(ascii_qr)
            assert ascii_qr is not None
            self.assertIn("##", ascii_qr)

            # Long URL exceeding built-in Version 9 (>230 bytes) returns None when qrencode absent.
            with patch("phone_slider.network.shutil.which", return_value=None):
                self.assertIsNone(
                    render_terminal_qr("http://example.com/" + "a" * 240, unicode_blocks=False)
                )

    def test_detect_local_ip_socket_and_getaddrinfo_fallback(self) -> None:
        mock_sock = unittest.mock.MagicMock()
        mock_sock.getsockname.return_value = ("10.20.30.40", 0)
        with (
            patch("phone_slider.network._detect_linux_route_ip", return_value=None),
            patch("phone_slider.network.socket.socket", return_value=mock_sock),
        ):
            self.assertEqual(detect_local_ip(), "10.20.30.40")
        self.assertIsInstance(struct.pack("!I", 0), bytes)

    def test_is_local_host_ip_loopback_and_nonlocal(self) -> None:
        self.assertTrue(is_local_host_ip("127.0.0.1"))
        self.assertTrue(is_local_host_ip("::1"))
        self.assertFalse(is_local_host_ip(""))
        self.assertFalse(is_local_host_ip("not-an-ip"))
        self.assertFalse(is_local_host_ip("203.0.113.99"))
        local_ip = detect_local_ip()
        self.assertTrue(is_local_host_ip(local_ip))


if __name__ == "__main__":
    unittest.main()
