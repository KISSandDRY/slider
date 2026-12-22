"""Zero-dependency RFC 6762 / DNS-SD mDNS responder for ``slider.local`` LAN discovery.

Advertises ``<name>.local`` (A + NSEC) and ``_http._tcp.local.`` / ``_https._tcp.local.``
(PTR/SRV/TXT) on IPv4 (``224.0.0.251:5353``) and IPv6 (``ff02::fb:5353``), supporting both
multicast and RFC 6762 §6.7 legacy unicast queries plus optional Linux ``avahi-publish``
integration. Secret URL tokens are NEVER placed in mDNS packets.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
import contextlib
import ipaddress
import logging
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any

from . import __version__

logger = logging.getLogger(__name__)

MDNS_GROUP = "224.0.0.251"
MDNS_GROUP_V6 = "ff02::fb"
MDNS_PORT = 5353
DEFAULT_MDNS_NAME = "slider"
DEFAULT_TTL = 120
LEGACY_UNICAST_TTL = 10

TYPE_A = 1
TYPE_PTR = 12
TYPE_TXT = 16
TYPE_AAAA = 28
TYPE_SRV = 33
TYPE_NSEC = 47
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


def parse_mdns_query_packet(
    packet: bytes,
) -> tuple[int, list[tuple[str, int, bool]], bytes]:
    """Parse an incoming mDNS query packet into ``(txid, questions, raw_question_section)``."""
    if len(packet) < 12:
        return (0, [], b"")
    txid, flags, qdcount, _ancount, _nscount, _arcount = struct.unpack("!HHHHHH", packet[:12])
    if flags & 0x8000:
        return (0, [], b"")
    offset = 12
    questions: list[tuple[str, int, bool]] = []
    for _ in range(min(qdcount, 32)):
        try:
            qname, offset = decode_dns_name(packet, offset)
        except ValueError:
            return (txid, questions, b"")
        if offset + 4 > len(packet):
            return (txid, questions, b"")
        qtype, qclass = struct.unpack("!HH", packet[offset : offset + 4])
        offset += 4
        unicast = bool(qclass & 0x8000)
        questions.append((qname.lower(), qtype, unicast))
    return (txid, questions, packet[12:offset])


def parse_mdns_queries(packet: bytes) -> list[tuple[str, int, bool]]:
    """Parse question records from an incoming mDNS query packet."""
    _txid, questions, _raw_q = parse_mdns_query_packet(packet)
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


def _encode_nsec_a_only(fqdn: str) -> bytes:
    """Encode RFC 6762 §6.1 NSEC rdata asserting only TYPE_A exists for *fqdn*."""
    # Window block 0, bitmap length 1 byte, bit 1 set (0x40) -> TYPE_A (1) only; proves no AAAA.
    return encode_dns_name(fqdn) + b"\x00\x01\x40"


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
    include_srv_txt: bool = True,
    include_meta_ptr: bool = False,
    include_nsec: bool = True,
    txid: int = 0,
    question_count: int = 0,
    question_section: bytes = b"",
    legacy_unicast: bool = False,
) -> bytes:
    """Build an RFC 6762 authoritative mDNS response packet with A/NSEC/PTR/SRV/TXT records."""
    fqdn = f"{hostname}.local."
    svc_type = service_type if service_type.endswith(".") else f"{service_type}."
    instance_fqdn = f"{instance_name}.{svc_type}"
    ipv4_bytes = socket.inet_aton(ipv4)
    unique_class = CLASS_IN if legacy_unicast else CLASS_IN_FLUSH
    effective_ttl = min(ttl, LEGACY_UNICAST_TTL) if legacy_unicast else ttl

    records: list[bytes] = [_pack_rr(fqdn, TYPE_A, unique_class, effective_ttl, ipv4_bytes)]
    if include_nsec and effective_ttl > 0:
        records.append(_pack_rr(fqdn, TYPE_NSEC, unique_class, effective_ttl, _encode_nsec_a_only(fqdn)))
    if include_meta_ptr:
        records.append(
            _pack_rr(DNS_SD_META_SERVICE, TYPE_PTR, CLASS_IN, effective_ttl, encode_dns_name(svc_type))
        )
    if include_ptr:
        records.append(
            _pack_rr(svc_type, TYPE_PTR, CLASS_IN, effective_ttl, encode_dns_name(instance_fqdn))
        )
    if include_srv_txt:
        srv_rdata = struct.pack("!HHH", 0, 0, int(port)) + encode_dns_name(fqdn)
        txt_rdata = encode_txt_rdata(txt_entries)
        records.append(_pack_rr(instance_fqdn, TYPE_SRV, unique_class, effective_ttl, srv_rdata))
        records.append(_pack_rr(instance_fqdn, TYPE_TXT, unique_class, effective_ttl, txt_rdata))

    qd_cnt = question_count if (legacy_unicast and question_section) else 0
    qd_bytes = question_section if qd_cnt > 0 else b""
    header = struct.pack("!HHHHHH", txid & 0xFFFF, 0x8400, qd_cnt, len(records), 0, 0)
    return header + qd_bytes + b"".join(records)


def is_mdns_eligible_ip(ip: str) -> bool:
    """Return True if *ip* is a non-loopback IPv4 address suitable for LAN mDNS."""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return False
    return not (addr.is_loopback or addr.is_unspecified or addr.is_multicast)


def _is_local_mdns_source(addr: Any) -> bool:
    """Accept queries only from LAN-private, link-local, or loopback source addresses."""
    if not isinstance(addr, tuple) or not addr:
        return True
    raw_ip = str(addr[0]).split("%", 1)[0]
    try:
        parsed = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    return bool(parsed.is_private or parsed.is_link_local or parsed.is_loopback)


class MdnsResponder:
    """Background RFC 6762 responder advertising ``<name>.local`` over IPv4 & IPv6 multicast UDP."""

    def __init__(
        self,
        *,
        name: str = DEFAULT_MDNS_NAME,
        ipv4: str,
        port: int,
        is_tls: bool = False,
        socket_factory: Callable[..., Any] = socket.socket,
        use_avahi: bool | None = None,
    ) -> None:
        self._base_name = validate_mdns_name(name)
        self.name = self._base_name
        self.ipv4 = ipv4
        self.port = int(port)
        self.is_tls = bool(is_tls)
        self.hostname = f"{self.name}.local"
        self.service_type = "_https._tcp.local." if self.is_tls else "_http._tcp.local."
        self.instance_name = f"Slider ({self.name})"
        self.conflict_count = 0
        self._on_hostname_change: Callable[[str], None] | None = None
        # Security invariant: NEVER include URL tokens or credentials in mDNS TXT records.
        self.txt_entries = (
            "path=/",
            f"tls={'1' if self.is_tls else '0'}",
            f"v={__version__}",
        )
        self._socket_factory = socket_factory
        self._use_avahi = (
            bool(sys.platform.startswith("linux") and socket_factory is socket.socket)
            if use_avahi is None
            else bool(use_avahi)
        )
        self._sock: Any = None
        self._sock_v6: Any = None
        self._avahi_proc: subprocess.Popen[bytes] | None = None
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._active = False
        self._stop_lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._last_mcast_reply_at = 0.0
        self._unicast_window: dict[str, tuple[float, int]] = {}

    def build_announcement(
        self,
        *,
        ttl: int = DEFAULT_TTL,
        include_ptr: bool = True,
        include_srv_txt: bool = True,
        include_meta: bool = False,
        txid: int = 0,
        question_count: int = 0,
        question_section: bytes = b"",
        legacy_unicast: bool = False,
    ) -> bytes:
        return build_mdns_response(
            hostname=self.name,
            instance_name=self.instance_name,
            service_type=self.service_type,
            ipv4=self.ipv4,
            port=self.port,
            txt_entries=self.txt_entries,
            ttl=ttl,
            include_ptr=include_ptr,
            include_srv_txt=include_srv_txt,
            include_meta_ptr=include_meta,
            include_nsec=ttl > 0,
            txid=txid,
            question_count=question_count,
            question_section=question_section,
            legacy_unicast=legacy_unicast,
        )

    def response_for_packet(
        self, packet: bytes, *, src_port: int = MDNS_PORT
    ) -> tuple[bytes, bool] | None:
        """Inspect an incoming mDNS query packet and return ``(response_bytes, unicast)`` if matched."""
        txid, questions, raw_q = parse_mdns_query_packet(packet)
        if not questions:
            return None
        is_legacy = src_port != MDNS_PORT
        if is_legacy and len(questions) != 1:
            return None
        fqdn = f"{self.name}.local."
        instance_fqdn = f"{self.instance_name}.{self.service_type}".lower()
        svc_lower = self.service_type.lower()
        matched_host = False
        matched_service = False
        include_meta = False
        unicast = False

        for qname, qtype, qu in questions:
            if qname == fqdn and qtype in (TYPE_A, TYPE_AAAA, TYPE_ANY):
                matched_host = True
                unicast = unicast or qu
            elif (qname == svc_lower and qtype in (TYPE_PTR, TYPE_ANY)) or (
                qname == instance_fqdn and qtype in (TYPE_SRV, TYPE_TXT, TYPE_ANY)
            ):
                matched_service = True
                unicast = unicast or qu
            elif qname == DNS_SD_META_SERVICE and qtype in (TYPE_PTR, TYPE_ANY):
                matched_service = True
                include_meta = True
                unicast = unicast or qu

        if not (matched_host or matched_service):
            return None
        only_host_legacy = is_legacy and matched_host and not matched_service
        return (
            self.build_announcement(
                ttl=DEFAULT_TTL,
                include_ptr=not only_host_legacy,
                include_srv_txt=not only_host_legacy,
                include_meta=include_meta,
                txid=txid if is_legacy else 0,
                question_count=len(questions) if is_legacy else 0,
                question_section=raw_q if is_legacy else b"",
                legacy_unicast=is_legacy,
            ),
            unicast or is_legacy,
        )

    def _allow_multicast_reply(self, now: float) -> bool:
        """Enforce RFC 6762 §6 minimum 1-second spacing between multicast responses."""
        with self._rate_lock:
            if (now - self._last_mcast_reply_at) < 1.0:
                return False
            self._last_mcast_reply_at = now
            return True

    def _allow_unicast_reply(self, src_ip: str, now: float) -> bool:
        """Bound per-source unicast responses to mitigate LAN reflection/amplification floods."""
        with self._rate_lock:
            if len(self._unicast_window) >= 128 and src_ip not in self._unicast_window:
                self._unicast_window = {
                    k: v for k, v in self._unicast_window.items() if (now - v[0]) < 1.0
                }
                if len(self._unicast_window) >= 128:
                    return False
            win_start, count = self._unicast_window.get(src_ip, (now, 0))
            if (now - win_start) >= 1.0:
                self._unicast_window[src_ip] = (now, 1)
                return True
            if count >= 5:
                return False
            self._unicast_window[src_ip] = (win_start, count + 1)
            return True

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

    def _try_open_ipv6_socket(self) -> Any | None:
        if not socket.has_ipv6 or self._socket_factory is not socket.socket:
            return None
        sock: Any = None
        try:
            sock = self._socket_factory(socket.AF_INET6, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            reuse_port = getattr(socket, "SO_REUSEPORT", None)
            if reuse_port is not None:
                with contextlib.suppress(OSError):
                    sock.setsockopt(socket.SOL_SOCKET, reuse_port, 1)
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind(("::", MDNS_PORT))
            mreq6 = socket.inet_pton(socket.AF_INET6, MDNS_GROUP_V6) + struct.pack("@I", 0)
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_JOIN_GROUP, mreq6)
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_HOPS, 255)
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_MULTICAST_LOOP, 1)
            sock.settimeout(0.5)
            return sock
        except OSError:
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.close()
            return None

    def _try_start_avahi_publish(self) -> None:
        if not self._use_avahi:
            return
        avahi_bin = shutil.which("avahi-publish") or shutil.which("avahi-publish-address")
        if not avahi_bin:
            return
        try:
            proc = subprocess.Popen(
                [avahi_bin, "-a", "-R", self.hostname, self.ipv4],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._avahi_proc = proc
        except OSError:
            self._avahi_proc = None

    def start(self) -> bool:
        """Bind UDP 5353 (IPv4 + optional IPv6), send startup announcement, and answer queries."""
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
        self._sock_v6 = self._try_open_ipv6_socket()
        self._stop_event.clear()
        self._active = True
        self._try_start_avahi_publish()

        packet = self.build_announcement(ttl=DEFAULT_TTL)
        with contextlib.suppress(OSError):
            sock.sendto(packet, (MDNS_GROUP, MDNS_PORT))
        if self._sock_v6 is not None:
            with contextlib.suppress(OSError):
                self._sock_v6.sendto(packet, (MDNS_GROUP_V6, MDNS_PORT))

        self._threads = []
        t4 = threading.Thread(
            target=self._serve_loop,
            args=(sock, (MDNS_GROUP, MDNS_PORT), False),
            name="slider-mdns-v4",
            daemon=True,
        )
        t4.start()
        self._threads.append(t4)
        if self._sock_v6 is not None:
            t6 = threading.Thread(
                target=self._serve_loop,
                args=(self._sock_v6, (MDNS_GROUP_V6, MDNS_PORT), False),
                name="slider-mdns-v6",
                daemon=True,
            )
            t6.start()
            self._threads.append(t6)
        logger.info("mDNS active: %s -> %s:%d", self.hostname, self.ipv4, self.port)
        return True

    def set_hostname_callback(self, callback: Callable[[str], None] | None) -> None:
        self._on_hostname_change = callback

    def status_dict(self) -> dict[str, Any]:
        return {
            "active": self._active,
            "hostname": self.hostname,
            "requested_name": f"{self._base_name}.local",
            "conflict_count": self.conflict_count,
            "ipv4": self.ipv4,
            "port": self.port,
        }

    def detect_conflict_in_packet(self, packet: bytes) -> str | None:
        """Return conflicting IPv4 address if *packet* advertises our ``.local`` name for another host."""
        if len(packet) < 12:
            return None
        _txid, flags, qdcount, ancount, _nscount, _arcount = struct.unpack("!HHHHHH", packet[:12])
        if (flags & 0x8000) == 0 or ancount == 0:
            return None
        offset = 12
        try:
            for _ in range(min(qdcount, 16)):
                _, offset = decode_dns_name(packet, offset)
                if offset + 4 > len(packet):
                    return None
                offset += 4
            our_fqdn = f"{self.name}.local."
            for _ in range(min(ancount, 32)):
                rname, offset = decode_dns_name(packet, offset)
                if offset + 10 > len(packet):
                    return None
                rtype, _rclass, ttl, rdlen = struct.unpack("!HHIH", packet[offset : offset + 10])
                offset += 10
                if offset + rdlen > len(packet):
                    return None
                rdata = packet[offset : offset + rdlen]
                offset += rdlen
                if rtype == TYPE_A and rdlen == 4 and ttl > 0 and rname.lower() == our_fqdn:
                    peer_ip = socket.inet_ntoa(rdata)
                    if peer_ip != self.ipv4:
                        return peer_ip
        except ValueError:
            return None
        return None

    def resolve_name_conflict(self, conflicting_ip: str = "") -> str:
        """RFC 6762 §9 conflict handler: step ``slider`` -> ``slider-2`` .. ``slider-9``."""
        with self._stop_lock:
            if self.conflict_count >= 8:
                return self.hostname
            self.conflict_count += 1
            suffix = f"-{self.conflict_count + 1}"
            stem = self._base_name[: 63 - len(suffix)].rstrip("-") or "slider"
            self.name = validate_mdns_name(f"{stem}{suffix}")
            self.hostname = f"{self.name}.local"
            self.instance_name = f"Slider ({self.name})"
            old_avahi = self._avahi_proc
            self._avahi_proc = None
            new_hostname = self.hostname
        if old_avahi is not None:
            with contextlib.suppress(OSError):
                old_avahi.terminate()
        if self._active:
            self._try_start_avahi_publish()
        logger.warning(
            "mDNS collision detected for %s.local (peer %s); switched to %s",
            self._base_name,
            conflicting_ip or "LAN peer",
            new_hostname,
        )
        cb = self._on_hostname_change
        if cb is not None:
            with contextlib.suppress(Exception):
                cb(new_hostname)
        return new_hostname

    def _serve_loop(self, sock: Any, mcast_dest: tuple[str, int], repeat_announce: bool) -> None:
        reannounced = not repeat_announce
        started_at = time.monotonic()
        while not self._stop_event.is_set():
            if not reannounced and (time.monotonic() - started_at) >= 1.0:
                reannounced = True
                with contextlib.suppress(OSError):
                    sock.sendto(self.build_announcement(ttl=DEFAULT_TTL), mcast_dest)
            try:
                data, addr = sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                break
            if not _is_local_mdns_source(addr):
                continue
            conflict_ip = self.detect_conflict_in_packet(data)
            if conflict_ip is not None:
                self.resolve_name_conflict(conflict_ip)
                with contextlib.suppress(OSError):
                    sock.sendto(self.build_announcement(ttl=DEFAULT_TTL), mcast_dest)
                continue
            src_ip = str(addr[0]) if isinstance(addr, tuple) and addr else ""
            src_port = int(addr[1]) if isinstance(addr, tuple) and len(addr) >= 2 else MDNS_PORT
            reply = self.response_for_packet(data, src_port=src_port)
            if reply is None:
                continue
            resp_bytes, _unicast = reply
            now = time.monotonic()
            with contextlib.suppress(OSError):
                if src_port != MDNS_PORT and addr:
                    if self._allow_unicast_reply(src_ip, now):
                        sock.sendto(resp_bytes, addr)
                elif self._allow_multicast_reply(now):
                    # Always answer standard port-5353 mDNS queries via multicast (RFC 6762 §5.4)
                    # so outbound firewalls (e.g. OpenSnitch) never see delayed per-peer unicast popups.
                    sock.sendto(resp_bytes, mcast_dest)

    def stop(self) -> None:
        """Send TTL=0 mDNS goodbye packets, stop Avahi helper, join threads, and close sockets."""
        with self._stop_lock:
            was_active = self._active
            self._active = False
            self._stop_event.set()
            threads = list(self._threads)
            self._threads.clear()
            sock_v4 = self._sock
            sock_v6 = self._sock_v6
            self._sock = None
            self._sock_v6 = None
            proc = self._avahi_proc
            self._avahi_proc = None
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=1.5)
        goodbye = self.build_announcement(ttl=0) if was_active else b""
        for sock, dest in (
            (sock_v4, (MDNS_GROUP, MDNS_PORT)),
            (sock_v6, (MDNS_GROUP_V6, MDNS_PORT)),
        ):
            if sock is None:
                continue
            if goodbye:
                with contextlib.suppress(OSError):
                    sock.sendto(goodbye, dest)
            with contextlib.suppress(OSError):
                sock.close()
        if proc is not None:
            with contextlib.suppress(OSError):
                proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except (OSError, subprocess.SubprocessError):
                with contextlib.suppress(OSError):
                    proc.kill()
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    proc.wait(timeout=1.0)
