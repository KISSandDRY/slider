"""Cross-platform firewall detection, temporary port opening, and fallback guidance."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
import re
import shutil
import subprocess
import sys
from typing import Callable, Literal

from .network import detect_linux_default_interface, is_loopback_host

logger = logging.getLogger(__name__)

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
PrivilegeMode = Literal["direct", "native_polkit", "pkexec", "sudo"]
VALID_ZONE_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,64}$")


@dataclass(frozen=True, slots=True)
class FirewallAdvice:
    """Detected firewall status, temporary open/close commands, and user guidance."""

    manager: str
    state: str
    message: str
    open_cmd: tuple[str, ...] = ()
    close_cmd: tuple[str, ...] = ()
    uses_native_polkit: bool = False


@dataclass(frozen=True, slots=True)
class FirewallOpenResult:
    """Result of attempting to open a temporary firewall port."""

    opened: bool
    manager: str | None
    reason: str = ""
    fallback_message: str = ""


def _active_systemd_services(
    services: tuple[str, ...],
    *,
    which: Callable[[str], str | None],
    run: CommandRunner,
) -> set[str]:
    """Query active states for multiple systemd units in a single subprocess call."""
    if not services:
        return set()
    systemctl = which("systemctl")
    if not systemctl:
        return set()
    try:
        res = run(
            [systemctl, "is-active", *services],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return set()

    lines = [line.strip() for line in res.stdout.splitlines()]
    return {
        svc
        for svc, status in zip(services, lines)
        if status in ("active", "activating")
    }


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


def _build_firewalld_advice(
    port: int,
    firewall_cmd: str,
    *,
    which: Callable[[str], str | None],
    run: CommandRunner,
    default_iface: str | None,
) -> FirewallAdvice:
    zone = _detect_nm_zone(iface=default_iface, which=which, run=run)
    zone_args = (f"--zone={zone}",) if zone else ()
    zone_flag = f"--zone={zone} " if zone else ""
    zone_label = f" (zone: {zone})" if zone else ""
    zone_note = (
        ""
        if zone
        else "\n  (If your Wi-Fi uses a non-default zone like 'home', add '--zone=<zone>')"
    )

    return FirewallAdvice(
        manager="firewalld",
        state="active",
        message=(
            f"[TIP] firewalld is active{zone_label}; to allow TCP port {port} temporarily:\n"
            f"  Allow for this session (no permanent rule):\n"
            f"    sudo firewall-cmd {zone_flag}--add-port={port}/tcp\n"
            f"  Remove early when finished (otherwise resets on reload/reboot):\n"
            f"    sudo firewall-cmd {zone_flag}--remove-port={port}/tcp{zone_note}"
        ),
        open_cmd=(firewall_cmd, *zone_args, f"--add-port={port}/tcp"),
        close_cmd=(firewall_cmd, *zone_args, f"--remove-port={port}/tcp"),
        uses_native_polkit=True,
    )


def _build_ufw_advice(
    port: int,
    ufw: str,
    *,
    run: CommandRunner,
) -> FirewallAdvice | None:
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
                if "Status: inactive" in status.stdout:
                    return None
                if re.search(rf"(?m)^\s*{port}(?:/tcp)?\b.*\bALLOW\b", status.stdout):
                    return None
        except (OSError, subprocess.SubprocessError):
            pass

    return FirewallAdvice(
        manager="ufw",
        state="active",
        message=(
            f"[TIP] ufw is active; to allow TCP port {port} temporarily:\n"
            f"  Allow:\n"
            f"    sudo ufw allow {port}/tcp\n"
            f"  Remove when finished:\n"
            f"    sudo ufw delete allow {port}/tcp"
        ),
        open_cmd=(ufw, "allow", f"{port}/tcp"),
        close_cmd=(ufw, "delete", "allow", f"{port}/tcp"),
    )


def _build_nftables_advice(port: int) -> FirewallAdvice:
    return FirewallAdvice(
        manager="nftables",
        state="active",
        message=(
            f"[TIP] nftables is active; ensure inbound TCP port {port} is temporarily permitted "
            f"in your input chain while presenting (without editing permanent config)."
        ),
    )


def _build_iptables_advice(port: int, iptables: str) -> FirewallAdvice:
    return FirewallAdvice(
        manager="iptables",
        state="active",
        message=(
            f"[TIP] iptables is active; to allow TCP port {port} temporarily:\n"
            f"  Allow:\n"
            f"    sudo iptables -I INPUT -p tcp --dport {port} -j ACCEPT\n"
            f"  Remove when finished:\n"
            f"    sudo iptables -D INPUT -p tcp --dport {port} -j ACCEPT"
        ),
        open_cmd=(iptables, "-I", "INPUT", "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"),
        close_cmd=(iptables, "-D", "INPUT", "-p", "tcp", "--dport", str(port), "-j", "ACCEPT"),
    )


def _build_windows_advice(port: int, ps: str) -> FirewallAdvice:
    rule_name = f"Phone Slider (TCP {port})"
    return FirewallAdvice(
        manager="windows",
        state="active",
        message=(
            f"[TIP] On Windows, ensure your Wi-Fi is set to 'Private' and allow Python in "
            f"Windows Defender Firewall (or add & remove a temporary rule for TCP {port}):\n"
            f'  New-NetFirewallRule -DisplayName "{rule_name}" -Direction Inbound '
            f"-Protocol TCP -LocalPort {port} -Action Allow -Profile Private\n"
            f'  Remove-NetFirewallRule -DisplayName "{rule_name}"'
        ),
        open_cmd=(
            ps,
            "-NoProfile",
            "-Command",
            f"New-NetFirewallRule -DisplayName '{rule_name}' -Direction Inbound "
            f"-Protocol TCP -LocalPort {port} -Action Allow -Profile Private",
        ),
        close_cmd=(
            ps,
            "-NoProfile",
            "-Command",
            f"Remove-NetFirewallRule -DisplayName '{rule_name}'",
        ),
    )


_LINUX_SERVICE_BINS: tuple[tuple[str, str], ...] = (
    ("firewalld", "firewall-cmd"),
    ("ufw", "ufw"),
    ("nftables", "nft"),
    ("iptables", "iptables"),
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
    """Detect the active firewall and return temporary allow/cleanup commands."""
    if is_loopback_host(host) or port <= 0:
        return None

    plat = platform if platform is not None else sys.platform
    if plat.startswith("linux"):
        available_bins: dict[str, str] = {}
        for service, binary_name in _LINUX_SERVICE_BINS:
            resolved = which(binary_name)
            if resolved:
                available_bins[service] = resolved

        active = _active_systemd_services(tuple(available_bins), which=which, run=run)
        if "firewalld" in active:
            iface = default_iface if default_iface is not None else detect_linux_default_interface()
            return _build_firewalld_advice(
                port,
                available_bins["firewalld"],
                which=which,
                run=run,
                default_iface=iface,
            )
        if "ufw" in active:
            return _build_ufw_advice(port, available_bins["ufw"], run=run)
        if "nftables" in active:
            return _build_nftables_advice(port)
        if "iptables" in active:
            return _build_iptables_advice(port, available_bins["iptables"])
        return None

    if plat == "win32":
        return _build_windows_advice(port, which("powershell") or "powershell")

    return None


def _is_windows_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


class TemporaryFirewallPort:
    """Manages opening a temporary firewall port for the server lifetime and removing it on exit."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        platform: str | None = None,
        which: Callable[[str], str | None] = shutil.which,
        run: CommandRunner = subprocess.run,
        default_iface: str | None = None,
        is_root: bool | None = None,
        has_gui: bool | None = None,
        has_tty: bool | None = None,
    ) -> None:
        self._host = host
        self._port = port
        self._platform = platform if platform is not None else sys.platform
        self._which = which
        self._run = run
        self._default_iface = default_iface
        self._is_root = is_root
        self._has_gui = has_gui
        self._has_tty = has_tty
        self._advice: FirewallAdvice | None = None
        self._opened = False
        self._priv_mode: PrivilegeMode | None = None

    def _effective_is_root(self) -> bool:
        if self._is_root is not None:
            return self._is_root
        if self._platform == "win32":
            return _is_windows_admin()
        return hasattr(os, "geteuid") and os.geteuid() == 0

    def _effective_has_gui(self) -> bool:
        if self._has_gui is not None:
            return self._has_gui
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))

    def _effective_has_tty(self) -> bool:
        if self._has_tty is not None:
            return self._has_tty
        return sys.stdin.isatty()

    def _select_privilege_mode(self, *, uses_native_polkit: bool) -> PrivilegeMode | None:
        if self._effective_is_root():
            return "direct"
        if self._platform == "win32":
            return None
        has_gui = self._effective_has_gui()
        if uses_native_polkit and has_gui:
            return "native_polkit"
        if has_gui and self._which("pkexec"):
            return "pkexec"
        if self._effective_has_tty() and self._which("sudo"):
            return "sudo"
        return None

    def _run_privileged(
        self,
        base_cmd: tuple[str, ...],
        mode: PrivilegeMode,
        *,
        gui_timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        cmd = list(base_cmd)
        if mode == "pkexec":
            pkexec = self._which("pkexec")
            if pkexec:
                cmd = [pkexec, *cmd]
        elif mode == "sudo":
            sudo = self._which("sudo")
            if sudo:
                cmd = [sudo, *cmd]

        interactive_tty = mode == "sudo"
        timeout = None if interactive_tty else (15.0 if mode == "direct" else gui_timeout)
        kwargs: dict[str, object] = {"timeout": timeout, "check": False}
        if not interactive_tty:
            kwargs["stdin"] = subprocess.DEVNULL
            kwargs["capture_output"] = True
            kwargs["text"] = True
        return self._run(cmd, **kwargs)

    def detect(self) -> FirewallAdvice | None:
        """Detect the active firewall advice once and cache it."""
        self._advice = detect_firewall_advice(
            self._host,
            self._port,
            platform=self._platform,
            which=self._which,
            run=self._run,
            default_iface=self._default_iface,
        )
        return self._advice

    def open(self, advice: FirewallAdvice | None = None) -> FirewallOpenResult:
        """Attempt to open the firewall port temporarily; return fallback advice if not possible."""
        resolved = advice if advice is not None else (self._advice or self.detect())
        self._advice = resolved
        if resolved is None:
            return FirewallOpenResult(opened=True, manager=None)

        if not resolved.open_cmd:
            return FirewallOpenResult(
                opened=False,
                manager=resolved.manager,
                reason=f"Automatic rule updates are not supported for {resolved.manager}",
                fallback_message=resolved.message,
            )

        mode = self._select_privilege_mode(uses_native_polkit=resolved.uses_native_polkit)
        if mode is None:
            reason = (
                "Administrator privileges required on Windows"
                if self._platform == "win32"
                else "No interactive Polkit GUI or TTY sudo prompt available"
            )
            return FirewallOpenResult(
                opened=False,
                manager=resolved.manager,
                reason=reason,
                fallback_message=resolved.message,
            )

        logger.debug("Opening temporary firewall port (%s, mode=%s)", resolved.manager, mode)
        try:
            res = self._run_privileged(resolved.open_cmd, mode, gui_timeout=120.0)
        except subprocess.TimeoutExpired:
            return FirewallOpenResult(
                opened=False,
                manager=resolved.manager,
                reason="Authentication timed out",
                fallback_message=resolved.message,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return FirewallOpenResult(
                opened=False,
                manager=resolved.manager,
                reason=str(exc),
                fallback_message=resolved.message,
            )

        if res.returncode != 0:
            err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
            return FirewallOpenResult(
                opened=False,
                manager=resolved.manager,
                reason=err or f"Exited with status {res.returncode}",
                fallback_message=resolved.message,
            )

        self._opened = True
        self._priv_mode = mode
        return FirewallOpenResult(opened=True, manager=resolved.manager)

    def close(self) -> bool:
        """Remove the temporary firewall rule if this session opened one."""
        if not self._opened or self._advice is None or not self._advice.close_cmd:
            return True
        self._opened = False
        mode = self._priv_mode or "direct"
        logger.debug("Removing temporary firewall port (%s, mode=%s)", self._advice.manager, mode)
        try:
            res = self._run_privileged(self._advice.close_cmd, mode, gui_timeout=30.0)
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Failed to remove temporary firewall port: %s", exc)
            return False
