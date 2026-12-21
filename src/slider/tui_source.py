"""TUI data-source protocol and in-process ``DirectStateSource`` adapter."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from .config import MODE_ALIASES

if TYPE_CHECKING:
    from .server import SliderHTTPServer


class TuiDataSource(Protocol):
    """Unified interface for both in-process server TUI and detached daemon ``attach`` TUI."""

    @property
    def supports_detach(self) -> bool: ...

    @property
    def remote_url(self) -> str: ...

    @property
    def admin_url(self) -> str: ...

    @property
    def no_qr(self) -> bool: ...

    @property
    def hotspot_ssid(self) -> str: ...

    @property
    def hotspot_password(self) -> str: ...

    def get_snapshot(self) -> dict[str, Any]: ...

    def get_logs(
        self, *, since: int = 0, min_level: str = "ALL", limit: int = 300
    ) -> tuple[list[dict[str, Any]], int]: ...

    def get_logs_page(
        self,
        *,
        since: int = 0,
        before: int = 0,
        from_start: bool = False,
        min_level: str = "ALL",
        query: str = "",
        limit: int = 250,
    ) -> dict[str, Any]: ...

    def clear_logs(self) -> int: ...

    def set_mode(self, mode: str) -> str: ...

    def set_join_policy(self, policy: str) -> str: ...

    def set_client_muted(self, target: str, muted: bool) -> str: ...

    def set_client_banned(self, ip: str, banned: bool) -> str: ...

    def release_ip_lock(self) -> str | None: ...

    def request_shutdown(self) -> None: ...


class DirectStateSource:
    """In-process ``TuiDataSource`` wrapping a running ``SliderHTTPServer``."""

    def __init__(
        self,
        server: SliderHTTPServer,
        *,
        remote_url: str,
        tls_fingerprint: str = "",
        no_qr: bool = False,
        hotspot_ssid: str = "",
        hotspot_password: str = "",
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        self._server = server
        self._remote_url = remote_url
        self._tls_fingerprint = tls_fingerprint
        self._no_qr = no_qr
        self._hotspot_ssid = hotspot_ssid
        self._hotspot_password = hotspot_password
        self._on_quit = on_quit

    @property
    def supports_detach(self) -> bool:
        return False

    @property
    def remote_url(self) -> str:
        return self._remote_url

    @property
    def admin_url(self) -> str:
        return f"{self._remote_url.rstrip('/')}/admin"

    @property
    def no_qr(self) -> bool:
        return self._no_qr

    @property
    def hotspot_ssid(self) -> str:
        return self._hotspot_ssid

    @property
    def hotspot_password(self) -> str:
        return self._hotspot_password

    def get_snapshot(self) -> dict[str, Any]:
        snap = self._server.state.get_admin_snapshot()
        if self._tls_fingerprint and not snap.get("tls_sha256"):
            snap["tls_sha256"] = self._tls_fingerprint
        return snap

    def get_logs_page(
        self,
        *,
        since: int = 0,
        before: int = 0,
        from_start: bool = False,
        min_level: str = "ALL",
        query: str = "",
        limit: int = 250,
    ) -> dict[str, Any]:
        return dict(
            self._server.state.log_buffer.snapshot_page(
                since=since,
                before=before,
                from_start=from_start,
                min_level=min_level,
                query=query,
                limit=limit,
            )
        )

    def get_logs(
        self, *, since: int = 0, min_level: str = "ALL", limit: int = 300
    ) -> tuple[list[dict[str, Any]], int]:
        return self._server.state.log_buffer.snapshot(since=since, min_level=min_level, limit=limit)

    def clear_logs(self) -> int:
        return self._server.state.log_buffer.clear()

    def set_mode(self, mode: str) -> str:
        resolved = MODE_ALIASES.get(mode.strip().lower(), mode.strip().lower())
        return self._server.state.set_mode(resolved)

    def set_join_policy(self, policy: str) -> str:
        return self._server.state.set_join_policy(policy.strip().lower())

    def set_client_muted(self, target: str, muted: bool) -> str:
        cleaned = target.strip()
        if cleaned.lower() == "all":
            self._server.state.set_all_clients_muted(muted)
            return f"All clients {'muted' if muted else 'unmuted'}"
        self._server.state.set_client_muted(cleaned, muted)
        return f"{cleaned} {'muted' if muted else 'unmuted'}"

    def set_client_banned(self, ip: str, banned: bool) -> str:
        cleaned = ip.strip()
        self._server.state.set_client_banned(cleaned, banned)
        return f"{cleaned} {'banned' if banned else 'unbanned'}"

    def release_ip_lock(self) -> str | None:
        return self._server.state.release_ip_lock()

    def request_shutdown(self) -> None:
        if self._on_quit is not None:
            self._server.state.stop_event.set()
            self._on_quit()
        else:
            self._server.state.request_shutdown()
