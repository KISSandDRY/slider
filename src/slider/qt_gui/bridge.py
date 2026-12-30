"""Thread-safe backend bridge (In-Process ServerState + Detached Daemon) & QThreadPool runner."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from .. import __version__, format_version
from .._security import mask_token_in_text
from ..config import RemoteConfig, build_config
from ..ctl import ControlError, LoopbackControlClient, read_active_session
from ..presentation import load_deck
from ..session_file import LocalSessionInfo

logger = logging.getLogger(__name__)


def as_dict(val: Any) -> dict[str, Any]:
    """Return *val* when it is a dict, otherwise an empty dict."""
    return val if isinstance(val, dict) else {}


class CockpitBackend(Protocol):
    """Unified interface consumed by all Qt Cockpit pages (in-process or detached daemon)."""

    @property
    def is_daemon(self) -> bool: ...

    @property
    def is_ephemeral(self) -> bool: ...

    @property
    def is_standby(self) -> bool: ...

    @property
    def remote_url(self) -> str: ...

    def snapshot(self) -> dict[str, Any]: ...
    def invite_urls(self, *, snapshot: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def get_logs(
        self,
        *,
        since: int = 0,
        before: int = 0,
        level: str = "ALL",
        query: str = "",
        fuzzy: bool = False,
        limit: int = 400,
    ) -> dict[str, Any]: ...
    def clear_logs(self) -> int: ...
    def set_mode(self, mode: str) -> str: ...
    def set_join_policy(self, policy: str) -> str: ...
    def set_monitor(self, monitor: str) -> str: ...
    def list_monitors(self) -> list[dict[str, Any]]: ...
    def toggle_join_pin(
        self, enable: bool | None = None, *, pin: str | None = None
    ) -> dict[str, Any]: ...
    def rotate_token(self, *, kick_existing: bool = False) -> dict[str, Any]: ...
    def mint_one_use_invite(
        self, *, role: str = "presenter", ttl_seconds: float = 180.0
    ) -> dict[str, Any]: ...
    def release_ip_lock(self) -> str | None: ...
    def reset_admin_claim(self) -> dict[str, Any]: ...
    def stop_standby(self) -> dict[str, Any]: ...
    def start_from_standby(self) -> dict[str, Any]: ...
    def panic_clear_overlay(self) -> int: ...
    def purge_session(self) -> dict[str, Any]: ...
    def mute_client(self, ip: str, muted: bool, *, duration_s: float | None = None) -> None: ...
    def mute_all(self, muted: bool) -> None: ...
    def kick_client(self, ip: str) -> None: ...
    def ban_client(self, ip: str, banned: bool, *, duration_s: float | None = None) -> None: ...
    def set_client_role(self, ip: str, role: str) -> None: ...
    def set_client_paint_blocked(self, ip: str, blocked: bool) -> bool: ...
    def clear_client_paints(self, ip: str) -> int: ...
    def delete_stroke(self, stroke_id: str, *, slide_key: str | None = None) -> bool: ...
    def transfer_admin(self, ip: str, *, password: str | None = None) -> dict[str, Any]: ...
    def cancel_admin_transfer(self) -> bool: ...
    def trust_mac(self, mac: str, *, label: str = "") -> bool: ...
    def untrust_mac(self, mac: str) -> bool: ...
    def list_trusted_macs(self) -> list[dict[str, Any]]: ...
    def set_black_screen(self, blacked: bool) -> dict[str, Any]: ...
    def jump_to_slide(self, slide: int) -> int: ...
    def control_rehearsal(
        self, action: str, *, target_minutes: float | None = None, has_target: bool = False
    ) -> dict[str, Any]: ...
    def set_qa_enabled(self, enabled: bool) -> dict[str, Any]: ...
    def moderate_qa(self, qid: str, action: str, *, merge_into: str = "") -> dict[str, Any]: ...
    def set_feature_flag(self, flag: str, enabled: bool) -> dict[str, Any]: ...
    def update_retention(self, *, purge_on_exit: bool | None = None) -> dict[str, Any]: ...
    def set_lock_ip(self, locked: bool) -> bool: ...
    def apply_live_config(self, opts: dict[str, Any]) -> dict[str, Any]: ...
    def export_report(
        self, *, scope: str, fmt: str, redact: bool, dest: Path | None = None
    ) -> tuple[str, Path | None]: ...
    def current_slide_thumbnail(self) -> bytes | None: ...
    def slide_review_data(self, slide_num: int | None = None) -> dict[str, Any]: ...
    def stop_server(self) -> None: ...


class InProcessBackend:
    """Direct adapter backed by the live in-process ``SliderHTTPServer`` & ``ServerState``."""

    def __init__(
        self,
        server: Any,
        *,
        remote_url: str,
        hot_reload_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        standby_fns: tuple[
            Callable[[], dict[str, Any]], Callable[[], dict[str, Any]], Callable[[], bool]
        ]
        | None = None,
    ) -> None:
        self.server = server
        self.state = server.state
        self._remote_url = remote_url
        self._hot_reload_fn = hot_reload_fn
        self._standby_fns = standby_fns

    @property
    def is_daemon(self) -> bool:
        return False

    @property
    def is_ephemeral(self) -> bool:
        return bool(getattr(self.state.config, "ephemeral", False))

    @property
    def is_standby(self) -> bool:
        if self._standby_fns is not None:
            return bool(self._standby_fns[2]())
        return False

    @property
    def remote_url(self) -> str:
        return str(getattr(self.state, "invite_url", "") or self._remote_url)

    def snapshot(self) -> dict[str, Any]:
        return dict(self.state.get_admin_snapshot())

    def invite_urls(self, *, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
        snap = snapshot if isinstance(snapshot, dict) else self.snapshot()
        base = str(snap.get("invite_url") or self.remote_url).rstrip("/")
        mdns = str(snap.get("mdns_url") or getattr(self.state, "mdns_url", "") or "").rstrip("/")
        role_links = as_dict(snap.get("role_links"))
        return {
            "remote": f"{base}/",
            "admin": str(role_links.get("admin") or f"{base}/admin"),
            "mdns": f"{mdns}/" if mdns else "",
            "presenter": f"{base}/",
            "co_presenter": str(role_links.get("presenter") or f"{base}/?role=presenter"),
            "moderator": str(role_links.get("moderator") or f"{base}/?role=moderator"),
            "viewer": str(role_links.get("viewer") or f"{base}/?role=viewer&view=qa"),
            "qa": f"{base}/?view=qa",
            "confidence": f"{base}/?view=confidence",
            "tls_sha256": str(snap.get("tls_sha256") or getattr(self.state, "tls_sha256", "") or ""),
        }

    def get_logs(
        self,
        *,
        since: int = 0,
        before: int = 0,
        level: str = "ALL",
        query: str = "",
        fuzzy: bool = False,
        limit: int = 400,
    ) -> dict[str, Any]:
        buf = getattr(self.state, "log_buffer", None)
        if buf is None:
            return {
                "entries": [],
                "latest_seq": since,
                "oldest_seq": 0,
                "has_older": False,
                "total_count": 0,
            }
        page = buf.snapshot_page(
            since=since,
            before=before,
            min_level=level,
            query=query,
            fuzzy=fuzzy,
            limit=limit,
        )
        if isinstance(page, dict):
            return {
                "entries": list(page.get("entries") or []),
                "latest_seq": int(page.get("latest_seq") or since),
                "oldest_seq": int(page.get("oldest_seq") or 0),
                "has_older": bool(page.get("has_older", False)),
                "total_count": int(page.get("total_count") or 0),
            }
        return {
            "entries": list(getattr(page, "entries", [])),
            "latest_seq": int(getattr(page, "latest_seq", since)),
            "oldest_seq": int(getattr(page, "oldest_seq", 0)),
            "has_older": bool(getattr(page, "has_older", False)),
            "total_count": int(getattr(page, "total_count", 0)),
        }

    def clear_logs(self) -> int:
        buf = getattr(self.state, "log_buffer", None)
        if buf is None:
            return 0
        return int(buf.clear())

    def set_mode(self, mode: str) -> str:
        return str(self.state.set_mode(mode))

    def set_join_policy(self, policy: str) -> str:
        return str(self.state.set_join_policy(policy))

    def set_monitor(self, monitor: str) -> str:
        return str(self.state.set_target_monitor(monitor))

    def list_monitors(self) -> list[dict[str, Any]]:
        return list(self.state.list_monitors())

    def toggle_join_pin(self, enable: bool | None = None, *, pin: str | None = None) -> dict[str, Any]:
        snap = self.snapshot()
        sec = as_dict(snap.get("security"))
        pin_info = as_dict(sec.get("pin"))
        current = bool(pin_info.get("enabled", sec.get("pin_enabled", False)))
        want = (not current) if enable is None else bool(enable)
        return dict(self.state.set_join_pin(enabled=want, pin=pin))

    def rotate_token(self, *, kick_existing: bool = False) -> dict[str, Any]:
        res = self.state.rotate_session_token(
            grace_seconds=0.0 if kick_existing else 60.0,
            kick_guests=bool(kick_existing),
            caller_ip="127.0.0.1",
        )
        new_tok = str(res.get("new_token") or res.get("token") or self.state.config.token)
        out = dict(res)
        out.setdefault("token", new_tok)
        parsed = urlsplit(self.remote_url)
        if parsed.scheme and parsed.netloc:
            self._remote_url = f"{parsed.scheme}://{parsed.netloc}/{new_tok}/"
            self.state.invite_url = self._remote_url
        if self.state.mdns_url:
            mp = urlsplit(self.state.mdns_url)
            if mp.scheme and mp.netloc:
                self.state.mdns_url = f"{mp.scheme}://{mp.netloc}/{new_tok}/"
        return out

    def mint_one_use_invite(
        self, *, role: str = "presenter", ttl_seconds: float = 180.0
    ) -> dict[str, Any]:
        ttl = max(30.0, min(86400.0, float(ttl_seconds)))
        inv = self.state.create_short_lived_invite(
            ttl_seconds=ttl,
            max_uses=1,
            role=role,
            view="qa" if role == "viewer" else "presenter",
            label=f"GUI {role}",
        )
        base = self.remote_url.rstrip("/")
        parsed = urlsplit(base)
        origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else base
        url = f"{origin}/invite/{inv.token}"
        return {
            "url": url,
            "id": inv.id,
            "role": inv.role,
            "ttl_seconds": int(ttl),
            "expires_at_wall": inv.expires_at_wall,
        }

    def release_ip_lock(self) -> str | None:
        rel = self.state.release_ip_lock()
        return str(rel) if rel else None

    def reset_admin_claim(self) -> dict[str, Any]:
        return dict(self.state.reset_admin_claim())

    def stop_standby(self) -> dict[str, Any]:
        if self._standby_fns is not None:
            return dict(self._standby_fns[0]())
        self.stop_server()
        return {"ok": True, "standby": False}

    def start_from_standby(self) -> dict[str, Any]:
        if self._standby_fns is not None:
            res = dict(self._standby_fns[1]())
            if res.get("url"):
                self._remote_url = str(res["url"])
            return res
        return {"ok": False, "standby": False}

    def panic_clear_overlay(self) -> int:
        return int(self.state.panic_clear_overlay())

    def purge_session(self) -> dict[str, Any]:
        return dict(self.state.purge_session_data(reason="gui-manual"))

    def mute_client(self, ip: str, muted: bool, *, duration_s: float | None = None) -> None:
        self.state.set_client_muted(ip, muted, duration_s=duration_s, caller_is_host=True)

    def mute_all(self, muted: bool) -> None:
        self.state.set_all_clients_muted(muted)

    def kick_client(self, ip: str) -> None:
        self.state.kick_client(ip, caller_is_host=True)

    def ban_client(self, ip: str, banned: bool, *, duration_s: float | None = None) -> None:
        self.state.set_client_banned(ip, banned, duration_s=duration_s, caller_is_host=True)

    def set_client_role(self, ip: str, role: str) -> None:
        self.state.set_client_role(ip, role, caller_is_host=True)

    def set_client_paint_blocked(self, ip: str, blocked: bool) -> bool:
        return bool(self.state.set_client_paint_blocked(ip, blocked, caller_is_host=True))

    def clear_client_paints(self, ip: str) -> int:
        return int(self.state.clear_client_annotations(ip))

    def delete_stroke(self, stroke_id: str, *, slide_key: str | None = None) -> bool:
        return bool(self.state.delete_annotation_stroke(stroke_id, slide_key=slide_key))

    def export_rehearsal_replay(self) -> dict[str, Any]:
        import base64

        pres = self.state.presentation
        deck = pres.deck if pres is not None else None
        thumbs: dict[int, str] = {}
        if deck is not None and deck.thumbs_ready:
            for s in deck.slides:
                raw = deck.get_thumbnail_bytes(s.number)
                if raw:
                    thumbs[s.number] = base64.b64encode(raw).decode("ascii")
        return dict(
            self.state.rehearsal.export_replay_dict(
                deck_name=deck.source_path.name if deck is not None else "",
                total_slides=pres.total_slides if pres is not None else None,
                slide_thumbnails=thumbs,
            )
        )

    def load_rehearsal_replay(self, payload: dict[str, Any]) -> dict[str, Any]:
        return dict(self.state.rehearsal.load_replay_dict(payload))

    def transfer_admin(self, ip: str, *, password: str | None = None) -> dict[str, Any]:
        if password is not None:
            self.state.config.transfer_password = password.strip() or None
        return dict(self.state.request_admin_transfer(ip, from_ip="127.0.0.1"))

    def cancel_admin_transfer(self) -> bool:
        return bool(self.state.cancel_admin_transfer())

    def trust_mac(self, mac: str, *, label: str = "") -> bool:
        res = self.state.trust_client(mac=mac, trusted=True, label=label)
        return bool(res.get("trusted", True))

    def untrust_mac(self, mac: str) -> bool:
        res = self.state.trust_client(mac=mac, trusted=False)
        return not bool(res.get("trusted", False))

    def list_trusted_macs(self) -> list[dict[str, Any]]:
        snap = self.snapshot()
        raw = snap.get("trusted_macs") or []
        return [item if isinstance(item, dict) else {"mac": str(item)} for item in raw]

    def set_black_screen(self, blacked: bool) -> dict[str, Any]:
        action = self.state.get_action("blank")
        pres = self.state.presentation
        if pres.is_blacked != bool(blacked) and action is not None:
            self.state.trigger_action(action, client_ip="127.0.0.1", user_agent="Slider-GUI")
        return {"blacked": bool(pres.is_blacked), "is_slideshow": bool(pres.is_in_slideshow)}

    def jump_to_slide(self, slide: int) -> int:
        return int(self.state.jump_to_slide(int(slide), client_ip="127.0.0.1", user_agent="Slider-GUI"))

    def control_rehearsal(
        self, action: str, *, target_minutes: float | None = None, has_target: bool = False
    ) -> dict[str, Any]:
        return dict(
            self.state.control_rehearsal(action, target_minutes=target_minutes, has_target=has_target)
        )

    def set_qa_enabled(self, enabled: bool) -> dict[str, Any]:
        return dict(self.state.set_qa_enabled(bool(enabled)))

    def moderate_qa(self, qid: str, action: str, *, merge_into: str = "") -> dict[str, Any]:
        if action == "merge" and merge_into:
            return dict(self.state.merge_qa_questions(qid, merge_into, is_admin=True))
        return dict(
            self.state.moderate_qa_question(
                qid, action=action, client_ip="127.0.0.1", user_agent="Slider-GUI", is_admin=True
            )
        )

    def set_feature_flag(self, flag: str, enabled: bool) -> dict[str, Any]:
        handlers: dict[str, Callable[[bool], Any]] = {
            "client_paint": self.state.set_client_paint_enabled,
            "clipboard": self.state.set_clipboard_enabled,
            "audio_stream": self.state.set_remote_audio_enabled,
            "mdns": self.state.toggle_mdns,
            "mod_can_mute": self.state.set_moderator_delegation,
            "qa_moderation": self.state.set_qa_moderation,
            "qa_anon": self.state.set_qa_anonymous_to_moderators,
            "privacy_guard": lambda v: self.state.set_privacy_guardrails(mute_audio=v, dnd=v),
            "handoff": self.state.set_stage_handoff_enabled,
            "reactions": self.state.set_reactions_enabled,
        }
        fn = handlers.get(flag)
        if fn is None:
            raise ValueError(f"Unknown feature flag: {flag}")
        res = fn(bool(enabled))
        return dict(res) if isinstance(res, dict) else {"ok": True, flag: bool(enabled)}

    def update_retention(self, *, purge_on_exit: bool | None = None) -> dict[str, Any]:
        return dict(self.state.update_retention_policy(purge_on_exit=purge_on_exit))

    def set_lock_ip(self, locked: bool) -> bool:
        return bool(self.state.set_lock_ip(bool(locked)))

    def apply_live_config(self, opts: dict[str, Any]) -> dict[str, Any]:
        if self._hot_reload_fn is not None:
            res = self._hot_reload_fn(opts)
            if isinstance(res, dict) and res.get("url"):
                self._remote_url = str(res["url"])
            return dict(res) if isinstance(res, dict) else {"ok": True}
        return dict(self.state.apply_live_runtime_options(opts))

    def load_deck_file(self, deck_path: str) -> dict[str, Any]:
        deck = load_deck(Path(deck_path).expanduser())
        self.state.presentation.deck = deck
        self.state.presentation.update_bounds(total_slides=deck.total_slides)
        self.state.notify_state_changed()
        return {"loaded": True, "slides": deck.total_slides, "name": deck.deck_title}

    def export_report(
        self, *, scope: str, fmt: str, redact: bool, dest: Path | None = None
    ) -> tuple[str, Path | None]:
        raw, _mime, _ext = self.state.export_session_report(fmt=fmt, scope=scope, redact_pii=redact)
        content = raw.decode("utf-8", errors="replace")
        if dest is not None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
            with contextlib.suppress(OSError):
                dest.chmod(0o600)
            return content, dest
        return content, None

    def current_slide_thumbnail(self) -> bytes | None:
        pres = self.state.presentation
        if pres.deck is None:
            return None
        slide_num = max(1, int(pres.current_slide or 1))
        thumb = pres.deck.get_thumbnail_bytes(slide_num)
        return bytes(thumb) if thumb else None

    def slide_review_data(self, slide_num: int | None = None) -> dict[str, Any]:
        return dict(self.state.get_slide_review_data(slide_num))

    def stop_server(self) -> None:
        self.state.request_shutdown()


class DaemonBackend:
    """Adapter controlling a detached ``slider -d`` daemon over TLS-pinned loopback HTTP."""

    def __init__(self, session: LocalSessionInfo) -> None:
        self.session = session
        self.client = LoopbackControlClient(session)
        self._remote_url = session.invite_url

    @classmethod
    def try_detect(cls, *, exclude_pid: int | None = None) -> DaemonBackend | None:
        skip_pid = os.getpid() if exclude_pid is None else exclude_pid
        try:
            session = read_active_session()
            if skip_pid and session.pid == skip_pid:
                return None
            return cls(session)
        except ControlError:
            return None

    @property
    def is_daemon(self) -> bool:
        return True

    @property
    def is_ephemeral(self) -> bool:
        return False

    @property
    def is_standby(self) -> bool:
        return False

    @property
    def remote_url(self) -> str:
        return self._remote_url

    def snapshot(self) -> dict[str, Any]:
        return self.client.get_state()

    def invite_urls(self, *, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
        if isinstance(snapshot, dict) and snapshot.get("invite_url"):
            base = str(snapshot.get("invite_url") or self._remote_url).rstrip("/")
            self._remote_url = f"{base}/"
            links = as_dict(snapshot.get("role_links"))
            mdns = str(snapshot.get("mdns_url") or "").rstrip("/")
            return {
                "remote": f"{base}/",
                "admin": str(links.get("admin") or f"{base}/admin"),
                "mdns": f"{mdns}/" if mdns else "",
                "presenter": f"{base}/",
                "co_presenter": str(links.get("presenter") or f"{base}/?role=presenter"),
                "moderator": str(links.get("moderator") or f"{base}/?role=moderator"),
                "viewer": str(links.get("viewer") or f"{base}/?role=viewer&view=qa"),
                "qa": f"{base}/?view=qa",
                "confidence": f"{base}/?view=confidence",
                "tls_sha256": str(snapshot.get("tls_sha256") or self.session.tls_sha256 or ""),
            }
        inv = self.client.get_invite()
        base = str(inv.get("url") or self._remote_url).rstrip("/")
        self._remote_url = f"{base}/"
        links = inv.get("role_links") or inv.get("role_urls") or inv.get("deep_links") or {}
        return {
            "remote": f"{base}/",
            "admin": str(links.get("admin") or f"{base}/admin"),
            "mdns": str(inv.get("mdns_url") or ""),
            "presenter": links.get("presenter", f"{base}/"),
            "co_presenter": links.get("co_presenter", links.get("presenter", f"{base}/?role=presenter")),
            "moderator": links.get("moderator", f"{base}/?role=moderator"),
            "viewer": links.get("viewer", f"{base}/?role=viewer&view=qa"),
            "qa": f"{base}/?view=qa",
            "confidence": f"{base}/?view=confidence",
            "tls_sha256": str(self.session.tls_sha256 or ""),
        }

    def get_logs(
        self,
        *,
        since: int = 0,
        before: int = 0,
        level: str = "ALL",
        query: str = "",
        fuzzy: bool = False,
        limit: int = 400,
    ) -> dict[str, Any]:
        return self.client.get_logs_page(
            since=since, before=before, level=level, query=query, fuzzy=fuzzy, limit=limit
        )

    def clear_logs(self) -> int:
        return self.client.clear_logs()

    def set_mode(self, mode: str) -> str:
        return self.client.set_mode(mode)

    def set_join_policy(self, policy: str) -> str:
        return self.client.set_join_policy(policy)

    def set_monitor(self, monitor: str) -> str:
        res = self.client._request_json("POST", "api/monitor", body={"monitor": monitor})
        return str(res.get("monitor", monitor))

    def list_monitors(self) -> list[dict[str, Any]]:
        res = self.client._request_json("GET", "api/monitors")
        raw = res.get("monitors") or []
        return [dict(m) for m in raw if isinstance(m, dict)]

    def toggle_join_pin(self, enable: bool | None = None, *, pin: str | None = None) -> dict[str, Any]:
        if enable is None and pin is None:
            return self.client.toggle_join_pin()
        body: dict[str, Any] = {"enabled": bool(enable)}
        if pin is not None:
            body["pin"] = pin
        return self.client._request_json("POST", "api/admin/security/pin", body=body)

    def rotate_token(self, *, kick_existing: bool = False) -> dict[str, Any]:
        res = self.client.rotate_token(kick_guests=bool(kick_existing))
        if self.session.invite_url:
            self._remote_url = self.session.invite_url
        return res

    def mint_one_use_invite(
        self, *, role: str = "presenter", ttl_seconds: float = 180.0
    ) -> dict[str, Any]:
        raw: Any = self.client.create_one_use_invite(role=role, ttl_seconds=ttl_seconds)
        if not isinstance(raw, dict):
            return {
                "url": str(raw or ""),
                "id": "",
                "role": role,
                "ttl_seconds": int(ttl_seconds),
                "expires_at_wall": None,
            }
        inv_raw = raw.get("invite")
        inv: dict[str, Any] = inv_raw if isinstance(inv_raw, dict) else {}
        return {
            "url": str(raw.get("url") or ""),
            "id": str(inv.get("id") or ""),
            "role": role,
            "ttl_seconds": int(ttl_seconds),
            "expires_at_wall": inv.get("expires_at_wall"),
        }

    def release_ip_lock(self) -> str | None:
        return self.client.release_ip_lock()

    def reset_admin_claim(self) -> dict[str, Any]:
        return self.client._request_json("POST", "api/admin/reset-admin", body={})

    def stop_standby(self) -> dict[str, Any]:
        self.stop_server()
        return {"ok": True, "standby": False}

    def start_from_standby(self) -> dict[str, Any]:
        return {"ok": False, "standby": False}

    def panic_clear_overlay(self) -> int:
        return self.client.panic_clear_overlay()

    def purge_session(self) -> dict[str, Any]:
        return self.client._request_json("POST", "api/admin/retention/purge", body={})

    def mute_client(self, ip: str, muted: bool, *, duration_s: float | None = None) -> None:
        body: dict[str, Any] = {"ip": ip, "muted": bool(muted)}
        if duration_s is not None:
            body["duration_s"] = float(duration_s)
        self.client._request_json("POST", "api/admin/clients/mute", body=body)

    def mute_all(self, muted: bool) -> None:
        self.client.set_client_muted("all", muted)

    def kick_client(self, ip: str) -> None:
        self.client.kick_client(ip)

    def ban_client(self, ip: str, banned: bool, *, duration_s: float | None = None) -> None:
        body: dict[str, Any] = {"ip": ip, "banned": bool(banned)}
        if duration_s is not None:
            body["duration_s"] = float(duration_s)
        self.client._request_json("POST", "api/admin/clients/ban", body=body)

    def set_client_role(self, ip: str, role: str) -> None:
        self.client._request_json("POST", "api/admin/clients/role", body={"ip": ip, "role": role})

    def set_client_paint_blocked(self, ip: str, blocked: bool) -> bool:
        res = self.client._request_json(
            "POST", "api/admin/clients/paint-block", body={"ip": ip, "blocked": bool(blocked)}
        )
        return bool(res.get("blocked", blocked))

    def clear_client_paints(self, ip: str) -> int:
        res = self.client._request_json("POST", "api/admin/annotations/clear-client", body={"ip": ip})
        return int(res.get("removed", res.get("cleared", 0)))

    def delete_stroke(self, stroke_id: str, *, slide_key: str | None = None) -> bool:
        return self.client.delete_annotation_stroke(stroke_id, slide_key=slide_key)

    def transfer_admin(self, ip: str, *, password: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"ip": ip}
        if password:
            payload["password"] = password
        return self.client._request_json("POST", "api/admin/transfer", body=payload)

    def cancel_admin_transfer(self) -> bool:
        res = self.client._request_json("POST", "api/admin/transfer/cancel", body={})
        return bool(res.get("ok", True))

    def trust_mac(self, mac: str, *, label: str = "") -> bool:
        res = self.client._request_json(
            "POST", "api/admin/trust", body={"mac": mac, "trusted": True, "label": label}
        )
        return bool(res.get("ok", True))

    def untrust_mac(self, mac: str) -> bool:
        res = self.client._request_json("POST", "api/admin/trust", body={"mac": mac, "trusted": False})
        return bool(res.get("ok", True))

    def list_trusted_macs(self) -> list[dict[str, Any]]:
        snap = self.snapshot()
        raw = snap.get("trusted_devices") or snap.get("trusted_macs") or []
        return [item if isinstance(item, dict) else {"mac": str(item)} for item in raw]

    def set_black_screen(self, blacked: bool) -> dict[str, Any]:
        return self.client._request_json("POST", "api/trigger/blank", body={})

    def jump_to_slide(self, slide: int) -> int:
        res = self.client._request_json("POST", "api/jump", body={"slide": int(slide)})
        return int(res.get("current_slide", res.get("slide", slide)))

    def control_rehearsal(
        self, action: str, *, target_minutes: float | None = None, has_target: bool = False
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"action": action}
        if has_target:
            body["target_minutes"] = target_minutes
        return self.client._request_json("POST", "api/admin/rehearsal", body=body)

    def set_qa_enabled(self, enabled: bool) -> dict[str, Any]:
        return self.client._request_json("POST", "api/admin/qa/toggle", body={"enabled": bool(enabled)})

    def moderate_qa(self, qid: str, action: str, *, merge_into: str = "") -> dict[str, Any]:
        if action == "merge" and merge_into:
            return self.client._request_json(
                "POST", "api/admin/qa/merge", body={"source_id": qid, "target_id": merge_into}
            )
        return self.client._request_json(
            "POST", "api/admin/qa/update", body={"id": qid, "action": action}
        )

    def set_feature_flag(self, flag: str, enabled: bool) -> dict[str, Any]:
        if flag == "privacy_guard":
            return self.client._request_json(
                "POST",
                "api/admin/privacy",
                body={"mute_audio": bool(enabled), "dnd": bool(enabled)},
            )
        endpoint_map = {
            "client_paint": ("api/admin/paint/toggle", "enabled"),
            "clipboard": ("api/admin/clipboard/toggle", "enabled"),
            "audio_stream": ("api/admin/audio/toggle", "enabled"),
            "mdns": ("api/admin/mdns/toggle", "enabled"),
            "mod_can_mute": ("api/admin/clients/moderator-delegation", "enabled"),
            "qa_moderation": ("api/admin/qa/moderation", "enabled"),
            "qa_anon": ("api/admin/qa/anonymous", "enabled"),
            "handoff": ("api/admin/handoff/toggle", "enabled"),
            "reactions": ("api/admin/reactions/toggle", "enabled"),
        }
        spec = endpoint_map.get(flag)
        if spec is None:
            raise ValueError(f"Unknown feature flag: {flag}")
        path, key = spec
        return self.client._request_json("POST", path, body={key: bool(enabled)})

    def update_retention(self, *, purge_on_exit: bool | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if purge_on_exit is not None:
            body["purge_on_exit"] = bool(purge_on_exit)
        return self.client._request_json("POST", "api/admin/retention", body=body)

    def set_lock_ip(self, locked: bool) -> bool:
        res = self.client._request_json("POST", "api/admin/ip-lock", body={"lock_ip": bool(locked)})
        return bool(res.get("lock_ip", locked))

    def apply_live_config(self, opts: dict[str, Any]) -> dict[str, Any]:
        res = self.client._request_json("POST", "api/admin/config/live", body=dict(opts))
        return dict(res.get("result") or res)

    def export_report(
        self, *, scope: str, fmt: str, redact: bool, dest: Path | None = None
    ) -> tuple[str, Path | None]:
        raw = self.client._request_bytes(
            "GET",
            f"api/admin/reports/export?scope={scope}&format={fmt}&redact={'1' if redact else '0'}",
        )
        content = raw.decode("utf-8", errors="replace")
        if dest is not None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            with contextlib.suppress(OSError):
                dest.chmod(0o600)
            return content, dest
        return content, None

    def current_slide_thumbnail(self) -> bytes | None:
        return None

    def slide_review_data(self, slide_num: int | None = None) -> dict[str, Any]:
        import base64

        target = max(1, int(slide_num or 1))
        try:
            data = self.client._request_json("GET", f"api/admin/stage/slide-review?slide={target}")
            thumb_b64 = str(data.get("thumbnail_b64") or "")
            thumb = base64.b64decode(thumb_b64) if thumb_b64 else None
            return {
                "slide": int(data.get("slide") or target),
                "total_slides": int(data.get("total_slides") or 0),
                "title": str(data.get("title") or ""),
                "thumbnail": thumb,
                "strokes": list(data.get("strokes") or []),
                "annotated_slides": int(data.get("annotated_slides") or 0),
            }
        except Exception:
            return {
                "slide": target,
                "total_slides": 0,
                "title": "",
                "thumbnail": None,
                "strokes": [],
                "annotated_slides": 0,
            }

    def stop_server(self) -> None:
        self.client._request_json("POST", "api/admin/shutdown", body={})


def build_gui_health_badges(server_or_snapshot: Any) -> list[dict[str, str]]:
    """Build structured health badges (backend, tls, access) from a server or snapshot dict."""
    if isinstance(server_or_snapshot, dict):
        snap = server_or_snapshot
        backend_name = str(snap.get("backend") or "unknown")
        is_tls = bool(snap.get("is_tls") or (snap.get("security") or {}).get("tls"))
        policy = str(snap.get("join_policy") or "allow")
        pin_on = bool((snap.get("security") or {}).get("pin_enabled", False))
    else:
        state = getattr(server_or_snapshot, "state", server_or_snapshot)
        snap = state.get_admin_snapshot() if hasattr(state, "get_admin_snapshot") else {}
        backend_obj = getattr(state, "backend", None)
        backend_name = str(getattr(backend_obj, "name", None) or snap.get("backend") or "unknown")
        is_tls = bool(getattr(server_or_snapshot, "is_tls", False) or snap.get("is_tls", False))
        policy = str(
            snap.get("join_policy") or getattr(getattr(state, "config", None), "join_policy", "allow")
        )
        pin_on = bool((snap.get("security") or {}).get("pin_enabled", False))

    return [
        {
            "id": "backend",
            "label": f"Backend: {backend_name}",
            "tone": "ok" if backend_name != "unknown" else "warn",
            "tooltip": f"Active OS input injection backend ({backend_name}).",
        },
        {
            "id": "tls",
            "label": "TLS: HTTPS" if is_tls else "TLS: HTTP",
            "tone": "ok" if is_tls else "warn",
            "tooltip": "Encrypted HTTPS/WSS transport"
            if is_tls
            else "Plain HTTP on LAN (enable --tls for HTTPS).",
        },
        {
            "id": "access",
            "label": f"Access: {policy}" + (" + PIN" if pin_on else ""),
            "tone": "ok" if pin_on else ("warn" if policy in ("muted", "reject") else "neutral"),
            "tooltip": f"New LAN client join policy is '{policy}'."
            + (" Join PIN required." if pin_on else ""),
        },
    ]


def build_sanitized_debug_summary(
    server_or_state: Any, *, remote_url: str = "", backend_name: str = ""
) -> str:
    """Build a copy-safe diagnostic JSON summary with all tokens, passwords & PINs redacted."""
    state = getattr(server_or_state, "state", server_or_state)
    snap = state.get_admin_snapshot() if hasattr(state, "get_admin_snapshot") else {}
    cfg = getattr(state, "config", None)
    token = str(getattr(cfg, "token", "") or "")
    resolved_url = remote_url or str(getattr(state, "invite_url", "") or "")
    safe_url = mask_token_in_text(resolved_url, token) if token else resolved_url
    resolved_backend = (
        backend_name
        or str(getattr(getattr(state, "backend", None), "name", "") or "")
        or str(snap.get("backend") or "")
    )
    badges = build_gui_health_badges(server_or_state)
    payload = {
        "slider_version": format_version(),
        "version": __version__,
        "protocol_version": int(snap.get("protocol_version") or 1),
        "remote_url": safe_url,
        "backend": resolved_backend,
        "mode": snap.get("mode", getattr(cfg, "mode", "")),
        "join_policy": snap.get("join_policy", getattr(cfg, "join_policy", "")),
        "is_tls": bool(getattr(server_or_state, "is_tls", False) or snap.get("is_tls", False)),
        "health_badges": badges,
        "client_count": len(snap.get("clients") or []),
        "telemetry": snap.get("telemetry") or {},
        "overlay": snap.get("overlay") or {},
        "presentation": {
            "active_window": (snap.get("presentation") or {}).get("window_title", ""),
            "is_presenting": bool((snap.get("presentation") or {}).get("is_presenting", False)),
            "slide": (snap.get("presentation") or {}).get("current_slide"),
            "total_slides": (snap.get("presentation") or {}).get("total_slides"),
        },
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def sanitize_snapshot_for_export(raw_snap: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow-sanitized copy of an admin snapshot with tokens/PINs/invites redacted."""
    snap = dict(raw_snap)
    snap.pop("token", None)
    if snap.get("invite_url"):
        snap["invite_url"] = "<redacted-url>"
    if snap.get("mdns_url"):
        snap["mdns_url"] = "<redacted-mdns-url>"
    if isinstance(snap.get("role_links"), dict):
        snap["role_links"] = {k: "<redacted-role-link>" for k in snap["role_links"]}
    sec = snap.get("security")
    if isinstance(sec, dict):
        sec = dict(sec)
        if isinstance(sec.get("pin"), dict):
            pin_copy = dict(sec["pin"])
            if pin_copy.get("pin"):
                pin_copy["pin"] = "****"
            sec["pin"] = pin_copy
        if sec.get("join_pin"):
            sec["join_pin"] = "****"
        if isinstance(sec.get("invites"), list):
            sec["invites"] = [
                {"id": i.get("id", ""), "role": i.get("role", "")}
                for i in sec["invites"]
                if isinstance(i, dict)
            ]
        snap["security"] = sec
    return snap


