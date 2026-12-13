"""Tests for network helper utilities."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.network import detect_local_ip  # noqa: E402


class NetworkTests(unittest.TestCase):
    def test_detect_local_ip_returns_string(self) -> None:
        ip = detect_local_ip()
        self.assertIsInstance(ip, str)
        self.assertTrue(len(ip) > 0)

    def test_detect_local_ip_falls_back_when_offline(self) -> None:
        with patch("phone_slider.network._detect_linux_route_ip", return_value=None):
            with patch("phone_slider.network.socket.socket") as mock_socket_cls:
                mock_socket_cls.return_value.connect.side_effect = OSError("Network unreachable")
                with patch("phone_slider.network.socket.getaddrinfo", side_effect=OSError("No DNS")):
                    self.assertEqual(detect_local_ip(), "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
