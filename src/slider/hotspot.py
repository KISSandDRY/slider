"""Cross-platform Wi-Fi hotspot with internet passthrough and capability detection."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading

from ._priv import CommandRunner, PrivilegeMode, run_privileged_command, select_privilege_mode
from .network import detect_linux_default_interface

logger = logging.getLogger(__name__)

VALID_IFACE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}$")
_IW_CHANNEL_RE = re.compile(r"\bchannel\s+(\d+)\s+\((\d+)\s+MHz\)")
_IP_ADDR_RE = re.compile(r"\binet\s+(\d+\.\d+\.\d+\.\d+)/")

_LINUX_NM_HOTSPOT_START_SCRIPT = """
set -e
WIFI_IFACE="$1"
CON_NAME="$2"
SSID="$3"
NMCLI_BIN="${4:-nmcli}"
IFS= read -r PSK
cleanup() {
  "$NMCLI_BIN" connection delete "$CON_NAME" >/dev/null 2>&1 || true
}
trap cleanup EXIT
printf 'set connection.interface-name %s\nset connection.autoconnect no\nset 802-11-wireless.ssid %s\nset 802-11-wireless.mode ap\nset 802-11-wireless-security.key-mgmt wpa-psk\nset 802-11-wireless-security.psk %s\nset ipv4.method shared\nsave temporary\nquit\n' \
  "$WIFI_IFACE" "$SSID" "$PSK" \
  | "$NMCLI_BIN" connection edit type wifi con-name "$CON_NAME" >/dev/null
"$NMCLI_BIN" connection up "$CON_NAME" >/dev/null
trap - EXIT
""".strip()

_LINUX_CONCURRENT_START_SCRIPT = """
set -e
WIFI_IFACE="$1"
AP_IFACE="$2"
CON_NAME="$3"
SSID="$4"
BAND="$5"
CHANNEL="$6"
IW_BIN="${7:-iw}"
NMCLI_BIN="${8:-nmcli}"
IFS= read -r PSK
cleanup() {
  "$NMCLI_BIN" connection delete "$CON_NAME" >/dev/null 2>&1 || true
  "$IW_BIN" dev "$AP_IFACE" del >/dev/null 2>&1 || true
}
"$IW_BIN" dev "$WIFI_IFACE" interface add "$AP_IFACE" type __ap
trap cleanup EXIT
"$NMCLI_BIN" device set "$AP_IFACE" managed yes >/dev/null 2>&1 || true
{
  printf 'set connection.interface-name %s\n' "$AP_IFACE"
  printf 'set connection.autoconnect no\n'
  printf 'set 802-11-wireless.ssid %s\n' "$SSID"
  printf 'set 802-11-wireless.mode ap\n'
  if [ -n "$BAND" ] && [ -n "$CHANNEL" ]; then
    printf 'set 802-11-wireless.band %s\n' "$BAND"
    printf 'set 802-11-wireless.channel %s\n' "$CHANNEL"
  fi
  printf 'set 802-11-wireless-security.key-mgmt wpa-psk\n'
  printf 'set 802-11-wireless-security.psk %s\n' "$PSK"
  printf 'set ipv4.method shared\n'
  printf 'save temporary\n'
  printf 'quit\n'
} | "$NMCLI_BIN" connection edit type wifi con-name "$CON_NAME" >/dev/null
"$NMCLI_BIN" connection up "$CON_NAME" >/dev/null
trap - EXIT
""".strip()

_LINUX_CONCURRENT_STOP_SCRIPT = """
set -e
NMCLI_BIN="${3:-nmcli}"
IW_BIN="${4:-iw}"
if "$NMCLI_BIN" connection show "$1" >/dev/null 2>&1; then
  "$NMCLI_BIN" connection down "$1" >/dev/null 2>&1 || true
  "$NMCLI_BIN" connection delete "$1" >/dev/null
fi
if "$IW_BIN" dev "$2" info >/dev/null 2>&1; then
  "$IW_BIN" dev "$2" del
fi
""".strip()

_LINUX_HOTSPOT_STOP_SCRIPT = """
set -e
NMCLI_BIN="${2:-nmcli}"
if "$NMCLI_BIN" connection show "$1" >/dev/null 2>&1; then
  "$NMCLI_BIN" connection down "$1" >/dev/null 2>&1 || true
  "$NMCLI_BIN" connection delete "$1" >/dev/null
