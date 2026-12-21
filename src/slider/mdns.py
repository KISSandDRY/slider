"""Zero-dependency RFC 6762 / DNS-SD mDNS responder for ``slider.local`` LAN discovery.

Advertises ``<name>.local`` (A record) and ``_http._tcp.local.`` / ``_https._tcp.local.``
(PTR/SRV/TXT) on ``224.0.0.251:5353``. Secret URL tokens are NEVER placed in mDNS packets.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import contextlib
import ipaddress
import logging
import re
import socket
import struct
import threading
from typing import Any

from . import __version__

logger = logging.getLogger(__name__)

MDNS_GROUP = "224.0.0.251"
MDNS_PORT = 5353
DEFAULT_MDNS_NAME = "slider"
DEFAULT_TTL = 120

TYPE_A = 1
TYPE_PTR = 12
TYPE_TXT = 16
TYPE_SRV = 33
TYPE_ANY = 255

CLASS_IN = 1
CLASS_IN_FLUSH = 0x8001
DNS_SD_META_SERVICE = "_services._dns-sd._udp.local."

_MDNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def validate_mdns_name(raw: str) -> str:
    """Validate and normalize an mDNS host label (e.g. ``'slider'`` -> ``'slider'``)."""
    cleaned = raw.strip().lower()
    if cleaned.endswith("."):
        cleaned = cleaned[:-1]
    if cleaned.endswith(".local"):
        cleaned = cleaned[:-6]
    if not _MDNS_LABEL_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid mDNS name {raw!r}: use 1-63 lowercase letters, digits, or hyphens.")
    return cleaned


def encode_dns_name(name: str) -> bytes:
    """Encode a dotted DNS domain name into RFC 1035 wire labels."""
    out = bytearray()
    for raw_label in name.strip(".").split("."):
        if not raw_label:
            continue
        encoded = raw_label.encode("ascii")
        if len(encoded) > 63:
            raise ValueError(f"DNS label exceeds 63 bytes: {raw_label!r}")
        out.append(len(encoded))
        out.extend(encoded)
    out.append(0)
    return bytes(out)


def decode_dns_name(packet: bytes, offset: int) -> tuple[str, int]:
    """Decode a DNS domain name with compression-pointer bounds & cycle protection."""
    labels: list[str] = []
    pos = offset
    end_pos = offset
    jumped = False
    jumps = 0
    pkt_len = len(packet)

    while True:
        if pos >= pkt_len:
            raise ValueError("Truncated DNS name")
        length = packet[pos]
        if length == 0:
            if not jumped:
                end_pos = pos + 1
            break
        if (length & 0xC0) == 0xC0:
            if pos + 1 >= pkt_len:
                raise ValueError("Truncated DNS compression pointer")
            ptr = ((length & 0x3F) << 8) | packet[pos + 1]
            if ptr >= pkt_len:
                raise ValueError("Out-of-bounds DNS compression pointer")
            if not jumped:
                end_pos = pos + 2
                jumped = True
            jumps += 1
            if jumps > 16:
                raise ValueError("DNS compression pointer loop")
            pos = ptr
            continue
        if (length & 0xC0) != 0:
            raise ValueError("Unsupported DNS label flags")
        pos += 1
        if pos + length > pkt_len:
            raise ValueError("Truncated DNS label payload")
        labels.append(packet[pos : pos + length].decode("utf-8", errors="replace"))
        pos += length
        if len(labels) > 64:
            raise ValueError("Excessive DNS label depth")

    return (".".join(labels) + "." if labels else ".", end_pos)


def parse_mdns_queries(packet: bytes) -> list[tuple[str, int, bool]]:
    """Parse question records from an incoming mDNS query packet.

    Returns ``[(qname_lower, qtype, unicast_requested), ...]`` or ``[]`` for responses/malformed data.
    """
    if len(packet) < 12:
        return []
    _txid, flags, qdcount, _ancount, _nscount, _arcount = struct.unpack("!HHHHHH", packet[:12])
    if flags & 0x8000:
        # Ignore mDNS responses (QR=1).
        return []
    offset = 12
    questions: list[tuple[str, int, bool]] = []
    for _ in range(min(qdcount, 32)):
        try:
            qname, offset = decode_dns_name(packet, offset)
        except ValueError:
            return questions
        if offset + 4 > len(packet):
            return questions
        qtype, qclass = struct.unpack("!HH", packet[offset : offset + 4])
        offset += 4
        unicast = bool(qclass & 0x8000)
        questions.append((qname.lower(), qtype, unicast))
    return questions


def encode_txt_rdata(entries: Sequence[str]) -> bytes:
    """Encode DNS-SD TXT key=value pairs (RFC 6763)."""
    if not entries:
        return b"\x00"
    out = bytearray()
    for entry in entries:
        raw = entry.encode("utf-8")[:255]
        out.append(len(raw))
        out.extend(raw)
    return bytes(out)


def _pack_rr(name: str, rtype: int, rclass: int, ttl: int, rdata: bytes) -> bytes:
    return (
        encode_dns_name(name) + struct.pack("!HHIH", rtype, rclass, max(0, int(ttl)), len(rdata)) + rdata
    )


def build_mdns_response(
    *,
    hostname: str,
    instance_name: str,
    service_type: str,
    ipv4: str,
    port: int,
    txt_entries: Sequence[str] = (),
    ttl: int = DEFAULT_TTL,
    include_ptr: bool = True,
    include_meta_ptr: bool = False,
) -> bytes:
    """Build an RFC 6762 authoritative mDNS response packet with A/PTR/SRV/TXT records."""
    fqdn = f"{hostname}.local."
    svc_type = service_type if service_type.endswith(".") else f"{service_type}."
    instance_fqdn = f"{instance_name}.{svc_type}"
    ipv4_bytes = socket.inet_aton(ipv4)
    srv_rdata = struct.pack("!HHH", 0, 0, int(port)) + encode_dns_name(fqdn)
    txt_rdata = encode_txt_rdata(txt_entries)

    records: list[bytes] = []
    if include_meta_ptr:
        records.append(_pack_rr(DNS_SD_META_SERVICE, TYPE_PTR, CLASS_IN, ttl, encode_dns_name(svc_type)))
    if include_ptr:
        records.append(_pack_rr(svc_type, TYPE_PTR, CLASS_IN, ttl, encode_dns_name(instance_fqdn)))
    records.append(_pack_rr(instance_fqdn, TYPE_SRV, CLASS_IN_FLUSH, ttl, srv_rdata))
    records.append(_pack_rr(instance_fqdn, TYPE_TXT, CLASS_IN_FLUSH, ttl, txt_rdata))
    records.append(_pack_rr(fqdn, TYPE_A, CLASS_IN_FLUSH, ttl, ipv4_bytes))

    header = struct.pack("!HHHHHH", 0, 0x8400, 0, len(records), 0, 0)
    return header + b"".join(records)


def is_mdns_eligible_ip(ip: str) -> bool:
    """Return True if *ip* is a non-loopback IPv4 address suitable for LAN mDNS."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return not (addr.is_loopback or addr.is_unspecified or addr.is_multicast)


