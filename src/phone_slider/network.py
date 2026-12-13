"""Networking utilities: LAN IP discovery and optional terminal QR rendering."""

from __future__ import annotations

import io
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys

SIOCGIFADDR = 0x8915


def is_loopback_host(host: str) -> bool:
    """Return True if *host* binds exclusively to loopback."""
    return host in ("127.0.0.1", "::1", "localhost")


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
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass

    return "127.0.0.1"


def render_terminal_qr(url: str) -> str | None:
    """Render a terminal-friendly QR code using ``qrcode`` or ``qrencode`` if available."""
    try:
        import qrcode  # type: ignore[import-not-found]
    except ImportError:
        qrcode = None

    if qrcode is not None:
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        buf = io.StringIO()
        qr.print_ascii(out=buf, invert=True)
        return buf.getvalue().rstrip("\n")

    qrencode_bin = shutil.which("qrencode")
    if qrencode_bin:
        try:
            res = subprocess.run(
                [qrencode_bin, "-t", "ANSIUTF8", "-m", "1", url],
                check=True,
                capture_output=True,
                text=True,
                timeout=3,
            )
            return res.stdout.rstrip("\n")
        except (OSError, subprocess.SubprocessError):
            return None

    return None
