"""TUI data-source protocol and in-process ``DirectStateSource`` adapter."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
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
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        self._server = server
        self._remote_url = remote_url
        self._tls_fingerprint = tls_fingerprint
        self._no_qr = no_qr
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

    def create_one_use_invite(self, *, role: str = "presenter") -> str:
        inv = self._server.state.create_short_lived_invite(
            ttl_seconds=120.0, max_uses=1, role=role, view="qa" if role == "viewer" else "presenter"
        )
        base = self._server.state.invite_url or self._remote_url
        tok = self._server.state.config.token
        origin = base.split(f"/{tok}", 1)[0].rstrip("/") if f"/{tok}" in base else base.rstrip("/")
        return f"{origin}/invite/{inv.token}"

    def toggle_join_pin(self) -> dict[str, Any]:
        currently = self._server.state.join_security.pin_required
        return self._server.state.set_join_pin(enabled=not currently)

    def rotate_token(self, *, kick_guests: bool = False) -> dict[str, Any]:
        return self._server.state.rotate_session_token(
            grace_seconds=0.0 if kick_guests else 60.0, kick_guests=kick_guests
        )

    def panic_clear_overlay(self) -> int:
        return self._server.state.panic_clear_overlay()

    def export_report(
        self,
        *,
        fmt: str = "md",
        scope: str = "combined",
        redact_pii: bool = True,
        output_path: str = "",
    ) -> Path:
        raw, _mime, ext = self._server.state.export_session_report(
            fmt=fmt, scope=scope, redact_pii=redact_pii
        )
        if output_path.strip():
            dest = Path(output_path.strip()).expanduser()
        else:
            stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
            suffix = f"-{scope}" if scope != "combined" else ""
            dest = Path.cwd() / f"slider-report{suffix}-{stamp}.{ext}"
        dest.write_bytes(raw)
        return dest

    def request_shutdown(self) -> None:
        if self._on_quit is not None:
            self._server.state.stop_event.set()
            self._on_quit()
        else:
            self._server.state.request_shutdown()
