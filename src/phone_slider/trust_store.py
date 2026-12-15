"""Persistent thread-safe local store of trusted client MAC addresses."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
from typing import Any

logger = logging.getLogger(__name__)

_MAC_SEP_RE = re.compile(r"^[0-9a-fA-F]{2}(?:[:-][0-9a-fA-F]{2}){5}$")
_ZERO_MAC = "00:00:00:00:00:00"
_BROADCAST_MAC = "ff:ff:ff:ff:ff:ff"


def normalize_mac(mac: str) -> str:
    """Normalize a colon/dash-separated MAC address to lowercase colon form."""
    cleaned = mac.strip()
    if not _MAC_SEP_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid MAC address: {mac!r}")
    normalized = cleaned.replace("-", ":").lower()
    if normalized in (_ZERO_MAC, _BROADCAST_MAC):
        raise ValueError(f"Cannot trust placeholder MAC address {normalized!r}.")
    return normalized


def default_trust_store_path() -> Path:
    """Return the XDG/AppData default path for persistent trusted devices JSON."""
    env_override = os.environ.get("PHONE_SLIDER_TRUST_STORE", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))).expanduser()
    return base / "phone_slider" / "trusted_devices.json"


@dataclass(frozen=True, slots=True)
class TrustedDevice:
    """Trusted client MAC entry persisted across server restarts."""

    mac: str
    label: str = ""
    trusted_at: str = ""

    def to_public_dict(self) -> dict[str, str]:
        return {
            "mac": self.mac,
            "label": self.label,
            "trusted_at": self.trusted_at,
        }


class TrustStore:
    """Thread-safe JSON store of permanently trusted LAN device MAC addresses."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path: Path | None = Path(path).expanduser() if path is not None else None
        self._lock = threading.Lock()
        self._devices: dict[str, TrustedDevice] = {}
        if self.path is not None:
            self._load()

    @classmethod
    def default(cls) -> TrustStore:
        return cls(default_trust_store_path())

    def _load(self) -> None:
        if self.path is None or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Could not load trust store %s: %s", self.path, exc)
            return
        items = raw.get("devices") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            return
        loaded: dict[str, TrustedDevice] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_mac = item.get("mac")
            if not isinstance(raw_mac, str):
                continue
            try:
                mac = normalize_mac(raw_mac)
            except ValueError:
                continue
            label = str(item.get("label") or "").strip()[:80]
            trusted_at = str(item.get("trusted_at") or "").strip()[:40]
            loaded[mac] = TrustedDevice(mac=mac, label=label, trusted_at=trusted_at)
        with self._lock:
            self._devices = loaded

    def _save_locked(self) -> None:
        if self.path is None:
            return
        payload: dict[str, Any] = {
            "version": 1,
            "devices": [dev.to_public_dict() for dev in sorted(self._devices.values(), key=lambda d: d.mac)],
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".trust_", suffix=".tmp", dir=str(self.path.parent))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, indent=2)
                    handle.write("\n")
                with contextlib.suppress(OSError):
                    os.chmod(tmp_path, 0o600)
                os.replace(tmp_path, self.path)
            except Exception:
                with contextlib.suppress(OSError):
                    tmp_path.unlink()
                raise
        except OSError as exc:
            logger.warning("Could not save trust store %s: %s", self.path, exc)

    def is_trusted(self, mac: str | None) -> bool:
        if not mac:
            return False
        try:
            normalized = normalize_mac(mac)
        except ValueError:
            return False
        with self._lock:
            return normalized in self._devices

    def trust(self, mac: str, *, label: str = "") -> TrustedDevice:
        normalized = normalize_mac(mac)
        clean_label = label.strip()[:80]
        now_iso = datetime.now(UTC).isoformat(timespec="seconds")
        with self._lock:
            existing = self._devices.get(normalized)
            entry = TrustedDevice(
                mac=normalized,
                label=clean_label or (existing.label if existing else ""),
                trusted_at=existing.trusted_at if existing and existing.trusted_at else now_iso,
            )
            self._devices[normalized] = entry
            self._save_locked()
            return entry

    def untrust(self, mac: str) -> bool:
        normalized = normalize_mac(mac)
        with self._lock:
            removed = self._devices.pop(normalized, None) is not None
            if removed:
                self._save_locked()
            return removed

    def list_devices(self) -> list[dict[str, str]]:
        with self._lock:
            return [
                dev.to_public_dict()
                for dev in sorted(self._devices.values(), key=lambda d: d.mac)
            ]
