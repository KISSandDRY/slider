"""Client identity resolution (hostname, MAC address, and device hint) with non-blocking cache."""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any

from ._security import sanitize_terminal_text
from .mac_oui import lookup_mac_vendor

_MAC_RE = re.compile(r"\b([0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5})\b")
_ZERO_MAC = "00:00:00:00:00:00"
MAX_DISPLAY_NAME_LEN = 20
_ACTION_RATE_WINDOW_S = 60.0
_MAX_ACTION_TIMESTAMPS = 240
_ANIMALS: tuple[str, ...] = (
    "Fox",
    "Lynx",
    "Owl",
    "Otter",
    "Hawk",
    "Orca",
    "Puma",
    "Wren",
    "Seal",
    "Kiwi",
    "Panda",
    "Crane",
    "Tiger",
    "Raven",
    "Moose",
    "Cobra",
    "Robin",
    "Shark",
    "Zebra",
    "Gecko",
    "Lemur",
    "Heron",
    "Bison",
    "Koala",
    "Falcon",
    "Badger",
    "Puffin",
    "Quail",
    "Sloth",
    "Tapir",
    "Mink",
    "Newt",
    "Viper",
    "Wolf",
    "Bear",
    "Dove",
    "Frog",
    "Ibis",
    "Kite",
    "Lark",
    "Swan",
    "Elk",
    "Hare",
    "Deer",
    "Finch",
    "Yak",
    "Crab",
    "Duck",
    "Goat",
    "Pike",
    "Mole",
    "Jay",
    "Bongo",
    "Llama",
    "Coral",
    "Vole",
)


