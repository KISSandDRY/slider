"""Cross-platform firewall status detection and temporary-rule guidance."""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
import shutil
import subprocess
import sys
from typing import Callable

from .network import detect_linux_default_interface, is_loopback_host

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
VALID_ZONE_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,64}$")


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


def _detect_nm_zone(
    *,
    iface: str | None,
    which: Callable[[str], str | None],
    run: CommandRunner,
) -> str | None:
    """Query NetworkManager for the active connection's firewalld zone without Polkit."""
    nmcli = which("nmcli")
    if not nmcli or not iface:
        return None
    try:
        uuid_res = run(
            [nmcli, "-g", "GENERAL.CON-UUID", "dev", "show", iface],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        con_uuid = uuid_res.stdout.strip()
        if uuid_res.returncode != 0 or not con_uuid or con_uuid == "--":
            return None

        zone_res = run(
            [nmcli, "-g", "connection.zone", "con", "show", "uuid", con_uuid],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        zone = zone_res.stdout.strip()
        if zone_res.returncode == 0 and VALID_ZONE_RE.match(zone):
            return zone
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _check_firewalld(
    port: int,
    *,
    which: Callable[[str], str | None],
    run: CommandRunner,
    default_iface: str | None = None,
) -> FirewallAdvice | None:
    if not which("firewall-cmd") or not _is_systemd_service_active("firewalld", which=which, run=run):
        return None

    zone = _detect_nm_zone(iface=default_iface, which=which, run=run)
    zone_flag = f"--zone={zone} " if zone else ""
    zone_label = f" (zone: {zone})" if zone else ""
    zone_note = (
        ""
        if zone
        else "\n  (If your Wi-Fi uses a non-default zone like 'home', add '--zone=<zone>')"
    )

    # Do not invoke `firewall-cmd --query-port` automatically: on systems where
    # Polkit gates firewalld queries, a background/timed-out check pops up an
    # unexpected password dialog and closes it mid-typing.
    return FirewallAdvice(
        manager="firewalld",
        state="active",
        message=(
            f"[TIP] firewalld is active{zone_label}; if your phone cannot connect on TCP port {port}:\n"
            f"  Allow temporarily for this session (no permanent rule):\n"
            f"    sudo firewall-cmd {zone_flag}--add-port={port}/tcp\n"
            f"  Remove early when finished (otherwise resets on reload/reboot):\n"
            f"    sudo firewall-cmd {zone_flag}--remove-port={port}/tcp{zone_note}"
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

    # `ufw status` requires root; only invoke it when already running as root.
    if hasattr(os, "geteuid") and os.geteuid() == 0:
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
    default_iface: str | None = None,
) -> FirewallAdvice | None:
    """Detect the active firewall and return temporary allow/cleanup guidance if needed."""
    if is_loopback_host(host) or port <= 0:
        return None

    plat = platform if platform is not None else sys.platform
    if plat.startswith("linux"):
        iface = default_iface if default_iface is not None else detect_linux_default_interface()
        advice = _check_firewalld(port, which=which, run=run, default_iface=iface)
        if advice is not None:
            return advice
        for detector in _LINUX_DETECTORS[1:]:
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
