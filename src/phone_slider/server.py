"""HTTP server, SSE event stream, and request handlers for Phone Slider."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
import contextlib
from dataclasses import dataclass, field
import hashlib
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
import json
import logging
import queue
import secrets
import socket
import sys
import threading
import time
from typing import Any, TypeGuard
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .backends.base import BackendError, InputBackend
from .client_info import ClientResolver
from .config import ActionConfig, RemoteConfig
from .events import EventBus
from .network import is_loopback_host
from .presentation import DeckError, PresentationState
from .preview import PreviewCache
from .window_info import WindowInfo, WindowInspector
from .ws import (
    OP_CLOSE,
    OP_PING,
    OP_PONG,
    OP_TEXT,
    WebSocketError,
    compute_accept_key,
    encode_ws_frame,
    read_ws_frame,
)

logger = logging.getLogger(__name__)

STATIC_MIME_TYPES: dict[str, str] = {
    "style.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml; charset=utf-8",
}

MAX_JSON_BODY_BYTES = 4096
_CSP_HEADER = (
    "default-src 'self'; style-src 'self'; script-src 'self'; "
    "img-src 'self' data:; connect-src 'self' ws: wss:; "
    "object-src 'none'; frame-ancestors 'none'"
)


def _load_web_asset(filename: str) -> bytes:
    return resources.files("phone_slider.web").joinpath(filename).read_bytes()


def _window_fingerprint(win: WindowInfo) -> tuple[str, str, int | None, int | None]:
    return (win.app_id, win.title, win.parsed_slide, win.parsed_total)


class LogBufferHandler(logging.Handler):
    """Thread-safe bounded in-memory log ring buffer for the Admin Console."""

    def __init__(self, maxlen: int = 400) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._entries: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._seq = 0

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:
            self.handleError(record)
            return
        ts = time.strftime("%H:%M:%S", time.localtime(record.created))
        short_name = record.name.removeprefix("phone_slider.")
        with self._lock:
            self._seq += 1
            self._entries.append(
                {
                    "seq": self._seq,
                    "ts": ts,
                    "level": record.levelname,
                    "levelno": record.levelno,
                    "logger": short_name,
                    "message": msg,
                }
            )

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._entries)

    def snapshot(
        self,
        *,
        since: int = 0,
        min_level: str = "ALL",
        limit: int = 200,
    ) -> tuple[list[dict[str, Any]], int]:
        level_map = {
            "ALL": logging.NOTSET,
            "DEBUG": logging.DEBUG,
            "INFO": logging.INFO,
            "WARNING": logging.WARNING,
            "ERROR": logging.ERROR,
        }
        threshold = level_map.get(min_level.upper(), logging.NOTSET)
        capped = max(1, min(400, limit))
        with self._lock:
            latest = self._seq
            items = [
                entry
                for entry in self._entries
                if entry["seq"] > since and entry["levelno"] >= threshold
            ]
        if len(items) > capped:
            items = items[-capped:]
        return items, latest

    def clear(self) -> int:
        with self._lock:
            cleared = len(self._entries)
            self._entries.clear()
            return cleared


@dataclass
class ServerState:
    """Thread-safe shared state, event bus, and caches across HTTP handler threads."""

    config: RemoteConfig
    backend: InputBackend
    on_client_locked: Callable[[str], None] | None = None
    client_resolver: ClientResolver = field(default_factory=ClientResolver)
    window_inspector: WindowInspector = field(default_factory=WindowInspector)
    presentation: PresentationState | None = None
    preview_cache: PreviewCache | None = None
    event_bus: EventBus = field(default_factory=EventBus)
    hotspot_info: dict[str, Any] | None = None
    authorized_ip: str | None = None
    started_at: float = field(default_factory=time.time)
    _ip_lock: threading.Lock = field(default_factory=threading.Lock)
    _input_lock: threading.Lock = field(default_factory=threading.Lock)
    _timer_lock: threading.Lock = field(default_factory=threading.Lock)
    _preview_timer: threading.Timer | None = None
    _stop_event: threading.Event = field(default_factory=threading.Event)
    _watcher_started: bool = False
    _was_in_presentation: bool = False
    _last_win_fp: tuple[str, str, int | None, int | None] | None = None
    _actions_by_id: dict[str, ActionConfig] = field(init=False)
    _assets: dict[str, bytes] = field(init=False)
    _ws_lock: threading.Lock = field(default_factory=threading.Lock)
    _ws_sockets: dict[socket.socket, str] = field(default_factory=dict)
    _admin_lock: threading.Lock = field(default_factory=threading.Lock)
    admin_ip: str | None = None
    _admin_sessions: set[str] = field(default_factory=set)
    _admin_failures: dict[str, list[float]] = field(default_factory=dict)
    _blocked_ips: set[str] = field(default_factory=set)
    log_buffer: LogBufferHandler = field(default_factory=LogBufferHandler)
    _mouse_cond: threading.Condition = field(default_factory=threading.Condition)
    _pending_dx: int = 0
    _pending_dy: int = 0
    _pending_scroll: int = 0
    _mouse_worker_started: bool = False

    def __post_init__(self) -> None:
        self._actions_by_id = self.config.action_map()
        if self.presentation is None:
            self.presentation = PresentationState(
                total_slides=self.config.total_slides,
                current_slide=self.config.initial_slide,
                jump_mode=self.config.jump_mode,
            )
        self.presentation.on_change = self._on_presentation_async_update
        if self.preview_cache is None:
            self.preview_cache = PreviewCache(enabled=self.config.enable_preview)
        self._assets = {
            "index.html": _load_web_asset("index.html"),
            "style.css": _load_web_asset("style.css"),
            "app.js": _load_web_asset("app.js"),
            "favicon.svg": _load_web_asset("favicon.svg"),
        }
        logging.getLogger("phone_slider").addHandler(self.log_buffer)

    def ensure_desktop_watcher(self) -> None:
        """Start the lightweight desktop metadata watcher once a presentation client subscribes."""
        if not self.config.presentation_hud or self._stop_event.is_set():
            return
        with self._timer_lock:
            if self._watcher_started:
                return
            self._watcher_started = True
        threading.Thread(target=self._desktop_watcher_loop, daemon=True).start()

    def _resync_slide_from_capture(self, win: WindowInfo) -> None:
        """Capture one frame and visually match it to restore ``current_slide``."""
        if (
            self.presentation is None
            or self.preview_cache is None
            or not self.preview_cache.enabled
            or win.parsed_slide is not None
            or not self.presentation.matches_active_window(win)
        ):
            return
        frame, _ = self.preview_cache.get_preview(win, force=True)
        if frame is not None:
            self.presentation.identify_slide_from_image(frame.data, frame.content_type)

    def _desktop_watcher_loop(self) -> None:
        """Poll window metadata at 1.5s intervals only while SSE subscribers exist.

        Does nothing (zero screenshots, zero events) unless the active window
        title, app, or parsed slide number actually changed.
        """
        while not self._stop_event.wait(1.5):
            if self.event_bus.subscriber_count == 0:
                continue
            win = self.window_inspector.get_active_window(force_refresh=True)
            fp = _window_fingerprint(win)
            if fp == self._last_win_fp:
                if self.presentation is not None:
                    self._was_in_presentation = self.presentation.matches_active_window(win)
                    # On Windows PowerPoint Slide Show, slide transitions may leave title unchanged.
                    if sys.platform == "win32" and win.icon_key == "powerpoint":
                        self.presentation.sync_from_window(win)
                continue
            self._last_win_fp = fp
            now_matched = False
            if self.presentation is not None:
                self.presentation.sync_from_window(win)
                now_matched = self.presentation.matches_active_window(win)
                if now_matched and not self._was_in_presentation and win.parsed_slide is None:
                    self._resync_slide_from_capture(win)
                self._was_in_presentation = now_matched
            self.notify_state_changed(invalidate_preview=not now_matched, delay_preview_s=0.0)

    def _on_presentation_async_update(self) -> None:
        win = self.window_inspector.get_active_window()
        matched = bool(self.presentation and self.presentation.matches_active_window(win))
        if matched and win.parsed_slide is None and sys.platform != "win32":
            self._resync_slide_from_capture(win)
        self.notify_state_changed(invalidate_preview=not matched, delay_preview_s=0.05)

    def _state_event_payload(self, win: WindowInfo, preview_ver: int) -> dict[str, Any]:
        pres = self.presentation
        preview_source = "deck" if (pres and pres.matches_active_window(win)) else "live"
        return {
            "preview_version": preview_ver,
            "preview_source": preview_source,
            "thumbs_ready": bool(pres and pres.deck and pres.deck.thumbs_ready),
            "current_slide": pres.current_slide if pres else 1,
            "total_slides": pres.total_slides if pres else None,
        }

    def notify_state_changed(
        self,
        *,
        invalidate_preview: bool = False,
        delay_preview_s: float = 0.15,
    ) -> None:
        """Broadcast a state update immediately and optionally schedule debounced preview invalidation."""
        if self._stop_event.is_set():
            return
        preview_ver = self.preview_cache.version if self.preview_cache else 0
        win = self.window_inspector.get_active_window()
        self.event_bus.publish("state", self._state_event_payload(win, preview_ver))
        if not invalidate_preview or self.preview_cache is None or not self.preview_cache.enabled:
            return

        if delay_preview_s <= 0:
            new_ver = self.preview_cache.invalidate()
            self.event_bus.publish("preview", {"preview_version": new_ver})
            return

        def _invalidate() -> None:
            if self._stop_event.is_set() or self.preview_cache is None:
                return
            latest_win = self.window_inspector.get_active_window(force_refresh=True)
            fp = _window_fingerprint(latest_win)
            if fp != self._last_win_fp:
                self._last_win_fp = fp
                if self.presentation is not None:
                    self.presentation.sync_from_window(latest_win)
            new_ver = self.preview_cache.invalidate()
            self.event_bus.publish("state", self._state_event_payload(latest_win, new_ver))
            self.event_bus.publish("preview", {"preview_version": new_ver})

        with self._timer_lock:
            if self._preview_timer is not None:
                self._preview_timer.cancel()
            timer = threading.Timer(delay_preview_s, _invalidate)
            timer.daemon = True
            self._preview_timer = timer
            timer.start()

    def close(self) -> None:
        """Stop background watcher/timers, wake SSE subscribers, and free caches."""
        self._stop_event.set()
        logging.getLogger("phone_slider").removeHandler(self.log_buffer)
        with self._mouse_cond:
            self._mouse_cond.notify_all()
        with self._ws_lock:
            sockets = list(self._ws_sockets.keys())
            self._ws_sockets.clear()
        for sock in sockets:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
        with self._timer_lock:
            if self._preview_timer is not None:
                self._preview_timer.cancel()
                self._preview_timer = None
        self.event_bus.close()
        if self.preview_cache is not None:
            self.preview_cache.clear()
        if self.presentation is not None:
            self.presentation.close()

    def register_ws(self, sock: socket.socket, client_ip: str = "") -> None:
        with self._ws_lock:
            self._ws_sockets[sock] = client_ip

    def unregister_ws(self, sock: socket.socket) -> None:
        with self._ws_lock:
            self._ws_sockets.pop(sock, None)

    def ensure_mouse_worker(self) -> None:
        """Start the coalescing mouse/scroll dispatcher thread once on demand."""
        with self._mouse_cond:
            if self._mouse_worker_started or self._stop_event.is_set():
                return
            self._mouse_worker_started = True
            worker = threading.Thread(
                target=self._mouse_worker_loop,
                name="phone-slider-mouse",
                daemon=True,
            )
            worker.start()

    def _mouse_worker_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._mouse_cond:
                while (
                    self._pending_dx == 0
                    and self._pending_dy == 0
                    and self._pending_scroll == 0
                    and not self._stop_event.is_set()
                ):
                    self._mouse_cond.wait(timeout=0.5)
                if self._stop_event.is_set():
                    return
                dx = self._pending_dx
                dy = self._pending_dy
                scroll = self._pending_scroll
                self._pending_dx = 0
                self._pending_dy = 0
                self._pending_scroll = 0
            try:
                with self._input_lock:
                    if dx or dy:
                        self.backend.move_mouse(dx, dy)
                    if scroll:
                        self.backend.scroll_mouse(scroll)
            except BackendError as exc:
                logger.warning("Coalesced mouse/scroll error: %s", exc)

    def authorize(
        self,
        token_segment: str,
        client_ip: str,
        *,
        user_agent: str = "",
    ) -> bool:
        """Verify URL token in constant time, blocklist check, IP lock, and first-admin role."""
        if not token_segment or not secrets.compare_digest(token_segment, self.config.token):
            return False

        with self._ip_lock:
            if client_ip in self._blocked_ips:
                return False

            if self.config.lock_ip:
                newly_locked = False
                if self.authorized_ip is None:
                    self.authorized_ip = client_ip
                    newly_locked = True
                allowed = client_ip == self.authorized_ip
            else:
                newly_locked = False
                allowed = True

        if not allowed:
            return False

        identity = self.client_resolver.observe(client_ip, user_agent=user_agent)
        if newly_locked:
            logger.info("Remote locked to device: %s", identity.format_log_tag())
            if self.on_client_locked is not None:
                self.on_client_locked(identity.format_log_tag())

        if self.config.admin_mode == "first" and not is_loopback_host(client_ip):
            assigned_admin = False
            with self._admin_lock:
                if self.admin_ip is None:
                    self.admin_ip = client_ip
                    assigned_admin = True
            if assigned_admin:
                logger.info(
                    "Admin role assigned to first connected device: %s",
                    identity.format_log_tag(),
                )
        return True

    def get_action(self, action_id: str) -> ActionConfig | None:
        return self._actions_by_id.get(action_id)

    def trigger_action(
        self,
        action: ActionConfig,
        *,
        client_ip: str = "unknown",
        user_agent: str = "",
    ) -> float:
        start = time.perf_counter()
        with self._input_lock:
            self.backend.press_keys(action.keys)
        elapsed_ms = (time.perf_counter() - start) * 1000.0

        identity = self.client_resolver.observe(
            client_ip,
            user_agent=user_agent,
            action_id=action.id,
        )
        slide_tag = ""
        if self.config.presentation_hud and self.presentation is not None:
            win = self.window_inspector.get_active_window()
            if self.presentation.should_track_action(win):
                cur = self.presentation.apply_action(action.id)
                tot = self.presentation.total_slides
                slide_tag = f" [slide={cur}/{tot}]" if tot else f" [slide={cur}]"
            else:
                slide_tag = " [outside presentation]"
            use_deck_thumb = self.presentation.matches_active_window(win)
            self._was_in_presentation = use_deck_thumb
            self.notify_state_changed(invalidate_preview=not use_deck_thumb, delay_preview_s=0.15)

        logger.info(
            "Action %r (%s) triggered by %s%s in %.1f ms",
            action.id,
            "+".join(action.keys),
            identity.format_log_tag(),
            slide_tag,
            elapsed_ms,
        )
        return elapsed_ms

    def jump_to_slide(
        self,
        target: int,
        *,
        client_ip: str = "unknown",
        user_agent: str = "",
    ) -> int:
        assert self.presentation is not None
        start = time.perf_counter()
        with self._input_lock:
            new_slide = self.presentation.jump_to_slide(target, self.backend)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        identity = self.client_resolver.observe(
            client_ip,
            user_agent=user_agent,
            action_id=f"jump:{target}",
        )
        tot = self.presentation.total_slides
        slide_desc = f"{new_slide}/{tot}" if tot else str(new_slide)
        logger.info(
            "Jump to slide %s (%s) triggered by %s in %.1f ms",
            slide_desc,
            self.presentation.jump_mode,
            identity.format_log_tag(),
            elapsed_ms,
        )
        win = self.window_inspector.get_active_window()
        use_deck_thumb = self.presentation.matches_active_window(win)
        self.notify_state_changed(invalidate_preview=not use_deck_thumb, delay_preview_s=0.18)
        return new_slide

    def _extract_admin_cookie(self, cookie_header: str) -> str:
        if not cookie_header:
            return ""
        jar: SimpleCookie = SimpleCookie()
        with contextlib.suppress(Exception):
            jar.load(cookie_header)
        morsel = jar.get("ps_admin")
        return morsel.value if morsel is not None else ""

    def _has_valid_admin_cookie(self, cookie_header: str) -> bool:
        tok = self._extract_admin_cookie(cookie_header)
        if not tok:
            return False
        with self._admin_lock:
            sessions = list(self._admin_sessions)
        # Iterate all active tokens cleanly without short-circuiting.
        matched = False
        for session in sessions:
            if secrets.compare_digest(tok, session):
                matched = True
        return matched

    def is_admin_request(self, client_ip: str, cookie_header: str = "") -> bool:
        """Return True when the caller is authorized to access Admin Console endpoints."""
        with self._ip_lock:
            if client_ip in self._blocked_ips:
                return False
        if self.config.admin_mode == "password":
            return self._has_valid_admin_cookie(cookie_header)
        return is_loopback_host(client_ip) or (self.admin_ip is not None and client_ip == self.admin_ip)

    def attempt_admin_login(self, client_ip: str, password: str) -> tuple[bool, int, str]:
        """Verify preset admin password with rate limiting and return session token or error."""
        expected = self.config.admin_password
        if self.config.admin_mode != "password" or not expected:
            return False, int(HTTPStatus.BAD_REQUEST), "Password admin mode is not enabled."
        now = time.monotonic()
        with self._admin_lock:
            recent = [t for t in self._admin_failures.get(client_ip, []) if now - t < 30.0]
            if recent:
                self._admin_failures[client_ip] = recent
            else:
                self._admin_failures.pop(client_ip, None)
            if len(recent) >= 5:
                return (
                    False,
                    int(HTTPStatus.TOO_MANY_REQUESTS),
                    "Too many failed attempts. Wait 30 seconds before retrying.",
                )

            if secrets.compare_digest(password, expected):
                self._admin_failures.pop(client_ip, None)
                session_tok = secrets.token_urlsafe(32)
                self._admin_sessions.add(session_tok)
                ok = True
            else:
                recent.append(now)
                self._admin_failures[client_ip] = recent
                session_tok = ""
                ok = False

        if ok:
            logger.info("Admin console unlocked for %s", client_ip)
            return True, int(HTTPStatus.OK), session_tok
        logger.warning("Failed admin password attempt from %s", client_ip)
        return False, int(HTTPStatus.FORBIDDEN), "Invalid admin password."

    def revoke_admin_session(self, cookie_header: str) -> None:
        tok = self._extract_admin_cookie(cookie_header)
        if not tok:
            return
        with self._admin_lock:
            for existing in list(self._admin_sessions):
                if secrets.compare_digest(tok, existing):
                    self._admin_sessions.discard(existing)

    def set_client_blocked(self, target_ip: str, blocked: bool) -> None:
        """Block or unblock a non-admin LAN client IP and drop any open WebSockets."""
        ip = target_ip.strip()
        if not ip:
            raise ValueError("Target client IP is required.")
        if blocked:
            if is_loopback_host(ip):
                raise ValueError("Cannot block host loopback address.")
            if self.admin_ip is not None and ip == self.admin_ip:
                raise ValueError("Cannot block the active Admin device.")
        with self._ip_lock:
            if blocked:
                self._blocked_ips.add(ip)
            else:
                self._blocked_ips.discard(ip)
        if blocked:
            with self._ws_lock:
                victim_socks = [sock for sock, s_ip in self._ws_sockets.items() if s_ip == ip]
            for sock in victim_socks:
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
                with contextlib.suppress(OSError):
                    sock.close()
        logger.warning("Client %s %s by admin", ip, "blocked" if blocked else "unblocked")

    def queue_mouse_move(
        self, dx: int, dy: int, *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        dx = max(-500, min(500, dx))
        dy = max(-500, min(500, dy))
        if dx or dy:
            self.ensure_mouse_worker()
            with self._mouse_cond:
                self._pending_dx = max(-2000, min(2000, self._pending_dx + dx))
                self._pending_dy = max(-2000, min(2000, self._pending_dy + dy))
                self._mouse_cond.notify()
        self.client_resolver.observe(client_ip, user_agent=user_agent, action_id="mouse:move")

    def queue_mouse_scroll(self, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        dy = max(-20, min(20, dy))
        if dy:
            self.ensure_mouse_worker()
            with self._mouse_cond:
                self._pending_scroll = max(-60, min(60, self._pending_scroll + dy))
                self._mouse_cond.notify()
        self.client_resolver.observe(client_ip, user_agent=user_agent, action_id="mouse:scroll")

    def _flush_pending_mouse_locked(self) -> None:
        with self._mouse_cond:
            dx = self._pending_dx
            dy = self._pending_dy
            scroll = self._pending_scroll
            self._pending_dx = 0
            self._pending_dy = 0
            self._pending_scroll = 0
        if dx or dy:
            self.backend.move_mouse(dx, dy)
        if scroll:
            self.backend.scroll_mouse(scroll)

    def move_mouse(self, dx: int, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        with self._input_lock:
            self.backend.move_mouse(dx, dy)
        self.client_resolver.observe(client_ip, user_agent=user_agent, action_id="mouse:move")

    def click_mouse(self, button: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        with self._input_lock:
            self._flush_pending_mouse_locked()
            self.backend.click_mouse(button)
        identity = self.client_resolver.observe(
            client_ip, user_agent=user_agent, action_id=f"mouse:{button}"
        )
        logger.info("Mouse click %r triggered by %s", button, identity.format_log_tag())

    def scroll_mouse(self, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        with self._input_lock:
            self.backend.scroll_mouse(dy)
        self.client_resolver.observe(client_ip, user_agent=user_agent, action_id="mouse:scroll")

    def type_text(self, text: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        win = self.window_inspector.get_active_window()
        with self._input_lock:
            self.backend.set_terminal_focused(win.icon_key == "terminal")
            self.backend.type_text(text)
        self.client_resolver.observe(client_ip, user_agent=user_agent, action_id="kbd:type")

    def press_keyboard_combo(
        self, keys: list[str], *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        with self._input_lock:
            self.backend.press_keys(keys)
        self.client_resolver.observe(client_ip, user_agent=user_agent, action_id=f"kbd:{'+'.join(keys)}")

    def get_presentation_snapshot(self, *, force_window_refresh: bool = False) -> dict[str, Any]:
        assert self.presentation is not None
        window = self.window_inspector.get_active_window(force_refresh=force_window_refresh)
        self._last_win_fp = _window_fingerprint(window)
        self.presentation.sync_from_window(window)
        payload = self.presentation.to_public_dict(
            window=window,
            preview_available=bool(self.preview_cache and self.preview_cache.enabled),
        )
        payload["state_version"] = self.event_bus.version
        payload["preview_version"] = self.preview_cache.version if self.preview_cache else 0
        return payload

    def get_debug_snapshot(self) -> dict[str, Any]:
        window = self.window_inspector.get_active_window()
        with self._ip_lock:
            blocked_snapshot = set(self._blocked_ips)
        with self._ws_lock:
            ws_count = len(self._ws_sockets)
        with self._admin_lock:
            admin_sessions = len(self._admin_sessions)
        clients = self.client_resolver.snapshot_all()
        for entry in clients:
            c_ip = str(entry.get("ip", ""))
            entry["blocked"] = c_ip in blocked_snapshot
            if is_loopback_host(c_ip):
                entry["role"] = "host"
            elif self.config.admin_mode == "first" and self.admin_ip and c_ip == self.admin_ip:
                entry["role"] = "admin"
            else:
                entry["role"] = "client"

        payload: dict[str, Any] = {
            "version": __version__,
            "platform": sys.platform,
            "profile": self.config.profile,
            "backend": self.backend.name,
            "admin_mode": self.config.admin_mode,
            "admin_ip": self.admin_ip,
            "admin_sessions": admin_sessions,
            "lock_ip": self.config.lock_ip,
            "authorized_ip": self.authorized_ip,
            "uptime_s": round(max(0.0, time.time() - self.started_at), 1),
            "sse_subscribers": self.event_bus.subscriber_count,
            "ws_clients": ws_count,
            "blocked_count": len(blocked_snapshot),
            "log_count": self.log_buffer.count,
            "window_source": self.window_inspector.detect_source_name(),
            "window": window.to_public_dict(),
            "clients": clients,
        }
        if self.config.presentation_hud and self.presentation is not None:
            payload["presentation"] = {
                "current_slide": self.presentation.current_slide,
                "total_slides": self.presentation.total_slides,
                "jump_mode": self.presentation.jump_mode,
                "deck": self.presentation.deck.source_path.name if self.presentation.deck else None,
                "thumbs_ready": self.presentation.deck.thumbs_ready if self.presentation.deck else False,
                "preview_version": self.preview_cache.version if self.preview_cache else 0,
            }
        if self.config.touchpad_mode:
            payload["touchpad"] = {"scroll_mode": self.config.scroll_mode}
        if self.hotspot_info:
            payload["hotspot"] = self.hotspot_info
        return payload


class PhoneSliderHTTPServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server holding shared ``ServerState``."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        state: ServerState,
    ) -> None:
        self.state = state
        super().__init__(server_address, RemoteRequestHandler)

    def handle_error(self, request: object, client_address: tuple[str, int] | object) -> None:
        logger.debug("Unhandled socket error from %s", client_address, exc_info=True)

    def server_close(self) -> None:
        self.state.close()
        super().server_close()


def _is_strict_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_keyboard_keys(raw_keys: object) -> list[str] | None:
    if (
        not isinstance(raw_keys, list)
        or not raw_keys
        or len(raw_keys) > 4
        or not all(isinstance(k, str) and k.strip() for k in raw_keys)
    ):
        return None
    return [k.strip() for k in raw_keys]


class RemoteRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the remote UI, SSE updates, WebSocket stream, and control endpoints."""

    server: PhoneSliderHTTPServer
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        with contextlib.suppress(OSError):
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def _parse_authorized_subpath(self) -> list[str] | None:
        raw_path = urlsplit(self.path).path
        segments = [seg for seg in raw_path.split("/") if seg]
        if not segments:
            return None
        client_ip = self.client_address[0]
        user_agent = self.headers.get("User-Agent", "")
        if not self.server.state.authorize(segments[0], client_ip, user_agent=user_agent):
            logger.warning("Rejected unauthorized %s %s from %s", self.command, raw_path, client_ip)
            return None
        return segments[1:]

    def _read_json_body(self) -> dict[str, Any] | None:
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            return None
        if length == 0:
            return {}
        if length < 0 or length > MAX_JSON_BODY_BYTES:
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _send_bytes(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        *,
        send_body: bool = True,
        cache_control: str = "no-store",
        etag: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache_control)
            if etag is not None:
                self.send_header("ETag", etag)
            if extra_headers:
                for hdr_k, hdr_v in extra_headers.items():
                    self.send_header(hdr_k, hdr_v)
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", _CSP_HEADER)
            self.end_headers()
            if send_body and body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            logger.debug("Client disconnected before response completed (%s)", self.client_address[0])

    def _send_not_modified(self, etag: str, *, cache_control: str = "no-store") -> None:
        try:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", cache_control)
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(
        self,
        status: HTTPStatus | int,
        payload: dict[str, Any],
        *,
        send_body: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self._send_bytes(
            HTTPStatus(status),
            encoded,
            "application/json; charset=utf-8",
            send_body=send_body,
            extra_headers=extra_headers,
        )

    def _require_admin(self, *, send_body: bool = True) -> bool:
        if self.server.state.is_admin_request(self.client_address[0], self.headers.get("Cookie", "")):
            return True
        self._send_json(
            HTTPStatus.FORBIDDEN,
            {"ok": False, "error": "Admin access required."},
            send_body=send_body,
        )
        return False

    def _send_forbidden(self, *, send_body: bool = True) -> None:
        self._send_bytes(
            HTTPStatus.FORBIDDEN,
            b"Forbidden",
            "text/plain; charset=utf-8",
            send_body=send_body,
        )

    def _handle_sse_events(self) -> None:
        self.close_connection = True
        self.server.state.ensure_desktop_watcher()
        sub = self.server.state.event_bus.subscribe()
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()

            initial = self.server.state.get_presentation_snapshot()
            self.wfile.write(f"event: state\ndata: {json.dumps(initial)}\n\n".encode())
            self.wfile.flush()

            while True:
                try:
                    msg = sub.get(timeout=25.0)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if msg is None:
                    break
                payload = json.dumps(msg.data)
                self.wfile.write(f"event: {msg.event}\ndata: {payload}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            logger.debug("SSE client disconnected (%s)", self.client_address[0])
        finally:
            sub.close()

    def _handle_api_get(self, subpath: list[str], query: str, *, send_body: bool) -> None:
        if subpath == ["api", "config"]:
            is_admin = self.server.state.is_admin_request(
                self.client_address[0], self.headers.get("Cookie", "")
            )
            self._send_json(
                HTTPStatus.OK,
                self.server.state.config.to_public_dict(
                    client_ip=self.client_address[0],
                    is_admin=is_admin,
                ),
                send_body=send_body,
            )
            return

        if subpath == ["api", "health"]:
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "backend": self.server.state.backend.name},
                send_body=send_body,
            )
            return

        if subpath == ["api", "state"]:
            self._send_json(
                HTTPStatus.OK,
                self.server.state.get_presentation_snapshot(),
                send_body=send_body,
            )
            return

        if subpath == ["api", "events"] and send_body:
            self._handle_sse_events()
            return

        if subpath == ["api", "preview"]:
            cache = self.server.state.preview_cache
            if cache is None or not cache.enabled:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"ok": False, "error": "Preview disabled"}, send_body=send_body
                )
                return
            qs = parse_qs(query)
            force = qs.get("force", ["0"])[0] in ("1", "true")
            window = self.server.state.window_inspector.get_active_window()
            frame, not_modified = cache.get_preview(
                window,
                force=force,
                if_none_match=self.headers.get("If-None-Match"),
            )
            if not_modified:
                self._send_not_modified(f'"{cache.version}"')
                return
            if frame is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "Preview unavailable"},
                    send_body=send_body,
                )
                return
            if (
                force
                and self.server.state.presentation is not None
                and window.parsed_slide is None
                and self.server.state.presentation.matches_active_window(window)
                and self.server.state.presentation.identify_slide_from_image(
                    frame.data, frame.content_type
                )
            ):
                self.server.state.notify_state_changed(invalidate_preview=False)
            self._send_bytes(
                HTTPStatus.OK,
                frame.data,
                frame.content_type,
                send_body=send_body,
                etag=frame.etag,
            )
            return

        if subpath in (["api", "debug"], ["api", "admin", "state"]):
            if not self._require_admin(send_body=send_body):
                return
            self._send_json(HTTPStatus.OK, self.server.state.get_debug_snapshot(), send_body=send_body)
            return

        if subpath == ["api", "admin", "logs"]:
            if not self._require_admin(send_body=send_body):
                return
            qs = parse_qs(query)
            try:
                since = int(qs.get("since", ["0"])[0])
            except ValueError:
                since = 0
            try:
                limit = int(qs.get("limit", ["200"])[0])
            except ValueError:
                limit = 200
            level = qs.get("level", ["ALL"])[0]
            entries, latest_seq = self.server.state.log_buffer.snapshot(
                since=since, min_level=level, limit=limit
            )
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "entries": entries, "latest_seq": latest_seq},
                send_body=send_body,
            )
            return

        if (
            len(subpath) == 4
            and subpath[0] == "api"
            and subpath[1] == "slides"
            and subpath[3] == "thumb"
        ):
            try:
                slide_num = int(subpath[2])
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Invalid slide number"},
                    send_body=send_body,
                )
                return
            pres = self.server.state.presentation
            deck = pres.deck if pres else None
            thumb = deck.get_thumbnail_bytes(slide_num) if deck else None
            if thumb is None or deck is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "Thumbnail not available"},
                    send_body=send_body,
                )
                return
            deck_tag = hashlib.sha256(str(deck.source_path).encode("utf-8")).hexdigest()[:12]
            etag = f'"{deck_tag}-{slide_num}"'
            if etag in (self.headers.get("If-None-Match") or ""):
                self._send_not_modified(etag, cache_control="private, max-age=300")
                return
            self._send_bytes(
                HTTPStatus.OK,
                thumb,
                "image/jpeg",
                send_body=send_body,
                cache_control="private, max-age=300",
                etag=etag,
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"}, send_body=send_body)

    def _handle_get_or_head(self, *, send_body: bool) -> None:
        parsed = urlsplit(self.path)
        raw_path = parsed.path
        if raw_path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        subpath = self._parse_authorized_subpath()
        if subpath is None:
            self._send_forbidden(send_body=send_body)
            return

        if subpath == ["ws"] and send_body:
            self._handle_websocket()
            return

        if not subpath:
            if not raw_path.endswith("/"):
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", f"/{self.server.state.config.token}/")
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                return
            self._send_bytes(
                HTTPStatus.OK,
                self.server.state._assets["index.html"],
                "text/html; charset=utf-8",
                send_body=send_body,
            )
            return

        if subpath == ["admin"]:
            self._send_bytes(
                HTTPStatus.OK,
                self.server.state._assets["index.html"],
                "text/html; charset=utf-8",
                send_body=send_body,
            )
            return

        if len(subpath) == 2 and subpath[0] == "admin" and subpath[1] in STATIC_MIME_TYPES:
            filename = subpath[1]
            self._send_bytes(
                HTTPStatus.OK,
                self.server.state._assets[filename],
                STATIC_MIME_TYPES[filename],
                send_body=send_body,
            )
            return

        if len(subpath) == 1 and subpath[0] in STATIC_MIME_TYPES:
            filename = subpath[0]
            self._send_bytes(
                HTTPStatus.OK,
                self.server.state._assets[filename],
                STATIC_MIME_TYPES[filename],
                send_body=send_body,
            )
            return

        self._handle_api_get(subpath, parsed.query, send_body=send_body)

    def do_GET(self) -> None:
        self._handle_get_or_head(send_body=True)

    def do_HEAD(self) -> None:
        self._handle_get_or_head(send_body=False)

    def _handle_websocket(self) -> None:
        upgrade = (self.headers.get("Upgrade") or "").strip().lower()
        conn_hdr = (self.headers.get("Connection") or "").lower()
        ws_key = (self.headers.get("Sec-WebSocket-Key") or "").strip()
        if upgrade != "websocket" or "upgrade" not in conn_hdr or not ws_key:
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Expected WebSocket upgrade request"}
            )
            return

        self.close_connection = True
        client_ip = self.client_address[0]
        user_agent = self.headers.get("User-Agent", "")
        state = self.server.state

        try:
            self.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", compute_accept_key(ws_key))
            self.end_headers()
            self.wfile.flush()
        except OSError:
            return

        send_lock = threading.Lock()

        def send_frame(opcode: int, payload: bytes = b"") -> None:
            frame = encode_ws_frame(opcode, payload)
            with send_lock:
                self.wfile.write(frame)
                self.wfile.flush()

        def send_json(data: dict[str, Any]) -> None:
            send_frame(OP_TEXT, json.dumps(data).encode("utf-8"))

        state.register_ws(self.connection, client_ip)
        logger.debug("WebSocket connected from %s", client_ip)
        try:
            while not state._stop_event.is_set():
                msg_frame = read_ws_frame(self.rfile)
                if msg_frame is None:
                    break
                opcode, payload = msg_frame
                if opcode == OP_CLOSE:
                    with contextlib.suppress(OSError):
                        send_frame(OP_CLOSE)
                    break
                if opcode == OP_PING:
                    send_frame(OP_PONG, payload)
                    continue
                if opcode != OP_TEXT:
                    continue
                try:
                    msg = json.loads(payload.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    send_json({"t": "err", "error": "Invalid JSON message"})
                    continue
                if not isinstance(msg, dict):
                    continue
                self._dispatch_ws_message(msg, client_ip, user_agent, send_json)
        except (WebSocketError, BrokenPipeError, ConnectionResetError, OSError):
            logger.debug("WebSocket disconnected (%s)", client_ip)
        finally:
            state.unregister_ws(self.connection)

    def _dispatch_ws_message(
        self,
        msg: dict[str, Any],
        client_ip: str,
        user_agent: str,
        send_json: Callable[[dict[str, Any]], None],
    ) -> None:
        kind = msg.get("t")
        state = self.server.state
        try:
            if kind == "m":
                dx, dy = msg.get("dx", 0), msg.get("dy", 0)
                if _is_strict_int(dx) and _is_strict_int(dy):
                    state.queue_mouse_move(dx, dy, client_ip=client_ip, user_agent=user_agent)
                return
            if kind == "s":
                dy = msg.get("dy", 0)
                if _is_strict_int(dy):
                    state.queue_mouse_scroll(dy, client_ip=client_ip, user_agent=user_agent)
                return
            if kind == "c":
                state.click_mouse(
                    str(msg.get("button", "left")), client_ip=client_ip, user_agent=user_agent
                )
                return
            if kind == "kt":
                raw_text = msg.get("text")
                if isinstance(raw_text, str) and 1 <= len(raw_text) <= 1000:
                    state.type_text(raw_text, client_ip=client_ip, user_agent=user_agent)
                else:
                    send_json({"t": "err", "error": "'text' must be 1..1000 characters"})
                return
            if kind == "kk":
                keys = _validate_keyboard_keys(msg.get("keys"))
                if keys is not None:
                    state.press_keyboard_combo(keys, client_ip=client_ip, user_agent=user_agent)
                else:
                    send_json({"t": "err", "error": "'keys' must be 1..4 non-empty strings"})
                return
            if kind == "ping":
                send_json({"t": "pong"})
                return
        except BackendError as exc:
            send_json({"t": "err", "error": str(exc)})

    def _handle_admin_post(self, tail: list[str], client_ip: str) -> None:
        token = self.server.state.config.token
        if tail == ["login"]:
            body = self._read_json_body()
            if body is None or not isinstance(body.get("password"), str):
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'password' must be a string"}
                )
                return
            ok, status, val = self.server.state.attempt_admin_login(client_ip, body["password"])
            if not ok:
                self._send_json(status, {"ok": False, "error": val})
                return
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "is_admin": True},
                extra_headers={
                    "Set-Cookie": f"ps_admin={val}; HttpOnly; SameSite=Strict; Path=/{token}"
                },
            )
            return

        if tail == ["logout"]:
            self.server.state.revoke_admin_session(self.headers.get("Cookie", ""))
            self._send_json(
                HTTPStatus.OK,
                {"ok": True},
                extra_headers={
                    "Set-Cookie": f"ps_admin=; HttpOnly; SameSite=Strict; Path=/{token}; Max-Age=0"
                },
            )
            return

        if not self._require_admin():
            return

        if tail == ["logs", "clear"]:
            cleared = self.server.state.log_buffer.clear()
            self._send_json(HTTPStatus.OK, {"ok": True, "cleared": cleared})
            return

        if tail == ["clients", "block"]:
            body = self._read_json_body()
            if (
                body is None
                or not isinstance(body.get("ip"), str)
                or not isinstance(body.get("blocked"), bool)
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": 'Expected JSON {"ip": str, "blocked": bool}'},
                )
                return
            try:
                self.server.state.set_client_blocked(body["ip"], body["blocked"])
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "state": self.server.state.get_debug_snapshot()},
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown admin endpoint"})

    def _handle_mouse_post(self, endpoint: str, client_ip: str, user_agent: str) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return

        try:
            if endpoint == "move":
                raw_dx, raw_dy = body.get("dx", 0), body.get("dy", 0)
                if (
                    isinstance(raw_dx, bool)
                    or isinstance(raw_dy, bool)
                    or not isinstance(raw_dx, int)
                    or not isinstance(raw_dy, int)
                ):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'dx' and 'dy' must be integers"}
                    )
                    return
                self.server.state.move_mouse(
                    max(-500, min(500, raw_dx)),
                    max(-500, min(500, raw_dy)),
                    client_ip=client_ip,
                    user_agent=user_agent,
                )
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if endpoint == "click":
                button = str(body.get("button", "left"))
                self.server.state.click_mouse(button, client_ip=client_ip, user_agent=user_agent)
                self._send_json(HTTPStatus.OK, {"ok": True, "button": button})
                return

            if endpoint == "scroll":
                raw_dy = body.get("dy", 0)
                if isinstance(raw_dy, bool) or not isinstance(raw_dy, int):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'dy' must be an integer"}
                    )
                    return
                self.server.state.scroll_mouse(
                    max(-20, min(20, raw_dy)),
                    client_ip=client_ip,
                    user_agent=user_agent,
                )
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
        except BackendError as exc:
            status = (
                HTTPStatus.BAD_REQUEST
                if "Unsupported mouse button" in str(exc)
                else HTTPStatus.INTERNAL_SERVER_ERROR
            )
            self._send_json(status, {"ok": False, "error": str(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown mouse endpoint"})

    def _handle_keyboard_post(self, endpoint: str, client_ip: str, user_agent: str) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return

        try:
            if endpoint == "type":
                raw_text = body.get("text")
                if not isinstance(raw_text, str) or not raw_text:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "'text' must be a non-empty string"},
                    )
                    return
                if len(raw_text) > 1000:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "'text' exceeds 1000 character limit"},
                    )
                    return
                self.server.state.type_text(raw_text, client_ip=client_ip, user_agent=user_agent)
                self._send_json(HTTPStatus.OK, {"ok": True, "length": len(raw_text)})
                return

            if endpoint == "key":
                keys = _validate_keyboard_keys(body.get("keys"))
                if keys is None:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "'keys' must be a list of 1..4 non-empty strings"},
                    )
                    return
                self.server.state.press_keyboard_combo(
                    keys,
                    client_ip=client_ip,
                    user_agent=user_agent,
                )
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
        except BackendError as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown keyboard endpoint"})

    def _handle_jump_post(self, client_ip: str, user_agent: str) -> None:
        body = self._read_json_body()
        if body is None or "slide" not in body:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"slide": N}'})
            return
        raw_slide = body.get("slide")
        if isinstance(raw_slide, bool) or not isinstance(raw_slide, int):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'slide' must be an integer"})
            return
        try:
            if "jump_mode" in body and self.server.state.presentation is not None:
                self.server.state.presentation.set_jump_mode(str(body["jump_mode"]))
            new_slide = self.server.state.jump_to_slide(
                raw_slide,
                client_ip=client_ip,
                user_agent=user_agent,
            )
        except DeckError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        except BackendError as exc:
            logger.error("Backend error jumping to slide %s: %s", raw_slide, exc)
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
            return

        payload = self.server.state.get_presentation_snapshot()
        payload["ok"] = True
        payload["current_slide"] = new_slide
        self._send_json(HTTPStatus.OK, payload)

    def _handle_state_post(self) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return
        pres = self.server.state.presentation
        assert pres is not None
        try:
            cur = body.get("current_slide")
            tot = body.get("total_slides")
            if cur is not None and (isinstance(cur, bool) or not isinstance(cur, int)):
                raise DeckError("'current_slide' must be an integer.")
            if tot is not None and (isinstance(tot, bool) or not isinstance(tot, int)):
                raise DeckError("'total_slides' must be an integer.")
            pres.update_bounds(current_slide=cur, total_slides=tot)
            if "jump_mode" in body:
                pres.set_jump_mode(str(body["jump_mode"]))
        except DeckError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        self.server.state.notify_state_changed(invalidate_preview=False)
        payload = self.server.state.get_presentation_snapshot()
        payload["ok"] = True
        self._send_json(HTTPStatus.OK, payload)

    def do_POST(self) -> None:
        subpath = self._parse_authorized_subpath()
        if subpath is None:
            self._send_forbidden()
            return

        client_ip = self.client_address[0]
        user_agent = self.headers.get("User-Agent", "")

        if len(subpath) >= 2 and subpath[0] == "api" and subpath[1] == "admin":
            self._handle_admin_post(subpath[2:], client_ip)
            return

        if len(subpath) == 3 and subpath[0] == "api" and subpath[1] == "mouse":
            self._handle_mouse_post(subpath[2], client_ip, user_agent)
            return

        if len(subpath) == 3 and subpath[0] == "api" and subpath[1] == "keyboard":
            self._handle_keyboard_post(subpath[2], client_ip, user_agent)
            return

        if subpath == ["api", "jump"]:
            self._handle_jump_post(client_ip, user_agent)
            return

        if subpath == ["api", "state"]:
            self._handle_state_post()
            return

        action_id: str | None = None
        legacy = False
        if len(subpath) == 3 and subpath[0] == "api" and subpath[1] == "trigger":
            action_id = subpath[2]
        elif len(subpath) == 1 and subpath[0] in ("next", "prev"):
            action_id = subpath[0]
            legacy = True

        if action_id is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown endpoint"})
            return

        action = self.server.state.get_action(action_id)
        if action is None:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": f"Unknown action: {action_id}"},
            )
            return

        try:
            self.server.state.trigger_action(
                action,
                client_ip=client_ip,
                user_agent=user_agent,
            )
        except BackendError as exc:
            logger.error("Backend error for action %s: %s", action_id, exc)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": str(exc)},
            )
            return

        if legacy:
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        response_payload: dict[str, Any] = {"ok": True, "action": action_id}
        if self.server.state.config.presentation_hud and self.server.state.presentation is not None:
            response_payload["current_slide"] = self.server.state.presentation.current_slide
            response_payload["total_slides"] = self.server.state.presentation.total_slides
        self._send_json(HTTPStatus.OK, response_payload)

    def log_message(self, format: str, *args: object) -> None:
        logger.debug("%s - %s", self.address_string(), format % args)


def create_server(
    config: RemoteConfig,
    backend: InputBackend,
    *,
    on_client_locked: Callable[[str], None] | None = None,
    presentation: PresentationState | None = None,
    window_inspector: WindowInspector | None = None,
    preview_cache: PreviewCache | None = None,
) -> PhoneSliderHTTPServer:
    """Create a configured ``PhoneSliderHTTPServer`` instance."""
    state = ServerState(
        config=config,
        backend=backend,
        on_client_locked=on_client_locked,
        presentation=presentation,
        window_inspector=window_inspector or WindowInspector(),
        preview_cache=preview_cache,
    )
    return PhoneSliderHTTPServer((config.host, config.port), state)
