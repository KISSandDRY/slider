"""Networking utilities: LAN IP discovery and optional terminal QR rendering."""

from __future__ import annotations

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
_MAX_LOCAL_IP_CACHE = 256
_local_ip_cache: dict[str, tuple[bool, float]] = {}
_local_ip_lock = threading.Lock()


def is_loopback_host(host: str) -> bool:
    """Return True if *host* binds exclusively to loopback."""
    return host in ("127.0.0.1", "::1", "localhost")


def is_local_host_ip(host: str) -> bool:
    """Return True when *host* belongs to this machine (loopback or a local interface IP)."""
    cleaned = host.strip()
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

    now = time.monotonic()
    with _local_ip_lock:
        cached = _local_ip_cache.get(cleaned)
        if cached is not None and (now - cached[1]) < _LOCAL_IP_TTL_S:
            return cached[0]

    family = socket.AF_INET6 if addr.version == 6 else socket.AF_INET
    is_local = False
    try:
        # Non-connecting UDP bind verifies kernel local NIC ownership with zero outbound traffic.
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.bind((cleaned, 0))
            is_local = True
    except OSError:
        is_local = False

    with _local_ip_lock:
        if len(_local_ip_cache) >= _MAX_LOCAL_IP_CACHE:
            _local_ip_cache.clear()
        _local_ip_cache[cleaned] = (is_local, now)
    return is_local


def detect_linux_default_interface() -> str | None:
    """Return the Linux default-route network interface name from /proc/net/route."""
    route_file = Path("/proc/net/route")
    if not route_file.is_file():
        return None

    try:
        lines = route_file.read_text(encoding="utf-8").splitlines()[1:]
    except OSError:
        return None

    for line in lines:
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
            return iface
    return None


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
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            continue
        finally:
            sock.close()

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, family=socket.AF_INET):
            ip = info[4][0]
            if isinstance(ip, str) and ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass

    return "127.0.0.1"


def _supports_unicode_blocks() -> bool:
    """Return True if stdout encoding supports Unicode half-block characters."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        "█▀▄".encode(encoding)
        return True
    except (LookupError, UnicodeEncodeError):
        return False


def render_terminal_qr(url: str, *, unicode_blocks: bool | None = None) -> str | None:
    """Render a terminal-friendly QR code using ``qrcode``, built-in encoder, or ``qrencode``."""
    use_unicode = _supports_unicode_blocks() if unicode_blocks is None else unicode_blocks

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