def generate_display_name(seq: int, *, pool: tuple[str, ...] | list[str] | None = None) -> str:
    """Return a short, distinct, memorable name capped at ``MAX_DISPLAY_NAME_LEN`` (20) chars."""
    names = pool if pool else _ANIMALS
    idx = max(0, int(seq) - 1)
    size = len(names)
    if idx < size:
        return str(names[idx])[:MAX_DISPLAY_NAME_LEN]
    cycle = (idx // size) + 1
    base = str(names[idx % size])
    return f"{base}-{cycle}"[:MAX_DISPLAY_NAME_LEN]


_HOSTNAME_MOBILE_HINTS = (
    "android",
    "iphone",
    "pixel",
    "galaxy-s",
    "galaxy-a",
    "galaxy-z",
    "oneplus",
    "redmi",
    "xiaomi",
    "huawei",
    "oppo",
    "vivo",
    "nothing-phone",
    "sm-s",
    "sm-a",
    "sm-g",
    "sm-f",
)
_HOSTNAME_TABLET_HINTS = (
    "ipad",
    "galaxy-tab",
    "sm-t",
    "sm-x",
    "pixel-tablet",
    "lenovo-tab",
    "mi-pad",
    "xiaomi-pad",
    "tab-",
)
_HOSTNAME_LAPTOP_HINTS = (
    "macbook",
    "thinkpad",
    "ideapad",
    "xps",
    "zenbook",
    "vivobook",
    "spectre",
    "envy",
    "elitebook",
    "latitude",
    "surface-laptop",
    "chromebook",
    "laptop",
    "notebook",
)


def _strip_ch_quotes(value: str) -> str:
    return (value or "").strip().strip('"').strip("'").strip()


def _infer_from_client_hints(
    plat: str,
    model: str,
    host: str,
    low: str,
    *,
    is_mobile_ch: bool,
    is_not_mobile_ch: bool,
) -> tuple[str, str] | None:
    if plat == "android":
        if is_mobile_ch:
            return "Android", "mobile"
        if any(tok in model for tok in ("tab", "pad", "sm-t", "sm-x")) or any(
            tok in host for tok in _HOSTNAME_TABLET_HINTS
        ):
            return "Android", "tablet"
        if is_not_mobile_ch and "mobile" not in low:
            return "Android", "tablet"
        return "Android", "mobile"
    if plat == "ios":
        return (
            ("iPad", "tablet")
            if ("ipad" in model or "ipad" in low or "ipad" in host)
            else ("iPhone", "mobile")
        )
    if plat in ("chrome os", "chromium os"):
        return "ChromeOS", "laptop"
    if plat == "macos":
        return "macOS", "laptop"
    if plat == "windows":
        return "Windows", ("laptop" if any(t in host for t in _HOSTNAME_LAPTOP_HINTS) else "desktop")
    return None


def _infer_from_ua(low: str, host: str, *, is_mobile_ch: bool) -> tuple[str, str]:
    if "ipad" in low or "tablet" in low or "kindle" in low or "silk/" in low or "playbook" in low:
        return ("iPad" if "ipad" in low else ("Android" if "android" in low else "Tablet")), "tablet"
    if "iphone" in low or "ipod" in low:
        return "iPhone", "mobile"
    if "windows phone" in low:
        return "Windows", "mobile"
    if "android" in low:
        return "Android", ("mobile" if ("mobile" in low or is_mobile_ch) else "tablet")
    if "mobile" in low:
        return ("Linux" if "linux" in low else ""), "mobile"
    if "cros" in low:
        return "ChromeOS", "laptop"
    if "macintosh" in low or "mac os x" in low:
        return "macOS", "laptop"
    is_laptop_host = any(t in host for t in _HOSTNAME_LAPTOP_HINTS)
    if "windows" in low:
        return "Windows", ("laptop" if is_laptop_host else "desktop")
    if "linux" in low or "x11" in low:
        return "Linux", ("laptop" if is_laptop_host else "desktop")
    return "", ("laptop" if is_laptop_host else "unknown")


def _infer_platform_from_hints(
    ua: str,
    *,
    ch_platform: str = "",
    ch_mobile: str = "",
    ch_model: str = "",
    hostname: str = "",
) -> tuple[str, str]:
    """Return ``(os_label, device_type)`` combining User-Agent, Client Hints, and hostname clues."""
    plat = _strip_ch_quotes(ch_platform).lower()
    model = _strip_ch_quotes(ch_model).lower()
    mob = _strip_ch_quotes(ch_mobile).lower()
    host = (hostname or "").strip().lower().removesuffix(".local")
    low = (ua or "").strip().lower()
    is_mobile_ch = mob in ("?1", "1", "true")
    is_not_mobile_ch = mob in ("?0", "0", "false")

    hint_res = _infer_from_client_hints(
        plat,
        model,
        host,
        low,
        is_mobile_ch=is_mobile_ch,
        is_not_mobile_ch=is_not_mobile_ch,
    )
    if hint_res is not None:
        return hint_res
    if host:
        if any(tok in host for tok in _HOSTNAME_TABLET_HINTS):
            return ("iPad" if "ipad" in host else "Android"), "tablet"
        if any(tok in host for tok in _HOSTNAME_MOBILE_HINTS):
            return ("iPhone" if "iphone" in host else "Android"), "mobile"
    return _infer_from_ua(low, host, is_mobile_ch=is_mobile_ch)


def classify_device_type(
    ua: str,
    *,
    device_hint: str = "",
    ch_platform: str = "",
    ch_mobile: str = "",
    ch_model: str = "",
    hostname: str = "",
) -> str:
    """Classify a client into ``'mobile'``, ``'tablet'``, ``'laptop'``, ``'desktop'``, or ``'unknown'``."""
    _os_lbl, dtype = _infer_platform_from_hints(
        ua,
        ch_platform=ch_platform,
        ch_mobile=ch_mobile,
        ch_model=ch_model,
        hostname=hostname,
    )
    if dtype != "unknown":
        return dtype
    hint_low = (device_hint or "").lower()
    if "ipad" in hint_low:
        return "tablet"
    if "iphone" in hint_low or "android" in hint_low:
        return "mobile"
    if "macos" in hint_low or "chromeos" in hint_low:
        return "laptop"
    if "windows" in hint_low or "linux" in hint_low:
        return "desktop"
    return "unknown"


def classify_mac_unavailable_reason(ip: str, *, platform: str | None = None) -> str:
    """Return a concise explanation of why a client's hardware MAC address cannot be observed."""
    clean = (ip or "").strip().lower()
    if clean in ("127.0.0.1", "::1", "localhost"):
        return "loopback interface (no hardware MAC)"
    if ":" in clean:
        return "IPv6 neighbor table unavailable"
    plat = platform if platform is not None else sys.platform
    if plat.startswith("linux") and not Path("/proc/net/arp").is_file():
        return "OS ARP table unavailable"
    return "routed subnet or OS ARP restriction (LAN segment only)"


@dataclass
class ClientIdentity:
    """Cached metadata for a connected client IP."""

    ip: str
    display_name: str = ""
    device_id: str = ""
    hostname: str | None = None
    mac: str | None = None
    device_hint: str = ""
    device_type: str = "unknown"
    first_seen: float = field(default_factory=time.monotonic)
    last_seen: float = field(default_factory=time.monotonic)
    request_count: int = 0
    last_action: str | None = None
    _action_timestamps: deque[float] = field(default_factory=deque, repr=False)
    _resolved_at: float = 0.0
    _local_probed_at: float = 0.0
    _resolving: bool = False
    _ua_seen: str = ""
    _ch_platform: str = ""
    _ch_mobile: str = ""
    _ch_model: str = ""

    def record_action_ts(self, now: float) -> None:
        cutoff = now - _ACTION_RATE_WINDOW_S
        while self._action_timestamps and self._action_timestamps[0] < cutoff:
            self._action_timestamps.popleft()
        self._action_timestamps.append(now)
        while len(self._action_timestamps) > _MAX_ACTION_TIMESTAMPS:
            self._action_timestamps.popleft()

    def actions_per_min(self, now: float | None = None) -> int:
        cur = time.monotonic() if now is None else now
        cutoff = cur - _ACTION_RATE_WINDOW_S
        return sum(1 for ts in self._action_timestamps if ts >= cutoff)

    def format_log_tag(self) -> str:
        """Format a concise log identifier such as ``10.0.0.5 (name=..., host=..., mac=..., device=...)``."""
        extras: list[str] = []
        if self.display_name:
            extras.append(f"name={sanitize_terminal_text(self.display_name)}")
        if self.hostname:
            extras.append(f"host={sanitize_terminal_text(self.hostname)}")
        if self.mac:
            extras.append(f"mac={self.mac}")
        if self.device_hint:
            extras.append(f"device={sanitize_terminal_text(self.device_hint)}")
        if not extras:
            return self.ip
        return f"{self.ip} ({', '.join(extras)})"

    def to_public_dict(self) -> dict[str, Any]:
        """Serialize safe client telemetry for the debug API."""
        now = time.monotonic()
        return {
            "ip": self.ip,
            "display_name": self.display_name or self.ip[:MAX_DISPLAY_NAME_LEN],
            "device_id": self.device_id,
            "hostname": self.hostname,
            "mac": self.mac,
            "mac_unavailable_reason": "" if self.mac else classify_mac_unavailable_reason(self.ip),
            "vendor": lookup_mac_vendor(self.mac),
            "device": self.device_hint,
            "device_type": self.device_type
            if self.device_type != "unknown"
            else classify_device_type(
                self._ua_seen,
                device_hint=self.device_hint,
                ch_platform=self._ch_platform,
                ch_mobile=self._ch_mobile,
                ch_model=self._ch_model,
                hostname=self.hostname or "",
            ),
            "requests": self.request_count,
            "action_rate": self.actions_per_min(now),
            "last_action": self.last_action,
            "last_seen_ago_s": round(max(0.0, now - self.last_seen), 1),
        }


def parse_user_agent(
    ua: str,
    *,
    ch_platform: str = "",
    ch_mobile: str = "",
    ch_model: str = "",
    hostname: str = "",
) -> str:
    """Extract a short OS + browser label combining User-Agent, Client Hints, and hostname."""
    os_label, _dtype = _infer_platform_from_hints(
        ua,
        ch_platform=ch_platform,
        ch_mobile=ch_mobile,
        ch_model=ch_model,
        hostname=hostname,
    )
    if not ua and not os_label:
        return ""

    browser = ""
    if "Edg/" in ua or "EdgA/" in ua or "EdgiOS/" in ua:
        browser = "Edge"
    elif "Firefox/" in ua or "FxiOS/" in ua:
        browser = "Firefox"
    elif "CriOS/" in ua or ("Chrome/" in ua and "Chromium/" not in ua):
        browser = "Chrome"
    elif "Chromium/" in ua:
        browser = "Chromium"
    elif "Safari/" in ua and "Chrome/" not in ua:
        browser = "Safari"
    elif "curl/" in ua:
        browser = "curl"

    if os_label and browser:
        return f"{os_label}/{browser}"
    return os_label or browser


def parse_proc_net_arp(content: str, ip: str) -> str | None:
    """Extract a normalized MAC address for *ip* from Linux ``/proc/net/arp`` text."""
    for line in content.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 4 and parts[0] == ip:
            mac = parts[3].lower()
            if _MAC_RE.fullmatch(mac) and mac != _ZERO_MAC:
                return mac
    return None


def parse_dnsmasq_leases(content: str, ip: str) -> str | None:
    """Extract a client hostname for *ip* from dnsmasq lease file lines."""
    for line in content.splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[2] == ip:
            hostname = parts[3].strip()
            if hostname and hostname != "*":
                return hostname
    return None


def lookup_dhcp_lease_hostname(ip: str) -> str | None:
    """Best-effort hostname lookup from NetworkManager dnsmasq lease files on Linux."""
    lease_dir = Path("/var/lib/NetworkManager")
    if not lease_dir.is_dir():
        return None
    try:
        for lease_file in lease_dir.glob("dnsmasq-*.leases"):
            try:
                text = lease_file.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            found = parse_dnsmasq_leases(text, ip)
            if found:
                return found
    except OSError:
        return None
    return None


def lookup_mac_address(
    ip: str,
    *,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str | None:
    """Look up the MAC address for a neighbor *ip* using OS ARP tables."""
    if ip in ("127.0.0.1", "::1", "localhost") or ":" in ip:
        return None

    plat = platform if platform is not None else sys.platform
    if plat.startswith("linux"):
        arp_file = Path("/proc/net/arp")
        try:
            if arp_file.is_file():
                return parse_proc_net_arp(arp_file.read_text(encoding="utf-8", errors="ignore"), ip)
        except OSError:
            return None
        return None

    arp_bin = which("arp")
    if not arp_bin:
        return None
    cmd = [arp_bin, "-a", ip] if plat == "win32" else [arp_bin, "-n", ip]
    try:
        res = run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    match = _MAC_RE.search(res.stdout)
    if not match:
        return None
    mac = match.group(1).replace("-", ":").lower()
    return None if mac == _ZERO_MAC else mac


class ClientResolver:
    """Thread-safe cache for non-blocking client IP -> hostname / MAC / device hints."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 300.0,
        max_clients: int = 256,
        enable_dns: bool = True,
        platform: str | None = None,
        mac_lookup: Callable[[str], str | None] | None = None,
        lease_lookup: Callable[[str], str | None] | None = None,
        dns_lookup: Callable[[str], str | None] | None = None,
    ) -> None:
        self._ttl = ttl_seconds
        self._max_clients = max(1, max_clients)
        self._enable_dns = enable_dns
        self._platform = platform if platform is not None else sys.platform
        self._mac_lookup = mac_lookup or (lambda ip: lookup_mac_address(ip, platform=self._platform))
        self._lease_lookup = lease_lookup or (
            lookup_dhcp_lease_hostname if self._platform.startswith("linux") else (lambda _ip: None)
        )
        self._dns_lookup = dns_lookup or self._default_dns_lookup
        self._lock = threading.Lock()
        self._clients: OrderedDict[str, ClientIdentity] = OrderedDict()
        self._mac_miss_at: OrderedDict[str, float] = OrderedDict()
        self._name_seq: int = 0
        self._name_pool: list[str] = list(_ANIMALS)
        secrets.SystemRandom().shuffle(self._name_pool)

    def _assign_name_locked(self, ip: str) -> str:
        if ip in ("127.0.0.1", "::1", "localhost"):
            return "Host"
        self._name_seq += 1
        return generate_display_name(self._name_seq, pool=self._name_pool)

    def peek_display_name(self, ip: str) -> str | None:
        """Return an existing display name for *ip* without creating a new client entry."""
        if ip in ("127.0.0.1", "::1", "localhost"):
            return "Host"
        with self._lock:
            entry = self._clients.get(ip)
            return entry.display_name if (entry is not None and entry.display_name) else None

    def get_display_name(self, ip: str) -> str:
        """Return the server-assigned display name for *ip* (creating one if unseen)."""
        if ip in ("127.0.0.1", "::1", "localhost"):
            return "Host"
        with self._lock:
            entry = self._clients.get(ip)
            if entry is not None:
                if not entry.display_name:
                    entry.display_name = self._assign_name_locked(ip)
                return entry.display_name
            now = time.monotonic()
            while len(self._clients) >= self._max_clients:
                self._clients.popitem(last=False)
            name = self._assign_name_locked(ip)
            self._clients[ip] = ClientIdentity(ip=ip, display_name=name, first_seen=now, last_seen=now)
            return name

    def set_device_id(self, ip: str, device_id: str) -> None:
        """Associate a stable hashed *device_id* (from HttpOnly session cookie) with *ip*."""
        clean = (device_id or "").strip()[:32]
        if not clean:
            return
        with self._lock:
            entry = self._clients.get(ip)
            if entry is not None:
                entry.device_id = clean

    def merge_roamed_client(self, old_ip: str, new_ip: str, *, device_id: str = "") -> None:
        """Deduplicate a roaming client by migrating metadata from *old_ip* to *new_ip* and removing *old_ip*."""
        if not old_ip or old_ip == new_ip:
            if device_id:
                self.set_device_id(new_ip, device_id)
            return
        with self._lock:
            old_entry = self._clients.pop(old_ip, None)
            self._mac_miss_at.pop(old_ip, None)
            if old_entry is None:
                if device_id and new_ip in self._clients:
                    self._clients[new_ip].device_id = device_id[:32]
                return
            now = time.monotonic()
            new_entry = self._clients.get(new_ip)
            if new_entry is None:
                new_entry = ClientIdentity(
                    ip=new_ip,
                    display_name=old_entry.display_name or self._assign_name_locked(new_ip),
                    device_id=device_id[:32] or old_entry.device_id,
                    hostname=old_entry.hostname,
                    device_hint=old_entry.device_hint,
                    device_type=old_entry.device_type,
                    first_seen=old_entry.first_seen,
                    last_seen=now,
                    request_count=old_entry.request_count,
                    last_action=old_entry.last_action,
                    _action_timestamps=deque(old_entry._action_timestamps),
                    _ua_seen=old_entry._ua_seen,
                    _ch_platform=old_entry._ch_platform,
                    _ch_mobile=old_entry._ch_mobile,
                    _ch_model=old_entry._ch_model,
                )
                self._clients[new_ip] = new_entry
            else:
                if old_entry.display_name:
                    new_entry.display_name = old_entry.display_name
                if device_id or old_entry.device_id:
                    new_entry.device_id = (device_id or old_entry.device_id)[:32]
                new_entry.first_seen = min(new_entry.first_seen, old_entry.first_seen)
                new_entry.request_count += old_entry.request_count
                if not new_entry.device_hint and old_entry.device_hint:
                    new_entry.device_hint = old_entry.device_hint
                if new_entry.device_type == "unknown" and old_entry.device_type != "unknown":
                    new_entry.device_type = old_entry.device_type
                if not new_entry.hostname and old_entry.hostname:
                    new_entry.hostname = old_entry.hostname
                if not new_entry.last_action and old_entry.last_action:
                    new_entry.last_action = old_entry.last_action
                if old_entry._action_timestamps:
                    merged_ts = sorted(
                        list(old_entry._action_timestamps) + list(new_entry._action_timestamps)
                    )[-_MAX_ACTION_TIMESTAMPS:]
                    new_entry._action_timestamps = deque(merged_ts)
            self._clients.move_to_end(new_ip)

    def transfer_display_name(self, old_ip: str, new_ip: str) -> None:
        """Preserve a client's server-assigned display name across Wi-Fi IP roaming."""
        self.merge_roamed_client(old_ip, new_ip)

    def has_client(self, ip: str) -> bool:
        """Return True if *ip* has been observed in the client cache."""
        with self._lock:
            return ip in self._clients

    def is_enriched(self, ip: str, *, user_agent: str = "", now: float | None = None) -> bool:
        """Return True when *ip* completed enrichment within TTL and has a device hint if sent."""
        cur = time.monotonic() if now is None else now
        with self._lock:
            entry = self._clients.get(ip)
            if entry is None or entry._resolved_at <= 0.0:
                return False
            if (cur - entry._resolved_at) >= self._ttl:
                return False
            return not (user_agent and not entry.device_hint and entry._ua_seen != user_agent)

    @staticmethod
    def _default_dns_lookup(ip: str) -> str | None:
        if ip in ("127.0.0.1", "::1"):
            return "localhost"
        try:
            host, _, _ = socket.gethostbyaddr(ip)
            return sanitize_terminal_text(host) or None
        except OSError:
            return None

    @staticmethod
    def _reclassify_entry_locked(entry: ClientIdentity) -> None:
        hint = parse_user_agent(
            entry._ua_seen,
            ch_platform=entry._ch_platform,
            ch_mobile=entry._ch_mobile,
            ch_model=entry._ch_model,
            hostname=entry.hostname or "",
        )
        dtype = classify_device_type(
            entry._ua_seen,
            device_hint=hint or entry.device_hint,
            ch_platform=entry._ch_platform,
            ch_mobile=entry._ch_mobile,
            ch_model=entry._ch_model,
            hostname=entry.hostname or "",
        )
        if hint:
            entry.device_hint = hint
        if dtype != "unknown":
            entry.device_type = dtype

    def observe_client_hints(
        self,
        ip: str,
        *,
        ch_platform: str = "",
        ch_mobile: str = "",
        ch_model: str = "",
        user_agent: str = "",
    ) -> None:
        """Merge HTTP Sec-CH-UA-* Client Hints for *ip* and refine OS/device classification."""
        p = _strip_ch_quotes(ch_platform)
        m = _strip_ch_quotes(ch_mobile)
        mdl = _strip_ch_quotes(ch_model)
        if not (p or m or mdl):
            return
        with self._lock:
            entry = self._clients.get(ip)
            if entry is None:
                return
            changed = False
            if p and p != entry._ch_platform:
                entry._ch_platform = p
                changed = True
            if m and m != entry._ch_mobile:
                entry._ch_mobile = m
                changed = True
            if mdl and mdl != entry._ch_model:
                entry._ch_model = mdl
                changed = True
            if user_agent and not entry._ua_seen:
                entry._ua_seen = user_agent
                changed = True
            if changed:
                self._reclassify_entry_locked(entry)

    def observe(
        self,
        ip: str,
        *,
        user_agent: str = "",
        action_id: str | None = None,
        ch_platform: str = "",
        ch_mobile: str = "",
        ch_model: str = "",
    ) -> ClientIdentity:
        """Record a request from *ip* and return its current cached ``ClientIdentity``."""
        now = time.monotonic()
        p_hint = _strip_ch_quotes(ch_platform)
        m_hint = _strip_ch_quotes(ch_mobile)
        mdl_hint = _strip_ch_quotes(ch_model)
        needs_refresh = False
        needs_local_probe = False

        with self._lock:
            entry = self._clients.get(ip)
            if entry is None:
                while len(self._clients) >= self._max_clients:
                    self._clients.popitem(last=False)
                entry = ClientIdentity(
                    ip=ip,
                    display_name=self._assign_name_locked(ip),
                    first_seen=now,
                    last_seen=now,
                    _ua_seen=user_agent,
                    _ch_platform=p_hint,
                    _ch_mobile=m_hint,
                    _ch_model=mdl_hint,
                )
                self._reclassify_entry_locked(entry)
                self._clients[ip] = entry
            else:
                if not entry.display_name:
                    entry.display_name = self._assign_name_locked(ip)
                entry.last_seen = now
                if user_agent:
                    entry._ua_seen = user_agent
                if p_hint:
                    entry._ch_platform = p_hint
                if m_hint:
                    entry._ch_mobile = m_hint
                if mdl_hint:
                    entry._ch_model = mdl_hint
                self._reclassify_entry_locked(entry)
                self._clients.move_to_end(ip)
            entry.request_count += 1
            if action_id is not None:
                entry.last_action = action_id
                entry.record_action_ts(now)

            if self._platform.startswith("linux") and (
                entry._local_probed_at <= 0.0 or (now - entry._local_probed_at) >= self._ttl
            ):
                entry._local_probed_at = now
                needs_local_probe = True

            stale = entry._resolved_at <= 0.0 or (now - entry._resolved_at) >= self._ttl
            if stale and not entry._resolving:
                entry._resolving = True
                needs_refresh = True

            snapshot = ClientIdentity(
                ip=entry.ip,
                display_name=entry.display_name,
                hostname=entry.hostname,
                mac=entry.mac,
                device_hint=entry.device_hint,
                device_type=entry.device_type,
                first_seen=entry.first_seen,
                last_seen=entry.last_seen,
                request_count=entry.request_count,
                last_action=entry.last_action,
            )

        if needs_local_probe:
            # Perform local /proc/net/arp + DHCP lease reads outside self._lock.
            probed_mac = self._mac_lookup(ip)
            probed_host = self._lease_lookup(ip)
            with self._lock:
                cur_entry = self._clients.get(ip)
                if cur_entry is not None:
                    if probed_mac:
                        cur_entry.mac = probed_mac
                    if probed_host:
                        cur_entry.hostname = sanitize_terminal_text(probed_host)
                        self._reclassify_entry_locked(cur_entry)
                    snapshot = ClientIdentity(
                        ip=cur_entry.ip,
                        display_name=cur_entry.display_name,
                        hostname=cur_entry.hostname,
                        mac=cur_entry.mac,
                        device_hint=cur_entry.device_hint,
                        device_type=cur_entry.device_type,
                        first_seen=cur_entry.first_seen,
                        last_seen=cur_entry.last_seen,
                        request_count=cur_entry.request_count,
                        last_action=cur_entry.last_action,
                    )

        if needs_refresh:
            threading.Thread(
                target=self._enrich_async,
                args=(ip,),
                daemon=True,
            ).start()

        return snapshot

    def _enrich_async(self, ip: str) -> None:
        mac: str | None = None
        hostname: str | None = None
        try:
            now = time.monotonic()
            with self._lock:
                entry = self._clients.get(ip)
                already_probed = (
                    entry is not None
                    and entry._local_probed_at > 0.0
                    and (now - entry._local_probed_at) < self._ttl
                )
                cur_mac = entry.mac if entry is not None else None
                cur_host = entry.hostname if entry is not None else None
            mac = cur_mac if already_probed else (self._mac_lookup(ip) or cur_mac)
            hostname = cur_host if already_probed else (self._lease_lookup(ip) or cur_host)
            if not hostname and self._enable_dns:
                hostname = self._dns_lookup(ip)
        except Exception:
            pass
        finally:
            now = time.monotonic()
            with self._lock:
                entry = self._clients.get(ip)
                if entry is not None:
                    entry._local_probed_at = max(entry._local_probed_at, now)
                    if mac:
                        entry.mac = mac
                    if hostname:
                        entry.hostname = sanitize_terminal_text(hostname)
                        self._reclassify_entry_locked(entry)
                    entry._resolved_at = now
                    entry._resolving = False

    def touch_fast(self, ip: str, *, action_id: str | None = None) -> None:
        """Update timestamps/counters for an already-cached IP with zero parsing/copy overhead."""
        now = time.monotonic()
        with self._lock:
            entry = self._clients.get(ip)
            if entry is not None:
                entry.last_seen = now
                entry.request_count += 1
                if action_id is not None:
                    entry.last_action = action_id
                    entry.record_action_ts(now)
                self._clients.move_to_end(ip)
                return
        self.observe(ip, action_id=action_id)

    def resolve_mac_quick(self, ip: str) -> str | None:
        """Return cached MAC for *ip* (refreshing on TTL expiry), or run a throttled ARP lookup."""
        now = time.monotonic()
        with self._lock:
            entry = self._clients.get(ip)
            if (
                entry is not None
                and entry.mac is not None
                and entry._local_probed_at > 0.0
                and (now - entry._local_probed_at) < self._ttl
            ):
                return entry.mac
            miss_at = self._mac_miss_at.get(ip)
            if miss_at is not None and (now - miss_at) < 10.0:
                return None

        mac = self._mac_lookup(ip)
        with self._lock:
            entry = self._clients.get(ip)
            if mac:
                self._mac_miss_at.pop(ip, None)
                if entry is not None:
                    entry.mac = mac
                    entry._local_probed_at = now
            else:
                if ip in self._mac_miss_at:
                    self._mac_miss_at.move_to_end(ip)
                elif len(self._mac_miss_at) >= self._max_clients:
                    self._mac_miss_at.popitem(last=False)
                self._mac_miss_at[ip] = now
        return mac

    def snapshot_all(self) -> list[dict[str, Any]]:
        """Return safe snapshots of all observed clients ordered by most recently seen."""
        with self._lock:
            ordered = sorted(self._clients.values(), key=lambda c: c.last_seen, reverse=True)
            return [item.to_public_dict() for item in ordered]
