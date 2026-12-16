"""Tests for non-blocking client identity resolution (hostname, MAC, User-Agent)."""

from __future__ import annotations

from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.client_info import (
    ClientResolver,
    parse_dnsmasq_leases,
    parse_proc_net_arp,
    parse_user_agent,
)

_SAMPLE_ARP = """IP address       HW type     Flags       HW address            Mask     Device
192.168.0.131    0x1         0x2         9c:a2:f4:cf:1a:15     *        wlan0
192.168.0.199    0x1         0x0         00:00:00:00:00:00     *        wlan0
"""

_SAMPLE_LEASES = """1765800000 aa:bb:cc:dd:ee:ff 10.42.0.25 Galaxy-S24 01:aa:bb:cc:dd:ee:ff
1765800001 11:22:33:44:55:66 10.42.0.30 * *
"""


class ClientInfoTests(unittest.TestCase):
    def test_parse_user_agent_hints(self) -> None:
        self.assertEqual(
            parse_user_agent("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) AppleWebKit/605.1 Safari/604.1"),
            "iPhone/Safari",
        )
        self.assertEqual(
            parse_user_agent("Mozilla/5.0 (Linux; Android 14) Chrome/124.0.0.0 Mobile Safari/537.36"),
            "Android/Chrome",
        )

    def test_parse_arp_and_dnsmasq_leases(self) -> None:
        self.assertEqual(parse_proc_net_arp(_SAMPLE_ARP, "192.168.0.131"), "9c:a2:f4:cf:1a:15")
        self.assertIsNone(parse_proc_net_arp(_SAMPLE_ARP, "192.168.0.199"))
        self.assertEqual(parse_dnsmasq_leases(_SAMPLE_LEASES, "10.42.0.25"), "Galaxy-S24")
        self.assertIsNone(parse_dnsmasq_leases(_SAMPLE_LEASES, "10.42.0.30"))

    def test_client_resolver_enriches_and_formats_log_tag(self) -> None:
        resolver = ClientResolver(
            platform="linux",
            mac_lookup=lambda ip: "aa:bb:cc:dd:ee:ff" if ip == "10.42.0.25" else None,
            lease_lookup=lambda _ip: None,
            dns_lookup=lambda ip: "alex-phone.lan" if ip == "10.42.0.25" else None,
        )
        first = resolver.observe(
            "10.42.0.25",
            user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Safari/604.1",
            action_id="next",
        )
        self.assertEqual(first.mac, "aa:bb:cc:dd:ee:ff")
        self.assertEqual(first.device_hint, "iPhone/Safari")

        # Wait briefly for background DNS enrichment thread to populate hostname
        for _ in range(30):
            snap = resolver.snapshot_all()[0]
            if snap["hostname"] == "alex-phone.lan":
                break
            time.sleep(0.02)

        updated = resolver.observe("10.42.0.25", action_id="prev")
        tag = updated.format_log_tag()
        self.assertIn("host=alex-phone.lan", tag)
        self.assertIn("mac=aa:bb:cc:dd:ee:ff", tag)
        self.assertIn("device=iPhone/Safari", tag)

    def test_client_resolver_bounds_memory_with_eviction(self) -> None:
        resolver = ClientResolver(
            max_clients=2,
            enable_dns=False,
            mac_lookup=lambda _ip: None,
            lease_lookup=lambda _ip: None,
        )
        resolver.observe("10.0.0.1")
        time.sleep(0.01)
        resolver.observe("10.0.0.2")
        time.sleep(0.01)
        resolver.observe("10.0.0.3")
        ips = {c["ip"] for c in resolver.snapshot_all()}
        self.assertEqual(ips, {"10.0.0.2", "10.0.0.3"})

    def test_linux_hot_path_throttles_local_mac_and_lease_lookups(self) -> None:
        mac_calls = 0
        lease_calls = 0

        def count_mac(_ip: str) -> None:
            nonlocal mac_calls
            mac_calls += 1

        def count_lease(_ip: str) -> None:
            nonlocal lease_calls
            lease_calls += 1

        resolver = ClientResolver(
            platform="linux",
            ttl_seconds=60.0,
            enable_dns=False,
            mac_lookup=count_mac,
            lease_lookup=count_lease,
        )
        for _ in range(25):
            resolver.observe("10.42.0.99", action_id="mouse:move")
        self.assertEqual(mac_calls, 1)
        self.assertEqual(lease_calls, 1)

    def test_is_enriched_and_touch_fast_preserves_lru(self) -> None:
        resolver = ClientResolver(
            platform="linux",
            ttl_seconds=60.0,
            max_clients=2,
            enable_dns=False,
            mac_lookup=lambda _ip: None,
            lease_lookup=lambda _ip: None,
        )
        resolver.observe("10.0.0.1", user_agent="Android/Chrome")
        for _ in range(30):
            if resolver.is_enriched("10.0.0.1", user_agent="Android/Chrome"):
                break
            time.sleep(0.01)
        self.assertTrue(resolver.is_enriched("10.0.0.1", user_agent="Android/Chrome"))

        resolver.observe("10.0.0.2", user_agent="iPhone/Safari")
        # Touching 10.0.0.1 moves it to MRU so adding 10.0.0.3 evicts 10.0.0.2 instead.
        resolver.touch_fast("10.0.0.1", action_id="next")
        resolver.observe("10.0.0.3", user_agent="Firefox")
        ips = {c["ip"] for c in resolver.snapshot_all()}
        self.assertEqual(ips, {"10.0.0.1", "10.0.0.3"})


if __name__ == "__main__":
    unittest.main()
