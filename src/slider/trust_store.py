"""Persistent thread-safe local store of trusted client MAC addresses."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
import re
import sys
import threading
from typing import Any

from ._security import atomic_write_private_json
from .errors import SchemaVersionError

logger = logging.getLogger(__name__)

TRUST_STORE_SCHEMA_VERSION = 1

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
    env_override = os.environ.get("SLIDER_TRUST_STORE", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))).expanduser()
    return base / "slider" / "trusted_devices.json"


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
        self._schema_read_only = False
        self.schema_notice: str = ""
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
        if not isinstance(raw, dict):
            return
        raw_ver = raw.get("version")
        if raw_ver is None:
            self.schema_notice = (
                f"Upgraded legacy trust store {self.path.name} to schema v{TRUST_STORE_SCHEMA_VERSION}."
            )
            logger.info("%s", self.schema_notice)
        elif (
            isinstance(raw_ver, bool)
            or not isinstance(raw_ver, int)
            or raw_ver > TRUST_STORE_SCHEMA_VERSION
        ):
            err = SchemaVersionError(
                "trusted devices store",
                raw_ver,
                TRUST_STORE_SCHEMA_VERSION,
                hint="Trust store opened read-only to avoid overwriting newer data; upgrade Slider.",
            )
            self._schema_read_only = True
            self.schema_notice = f"{err.user_message} {err.hint}"
            logger.warning("%s", self.schema_notice)
        items = raw.get("devices")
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
        if self.path is None or self._schema_read_only:
            return
        payload: dict[str, Any] = {
            "version": TRUST_STORE_SCHEMA_VERSION,
            "devices": [
                dev.to_public_dict() for dev in sorted(self._devices.values(), key=lambda d: d.mac)
            ],
        }
        try:
            atomic_write_private_json(self.path, payload)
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
            return [dev.to_public_dict() for dev in sorted(self._devices.values(), key=lambda d: d.mac)]