def build_config_from_gui_options(options: dict[str, Any] | None = None, **kwargs: Any) -> RemoteConfig:
    """Validate (with plain-English errors) and construct a ``RemoteConfig`` from GUI options."""
    from ..config import MODE_ALIASES, MODES

    merged: dict[str, Any] = dict(options or {})
    merged.update(kwargs)

    mode_val = merged.get("mode")
    if mode_val is not None:
        m_clean = str(mode_val).strip().lower()
        if m_clean not in MODES and m_clean not in MODE_ALIASES:
            raise ValueError(f"Unknown mode '{mode_val}'. Choose from: {', '.join(sorted(MODES))}.")

    port_val = merged.get("port")
    if port_val not in (None, ""):
        p_int = int(port_val)
        if p_int != 0 and not (1024 <= p_int <= 65535):
            raise ValueError("Port must be between 1024 and 65535 (or 0 for an automatic port).")

    pin_val = merged.get("join_pin")
    if pin_val not in (None, ""):
        from ..join_security import validate_join_pin

        validate_join_pin(str(pin_val).strip())

    admin_mode_val = str(merged.get("admin_mode") or "first").strip().lower()
    admin_pass_val = merged.get("admin_password")
    if admin_mode_val == "password":
        pw = str(admin_pass_val or "").strip()
        if len(pw) < 4:
            raise ValueError(
                "Admin password must be at least 4 characters when admin mode is 'password'."
            )

    lock_ip_resolved: bool | None = None
    if "lock_ip" in merged:
        lock_ip_resolved = bool(merged["lock_ip"])
    elif "no_ip_lock" in merged:
        lock_ip_resolved = not bool(merged["no_ip_lock"])

    no_auto = merged.get("no_auto_daemon", merged.get("no_ydotoold"))
    return build_config(
        config_path=merged.get("config_path") or None,
        host=merged.get("host") or None,
        port=int(port_val) if port_val not in (None, "") else None,
        random_port=bool(merged["random_port"]) if "random_port" in merged else None,
        token=merged.get("token") or None,
        lock_ip=lock_ip_resolved,
        title=merged.get("title") or None,
        auto_title_mode=str(merged["auto_title_mode"]) if merged.get("auto_title_mode") else None,
        mode=str(mode_val) if mode_val else None,
        backend=merged.get("backend") or None,
        auto_start_daemon=(not bool(no_auto)) if no_auto is not None else None,
        initial_slide=int(merged["slide"]) if merged.get("slide") not in (None, "") else None,
        jump_mode=merged.get("jump_mode") or None,
        deck_path=merged.get("deck_path") or None,
        admin_mode=merged.get("admin_mode") or None,
        admin_password=merged.get("admin_password") or None,
        join_pin=str(pin_val).strip() if pin_val not in (None, "") else None,
        transfer_password=merged.get("transfer_password") or None,
        transfer_timeout=(
            int(merged["transfer_timeout"]) if merged.get("transfer_timeout") not in (None, "") else None
        ),
        tls=bool(merged["tls"]) if "tls" in merged else None,
        tls_cert=merged.get("tls_cert") or None,
        tls_key=merged.get("tls_key") or None,
        enable_preview=(not bool(merged["no_preview"])) if "no_preview" in merged else None,
        enable_overlay=(not bool(merged["no_overlay"])) if "no_overlay" in merged else None,
        rehearsal_mode=bool(merged["rehearsal"]) if "rehearsal" in merged else None,
        target_minutes=(
            float(merged["target_minutes"]) if merged.get("target_minutes") not in (None, "") else None
        ),
        qa_enabled=bool(merged["qa"]) if "qa" in merged else None,
        enable_mdns=(not bool(merged["no_mdns"])) if "no_mdns" in merged else None,
        mdns_name=merged.get("mdns_name") or None,
        join_policy=merged.get("join_policy") or None,
        trust_store_path=merged.get("trust_store_path") or None,
        use_trust_store=(not bool(merged["no_trust_store"])) if "no_trust_store" in merged else None,
        purge_on_exit=bool(merged["purge_on_exit"]) if "purge_on_exit" in merged else None,
        zero_trace=bool(merged.get("zero_trace", merged.get("ephemeral")))
        if ("zero_trace" in merged or "ephemeral" in merged)
        else None,
        trusted_proxies=merged.get("trusted_proxies") or None,
        target_monitor=merged.get("monitor") or None,
    )