fi
""".strip()

_WINDOWS_TETHER_START_PS = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await-WinRT($op, $resultType) {
  $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
  $task.Wait()
  return $task.Result
}
$profile = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]::GetInternetConnectionProfile()
if (-not $profile) { throw 'No active internet connection profile found.' }
$mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]::CreateFromConnectionProfile($profile)
$cfg = $mgr.GetCurrentAccessPointConfiguration()
$wasOn = if ($mgr.TetheringOperationalState -eq 'On') { '1' } else { '0' }
if ($wasOn -eq '0') {
  $res = Await-WinRT ($mgr.StartTetheringAsync()) ([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult])
  if ($res.Status -ne 'Success') { throw "StartTethering failed: $($res.Status) $($res.AdditionalErrorMessage)" }
}
$ipObj = Get-NetIPAddress -AddressFamily IPv4 -InterfaceAlias 'Local Area Connection*' -ErrorAction SilentlyContinue |
  Where-Object { $_.IPAddress -like '192.168.137.*' } | Select-Object -First 1
$ip = if ($ipObj) { $ipObj.IPAddress } else { '192.168.137.1' }
Write-Output ("SSID=" + $cfg.Ssid)
Write-Output ("PASS=" + $cfg.Passphrase)
Write-Output ("IP=" + $ip)
Write-Output ("WAS_ON=" + $wasOn)
""".strip()

_WINDOWS_TETHER_STOP_PS = """
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
$profile = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]::GetInternetConnectionProfile()
if ($profile) {
  $mgr = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager,Windows.Networking.NetworkOperators,ContentType=WindowsRuntime]::CreateFromConnectionProfile($profile)
  if ($mgr.TetheringOperationalState -eq 'On') {
    $task = $asTaskGeneric.MakeGenericMethod([Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult]).Invoke($null, @($mgr.StopTetheringAsync()))
    $task.Wait()
  }
}
""".strip()


@dataclass(frozen=True, slots=True)
class HotspotCapability:
    """Hardware and OS readiness report for Wi-Fi hotspot + internet passthrough."""

    platform: str
    supported: bool
    mode: str  # "ethernet_to_wifi", "ap_sta_concurrent", "standalone_only", "winrt_mobile_hotspot", "unavailable"
    wifi_iface: str | None = None
    uplink_iface: str | None = None
    ap_sta_concurrent: bool = False
    max_channels: int = 1
    summary: str = ""


@dataclass(frozen=True, slots=True)
class HotspotStartResult:
    """Outcome of attempting to start a temporary hotspot."""

    started: bool
    ssid: str = ""
    password: str = ""
    ap_iface: str = ""
    ap_ip: str = ""
    passthrough: bool = False
    reason: str = ""
    fallback_advice: str = ""


def _escape_wifi_qr_field(value: str) -> str:
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace(":", "\\:")


def format_wifi_qr_payload(ssid: str, password: str) -> str:
    """Build a ZXing-compatible ``WIFI:`` QR payload for one-scan phone onboarding."""
    escaped_ssid = _escape_wifi_qr_field(ssid)
    if not password:
        return f"WIFI:T:nopass;S:{escaped_ssid};;"
    escaped_pass = _escape_wifi_qr_field(password)
    return f"WIFI:T:WPA;S:{escaped_ssid};P:{escaped_pass};;"


def parse_iw_concurrency(iw_list_text: str) -> tuple[bool, bool, int]:
    """Parse ``iw list`` output -> ``(supports_ap, supports_ap_sta, max_channels)``."""
    supports_ap = False
    supports_ap_sta = False
    max_channels = 1

    in_combos = False
    for raw_line in iw_list_text.splitlines():
        line = raw_line.strip()
        if "valid interface combinations:" in line:
            in_combos = True
            continue
        if in_combos:
            if line and not line.startswith(("*", "#")) and "total <=" not in line:
                in_combos = False
                continue
            has_managed = "managed" in line
            has_ap = bool(re.search(r"\bAP\b", line))
            if has_ap:
                supports_ap = True
            if has_managed and has_ap:
                supports_ap_sta = True
                ch_match = re.search(r"#channels\s*<=\s*(\d+)", line)
                if ch_match:
                    max_channels = max(max_channels, int(ch_match.group(1)))
    return supports_ap, supports_ap_sta, max_channels


