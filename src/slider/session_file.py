"""Local owner-only runtime session file and cross-platform process supervision helpers."""

from __future__ import annotations

import contextlib
from dataclasses import asdict, dataclass
import json
import logging
import os
from pathlib import Path
import signal
import sys
from typing import Any

from ._security import atomic_write_private_json
from .errors import SchemaVersionError

logger = logging.getLogger(__name__)

SESSION_SCHEMA_VERSION = 2


def default_state_dir() -> Path:
    """Return the XDG State / LocalAppData directory for local Slider runtime state."""
    env_override = os.environ.get("SLIDER_STATE_DIR", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    else:
        base = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))).expanduser()
    return base / "slider"


def default_session_path() -> Path:
    """Return the default path to the active local session JSON metadata file."""
    return default_state_dir() / "session.json"


def default_daemon_log_path() -> Path:
    """Return the default path to the detached background server log file."""
    return default_state_dir() / "server.log"


def resolve_loopback_connect_host(bind_host: str) -> str:
    """Map a bind address (such as ``0.0.0.0`` or ``::``) to a safe loopback connect host."""
    cleaned = bind_host.strip()
    if cleaned in ("", "0.0.0.0", "*"):
        return "127.0.0.1"
    if cleaned == "::":
        return "::1"
    return cleaned


@dataclass(slots=True)
class LocalSessionInfo:
    """Metadata describing an active local Slider instance."""

    pid: int
    host: str
    port: int
    connect_host: str
    is_tls: bool
    tls_sha256: str
    token: str
    ctl_secret: str
    invite_url: str
    mode: str
    admin_mode: str
    started_at: float
    hotspot: dict[str, Any] | None = None
    schema_version: int = SESSION_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LocalSessionInfo:
        raw_schema = data.get("schema_version")
        if raw_schema is None:
            # v1 session files omitted schema_version — migrate transparently.
            schema_ver = 1
            logger.info("Migrating legacy v1 local session file to schema v%d.", SESSION_SCHEMA_VERSION)
        elif isinstance(raw_schema, bool) or not isinstance(raw_schema, int) or raw_schema < 1:
            raise SchemaVersionError("session file", raw_schema, SESSION_SCHEMA_VERSION)
        elif raw_schema > SESSION_SCHEMA_VERSION:
            raise SchemaVersionError(
                "session file",
                raw_schema,
                SESSION_SCHEMA_VERSION,
                hint="A newer Slider instance wrote session.json. Upgrade Slider or stop the newer instance.",
            )
        else:
            schema_ver = raw_schema
        return cls(
            pid=int(data["pid"]),
            host=str(data.get("host", "0.0.0.0")),
            port=int(data["port"]),
            connect_host=str(data.get("connect_host", "127.0.0.1")),
            is_tls=bool(data.get("is_tls", False)),
            tls_sha256=str(data.get("tls_sha256", "")),
            token=str(data["token"]),
            ctl_secret=str(data["ctl_secret"]),
            invite_url=str(data.get("invite_url", "")),
            mode=str(data.get("mode", "presentation")),
            admin_mode=str(data.get("admin_mode", "first")),
            started_at=float(data.get("started_at", 0.0)),
            hotspot=data.get("hotspot") if isinstance(data.get("hotspot"), dict) else None,
            schema_version=schema_ver,
        )


def write_session_file(info: LocalSessionInfo, *, path: Path | None = None) -> Path:
    """Persist *info* atomically with ``0o600`` owner-only permissions on POSIX."""
    target = path or default_session_path()
    atomic_write_private_json(target, info.to_dict())
    return target


def read_session_file(
    *, path: Path | None = None, strict_schema: bool = False
) -> LocalSessionInfo | None:
    """Read and parse the active local session file, returning ``None`` when absent/invalid."""
    target = path or default_session_path()
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        return LocalSessionInfo.from_dict(data)
    except SchemaVersionError as exc:
        logger.warning("%s %s", exc.user_message, exc.hint)
        if strict_schema:
            raise
        return None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def remove_session_if_pid(pid: int, *, path: Path | None = None) -> None:
    """Delete the session file only when its stored ``pid`` matches *pid*."""
    target = path or default_session_path()
    existing = read_session_file(path=target)
    if existing is None or existing.pid != pid:
        return
    with contextlib.suppress(OSError):
        target.unlink()


def is_pid_alive(pid: int, *, platform: str | None = None) -> bool:
    """Return True if a process with OS *pid* appears to be running."""
    if pid <= 0:
        return False
    plat = platform or sys.platform
    if plat == "win32":
        import ctypes
        from ctypes import wintypes

        win_dll = getattr(ctypes, "WinDLL", None)
        if win_dll is None:
            return False
        kernel32 = win_dll("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL

        process_query_limited_info = 0x1000
        still_active = 259
        handle = kernel32.OpenProcess(process_query_limited_info, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            return bool(ok and exit_code.value == still_active)
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def terminate_pid(pid: int) -> bool:
    """Best-effort graceful termination signal to *pid* across POSIX and Windows."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        win_dll = getattr(ctypes, "WinDLL", None)
        if win_dll is None:
            return False
        kernel32 = win_dll("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel32.TerminateProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL

        process_terminate = 0x0001
        handle = kernel32.OpenProcess(process_terminate, False, pid)
        if not handle:
            return False
        try:
            return bool(kernel32.TerminateProcess(handle, 0))
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False
