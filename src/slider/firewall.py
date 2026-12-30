"""Cross-platform firewall detection, temporary port opening, and fallback guidance."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading

from ._priv import CommandRunner, PrivilegeMode, run_privileged_command, select_privilege_mode
from .network import detect_linux_default_interface, is_loopback_host

logger = logging.getLogger(__name__)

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
    open_command: str = ""


def format_firewall_open_command(advice: FirewallAdvice | None) -> str:
    """Return a clean user-runnable shell command for *advice*, if available."""
    if advice is None or not advice.open_cmd:
        return ""
    if advice.manager in ("firewalld", "ufw", "nftables", "iptables"):
        return "sudo " + shlex.join(advice.open_cmd)
    return shlex.join(advice.open_cmd)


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
        svc for svc, status in zip(services, lines, strict=False) if status in ("active", "activating")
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
        "" if zone else "\n  (If your Wi-Fi uses a non-default zone like 'home', add '--zone=<zone>')"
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
    is_root: bool | None = None,
) -> FirewallAdvice | None:
    running_as_root = is_root if is_root is not None else (hasattr(os, "geteuid") and os.geteuid() == 0)
    if running_as_root:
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
                if re.search(rf"(?m)^\s*{port}(?:/tcp)?\s+ALLOW\s+(?:IN\s+)?Anywhere\b", status.stdout):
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
    rule_name = f"Slider (TCP {port})"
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
    is_root: bool | None = None,
) -> FirewallAdvice | None:
    """Detect the active firewall and return temporary allow/cleanup commands."""
    if is_loopback_host(host) or not (1 <= port <= 65535):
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
            return _build_ufw_advice(port, available_bins["ufw"], run=run, is_root=is_root)
        if "nftables" in active:
            return _build_nftables_advice(port)
        if "iptables" in active:
            return _build_iptables_advice(port, available_bins["iptables"])
        return None

    if plat == "win32":
        ps = which("powershell") or which("powershell.exe") or which("pwsh") or "powershell"
        return _build_windows_advice(port, ps)

    if plat == "darwin":
        fw_bin = "/usr/libexec/ApplicationFirewall/socketfilterfw"
        py_exe = shlex.quote(sys.executable)
        return FirewallAdvice(
            manager="macos-alf",
            state="active",
            message=(
                "[TIP] On macOS, if incoming connections are blocked by Application Firewall, "
                "allow Python in System Settings -> Network -> Firewall (or run):\n"
                f"  sudo {fw_bin} --add {py_exe} && sudo {fw_bin} --unblockapp {py_exe}"
            ),
        )

    return None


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
        self._close_lock = threading.Lock()
        self.last_result: FirewallOpenResult | None = None

    def _select_privilege_mode(self, *, uses_native_polkit: bool) -> PrivilegeMode | None:
        return select_privilege_mode(
            platform=self._platform,
            which=self._which,
            uses_native_polkit=uses_native_polkit,
            is_root_override=self._is_root,
            has_gui_override=self._has_gui,
            has_tty_override=self._has_tty,
        )

    def _run_privileged(
        self,
        base_cmd: tuple[str, ...],
        mode: PrivilegeMode,
        *,
        gui_timeout: float,
    ) -> subprocess.CompletedProcess[str]:
        return run_privileged_command(
            base_cmd,
            mode,
            which=self._which,
            run=self._run,
            gui_timeout=gui_timeout,
        )

    def detect(self) -> FirewallAdvice | None:
        """Detect the active firewall advice once and cache it."""
        self._advice = detect_firewall_advice(
            self._host,
            self._port,
            platform=self._platform,
            which=self._which,
            run=self._run,
            default_iface=self._default_iface,
            is_root=self._is_root,
        )
        return self._advice

    def open(self, advice: FirewallAdvice | None = None) -> FirewallOpenResult:
        """Attempt to open the firewall port temporarily; return fallback advice if not possible."""
        resolved = advice if advice is not None else (self._advice or self.detect())
        self._advice = resolved
        if resolved is None:
            res_ok = FirewallOpenResult(opened=True, manager=None)
            self.last_result = res_ok
            return res_ok

        cmd_text = format_firewall_open_command(resolved)
        if not resolved.open_cmd:
            res_un = FirewallOpenResult(
                opened=False,
                manager=resolved.manager,
                reason=f"Automatic rule updates are not supported for {resolved.manager}",
                fallback_message=resolved.message,
                open_command=cmd_text,
            )
            self.last_result = res_un
            return res_un

        mode = self._select_privilege_mode(uses_native_polkit=resolved.uses_native_polkit)
        if mode is None:
            reason = (
                "Administrator privileges required on Windows"
                if self._platform == "win32"
                else "No interactive Polkit GUI or TTY sudo prompt available"
            )
            res_priv = FirewallOpenResult(
                opened=False,
                manager=resolved.manager,
                reason=reason,
                fallback_message=resolved.message,
                open_command=cmd_text,
            )
            self.last_result = res_priv
            return res_priv

        logger.debug("Opening temporary firewall port (%s, mode=%s)", resolved.manager, mode)
        try:
            res = self._run_privileged(resolved.open_cmd, mode, gui_timeout=120.0)
        except subprocess.TimeoutExpired:
            res_to = FirewallOpenResult(
                opened=False,
                manager=resolved.manager,
                reason="Authentication timed out",
                fallback_message=resolved.message,
                open_command=cmd_text,
            )
            self.last_result = res_to
            return res_to
        except (OSError, subprocess.SubprocessError) as exc:
            res_exc = FirewallOpenResult(
                opened=False,
                manager=resolved.manager,
                reason=str(exc),
                fallback_message=resolved.message,
                open_command=cmd_text,
            )
            self.last_result = res_exc
            return res_exc

        if res.returncode != 0:
            err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
            res_err = FirewallOpenResult(
                opened=False,
                manager=resolved.manager,
                reason=err or f"Exited with status {res.returncode}",
                fallback_message=resolved.message,
                open_command=cmd_text,
            )
            self.last_result = res_err
            return res_err

        self._opened = True
        self._priv_mode = mode
        res_done = FirewallOpenResult(opened=True, manager=resolved.manager, open_command=cmd_text)
        self.last_result = res_done
        return res_done

    def close(self) -> bool:
        """Remove the temporary firewall rule if this session opened one (thread-safe & idempotent)."""
        with self._close_lock:
            if not self._opened or self._advice is None or not self._advice.close_cmd:
                return True
            self._opened = False
            advice = self._advice
            mode = self._priv_mode or "direct"
        logger.debug("Removing temporary firewall port (%s, mode=%s)", advice.manager, mode)
        try:
            res = self._run_privileged(advice.close_cmd, mode, gui_timeout=30.0)
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("Failed to remove temporary firewall port: %s", exc)
            return False


def configure_server_firewall(
    firewall: TemporaryFirewallPort | None,
    port: int,
    *,
    skip: bool = False,
) -> bool:
    """Detect and open a temporary firewall port with structured logging on ``firewall``."""
    if skip or firewall is None:
        logger.info("Automatic firewall check skipped (--no-firewall-check).")
        return False

    advice = firewall.detect()
    if advice is None:
        logger.info("No active local firewall detected for TCP port %d.", port)
        return False

    logger.info(
        "Detected %s; requesting temporary access for TCP port %d...",
        advice.manager,
        port,
    )
    res = firewall.open(advice)
    if res.opened and res.manager:
        logger.info(
            "Temporarily opened TCP port %d (%s); will remove on exit.",
            port,
            res.manager,
        )
        return True
    if not res.opened:
        logger.warning("Could not auto-open port %d (%s).", port, res.reason)
        if res.fallback_message:
            for tip_line in res.fallback_message.splitlines():
                if tip_line.strip():
                    logger.warning("%s", tip_line.rstrip())
    return False