def parse_iw_channel_info(iw_info_text: str) -> tuple[str | None, int | None]:
    """Parse ``iw dev <iface> info`` -> ``(nm_band, channel)``."""
    match = _IW_CHANNEL_RE.search(iw_info_text)
    if not match:
        return None, None
    channel = int(match.group(1))
    freq_mhz = int(match.group(2))
    band = "a" if freq_mhz >= 4900 else "bg"
    return band, channel


def _detect_linux_wifi_device(
    *,
    nmcli: str,
    run: CommandRunner,
) -> tuple[str | None, bool]:
    """Return ``(wifi_iface, is_connected)`` via NetworkManager."""
    try:
        res = run(
            [nmcli, "-t", "-f", "DEVICE,TYPE,STATE", "device"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None, False

    if res.returncode != 0:
        return None, False

    fallback_dev: str | None = None
    for line in res.stdout.splitlines():
        parts = line.split(":")
        if len(parts) < 3:
            continue
        dev, dev_type, state = parts[0], parts[1], parts[2]
        if dev_type == "wifi" and VALID_IFACE_RE.match(dev):
            if state == "connected":
                return dev, True
            if fallback_dev is None:
                fallback_dev = dev
    return fallback_dev, False


def detect_hotspot_capability(
    *,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: CommandRunner = subprocess.run,
    default_iface: str | None = None,
    wifi_iface: str | None = None,
) -> HotspotCapability:
    """Inspect whether this host can create a Wi-Fi hotspot with internet passthrough."""
    plat = platform if platform is not None else sys.platform
    if plat == "win32":
        ps = which("powershell") or which("powershell.exe")
        if not ps:
            return HotspotCapability(
                platform="win32",
                supported=False,
                mode="unavailable",
                summary="Windows PowerShell not found for Mobile Hotspot automation.",
            )
        return HotspotCapability(
            platform="win32",
            supported=True,
            mode="winrt_mobile_hotspot",
            summary="Windows Mobile Hotspot (WinRT NetworkOperatorTetheringManager; adapter-dependent)",
        )

    if plat == "darwin":
        return HotspotCapability(
            platform="darwin",
            supported=False,
            mode="macos_internet_sharing",
            summary="macOS: enable Internet Sharing in System Settings -> General -> Sharing (or use phone hotspot).",
        )

    if not plat.startswith("linux"):
        return HotspotCapability(
            platform=plat,
            supported=False,
            mode="unavailable",
            summary=f"Hotspot automation is not supported on {plat!r}.",
        )

    nmcli = which("nmcli")
    if not nmcli:
        return HotspotCapability(
            platform="linux",
            supported=False,
            mode="unavailable",
            summary="NetworkManager ('nmcli') not found.",
        )

    detected_wifi, wifi_connected = _detect_linux_wifi_device(nmcli=nmcli, run=run)
    resolved_wifi = wifi_iface or detected_wifi
    if not resolved_wifi:
        return HotspotCapability(
            platform="linux",
            supported=False,
            mode="unavailable",
            summary="No Wi-Fi adapter detected by NetworkManager.",
        )

    uplink = default_iface if default_iface is not None else detect_linux_default_interface()
    if uplink and uplink != resolved_wifi:
        return HotspotCapability(
            platform="linux",
            supported=True,
            mode="ethernet_to_wifi",
            wifi_iface=resolved_wifi,
            uplink_iface=uplink,
            summary=f"Ethernet/uplink ({uplink}) -> Wi-Fi AP ({resolved_wifi}) supported via NetworkManager.",
        )

    wifi_iface = resolved_wifi

    iw = which("iw")
    ap_sta = False
    max_channels = 1
    if iw:
        try:
            iw_res = run(
                [iw, "list"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if iw_res.returncode == 0:
                _, ap_sta, max_channels = parse_iw_concurrency(iw_res.stdout)
        except (OSError, subprocess.SubprocessError):
            pass

    if wifi_connected and ap_sta:
        return HotspotCapability(
            platform="linux",
            supported=True,
            mode="ap_sta_concurrent",
            wifi_iface=wifi_iface,
            uplink_iface=uplink,
            ap_sta_concurrent=True,
            max_channels=max_channels,
            summary=(
                f"Single-radio Wi-Fi AP+STA concurrency supported on {wifi_iface} "
                f"(#channels <= {max_channels}; requires root/Polkit)."
            ),
        )

    return HotspotCapability(
        platform="linux",
        supported=False,
        mode="standalone_only",
        wifi_iface=wifi_iface,
        uplink_iface=uplink,
        ap_sta_concurrent=False,
        summary=(
            f"Wi-Fi adapter {wifi_iface} cannot share an active Wi-Fi uplink without AP+STA concurrency "
            "(use Ethernet uplink, or connect laptop to your phone's hotspot)."
        ),
    )


def _query_iface_ipv4(iface: str, *, which: Callable[[str], str | None], run: CommandRunner) -> str:
    ip_bin = which("ip")
    if not ip_bin:
        return "10.42.0.1"
    try:
        res = run(
            [ip_bin, "-4", "-o", "addr", "show", "dev", iface],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        match = _IP_ADDR_RE.search(res.stdout)
        if match:
            return match.group(1)
    except (OSError, subprocess.SubprocessError):
        pass
    return "10.42.0.1"


class HotspotSession:
    """Manages a temporary Wi-Fi hotspot with internet passthrough and exit cleanup."""

    def __init__(
        self,
        *,
        ssid: str | None = None,
        password: str | None = None,
        ifname: str | None = None,
        platform: str | None = None,
        which: Callable[[str], str | None] = shutil.which,
        run: CommandRunner = subprocess.run,
        is_root: bool | None = None,
        has_gui: bool | None = None,
        has_tty: bool | None = None,
    ) -> None:
        self._ssid = ssid or f"Slider-{secrets.token_hex(2).upper()}"
        self._password = password if password is not None else secrets.token_urlsafe(9)[:12]
        self._ifname_override = ifname
        self._platform = platform if platform is not None else sys.platform
        self._which = which
        self._run = run
        self._is_root = is_root
        self._has_gui = has_gui
        self._has_tty = has_tty

        self._active = False
        self._win_was_on = False
        self._con_name = f"slider-ap-{secrets.token_hex(2)}"
        self._ap_iface = ""
        self._concurrent_virtual = False
        self._priv_mode: PrivilegeMode | None = None
        self._stop_lock = threading.Lock()

    def start(self) -> HotspotStartResult:
        """Start the hotspot with internet passthrough if supported."""
        if self._platform == "win32":
            return self._start_windows()
        if self._platform.startswith("linux"):
            return self._start_linux()
        return HotspotStartResult(
            started=False,
            reason=f"Hotspot not supported on {self._platform!r}",
            fallback_advice="Connect your laptop to your phone's hotspot instead.",
        )

    def _start_windows(self) -> HotspotStartResult:
        ps = self._which("powershell.exe") or self._which("powershell")
        if not ps:
            return HotspotStartResult(
                started=False,
                reason="Windows PowerShell not found",
                fallback_advice="Enable Mobile Hotspot in Windows Settings -> Network & internet -> Mobile hotspot.",
            )
        try:
            res = self._run(
                [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", _WINDOWS_TETHER_START_PS],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return HotspotStartResult(
                started=False,
                reason=str(exc),
                fallback_advice="Enable Mobile Hotspot in Windows Settings or connect laptop to phone's hotspot.",
            )

        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            return HotspotStartResult(
                started=False,
                reason=err or f"Exited with status {res.returncode}",
                fallback_advice="Enable Mobile Hotspot in Windows Settings or connect laptop to phone's hotspot.",
            )

        parsed: dict[str, str] = {}
        for line in res.stdout.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                parsed[k.strip()] = v.strip()

        self._active = True
        self._win_was_on = parsed.get("WAS_ON") == "1"
        return HotspotStartResult(
            started=True,
            ssid=parsed.get("SSID", ""),
            password=parsed.get("PASS", ""),
            ap_ip=parsed.get("IP", "192.168.137.1"),
            passthrough=True,
        )

    def _start_linux(self) -> HotspotStartResult:
        cap = detect_hotspot_capability(
            platform="linux",
            which=self._which,
            run=self._run,
            wifi_iface=self._ifname_override,
        )
        wifi_iface = self._ifname_override or cap.wifi_iface
        if not wifi_iface or not VALID_IFACE_RE.match(wifi_iface):
            return HotspotStartResult(
                started=False,
                reason=cap.summary or "No usable Wi-Fi interface found",
                fallback_advice="Connect your laptop to your phone's hotspot (or USB tethering).",
            )

        ssid_bytes = self._ssid.encode("utf-8")
        if (
            not ssid_bytes
            or len(ssid_bytes) > 32
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in self._ssid)
        ):
            return HotspotStartResult(
                started=False,
                reason="Wi-Fi SSID must be 1-32 UTF-8 bytes without control characters",
            )

        if len(self._password) < 8:
            return HotspotStartResult(
                started=False,
                reason="WPA2 hotspot password must be at least 8 characters",
            )
        if (
            len(self._password) > 63
            or self._password.startswith("-")
            or any(ord(ch) < 32 or ord(ch) > 126 for ch in self._password)
        ):
            return HotspotStartResult(
                started=False,
                reason="WPA2 hotspot password must be 8-63 printable ASCII characters (not starting with '-')",
            )

        if cap.mode == "standalone_only":
            return HotspotStartResult(
                started=False,
                reason=cap.summary,
                fallback_advice="Connect your laptop to your phone's hotspot or plug in Ethernet.",
            )

        if cap.mode == "ap_sta_concurrent":
            return self._start_linux_concurrent(wifi_iface, cap.max_channels)

        if cap.mode == "ethernet_to_wifi":
            return self._start_linux_nm_hotspot(wifi_iface)

        return HotspotStartResult(
            started=False,
            reason=cap.summary,
            fallback_advice="Connect your laptop to your phone's hotspot instead.",
        )

    def _start_linux_nm_hotspot(self, wifi_iface: str) -> HotspotStartResult:
        nmcli = self._which("nmcli")
        if not nmcli:
            return HotspotStartResult(
                started=False,
                reason="NetworkManager ('nmcli') not found.",
            )
        mode = select_privilege_mode(
            platform="linux",
            which=self._which,
            uses_native_polkit=True,
            is_root_override=self._is_root,
            has_gui_override=self._has_gui,
            has_tty_override=self._has_tty,
        )
        if mode is None:
            return HotspotStartResult(
                started=False,
                reason="No interactive Polkit GUI or TTY sudo prompt available",
                fallback_advice=(
                    f"Run manually: nmcli dev wifi hotspot ifname {wifi_iface} "
                    f"ssid {shlex.quote(self._ssid)} password <pass>"
                ),
            )

        sh_bin = self._which("sh") or "/bin/sh"
        cmd = [
            sh_bin,
            "-c",
            _LINUX_NM_HOTSPOT_START_SCRIPT,
            "_",
            wifi_iface,
            self._con_name,
            self._ssid,
            nmcli,
        ]
        try:
            res = run_privileged_command(
                cmd,
                mode,
                which=self._which,
                run=self._run,
                input_text=f"{self._password}\n",
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return HotspotStartResult(started=False, reason=str(exc))

        if res.returncode != 0:
            err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
            return HotspotStartResult(
                started=False,
                reason=err or f"Exited with status {res.returncode}",
                fallback_advice="Connect your laptop to your phone's hotspot instead.",
            )

        self._active = True
        self._ap_iface = wifi_iface
        self._concurrent_virtual = False
        self._priv_mode = mode
        ap_ip = _query_iface_ipv4(wifi_iface, which=self._which, run=self._run)
        return HotspotStartResult(
            started=True,
            ssid=self._ssid,
            password=self._password,
            ap_iface=wifi_iface,
            ap_ip=ap_ip,
            passthrough=True,
        )

    def _start_linux_concurrent(self, wifi_iface: str, max_channels: int) -> HotspotStartResult:
        iw = self._which("iw")
        nmcli = self._which("nmcli")
        if not iw or not nmcli:
            return HotspotStartResult(
                started=False,
                reason="Both 'iw' and 'nmcli' are required for AP+STA concurrent hotspot.",
                fallback_advice="Connect your laptop to your phone's hotspot instead.",
            )

        band, channel = None, None
        if max_channels <= 1:
            try:
                info = self._run(
                    [iw, "dev", wifi_iface, "info"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=False,
                )
                band, channel = parse_iw_channel_info(info.stdout)
            except (OSError, subprocess.SubprocessError):
                pass

        mode = select_privilege_mode(
            platform="linux",
            which=self._which,
            uses_native_polkit=False,  # `iw interface add` requires root (pkexec/sudo)
            is_root_override=self._is_root,
            has_gui_override=self._has_gui,
            has_tty_override=self._has_tty,
        )
        if mode is None:
            return HotspotStartResult(
                started=False,
                reason="Root privileges (pkexec/sudo) required to create virtual AP interface",
                fallback_advice="Connect your laptop to your phone's hotspot instead.",
            )

        ap_iface = "slider-ap0"
        sh_bin = self._which("sh") or "/bin/sh"
        cmd = [
            sh_bin,
            "-c",
            _LINUX_CONCURRENT_START_SCRIPT,
            "_",
            wifi_iface,
            ap_iface,
            self._con_name,
            self._ssid,
            band or "",
            str(channel) if channel else "",
            iw,
            nmcli,
        ]
        try:
            res = run_privileged_command(
                cmd,
                mode,
                which=self._which,
                run=self._run,
                input_text=f"{self._password}\n",
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return HotspotStartResult(
                started=False,
                reason=str(exc),
                fallback_advice="Connect your laptop to your phone's hotspot instead.",
            )

        if res.returncode != 0:
            err = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip()
            return HotspotStartResult(
                started=False,
                reason=err or f"Concurrent AP startup failed (status {res.returncode})",
                fallback_advice=(
                    "Some Wi-Fi adapters/5GHz DFS channels reject AP+STA concurrency. "
                    "Connect your laptop to your phone's hotspot instead."
                ),
            )

        self._active = True
        self._ap_iface = ap_iface
        self._concurrent_virtual = True
        self._priv_mode = mode
        ap_ip = _query_iface_ipv4(ap_iface, which=self._which, run=self._run)
        return HotspotStartResult(
            started=True,
            ssid=self._ssid,
            password=self._password,
            ap_iface=ap_iface,
            ap_ip=ap_ip,
            passthrough=True,
        )

    def stop(self) -> bool:
        """Tear down the temporary hotspot and restore the original network state (idempotent)."""
        with self._stop_lock:
            if not self._active:
                return True
            self._active = False
            win_was_on = self._win_was_on
            mode = self._priv_mode or "direct"
            concurrent_virtual = self._concurrent_virtual
            con_name = self._con_name
            ap_iface = self._ap_iface

        if self._platform == "win32":
            if win_was_on:
                return True
            ps = self._which("powershell.exe") or self._which("powershell")
            if not ps:
                return False
            try:
                res = self._run(
                    [
                        ps,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-Command",
                        _WINDOWS_TETHER_STOP_PS,
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                return res.returncode == 0
            except (OSError, subprocess.SubprocessError):
                return False

        sh_bin = self._which("sh") or "/bin/sh"
        nmcli_bin = self._which("nmcli") or "nmcli"
        iw_bin = self._which("iw") or "iw"
        if concurrent_virtual:
            cmd = [
                sh_bin,
                "-c",
                _LINUX_CONCURRENT_STOP_SCRIPT,
                "_",
                con_name,
                ap_iface,
                nmcli_bin,
                iw_bin,
            ]
        else:
            cmd = [sh_bin, "-c", _LINUX_HOTSPOT_STOP_SCRIPT, "_", con_name, nmcli_bin]
        try:
            res = run_privileged_command(cmd, mode, which=self._which, run=self._run, gui_timeout=30.0)
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False


def start_hotspot_with_logging(session: HotspotSession) -> HotspotStartResult:
    """Start *session* and emit structured lifecycle messages on the ``hotspot`` logger."""
    logger.info("Starting temporary Wi-Fi hotspot with internet passthrough...")
    res = session.start()
    if res.started:
        logger.info(
            "Active hotspot SSID=%r | AP_IP=%s | Passthrough=%s",
            res.ssid,
            res.ap_ip,
            res.passthrough,
        )
    else:
        logger.warning("Could not start hotspot (%s).", res.reason)
        if res.fallback_advice:
            logger.warning("Tip: %s", res.fallback_advice)
    return res
