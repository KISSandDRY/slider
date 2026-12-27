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


def classify_device_type(ua: str, *, device_hint: str = "") -> str:
    """Classify a client User-Agent into ``'mobile'``, ``'tablet'``, ``'laptop'``, ``'desktop'``, or ``'unknown'``."""
    raw = (ua or "").strip()
    low = raw.lower()
    if raw:
        if "ipad" in low or "tablet" in low or "kindle" in low or "silk/" in low or "playbook" in low:
            return "tablet"
        if "iphone" in low or "ipod" in low or "windows phone" in low or "mobile" in low:
            return "mobile"
        if "android" in low:
            # Android tablets omit the "Mobile" token in Chrome/Firefox/Edge UAs
            return "tablet"
        if "macintosh" in low or "mac os x" in low or "cros" in low:
            return "laptop"
        if "windows" in low or "linux" in low or "x11" in low:
            return "desktop"
    hint_low = (device_hint or "").lower()
    if "ipad" in hint_low:
        return "tablet"
    if "iphone" in hint_low or "android" in hint_low:
        return "mobile"
    if "macos" in hint_low:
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
            "hostname": self.hostname,
            "mac": self.mac,
            "mac_unavailable_reason": "" if self.mac else classify_mac_unavailable_reason(self.ip),
            "vendor": lookup_mac_vendor(self.mac),
            "device": self.device_hint,
            "device_type": self.device_type
            if self.device_type != "unknown"
            else classify_device_type(self._ua_seen, device_hint=self.device_hint),
            "requests": self.request_count,
            "action_rate": self.actions_per_min(now),
            "last_action": self.last_action,
            "last_seen_ago_s": round(max(0.0, now - self.last_seen), 1),
        }


def parse_user_agent(ua: str) -> str:
    """Extract a short OS + browser label from an HTTP User-Agent string."""
    if not ua:
        return ""

    os_label = ""
    if "iPhone" in ua:
        os_label = "iPhone"
    elif "iPad" in ua:
        os_label = "iPad"
    elif "Android" in ua:
        os_label = "Android"
    elif "Windows" in ua:
        os_label = "Windows"
    elif "Macintosh" in ua or "Mac OS X" in ua:
        os_label = "macOS"
    elif "Linux" in ua:
        os_label = "Linux"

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

    def transfer_display_name(self, old_ip: str, new_ip: str) -> None:
        """Preserve a client's server-assigned display name across Wi-Fi IP roaming."""
        with self._lock:
            old_entry = self._clients.get(old_ip)
            if old_entry is None or not old_entry.display_name:
                return
            name = old_entry.display_name
            new_entry = self._clients.get(new_ip)
            if new_entry is not None:
                new_entry.display_name = name
            else:
                now = time.monotonic()
                self._clients[new_ip] = ClientIdentity(
                    ip=new_ip, display_name=name, first_seen=now, last_seen=now
                )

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

    def observe(
        self,
        ip: str,
        *,
        user_agent: str = "",
        action_id: str | None = None,
    ) -> ClientIdentity:
        """Record a request from *ip* and return its current cached ``ClientIdentity``."""
        now = time.monotonic()
        device_hint = parse_user_agent(user_agent)
        device_type = classify_device_type(user_agent, device_hint=device_hint)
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
                    device_hint=device_hint,
                    device_type=device_type,
                    first_seen=now,
                    last_seen=now,
                    _ua_seen=user_agent,
                )
                self._clients[ip] = entry
            else:
                if not entry.display_name:
                    entry.display_name = self._assign_name_locked(ip)
                entry.last_seen = now
                if user_agent:
                    entry._ua_seen = user_agent
                if device_hint:
                    entry.device_hint = device_hint
                if device_type != "unknown":
                    entry.device_type = device_type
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
                    snapshot = ClientIdentity(
                        ip=cur_entry.ip,
                        display_name=cur_entry.display_name,
                        hostname=cur_entry.hostname,
                        mac=cur_entry.mac,
                        device_hint=cur_entry.device_hint,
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
