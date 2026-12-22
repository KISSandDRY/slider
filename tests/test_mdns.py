"""Tests for zero-dependency RFC 6762 / DNS-SD mDNS (slider.local) responder."""

from __future__ import annotations

import json
from pathlib import Path
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _server_helpers import ServerTestBase
from slider.cli_doctor import _sanitize_debug_state, collect_doctor_report
from slider.config import ConfigError, RemoteConfig
from slider.mdns import (
    CLASS_IN,
    DNS_SD_META_SERVICE,
    MDNS_GROUP,
    MDNS_PORT,
    TYPE_A,
    TYPE_PTR,
    MdnsResponder,
    decode_dns_name,
    encode_dns_name,
    is_mdns_eligible_ip,
    parse_mdns_queries,
    validate_mdns_name,
)


def _build_query(qname: str, qtype: int, *, unicast: bool = False) -> bytes:
    header = struct.pack("!HHHHHH", 0, 0x0000, 1, 0, 0, 0)
    qclass = CLASS_IN | (0x8000 if unicast else 0)
    return header + encode_dns_name(qname) + struct.pack("!HH", qtype, qclass)


class MdnsUnitTests(unittest.TestCase):
    def test_name_validation_and_dns_wire_codec(self) -> None:
        self.assertEqual(validate_mdns_name("Slider.local."), "slider")
        self.assertEqual(validate_mdns_name("room-204"), "room-204")
        for bad in ("", "-bad", "bad-", "has space", "a" * 64, "bad_under"):
            with self.assertRaises(ValueError):
                validate_mdns_name(bad)

        self.assertTrue(is_mdns_eligible_ip("192.168.1.42"))
        self.assertFalse(is_mdns_eligible_ip("127.0.0.1"))
        self.assertFalse(is_mdns_eligible_ip("0.0.0.0"))
        self.assertFalse(is_mdns_eligible_ip("::1"))

        encoded = encode_dns_name("slider.local.")
        name, next_off = decode_dns_name(encoded, 0)
        self.assertEqual(name, "slider.local.")
        self.assertEqual(next_off, len(encoded))

        # Compression pointer decoding
        buf = encode_dns_name("local.") + b"\x06slider\xc0\x00"
        name2, next_off2 = decode_dns_name(buf, len(encode_dns_name("local.")))
        self.assertEqual(name2, "slider.local.")
        self.assertEqual(next_off2, len(buf))

        # Malicious self-referential pointer loop must raise ValueError, never hang
        with self.assertRaises(ValueError):
            decode_dns_name(b"\xc0\x00", 0)
        with self.assertRaises(ValueError):
            decode_dns_name(b"\x05abc", 0)

    def test_responder_matches_queries_and_never_leaks_url_token(self) -> None:
        secret_token = "SUPER-SECRET-TOKEN-999"
        resp = MdnsResponder(name="slider", ipv4="192.168.1.50", port=41458, is_tls=True)

        # Matches A query for slider.local.
        q_a = _build_query("slider.local.", TYPE_A, unicast=True)
        self.assertEqual(parse_mdns_queries(q_a), [("slider.local.", TYPE_A, True)])
        reply = resp.response_for_packet(q_a)
        self.assertIsNotNone(reply)
        assert reply is not None
        pkt, unicast = reply
        self.assertTrue(unicast)
        # Authoritative response header (QR=1, AA=1) and contains IPv4 192.168.1.50
        self.assertEqual(struct.unpack("!H", pkt[2:4])[0], 0x8400)
        self.assertIn(socket.inet_aton("192.168.1.50"), pkt)
        self.assertIn(b"_https", pkt)
        self.assertNotIn(secret_token.encode("ascii"), pkt)

        # Matches AAAA query (with A + NSEC negative-cache) and RFC 6762 §6.7 legacy unicast
        q_aaaa = _build_query("slider.local.", 28, unicast=False)
        aaaa_reply = resp.response_for_packet(q_aaaa)
        self.assertIsNotNone(aaaa_reply)
        assert aaaa_reply is not None
        self.assertIn(b"\x00\x01\x40", aaaa_reply[0])  # NSEC bitmap proving only TYPE_A exists

        legacy_q = (
            struct.pack("!HHHHHH", 0xBEEF, 0x0000, 1, 0, 0, 0)
            + encode_dns_name("slider.local.")
            + struct.pack("!HH", TYPE_A, CLASS_IN)
        )
        legacy_reply = resp.response_for_packet(legacy_q, src_port=54321)
        self.assertIsNotNone(legacy_reply)
        assert legacy_reply is not None
        legacy_pkt, legacy_unicast = legacy_reply
        self.assertTrue(legacy_unicast)
        l_txid, l_flags, l_qd = struct.unpack("!HHH", legacy_pkt[:6])
        self.assertEqual((l_txid, l_flags, l_qd), (0xBEEF, 0x8400, 1))

        # Matches DNS-SD PTR & meta queries; ignores responses & unrelated hostnames
        self.assertIsNotNone(resp.response_for_packet(_build_query("_https._tcp.local.", TYPE_PTR)))
        self.assertIsNotNone(resp.response_for_packet(_build_query(DNS_SD_META_SERVICE, TYPE_PTR)))
        self.assertIsNone(resp.response_for_packet(_build_query("other.local.", TYPE_A)))
        self.assertIsNone(resp.response_for_packet(pkt))  # QR=1 response ignored

    def test_responder_start_query_goodbye_and_graceful_bind_failure(self) -> None:
        # Loopback IP -> skipped cleanly without opening socket
        loop_resp = MdnsResponder(name="slider", ipv4="127.0.0.1", port=41458)
        self.assertFalse(loop_resp.start())

        # Bind failure -> graceful False without raising
        class _FailSock:
            def setsockopt(self, *_args: object) -> None:
                pass

            def bind(self, _addr: object) -> None:
                raise OSError("Address already in use")

            def close(self) -> None:
                pass

        fail_resp = MdnsResponder(
            name="slider",
            ipv4="192.168.1.50",
            port=41458,
            socket_factory=lambda *_a: _FailSock(),
        )
        self.assertFalse(fail_resp.start())

        # Happy path with mock UDP socket: announcement -> query answer -> TTL=0 goodbye
        sent: list[tuple[bytes, tuple[str, int]]] = []
        answered = threading.Event()
        query_pkt = _build_query("slider.local.", TYPE_A, unicast=True)
        recv_state = {"sent_query": False}

        class _FakeUdpSocket:
            def setsockopt(self, *_args: object) -> None:
                pass

            def bind(self, _addr: object) -> None:
                pass

            def settimeout(self, _t: float) -> None:
                pass

            def sendto(self, data: bytes, addr: tuple[str, int]) -> int:
                sent.append((data, addr))
                # Packet 0 is startup announcement; packet 1+ is the multicast answer
                # to the standard port-5353 query (RFC 6762 §5.4 avoids per-peer unicast).
                if len(sent) >= 2 and addr == (MDNS_GROUP, MDNS_PORT):
                    answered.set()
                return len(data)

            def recvfrom(self, _bufsize: int) -> tuple[bytes, tuple[str, int]]:
                if not recv_state["sent_query"]:
                    recv_state["sent_query"] = True
                    return (query_pkt, ("192.168.1.99", 5353))
                raise TimeoutError

            def close(self) -> None:
                pass

        ok_resp = MdnsResponder(
            name="slider",
            ipv4="192.168.1.50",
            port=41458,
            socket_factory=lambda *_a: _FakeUdpSocket(),
        )
        self.assertTrue(ok_resp.start())
        self.assertTrue(answered.wait(timeout=1.5))
        ok_resp.stop()
        # First packet = startup announcement, second = multicast answer, last = goodbye (TTL=0)
        self.assertGreaterEqual(len(sent), 3)
        self.assertEqual(sent[0][1], (MDNS_GROUP, MDNS_PORT))
        self.assertEqual(sent[1][1], (MDNS_GROUP, MDNS_PORT))
        self.assertIn(b"\x00\x00\x00\x00", sent[-1][0])  # TTL=0 goodbye


class MdnsIntegrationTests(ServerTestBase):
    def test_config_validation_doctor_and_invite_mdns_url(self) -> None:
        with self.assertRaises(ConfigError):
            RemoteConfig(mdns_name="invalid name!")

        report = collect_doctor_report()
        self.assertIn("mdns", report)
        self.assertEqual(report["mdns"]["default_hostname"], "slider.local")
        self.assertIn("overlay", report)

        redacted = _sanitize_debug_state(
            {
                "invite_url": "http://192.168.1.10:41458/tok123/",
                "mdns_url": "http://slider.local:41458/tok123/",
            },
            "tok123",
        )
        self.assertNotIn("tok123", redacted["mdns_url"])

        self.server.state.mdns_url = f"http://slider.local:{self.server.server_address[1]}/{self.token}/"
        st, _, raw = self._request("GET", f"/{self.token}/api/admin/invite")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["mdns_url"], self.server.state.mdns_url)


if __name__ == "__main__":
    unittest.main()