class MdnsResponder:
    """Background RFC 6762 responder advertising ``<name>.local`` over LAN multicast UDP."""

    def __init__(
        self,
        *,
        name: str = DEFAULT_MDNS_NAME,
        ipv4: str,
        port: int,
        is_tls: bool = False,
        socket_factory: Callable[..., Any] = socket.socket,
    ) -> None:
        self.name = validate_mdns_name(name)
        self.ipv4 = ipv4
        self.port = int(port)
        self.is_tls = bool(is_tls)
        self.hostname = f"{self.name}.local"
        self.service_type = "_https._tcp.local." if self.is_tls else "_http._tcp.local."
        self.instance_name = f"Slider ({self.name})"
        # Security invariant: NEVER include URL tokens or credentials in mDNS TXT records.
        self.txt_entries = (
            "path=/",
            f"tls={'1' if self.is_tls else '0'}",
            f"v={__version__}",
        )
        self._socket_factory = socket_factory
        self._sock: Any = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._active = False

    @property
    def active(self) -> bool:
        return self._active

    def build_announcement(self, *, ttl: int = DEFAULT_TTL, include_meta: bool = False) -> bytes:
        return build_mdns_response(
            hostname=self.name,
            instance_name=self.instance_name,
            service_type=self.service_type,
            ipv4=self.ipv4,
            port=self.port,
            txt_entries=self.txt_entries,
            ttl=ttl,
            include_ptr=True,
            include_meta_ptr=include_meta,
        )

    def response_for_packet(self, packet: bytes) -> tuple[bytes, bool] | None:
        """Inspect an incoming mDNS query packet and return ``(response_bytes, unicast)`` if matched."""
        questions = parse_mdns_queries(packet)
        if not questions:
            return None
        fqdn = f"{self.name}.local."
        instance_fqdn = f"{self.instance_name}.{self.service_type}".lower()
        svc_lower = self.service_type.lower()
        matched = False
        include_meta = False
        unicast = False

        for qname, qtype, qu in questions:
            if (
                (qname == fqdn and qtype in (TYPE_A, TYPE_ANY))
                or (qname == svc_lower and qtype in (TYPE_PTR, TYPE_ANY))
                or (qname == instance_fqdn and qtype in (TYPE_SRV, TYPE_TXT, TYPE_ANY))
            ):
                matched = True
                unicast = unicast or qu
            elif qname == DNS_SD_META_SERVICE and qtype in (TYPE_PTR, TYPE_ANY):
                matched = True
                include_meta = True
                unicast = unicast or qu

        if not matched:
            return None
        return (self.build_announcement(ttl=DEFAULT_TTL, include_meta=include_meta), unicast)

    def _open_multicast_socket(self) -> Any:
        sock = self._socket_factory(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            reuse_port = getattr(socket, "SO_REUSEPORT", None)
            if reuse_port is not None:
                with contextlib.suppress(OSError):
                    sock.setsockopt(socket.SOL_SOCKET, reuse_port, 1)
            sock.bind(("", MDNS_PORT))
            mreq = socket.inet_aton(MDNS_GROUP) + socket.inet_aton(self.ipv4)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(self.ipv4))
            sock.settimeout(0.5)
            return sock
        except Exception:
            with contextlib.suppress(OSError):
                sock.close()
            raise

    def start(self) -> bool:
        """Bind UDP 5353, send startup announcement, and begin answering LAN queries."""
        if self._active or not is_mdns_eligible_ip(self.ipv4):
            return False
        try:
            sock = self._open_multicast_socket()
        except OSError as exc:
            logger.debug(
                "mDNS responder could not bind UDP %d (%s); continuing with LAN IP.", MDNS_PORT, exc
            )
            return False

        self._sock = sock
        self._stop_event.clear()
        self._active = True
        packet = self.build_announcement(ttl=DEFAULT_TTL)
        with contextlib.suppress(OSError):
            sock.sendto(packet, (MDNS_GROUP, MDNS_PORT))
        self._thread = threading.Thread(target=self._serve_loop, name="slider-mdns", daemon=True)
        self._thread.start()
        logger.info("mDNS active: %s -> %s:%d", self.hostname, self.ipv4, self.port)
        return True

    def _serve_loop(self) -> None:
        sock = self._sock
        if sock is None:
            return
        while not self._stop_event.is_set():
            try:
                data, addr = sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                break
            reply = self.response_for_packet(data)
            if reply is None:
                continue
            resp_bytes, unicast = reply
            with contextlib.suppress(OSError):
                sock.sendto(resp_bytes, (MDNS_GROUP, MDNS_PORT))
                if unicast and addr:
                    sock.sendto(resp_bytes, addr)

    def stop(self) -> None:
        """Send TTL=0 mDNS goodbye packet and close the multicast socket cleanly."""
        was_active = self._active
        self._active = False
        self._stop_event.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            if was_active:
                goodbye = self.build_announcement(ttl=0)
                with contextlib.suppress(OSError):
                    sock.sendto(goodbye, (MDNS_GROUP, MDNS_PORT))
            with contextlib.suppress(OSError):
                sock.close()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