def create_task_runner() -> Any:
    """Create a ``QObject`` wrapper around ``QThreadPool`` for non-blocking background jobs."""
    from PySide6 import QtCore

    class _WorkerSignals(QtCore.QObject):
        done = QtCore.Signal(object)
        failed = QtCore.Signal(str)

    class _FnRunnable(QtCore.QRunnable):
        def __init__(self, fn: Callable[[], Any]) -> None:
            super().__init__()
            self.fn = fn
            self.signals = _WorkerSignals()

        def run(self) -> None:
            try:
                res = self.fn()
            except Exception as exc:
                with contextlib.suppress(RuntimeError):
                    self.signals.failed.emit(str(exc))
            else:
                with contextlib.suppress(RuntimeError):
                    self.signals.done.emit(res)

    class TaskRunner(QtCore.QObject):
        def __init__(self) -> None:
            super().__init__()
            self._pool = QtCore.QThreadPool.globalInstance()
            self._live_signals: set[_WorkerSignals] = set()

        def submit(
            self,
            fn: Callable[[], Any],
            *,
            on_done: Callable[[Any], None] | None = None,
            on_error: Callable[[str], None] | None = None,
        ) -> None:
            task = _FnRunnable(fn)
            sig = task.signals
            self._live_signals.add(sig)

            def _ok(val: Any) -> None:
                self._live_signals.discard(sig)
                if on_done is not None:
                    on_done(val)

            def _err(msg: str) -> None:
                self._live_signals.discard(sig)
                if on_error is not None:
                    on_error(msg)

            sig.done.connect(_ok)
            sig.failed.connect(_err)
            self._pool.start(task)

    return TaskRunner()
