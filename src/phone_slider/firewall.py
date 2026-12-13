"""Cross-platform firewall status detection and temporary-rule guidance."""

from __future__ import annotations

from dataclasses import dataclass
import re
import shutil
import subprocess
import sys
from typing import Callable

from .network import is_loopback_host

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True, slots=True)
class FirewallAdvice:
    """Actionable firewall status and temporary open/close instructions."""

    manager: str
    state: str
    message: str


def _is_systemd_service_active(
    service: str,
    *,
    which: Callable[[str], str | None],
    run: CommandRunner,
) -> bool:
    systemctl = which("systemctl")
    if not systemctl:
        return False
    try:
        res = run(
            [systemctl, "is-active", "--quiet", service],
            stdin=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _check_firewalld(
    port: int,
    *,
    which: Callable[[str], str | None],
    run: CommandRunner,
) -> FirewallAdvice | None:
    firewall_cmd = which("firewall-cmd")
    if not firewall_cmd or not _is_systemd_service_active("firewalld", which=which, run=run):
        return None
    try:
        query = run(
            [firewall_cmd, f"--query-port={port}/tcp"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        query = None

    if query is not None and query.returncode == 0:
        return None

    blocked = query is not None and query.returncode == 1
    header = (
        f"[WARNING] firewalld is active and TCP port {port} is blocked."
        if blocked
        else f"[TIP] firewalld is active; if your phone cannot connect on TCP port {port}:"
    )
    return FirewallAdvice(
        manager="firewalld",
        state="blocked" if blocked else "active",
        message=(
            f"{header}\n"
            f"  Allow temporarily for this session (no permanent rule):\n"
            f"    sudo firewall-cmd --add-port={port}/tcp\n"
            f"  Remove early when finished (otherwise resets on reload/reboot):\n"
            f"    sudo firewall-cmd --remove-port={port}/tcp"
        ),
    )


def _check_ufw(
    port: int,
    *,
    which: Callable[[str], str | None],
    run: CommandRunner,
) -> FirewallAdvice | None:
    ufw = which("ufw")
    if not ufw or not _is_systemd_service_active("ufw", which=which, run=run):
        return None

    # `ufw status` typically requires root; if readable, avoid warning when already allowed.
    try:
        status = run(
            [ufw, "status"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if status.returncode == 0:
            out = status.stdout
            if "Status: inactive" in out:
                return None
            port_re = re.compile(rf"(?m)^\s*{port}(?:/tcp)?\b.*\bALLOW\b")
            if port_re.search(out):
                return None
    except (OSError, subprocess.SubprocessError):
        pass

    return FirewallAdvice(
        manager="ufw",
        state="active",
        message=(
            f"[TIP] ufw is active; if your phone cannot connect on TCP port {port}:\n"
            f"  Allow temporarily:\n"
            f"    sudo ufw allow {port}/tcp\n"
            f"  Remove when finished:\n"
            f"    sudo ufw delete allow {port}/tcp"
        ),
    )


def _check_nftables(
    port: int,
    *,
    which: Callable[[str], str | None],
    run: CommandRunner,
) -> FirewallAdvice | None:
    if not which("nft") or not _is_systemd_service_active("nftables", which=which, run=run):
        return None
    return FirewallAdvice(
        manager="nftables",
        state="active",
        message=(
            f"[TIP] nftables is active; ensure inbound TCP port {port} is temporarily permitted "
            f"in your input chain while presenting (without editing permanent config)."
        ),
    )


def _check_iptables(
    port: int,
    *,
    which: Callable[[str], str | None],
    run: CommandRunner,
) -> FirewallAdvice | None:
    if not which("iptables") or not _is_systemd_service_active("iptables", which=which, run=run):
        return None
    return FirewallAdvice(
        manager="iptables",
        state="active",
        message=(
            f"[TIP] iptables is active; if your phone cannot connect on TCP port {port}:\n"
            f"  Allow temporarily:\n"
            f"    sudo iptables -I INPUT -p tcp --dport {port} -j ACCEPT\n"
            f"  Remove when finished:\n"
            f"    sudo iptables -D INPUT -p tcp --dport {port} -j ACCEPT"
        ),
    )


_LINUX_DETECTORS = (
    _check_firewalld,
    _check_ufw,
    _check_nftables,
    _check_iptables,
)


def detect_firewall_advice(
    host: str,
    port: int,
    *,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: CommandRunner = subprocess.run,
) -> FirewallAdvice | None:
    """Detect the active firewall and return temporary allow/cleanup guidance if needed."""
    if is_loopback_host(host) or port <= 0:
        return None

    plat = platform if platform is not None else sys.platform
    if plat.startswith("linux"):
        for detector in _LINUX_DETECTORS:
            advice = detector(port, which=which, run=run)
            if advice is not None:
                return advice
        return None

    if plat == "win32":
        return FirewallAdvice(
            manager="windows",
            state="active",
            message=(
                f"[TIP] On Windows, ensure your Wi-Fi is set to 'Private' and allow Python in "
                f"Windows Defender Firewall (or add & remove a temporary rule for TCP {port}):\n"
                f'  New-NetFirewallRule -DisplayName "Phone Slider" -Direction Inbound '
                f"-Protocol TCP -LocalPort {port} -Action Allow -Profile Private\n"
                f'  Remove-NetFirewallRule -DisplayName "Phone Slider"'
            ),
        )

    return None
