"""Networking utilities: LAN IP discovery and optional terminal QR rendering."""

from __future__ import annotations

import contextlib
import ctypes
import functools
import io
import ipaddress
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

from .qr import encode_qr_matrix, format_qr_terminal

SIOCGIFADDR = 0x8915
_LOCAL_IP_TTL_S = 5.0
_local_ips_cache: tuple[frozenset[str], float] | None = None
_local_ip_lock = threading.Lock()


class _SockAddr(ctypes.Structure):
    _fields_ = [("sa_family", ctypes.c_ushort), ("sa_data", ctypes.c_char * 14)]


class _IfAddrs(ctypes.Structure):
    pass


_IfAddrs._fields_ = [
    ("ifa_next", ctypes.POINTER(_IfAddrs)),
    ("ifa_name", ctypes.c_char_p),
    ("ifa_flags", ctypes.c_uint),
    ("ifa_addr", ctypes.POINTER(_SockAddr)),
    ("ifa_netmask", ctypes.c_void_p),
    ("ifa_ifu", ctypes.c_void_p),
    ("ifa_data", ctypes.c_void_p),
]


@functools.lru_cache(maxsize=1)
def _load_posix_libc() -> ctypes.CDLL | None:
    """Load the process libc handle once without spawning ``ldconfig`` via ``find_library``."""
    try:
        libc = ctypes.CDLL(None)
        libc.getifaddrs.argtypes = [ctypes.POINTER(ctypes.POINTER(_IfAddrs))]
        libc.getifaddrs.restype = ctypes.c_int
        libc.freeifaddrs.argtypes = [ctypes.POINTER(_IfAddrs)]
        libc.freeifaddrs.restype = None
        libc.getnameinfo.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_char_p,
            ctypes.c_uint,
            ctypes.c_char_p,
            ctypes.c_uint,
            ctypes.c_int,
        ]
        libc.getnameinfo.restype = ctypes.c_int
        return libc
    except (OSError, AttributeError):
        return None


def _enumerate_posix_interface_ips() -> set[str]:
    """Enumerate local kernel interface IPs via libc ``getifaddrs`` + ``getnameinfo``."""
    libc = _load_posix_libc()
    if libc is None:
        return set()

    head = ctypes.POINTER(_IfAddrs)()
    if libc.getifaddrs(ctypes.byref(head)) != 0 or not head:
        return set()

    ips: set[str] = set()
    is_bsd = sys.platform == "darwin" or "bsd" in sys.platform
    sa_in_len = 16
    sa_in6_len = 28
    ni_numerichost = 1 if sys.platform.startswith("linux") else 2
    host_buf = ctypes.create_string_buffer(256)
    try:
        cur = head
        while cur:
            entry = cur.contents
            if entry.ifa_addr:
                if is_bsd:
                    raw_prefix = ctypes.string_at(entry.ifa_addr, 2)
                    family = raw_prefix[1]
                    sa_len = raw_prefix[0]
                else:
                    family = int(entry.ifa_addr.contents.sa_family)
                    sa_len = (
                        sa_in_len
                        if family == socket.AF_INET
                        else (sa_in6_len if family == socket.AF_INET6 else 0)
                    )
                if family in (socket.AF_INET, socket.AF_INET6) and sa_len > 0:
                    rc = libc.getnameinfo(
                        entry.ifa_addr,
                        sa_len,
                        host_buf,
                        len(host_buf),
                        None,
                        0,
                        ni_numerichost,
                    )
                    if rc == 0:
                        raw_ip = host_buf.value.decode("ascii", errors="ignore").split("%", 1)[0]
                        with contextlib.suppress(ValueError):
                            ips.add(str(ipaddress.ip_address(raw_ip)))
            cur = entry.ifa_next
    finally:
        libc.freeifaddrs(head)
    return ips


def _enumerate_local_interface_ips() -> frozenset[str]:
    """Return all currently assigned local host IPs without relying on ``sock.bind()``."""
    ips: set[str] = {"127.0.0.1", "::1"}
    if sys.platform != "win32":
        ips.update(_enumerate_posix_interface_ips())
    else:
        with contextlib.suppress(OSError):
            for info in socket.getaddrinfo(socket.gethostname(), None):
                raw_ip = str(info[4][0]).split("%", 1)[0]
                with contextlib.suppress(ValueError):
                    ips.add(str(ipaddress.ip_address(raw_ip)))
    if sys.platform.startswith("linux"):
        route_ip = _detect_linux_route_ip()
        if route_ip:
            ips.add(route_ip)
    return frozenset(ips)


def is_loopback_host(host: str) -> bool:
    """Return True if *host* binds exclusively to loopback."""
    return host in ("127.0.0.1", "::1", "localhost")


