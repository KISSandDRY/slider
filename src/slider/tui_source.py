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
        fuzzy: bool = False,
        limit: int = 250,
    ) -> dict[str, Any]: ...

    def clear_logs(self) -> int: ...

    def set_mode(self, mode: str) -> str: ...

    def set_join_policy(self, policy: str) -> str: ...

    def set_client_muted(self, target: str, muted: bool) -> str: ...

    def set_client_banned(self, ip: str, banned: bool) -> str: ...

    def release_ip_lock(self) -> str | None: ...

    def request_shutdown(self) -> None: ...


_FEATURE_NAMES: tuple[str, ...] = (
    "rehearsal",
    "handoff",
    "qa",
    "qa_mod",
    "reactions",
    "paint",
    "audio",
    "clipboard",
    "mdns",
    "mod_delegate",
    "privacy_audio",
    "privacy_dnd",
    "mute_all",
)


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
        fuzzy: bool = False,
        limit: int = 250,
    ) -> dict[str, Any]:
        return dict(
            self._server.state.log_buffer.snapshot_page(
                since=since,
                before=before,
                from_start=from_start,
                min_level=min_level,
                query=query,
                fuzzy=fuzzy,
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
        self._server.state.set_client_muted(cleaned, muted, caller_is_host=True)
        return f"{cleaned} {'muted' if muted else 'unmuted'}"

    def set_client_banned(self, ip: str, banned: bool) -> str:
        cleaned = ip.strip()
        self._server.state.set_client_banned(cleaned, banned, caller_is_host=True)
        return f"{cleaned} {'banned' if banned else 'unbanned'}"

    def kick_client(self, ip: str) -> str:
        cleaned = ip.strip()
        self._server.state.kick_client(cleaned, caller_is_host=True)
        return f"{cleaned} kicked"

    def set_lock_ip(self, locked: bool) -> bool:
        return self._server.state.set_lock_ip(bool(locked))

    def reset_admin_claim(self) -> str | None:
        return self._server.state.reset_admin_claim()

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

    def set_feature(self, feature: str, enabled: bool) -> dict[str, Any]:
        key = feature.strip().lower()
        st = self._server.state
        if key == "rehearsal":
            return st.control_rehearsal("enable" if enabled else "disable")
        if key == "handoff":
            return st.set_stage_handoff_enabled(enabled)
        if key == "qa":
            return st.set_qa_enabled(enabled)
        if key == "qa_mod":
            return st.set_qa_moderation(enabled)
        if key == "reactions":
            return st.set_reactions_enabled(enabled)
        if key == "paint":
            return {"enabled": st.set_client_paint_enabled(enabled)}
        if key == "audio":
            return st.set_remote_audio_enabled(enabled)
        if key == "clipboard":
            return {"enabled": st.set_clipboard_enabled(enabled)}
        if key == "mdns":
            return st.toggle_mdns(enabled)
        if key == "mod_delegate":
            return {"delegated": st.set_moderator_delegation(enabled)}
        if key == "privacy_audio":
            return st.set_privacy_guardrails(mute_audio=enabled)
        if key == "privacy_dnd":
            return st.set_privacy_guardrails(dnd=enabled)
        if key == "mute_all":
            st.set_all_clients_muted(enabled)
            return {"muted": enabled}
        raise ValueError(f"Unknown feature {feature!r}.")

    def set_monitor(self, monitor_id: str) -> str:
        return self._server.state.set_target_monitor(monitor_id)

    def set_auto_title_mode(self, mode: str) -> str:
        return self._server.state.set_auto_title_mode(mode)

    def set_client_role(self, ip: str, role: str) -> str:
        clean_role = role.strip().lower()
        self._server.state.set_client_role(ip.strip(), clean_role, caller_is_host=True)
        return f"{ip.strip()} role set to {clean_role}"

    def set_trusted_mac(self, mac: str, trusted: bool, label: str = "") -> str:
        clean_mac = mac.strip()
        self._server.state.trust_client(mac=clean_mac, trusted=trusted, label=label)
        return f"{'Trusted' if trusted else 'Removed trusted'} MAC {clean_mac}"

    def purge_session_now(self) -> dict[str, Any]:
        return self._server.state.retention.purge_now(reason="tui_manual")

    def export_debug_bundle(self, output_path: str = "") -> Path:
        from .cli_doctor import create_debug_bundle_bytes

        raw = create_debug_bundle_bytes(
            live_state=self._server.state,
            host=self._server.state.config.host,
            port=self._server.server_address[1],
        )
        if output_path.strip():
            dest = Path(output_path.strip()).expanduser()
        else:
            stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
            dest = Path.cwd() / f"slider-diagnostics-{stamp}.zip"
        dest.write_bytes(raw)
        return dest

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