def is_local_host_ip(host: str) -> bool:
    """Return True when *host* belongs to this machine (loopback or an assigned local NIC IP)."""
    cleaned = host.strip().split("%", 1)[0]
    if not cleaned:
        return False
    if is_loopback_host(cleaned):
        return True
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    if addr.is_loopback:
        return True

    canonical = str(addr)
    with _local_ip_lock:
        now = time.monotonic()
        if _local_ips_cache is not None and (now - _local_ips_cache[1]) < _LOCAL_IP_TTL_S:
            return canonical in _local_ips_cache[0]
        local_ips = _enumerate_local_interface_ips()
        globals()["_local_ips_cache"] = (local_ips, time.monotonic())
        return canonical in local_ips


def detect_linux_default_interface() -> str | None:
    """Return the lowest-metric Linux default-route interface name from /proc/net/route."""
    route_file = Path("/proc/net/route")
    if not route_file.is_file():
        return None

    try:
        lines = route_file.read_text(encoding="utf-8").splitlines()[1:]
    except OSError:
        return None

    candidates: list[tuple[int, int, str]] = []
    for idx, line in enumerate(lines):
        parts = line.split()
        if len(parts) < 4:
            continue
        iface, destination, flags_hex = parts[0], parts[1], parts[3]
        try:
            flags = int(flags_hex, 16)
        except ValueError:
            continue
        # RTF_UP (0x1) | RTF_GATEWAY (0x2) with default destination 0.0.0.0
        if destination == "00000000" and (flags & 0x3) == 0x3:
            metric = 0
            if len(parts) > 6:
                with contextlib.suppress(ValueError):
                    metric = int(parts[6])
            candidates.append((metric, idx, iface))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][2]


def _detect_linux_route_ip() -> str | None:
    """Read the Linux default-route interface IP via /proc/net/route + ioctl.

    Avoids calling ``socket.connect()`` on an external IP, which prevents
    outbound application firewalls (e.g. OpenSnitch) from prompting on startup.
    """
    iface = detect_linux_default_interface()
    if not iface:
        return None

    try:
        import fcntl
    except ImportError:
        return None

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        ifreq = struct.pack("256s", iface[:15].encode("ascii", errors="ignore"))
        res = fcntl.ioctl(sock.fileno(), SIOCGIFADDR, ifreq)
        ip = socket.inet_ntoa(res[20:24])
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        return None
    finally:
        sock.close()
    return None


def detect_local_ip() -> str:
    """Determine the preferred local IPv4 address for LAN connections."""
    if sys.platform.startswith("linux"):
        linux_ip = _detect_linux_route_ip()
        if linux_ip:
            return linux_ip

    for probe_ip, probe_port in (("8.8.8.8", 80), ("10.255.255.255", 1), ("192.0.2.1", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((probe_ip, probe_port))
            ip = str(sock.getsockname()[0])
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            continue
        finally:
            sock.close()

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, family=socket.AF_INET):
            addr = info[4][0]
            if isinstance(addr, str) and addr and not addr.startswith("127."):
                return addr
    except OSError:
        pass

    return "127.0.0.1"


def supports_unicode_blocks() -> bool:
    """Return True if stdout encoding supports Unicode half-block characters."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        "█▀▄".encode(encoding)
        return True
    except (LookupError, UnicodeEncodeError):
        return False


_supports_unicode_blocks = supports_unicode_blocks


def render_terminal_qr(url: str, *, unicode_blocks: bool | None = None) -> str | None:
    """Render a terminal-friendly QR code using ``qrcode``, built-in encoder, or ``qrencode``."""
    use_unicode = supports_unicode_blocks() if unicode_blocks is None else unicode_blocks

    try:
        import qrcode
    except ImportError:
        qrcode = None

    if qrcode is not None:
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        buf = io.StringIO()
        if use_unicode:
            qr.print_ascii(out=buf, invert=True)
            return buf.getvalue().rstrip("\n")
        return format_qr_terminal(qr.get_matrix(), border=1, unicode_blocks=False)

    try:
        matrix = encode_qr_matrix(url)
        return format_qr_terminal(matrix, border=1, unicode_blocks=use_unicode)
    except ValueError:
        pass

    qrencode_bin = shutil.which("qrencode")
    if qrencode_bin:
        try:
            fmt = "ANSIUTF8" if use_unicode else "ASCII"
            res = subprocess.run(
                [qrencode_bin, "-t", fmt, "-m", "1", url],
                check=True,
                capture_output=True,
                text=True,
                timeout=3,
            )
            return res.stdout.rstrip("\n")
        except (OSError, subprocess.SubprocessError):
            return None

    return None
