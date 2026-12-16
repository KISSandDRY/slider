"""Thread-safe shared server state, auth/admin enforcement, and coalesced input dispatch."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass, field
import gzip
from http import HTTPStatus
from http.cookies import SimpleCookie
from importlib import resources
import ipaddress
import logging
import secrets
import socket
import sys
import threading
import time
from typing import Any

from . import __version__
from .backends.base import BackendError, InputBackend
from .client_info import ClientResolver
from .config import (
    PROFILE_ALIASES,
    PROFILES,
    VALID_JOIN_POLICIES,
    ActionConfig,
    ConfigError,
    RemoteConfig,
    get_profile,
)
from .events import EventBus
from .log_buffer import LogBufferHandler
from .network import is_loopback_host
from .presentation import PresentationState
from .preview import PreviewCache, PreviewFrame
from .trust_store import TrustStore
from .window_info import WindowInfo, WindowInspector
from .ws import OP_BINARY

logger = logging.getLogger(__name__)

ADMIN_SESSION_TTL_S = 12 * 3600.0
MAX_ADMIN_SESSIONS = 64
FAILURE_WINDOW_S = 30.0
MAX_ADMIN_FAILURES = 5
MAX_TOKEN_FAILURES = 20
MAX_FAILURE_IPS = 256
POINTER_BOOST_WINDOW_S = 2.2
POINTER_STREAM_INTERVAL_S = 0.11
HTTP_PRESENCE_TTL_S = 8.0
MAX_HTTP_PRESENCE_IPS = 512

_BINARY_PREVIEW_MAGIC = b"PSF1"
_MIME_TO_BINARY_CODE: dict[str, int] = {
    "image/jpeg": 1,
    "image/bmp": 2,
}


def encode_binary_preview_packet(frame: PreviewFrame) -> bytes:
    """Encode a ``PreviewFrame`` into a compact binary WebSocket payload."""
    code = _MIME_TO_BINARY_CODE.get(frame.content_type, 0)
    return _BINARY_PREVIEW_MAGIC + bytes([code]) + int(frame.version).to_bytes(4, "big") + frame.data


WEB_ASSET_FILES: tuple[str, ...] = (
    "index.html",
    "style.css",
    "admin.css",
    "app.js",
    "remote_pad.js",
    "presenter.js",
    "admin.js",
    "favicon.svg",
)


def _load_web_asset(filename: str) -> bytes:
    return resources.files("phone_slider.web").joinpath(filename).read_bytes()


def _window_fingerprint(win: WindowInfo) -> tuple[str, str, int | None, int | None]:
    return (win.app_id, win.title, win.parsed_slide, win.parsed_total)


def _prune_window_failures(
    store: dict[str, list[float]],
    client_ip: str,
    now: float,
    limit: int,
) -> bool:
    """Return True if *client_ip* is currently over *limit* within ``FAILURE_WINDOW_S``."""
    recent = [t for t in store.get(client_ip, []) if now - t < FAILURE_WINDOW_S]
    if recent:
        store[client_ip] = recent
    else:
        store.pop(client_ip, None)
    return len(recent) >= limit


def _record_window_failure(store: dict[str, list[float]], client_ip: str, now: float) -> None:
    recent = [t for t in store.get(client_ip, []) if now - t < FAILURE_WINDOW_S]
    recent.append(now)
    if client_ip not in store and len(store) >= MAX_FAILURE_IPS:
        oldest = next(iter(store))
        store.pop(oldest, None)
    store[client_ip] = recent


class TransferRateLimitError(PermissionError):
    """Raised when too many invalid admin transfer password guesses occur."""


class PendingAdminTransfer:
    """In-flight admin role transfer waiting for target client confirmation."""

    __slots__ = ("created_at", "expires_at", "from_ip", "target_ip", "transfer_id")

    def __init__(
        self,
        *,
        transfer_id: str,
        target_ip: str,
        from_ip: str,
        created_at: float,
        expires_at: float,
    ) -> None:
        self.transfer_id = transfer_id
        self.target_ip = target_ip
        self.from_ip = from_ip
        self.created_at = created_at
        self.expires_at = expires_at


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
    trust_store: TrustStore | None = None
    invite_url: str = ""
    hotspot_info: dict[str, Any] | None = None
    authorized_ip: str | None = None
    started_at: float = field(default_factory=time.time)
    _ip_lock: threading.Lock = field(default_factory=threading.Lock)
    _input_lock: threading.Lock = field(default_factory=threading.Lock)
    _timer_lock: threading.Lock = field(default_factory=threading.Lock)
    _preview_timer: threading.Timer | None = None
    _stop_event: threading.Event = field(default_factory=threading.Event)
    _watcher_started: bool = False
    _stream_started: bool = False
    _pointer_activity_event: threading.Event = field(default_factory=threading.Event)
    _last_pointer_activity: float = 0.0
    _last_sse_stream_push: float = 0.0
    _was_in_presentation: bool = False
    _last_win_fp: tuple[str, str, int | None, int | None] | None = None
    _last_watcher_grid: tuple[float, ...] | None = None
    _actions_by_id: dict[str, ActionConfig] = field(init=False)
    _assets: dict[str, bytes] = field(init=False)
    _assets_gz: dict[str, bytes] = field(init=False)
    _ws_lock: threading.Lock = field(default_factory=threading.Lock)
    _ws_sockets: dict[socket.socket, str] = field(default_factory=dict)
    _ws_frame_senders: dict[socket.socket, Callable[[int, bytes], None]] = field(default_factory=dict)
    _sse_clients: dict[int, str] = field(default_factory=dict)
    _stream_started_seq: dict[int, int] = field(default_factory=dict)
    _http_last_seen: dict[str, tuple[float, int]] = field(default_factory=dict)
    _presence_seq: int = 0
    _left_ips: set[str] = field(default_factory=set)
    _admitted_ips: set[str] = field(default_factory=set)
    _admin_lock: threading.Lock = field(default_factory=threading.Lock)
    admin_ip: str | None = None
    _admin_sessions: dict[str, float] = field(default_factory=dict)
    _pending_transfer: PendingAdminTransfer | None = None
    _transfer_timer: threading.Timer | None = None
    _transfer_outcome: tuple[float, str, str] | None = None
    _admin_failures: dict[str, list[float]] = field(default_factory=dict)
    _transfer_failures: dict[str, list[float]] = field(default_factory=dict)
    _token_failures: dict[str, list[float]] = field(default_factory=dict)
    _banned_ips: set[str] = field(default_factory=set)
    _muted_ips: set[str] = field(default_factory=set)
    _unmuted_ips: set[str] = field(default_factory=set)
    clients_muted: bool = False
    join_policy: str = field(init=False)
    log_buffer: LogBufferHandler = field(default_factory=LogBufferHandler)
    _mouse_cond: threading.Condition = field(default_factory=threading.Condition)
    _pending_dx: int = 0
    _pending_dy: int = 0
    _pending_scroll: int = 0
    _mouse_worker_started: bool = False

    def __post_init__(self) -> None:
        self._actions_by_id = self.config.action_map()
        self.join_policy = self.config.join_policy
        if self.presentation is None:
            self.presentation = PresentationState(
                total_slides=self.config.total_slides,
                current_slide=self.config.initial_slide,
                jump_mode=self.config.jump_mode,
                jump_mode_auto=self.config.jump_mode_auto,
            )
        self.presentation.on_change = self._on_presentation_async_update
        if self.preview_cache is None:
            self.preview_cache = PreviewCache(enabled=self.config.enable_preview)
        self._assets = {name: _load_web_asset(name) for name in WEB_ASSET_FILES}
        self._assets_gz = {
            name: gzip.compress(raw, compresslevel=6) for name, raw in self._assets.items()
        }
        logging.getLogger("phone_slider").addHandler(self.log_buffer)

    def ensure_desktop_watcher(self) -> None:
        """Start the lightweight desktop metadata watcher (and adaptive remote stream) when needed."""
        wants_watcher = self.config.presentation_hud or (
            self.config.pointer_mode and self.config.enable_preview
        )
        if not wants_watcher or self._stop_event.is_set():
            return
        start_watcher = False
        start_stream = False
        with self._timer_lock:
            if not self._watcher_started:
                self._watcher_started = True
                start_watcher = True
            if (
                self.config.pointer_mode
                and self.preview_cache is not None
                and self.preview_cache.enabled
                and not self._stream_started
            ):
                self._stream_started = True
                start_stream = True
        if start_watcher:
            threading.Thread(
                target=self._desktop_watcher_loop,
                name="phone-slider-watcher",
                daemon=True,
            ).start()
        if start_stream:
            threading.Thread(
                target=self._pointer_stream_loop,
                name="phone-slider-preview-stream",
                daemon=True,
            ).start()

    def record_pointer_activity(self) -> None:
        """Mark active remote interaction to temporarily boost preview capture cadence."""
        if (
            self._stop_event.is_set()
            or not self.config.pointer_mode
            or self.preview_cache is None
            or not self.preview_cache.enabled
        ):
            return
        self._last_pointer_activity = time.monotonic()
        self._pointer_activity_event.set()

    def _pointer_stream_loop(self) -> None:
        """Push binary WS / adaptive preview frames during active remote gestures."""
        while not self._stop_event.is_set():
            if not self._pointer_activity_event.wait(timeout=1.0):
                continue
            self._pointer_activity_event.clear()
            while not self._stop_event.is_set():
                now = time.monotonic()
                if (now - self._last_pointer_activity) >= POINTER_BOOST_WINDOW_S:
                    break
                with self._ws_lock:
                    has_listeners = bool(self._ws_sockets or self._sse_clients)
                if (
                    not has_listeners
                    or not self.config.pointer_mode
                    or self.preview_cache is None
                    or not self.preview_cache.enabled
                ):
                    break
                win = self.window_inspector.get_active_window()
                t0 = time.monotonic()
                frame, changed, new_grid = self.preview_cache.store_if_changed(
                    win, prev_grid=self._last_watcher_grid
                )
                if new_grid is not None:
                    self._last_watcher_grid = new_grid
                if changed and frame is not None:
                    self.broadcast_ws_preview(frame)
                    now_push = time.monotonic()
                    if (now_push - self._last_sse_stream_push) >= 0.28:
                        self._last_sse_stream_push = now_push
                        self.event_bus.publish("preview", {"preview_version": frame.version})
                elapsed = time.monotonic() - t0
                sleep_s = max(0.05, POINTER_STREAM_INTERVAL_S - elapsed)
                if self._stop_event.wait(sleep_s):
                    return

    @staticmethod
    def _is_powerpoint_com_window(win: WindowInfo) -> bool:
        return sys.platform == "win32" and win.icon_key == "powerpoint"

    def _should_prefer_live_preview(self, win: WindowInfo) -> bool:
        if self.config.pointer_mode:
            return True
        return bool(
            self.preview_cache is not None
            and self.preview_cache.enabled
            and self.config.presentation_hud
            and self.presentation is not None
            and win.parsed_slide is None
            and not self._is_powerpoint_com_window(win)
            and self.presentation.needs_visual_sync
        )

    def _should_invalidate_preview(self, win: WindowInfo, *, use_deck_thumb: bool = False) -> bool:
        if self.config.pointer_mode:
            return True
        if self.config.presentation_hud and self.presentation is not None:
            effective_deck = use_deck_thumb and not self._should_prefer_live_preview(win)
            return self.presentation.is_active_presentation(win) and not effective_deck
        return False

    def _resync_slide_from_capture(self, win: WindowInfo) -> bool:
        """Capture one frame and visually match it to restore ``current_slide``."""
        if (
            self.presentation is None
            or self.preview_cache is None
            or not self.preview_cache.enabled
            or win.parsed_slide is not None
            or self._is_powerpoint_com_window(win)
            or not self.presentation.matches_active_window(win)
        ):
            return False
        frame, _changed, new_grid = self.preview_cache.store_if_changed(win, prev_grid=None)
        if new_grid is not None:
            self._last_watcher_grid = new_grid
        if frame is None:
            return False
        return self.presentation.identify_slide_from_image(frame.data, frame.content_type) is not None

    def _poll_host_visual_update(self, win: WindowInfo, *, now_presenting: bool) -> None:
        if self.preview_cache is None or not self.preview_cache.enabled:
            return
        frame, changed, new_grid = self.preview_cache.store_if_changed(
            win, prev_grid=self._last_watcher_grid
        )
        if new_grid is not None:
            self._last_watcher_grid = new_grid
        if frame is None:
            return

        slide_changed = False
        sync_changed = False
        now_matched = False
        if (
            now_presenting
            and self.config.presentation_hud
            and self.presentation is not None
            and self.presentation.matches_active_window(win)
            and win.parsed_slide is None
            and not self._is_powerpoint_com_window(win)
        ):
            now_matched = True
            if changed or self.presentation.needs_visual_sync:
                prev_slide = self.presentation.current_slide
                prev_needed = self.presentation.needs_visual_sync
                matched = self.presentation.identify_slide_from_image(frame.data, frame.content_type)
                if matched is not None:
                    slide_changed = matched != prev_slide
                    sync_changed = prev_needed
                elif changed and not self.presentation.looks_like_current_slide(
                    frame.data, frame.content_type
                ):
                    self.presentation.mark_visual_sync_needed()
                    sync_changed = not prev_needed

        if not (changed or slide_changed or sync_changed):
            return
        self.event_bus.publish("state", self._state_event_payload(win, frame.version))
        if self._should_invalidate_preview(win, use_deck_thumb=now_matched):
            self.event_bus.publish("preview", {"preview_version": frame.version})

    def _desktop_watcher_loop(self) -> None:
        """Poll window metadata at 1.0s intervals only while SSE subscribers exist."""
        while not self._stop_event.wait(1.0):
            if self.event_bus.subscriber_count == 0 or not (
                self.config.presentation_hud or (self.config.pointer_mode and self.config.enable_preview)
            ):
                continue
            win = self.window_inspector.get_active_window(force_refresh=True)
            fp = _window_fingerprint(win)
            if fp == self._last_win_fp:
                now_presenting = False
                if self.presentation is not None and self.config.presentation_hud:
                    now_presenting = self.presentation.is_active_presentation(win)
                    self._was_in_presentation = (
                        now_presenting and self.presentation.matches_active_window(win)
                    )
                    if now_presenting:
                        self.presentation.sync_from_window(win)
                wants_visual_poll = bool(
                    self.preview_cache is not None
                    and self.preview_cache.enabled
                    and (
                        self.config.pointer_mode
                        or (
                            self.config.presentation_hud
                            and now_presenting
                            and self.presentation is not None
                            and not self.presentation.is_blacked
                            and win.parsed_slide is None
                            and not (
                                self._is_powerpoint_com_window(win)
                                and self.presentation.matches_active_window(win)
                            )
                        )
                    )
                )
                if wants_visual_poll:
                    self._poll_host_visual_update(win, now_presenting=now_presenting)
                continue
            self._last_win_fp = fp
            self._last_watcher_grid = None
            now_presenting = False
            now_matched = False
            if self.presentation is not None and self.config.presentation_hud:
                now_presenting = self.presentation.is_active_presentation(win)
                if now_presenting or win.icon_key == "browser":
                    self.presentation.sync_from_window(win)
                now_presenting = self.presentation.is_active_presentation(win)
                if now_presenting:
                    now_matched = self.presentation.matches_active_window(win)
                    if (
                        now_matched
                        and win.parsed_slide is None
                        and not self._is_powerpoint_com_window(win)
                    ):
                        self._resync_slide_from_capture(win)
                else:
                    self.presentation.is_blacked = False
                self._was_in_presentation = now_matched
            self.notify_state_changed(
                invalidate_preview=self._should_invalidate_preview(win, use_deck_thumb=now_matched),
                delay_preview_s=0.0,
            )

    def _on_presentation_async_update(self) -> None:
        win = self.window_inspector.get_active_window(force_refresh=True)
        is_presenting = bool(self.presentation and self.presentation.is_active_presentation(win))
        matched = bool(
            is_presenting and self.presentation and self.presentation.matches_active_window(win)
        )
        self._was_in_presentation = matched
        if matched and win.parsed_slide is None and not self._is_powerpoint_com_window(win):
            self._resync_slide_from_capture(win)
        self.notify_state_changed(
            invalidate_preview=self._should_invalidate_preview(win, use_deck_thumb=matched),
            delay_preview_s=0.05,
        )

    def _state_event_payload(self, win: WindowInfo, preview_ver: int) -> dict[str, Any]:
        pres = self.presentation
        hud = bool(self.config.presentation_hud)
        is_presenting = bool(hud and pres and pres.is_active_presentation(win))
        deck_matches = bool(is_presenting and pres is not None and pres.window_matches_loaded_deck(win))
        matched_deck = pres.deck if (deck_matches and pres is not None) else None
        preview_source = (
            "deck"
            if (
                is_presenting
                and pres
                and pres.matches_active_window(win)
                and not self._should_prefer_live_preview(win)
            )
            else "live"
        )
        with self._admin_lock:
            current_admin_ip = self.admin_ip
        return {
            "profile": self.config.profile,
            "is_presenting": is_presenting,
            "is_blacked": bool(hud and pres and pres.is_blacked and is_presenting),
            "admin_ip": current_admin_ip,
            "clients_muted": self.clients_muted,
            "pending_transfer": self.get_pending_transfer_public(),
            "preview_version": preview_ver,
            "preview_source": preview_source,
            "deck_id": matched_deck.deck_id if matched_deck is not None else 0,
            "deck_name": matched_deck.source_path.name if matched_deck is not None else None,
            "current_notes": (pres.get_current_notes(win) if (hud and pres is not None) else ""),
            "thumbs_ready": bool(matched_deck and matched_deck.thumbs_ready),
            "current_slide": pres.current_slide if (hud and pres) else 1,
            "total_slides": pres.total_slides if (hud and pres) else None,
        }

    def notify_state_changed(
        self,
        *,
        invalidate_preview: bool = False,
        verify_slide_on_timer: bool = False,
        delay_preview_s: float = 0.15,
    ) -> None:
        """Broadcast a state update immediately and optionally schedule debounced preview/slide sync."""
        if self._stop_event.is_set():
            return
        preview_ver = self.preview_cache.version if self.preview_cache else 0
        win = self.window_inspector.get_active_window()
        self.event_bus.publish("state", self._state_event_payload(win, preview_ver))
        if (
            (not invalidate_preview and not verify_slide_on_timer)
            or self.preview_cache is None
            or not self.preview_cache.enabled
        ):
            return

        if delay_preview_s <= 0:
            if invalidate_preview:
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
                self._last_watcher_grid = None
                if self.presentation is not None and self.config.presentation_hud:
                    self.presentation.sync_from_window(latest_win)
            is_presenting = bool(
                self.presentation is not None and self.presentation.is_active_presentation(latest_win)
            )
            if not self.config.pointer_mode and self.presentation is not None and not is_presenting:
                return

            if (
                verify_slide_on_timer
                and self.config.presentation_hud
                and self.presentation is not None
                and is_presenting
                and not self.presentation.is_blacked
                and latest_win.parsed_slide is None
                and not self._is_powerpoint_com_window(latest_win)
                and self.presentation.matches_active_window(latest_win)
            ):
                frame, changed, new_grid = self.preview_cache.store_if_changed(
                    latest_win, prev_grid=None
                )
                if new_grid is not None:
                    self._last_watcher_grid = new_grid
                slide_changed = False
                if frame is not None:
                    prev_slide = self.presentation.current_slide
                    prev_needed = self.presentation.needs_visual_sync
                    matched = self.presentation.identify_slide_from_image(frame.data, frame.content_type)
                    if matched is not None:
                        slide_changed = matched != prev_slide or prev_needed
                if (
                    invalidate_preview
                    or slide_changed
                    or (changed and self.presentation.needs_visual_sync)
                ):
                    ver = frame.version if frame is not None else self.preview_cache.version
                    self.event_bus.publish("state", self._state_event_payload(latest_win, ver))
                    if invalidate_preview or self._should_prefer_live_preview(latest_win):
                        self.event_bus.publish("preview", {"preview_version": ver})
                return

            if invalidate_preview:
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
        self._pointer_activity_event.set()
        logging.getLogger("phone_slider").removeHandler(self.log_buffer)
        with self._mouse_cond:
            self._mouse_cond.notify_all()
        with self._ws_lock:
            sockets = list(self._ws_sockets.keys())
            self._ws_sockets.clear()
            self._ws_frame_senders.clear()
            self._sse_clients.clear()
            self._stream_started_seq.clear()
            self._http_last_seen.clear()
        for sock in sockets:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
        with self._timer_lock:
            if self._preview_timer is not None:
                self._preview_timer.cancel()
                self._preview_timer = None
            if self._transfer_timer is not None:
                self._transfer_timer.cancel()
                self._transfer_timer = None
        self.event_bus.close()
        if self.preview_cache is not None:
            self.preview_cache.clear()
        if self.presentation is not None:
            self.presentation.close()

    def _live_ips_locked(self, now: float | None = None) -> set[str]:
        cur = time.monotonic() if now is None else now
        socket_live = {ip for ip in self._ws_sockets.values() if ip} | {
            ip for ip in self._sse_clients.values() if ip
        }
        http_live: set[str] = set()
        expired: list[str] = []
        for ip, (ts, _seq) in self._http_last_seen.items():
            if (cur - ts) < HTTP_PRESENCE_TTL_S:
                http_live.add(ip)
            else:
                expired.append(ip)
        for ip in expired:
            self._http_last_seen.pop(ip, None)
            if ip not in socket_live:
                self._left_ips.add(ip)
        return socket_live | http_live

    def record_client_activity(self, client_ip: str) -> None:
        """Mark *client_ip* as actively connected based on recent authorized requests."""
        if not client_ip:
            return
        now = time.monotonic()
        with self._ws_lock:
            was_left = client_ip in self._left_ips
            self._presence_seq += 1
            if (
                client_ip not in self._http_last_seen
                and len(self._http_last_seen) >= MAX_HTTP_PRESENCE_IPS
            ):
                oldest = next(iter(self._http_last_seen))
                self._http_last_seen.pop(oldest, None)
            self._http_last_seen[client_ip] = (now, self._presence_seq)
            self._left_ips.discard(client_ip)
        if was_left:
            self.notify_state_changed(invalidate_preview=False)

    def _mark_stream_disconnected_locked(self, key: int, c_ip: str, now: float) -> str:
        started_seq = self._stream_started_seq.pop(key, 0)
        if not c_ip:
            return ""
        if c_ip in self._ws_sockets.values() or c_ip in self._sse_clients.values():
            return ""
        entry = self._http_last_seen.get(c_ip)
        if entry is not None:
            last_ts, last_seq = entry
            if last_seq > started_seq and (now - last_ts) < HTTP_PRESENCE_TTL_S:
                return ""
            self._http_last_seen.pop(c_ip, None)
        self._left_ips.add(c_ip)
        return c_ip

    def register_ws(
        self,
        sock: socket.socket,
        client_ip: str = "",
        send_frame: Callable[[int, bytes], None] | None = None,
    ) -> None:
        with self._ws_lock:
            self._ws_sockets[sock] = client_ip
            self._presence_seq += 1
            self._stream_started_seq[id(sock)] = self._presence_seq
            if send_frame is not None:
                self._ws_frame_senders[sock] = send_frame
            if client_ip:
                self._left_ips.discard(client_ip)
        self.notify_state_changed(invalidate_preview=False)

    def broadcast_ws_preview(self, frame: PreviewFrame) -> int:
        """Push a binary scaled preview frame directly over open WebSockets."""
        with self._ws_lock:
            targets = list(self._ws_frame_senders.items())
        if not targets:
            return 0
        packet = encode_binary_preview_packet(frame)
        delivered = 0
        for _sock, sender in targets:
            try:
                sender(OP_BINARY, packet)
                delivered += 1
            except OSError:
                continue
        return delivered

    def unregister_ws(self, sock: socket.socket) -> None:
        now = time.monotonic()
        with self._ws_lock:
            c_ip = self._ws_sockets.pop(sock, "")
            self._ws_frame_senders.pop(sock, None)
            became_offline_ip = self._mark_stream_disconnected_locked(id(sock), c_ip, now)
        if became_offline_ip:
            self._handle_client_went_offline(became_offline_ip)
        elif c_ip:
            self.notify_state_changed(invalidate_preview=False)

    def register_sse(self, sub: Any, client_ip: str) -> None:
        with self._ws_lock:
            self._sse_clients[id(sub)] = client_ip
            self._presence_seq += 1
            self._stream_started_seq[id(sub)] = self._presence_seq
            if client_ip:
                self._left_ips.discard(client_ip)
        self.notify_state_changed(invalidate_preview=False)

    def unregister_sse(self, sub: Any) -> None:
        now = time.monotonic()
        with self._ws_lock:
            c_ip = self._sse_clients.pop(id(sub), "")
            became_offline_ip = self._mark_stream_disconnected_locked(id(sub), c_ip, now)
        if became_offline_ip:
            self._handle_client_went_offline(became_offline_ip)
        elif c_ip:
            self.notify_state_changed(invalidate_preview=False)

    def _handle_client_went_offline(self, client_ip: str) -> None:
        if self._stop_event.is_set():
            return
        with self._admin_lock:
            if self._pending_transfer and self._pending_transfer.target_ip == client_ip:
                self._pending_transfer = None
                self._transfer_outcome = (time.monotonic(), "left", client_ip)
                self._cancel_transfer_timer_locked()
                logger.info("Cancelled pending admin transfer because %s left", client_ip)
        self.notify_state_changed(invalidate_preview=False)

    def _drop_ws_for_ip(self, target_ip: str) -> int:
        with self._ws_lock:
            victims = [sock for sock, s_ip in self._ws_sockets.items() if s_ip == target_ip]
        for sock in victims:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
        return len(victims)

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

    def has_valid_token(self, candidate: str) -> bool:
        return bool(candidate and secrets.compare_digest(candidate, self.config.token))

    def get_admin_ip(self) -> str | None:
        with self._admin_lock:
            return self.admin_ip

    def is_token_rate_limited(self, client_ip: str) -> bool:
        now = time.monotonic()
        with self._admin_lock:
            return _prune_window_failures(self._token_failures, client_ip, now, MAX_TOKEN_FAILURES)

    def record_token_failure(self, client_ip: str) -> None:
        now = time.monotonic()
        with self._admin_lock:
            _record_window_failure(self._token_failures, client_ip, now)

    def is_mac_trusted(self, mac: str | None) -> bool:
        return bool(self.trust_store is not None and self.trust_store.is_trusted(mac))

    def is_ip_trusted(self, client_ip: str) -> bool:
        if is_loopback_host(client_ip):
            return True
        if self.trust_store is None:
            return False
        mac = self.client_resolver.resolve_mac_quick(client_ip)
        return self.trust_store.is_trusted(mac)

    def authorize(
        self,
        token_segment: str,
        client_ip: str,
        *,
        user_agent: str = "",
    ) -> bool:
        """Verify URL token, ban list, join policy, IP lock, and first-admin role."""
        if not token_segment or not secrets.compare_digest(token_segment, self.config.token):
            return False

        is_loopback = is_loopback_host(client_ip)
        with self._ip_lock:
            if client_ip in self._banned_ips:
                return False
            already_admitted = client_ip in self._admitted_ips
            policy = self.join_policy

        trusted = False
        if not already_admitted and not is_loopback and policy != "allow":
            trusted = self.is_ip_trusted(client_ip)

        with self._admin_lock:
            will_claim_first_admin = (
                self.config.admin_mode == "first" and not is_loopback and self.admin_ip is None
            )

        rejected_by_policy = False
        muted_by_policy = False
        with self._ip_lock:
            if client_ip in self._banned_ips:
                return False
            already_admitted = client_ip in self._admitted_ips
            if not already_admitted and not is_loopback and not will_claim_first_admin and not trusted:
                if self.join_policy == "reject":
                    rejected_by_policy = True
                elif self.join_policy == "muted":
                    self._muted_ips.add(client_ip)
                    self._unmuted_ips.discard(client_ip)
                    muted_by_policy = True

            if rejected_by_policy:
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

            if allowed:
                self._admitted_ips.add(client_ip)

        if not allowed:
            return False

        needs_identity = bool(muted_by_policy or newly_locked or will_claim_first_admin)
        if (
            already_admitted
            and not needs_identity
            and self.client_resolver.is_enriched(client_ip, user_agent=user_agent)
        ):
            self.client_resolver.touch_fast(client_ip)
            self.record_client_activity(client_ip)
            return True

        identity = self.client_resolver.observe(client_ip, user_agent=user_agent)
        self.record_client_activity(client_ip)
        if muted_by_policy:
            logger.info("Client %s joined muted by default join policy", identity.format_log_tag())
        if newly_locked:
            logger.info("Remote locked to device: %s", identity.format_log_tag())
            if self.on_client_locked is not None:
                self.on_client_locked(identity.format_log_tag())

        if self.config.admin_mode == "first" and not is_loopback:
            assigned_admin = False
            with self._admin_lock:
                if self.admin_ip is None:
                    self.admin_ip = client_ip
                    assigned_admin = True
            if assigned_admin:
                with self._ip_lock:
                    self._muted_ips.discard(client_ip)
                logger.info(
                    "Admin role assigned to first connected device: %s",
                    identity.format_log_tag(),
                )
        return True

    def is_client_muted(self, client_ip: str, cookie_header: str = "") -> bool:
        with self._ip_lock:
            individually_muted = client_ip in self._muted_ips
            all_muted = self.clients_muted
            explicitly_unmuted = client_ip in self._unmuted_ips
        if individually_muted:
            return True
        if not all_muted or explicitly_unmuted:
            return False
        return not self.is_admin_request(client_ip, cookie_header)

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
            win = self.window_inspector.get_active_window(force_refresh=True)
            is_presenting = self.presentation.is_active_presentation(win)
            if is_presenting and self.presentation.should_track_action(win):
                cur = self.presentation.apply_action(action.id)
                tot = self.presentation.total_slides
                slide_tag = f" [slide={cur}/{tot}]" if tot else f" [slide={cur}]"
            else:
                if action.id in ("blank", "exit") and is_presenting:
                    self.presentation.apply_action(action.id)
                slide_tag = " [outside presentation]"
            use_deck_thumb = is_presenting and self.presentation.matches_active_window(win)
            self._was_in_presentation = use_deck_thumb
            should_inv = not self.presentation.is_blacked and self._should_invalidate_preview(
                win, use_deck_thumb=use_deck_thumb
            )
            should_verify = (
                is_presenting
                and not self.presentation.is_blacked
                and win.parsed_slide is None
                and not self._is_powerpoint_com_window(win)
                and action.id not in ("blank", "exit")
            )
            self.notify_state_changed(
                invalidate_preview=should_inv,
                verify_slide_on_timer=should_verify,
                delay_preview_s=0.22 if should_verify else 0.15,
            )
        elif self.config.pointer_mode:
            self.notify_state_changed(invalidate_preview=True, delay_preview_s=0.18)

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
        if self.presentation is None:
            raise RuntimeError("Presentation controller is not initialized.")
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
        win = self.window_inspector.get_active_window(force_refresh=True)
        is_presenting = self.presentation.is_active_presentation(win)
        use_deck_thumb = is_presenting and self.presentation.matches_active_window(win)
        should_verify = (
            is_presenting
            and not self.presentation.is_blacked
            and win.parsed_slide is None
            and not self._is_powerpoint_com_window(win)
        )
        self.notify_state_changed(
            invalidate_preview=self._should_invalidate_preview(win, use_deck_thumb=use_deck_thumb),
            verify_slide_on_timer=should_verify,
            delay_preview_s=0.22 if should_verify else 0.18,
        )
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
        now = time.monotonic()
        with self._admin_lock:
            expired = [k for k, exp in self._admin_sessions.items() if exp <= now]
            for k in expired:
                self._admin_sessions.pop(k, None)
            sessions = list(self._admin_sessions.keys())
        matched = False
        for session in sessions:
            if secrets.compare_digest(tok, session):
                matched = True
        return matched

    def is_admin_request(self, client_ip: str, cookie_header: str = "") -> bool:
        """Return True when the caller is authorized to access Admin Console endpoints."""
        with self._ip_lock:
            if client_ip in self._banned_ips:
                return False
        if self.config.admin_mode == "password":
            return self._has_valid_admin_cookie(cookie_header)
        with self._admin_lock:
            current_admin = self.admin_ip
        return is_loopback_host(client_ip) or (current_admin is not None and client_ip == current_admin)

    def attempt_admin_login(self, client_ip: str, password: str) -> tuple[bool, int, str]:
        """Verify preset admin password with rate limiting and return session token or error."""
        expected = self.config.admin_password
        if self.config.admin_mode != "password" or not expected:
            return False, int(HTTPStatus.BAD_REQUEST), "Password admin mode is not enabled."
        now = time.monotonic()
        with self._admin_lock:
            if _prune_window_failures(self._admin_failures, client_ip, now, MAX_ADMIN_FAILURES):
                return (
                    False,
                    int(HTTPStatus.TOO_MANY_REQUESTS),
                    "Too many failed attempts. Wait 30 seconds before retrying.",
                )

            if secrets.compare_digest(password, expected):
                self._admin_failures.pop(client_ip, None)
                expired = [k for k, exp in self._admin_sessions.items() if exp <= now]
                for k in expired:
                    self._admin_sessions.pop(k, None)
                while len(self._admin_sessions) >= MAX_ADMIN_SESSIONS:
                    oldest_tok = next(iter(self._admin_sessions))
                    self._admin_sessions.pop(oldest_tok, None)
                session_tok = secrets.token_urlsafe(32)
                self._admin_sessions[session_tok] = now + ADMIN_SESSION_TTL_S
                ok = True
            else:
                _record_window_failure(self._admin_failures, client_ip, now)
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
                    self._admin_sessions.pop(existing, None)

    def _validate_target_client(self, target_ip: str, *, verb: str) -> str:
        ip = target_ip.strip()
        if not ip:
            raise ValueError("Target client IP is required.")
        if is_loopback_host(ip):
            raise ValueError(f"Cannot {verb} host loopback address.")
        with self._admin_lock:
            current_admin = self.admin_ip
        if current_admin is not None and ip == current_admin:
            raise ValueError(f"Cannot {verb} the active Admin device.")
        return ip

    def set_client_banned(self, target_ip: str, banned: bool) -> None:
        """Ban or unban a non-admin LAN client IP and drop open WebSockets."""
        ip = self._validate_target_client(target_ip, verb="ban") if banned else target_ip.strip()
        if not ip:
            raise ValueError("Target client IP is required.")
        with self._ip_lock:
            if banned:
                self._banned_ips.add(ip)
                self._admitted_ips.discard(ip)
                if self.authorized_ip == ip:
                    self.authorized_ip = None
            else:
                self._banned_ips.discard(ip)
        if banned:
            self._drop_ws_for_ip(ip)
        logger.warning("Client %s %s by admin", ip, "banned" if banned else "unbanned")
        self.notify_state_changed(invalidate_preview=False)

    def set_client_muted(self, target_ip: str, muted: bool) -> None:
        """Mute or unmute input commands from *target_ip* without disconnecting UI view."""
        ip = self._validate_target_client(target_ip, verb="mute") if muted else target_ip.strip()
        if not ip:
            raise ValueError("Target client IP is required.")
        with self._ip_lock:
            if self.clients_muted:
                if muted:
                    self._unmuted_ips.discard(ip)
                else:
                    self._unmuted_ips.add(ip)
            else:
                if muted:
                    self._muted_ips.add(ip)
                else:
                    self._muted_ips.discard(ip)
        logger.info("Client %s %s by admin", ip, "muted" if muted else "unmuted")
        self.notify_state_changed(invalidate_preview=False)

    def set_all_clients_muted(self, muted: bool) -> None:
        """Globally mute or unmute all non-admin clients (view-only mode)."""
        with self._ip_lock:
            self.clients_muted = muted
            self._muted_ips.clear()
            self._unmuted_ips.clear()
        logger.info(
            "All non-admin clients %s by admin",
            "muted (view-only mode)" if muted else "unmuted",
        )
        self.notify_state_changed(invalidate_preview=False)

    def set_profile(self, profile_name: str) -> str:
        """Switch the active remote layout profile live across all connected clients."""
        cleaned = profile_name.strip().lower()
        try:
            profile_def = get_profile(cleaned)
        except ConfigError as exc:
            raise ValueError(str(exc)) from exc
        canonical = PROFILE_ALIASES.get(cleaned, cleaned)
        prev_profile = self.config.profile
        prev_def = PROFILES.get(prev_profile)

        with self._timer_lock:
            if self._preview_timer is not None:
                self._preview_timer.cancel()
                self._preview_timer = None
            self.config.profile = canonical
            if prev_def is None or self.config.title == prev_def.title:
                self.config.title = profile_def.title
            self.config.actions = profile_def.actions
            self.config.swipe_left_action = profile_def.swipe_left_action
            self.config.swipe_right_action = profile_def.swipe_right_action
            self.config.presentation_hud = canonical == "presentation"
            self.config.pointer_mode = canonical == "remote"
            self._actions_by_id = self.config.action_map()
            self._last_win_fp = None
            self._last_watcher_grid = None

        if not self.config.presentation_hud and self.presentation is not None:
            self.presentation.is_blacked = False
        if self.config.pointer_mode:
            self.ensure_mouse_worker()
        if self.config.presentation_hud or (self.config.pointer_mode and self.config.enable_preview):
            self.ensure_desktop_watcher()
        if self.config.presentation_hud and self.presentation is not None:
            win = self.window_inspector.get_active_window(force_refresh=True)
            self.presentation.sync_from_window(win)

        logger.info(
            "Profile switched live from %r to %r (hud=%s, pointer=%s)",
            prev_profile,
            canonical,
            self.config.presentation_hud,
            self.config.pointer_mode,
        )
        self.event_bus.publish(
            "config",
            {
                "profile": canonical,
                "presentation_hud": bool(self.config.presentation_hud),
                "pointer_mode": bool(self.config.pointer_mode),
            },
        )
        wants_preview = bool(
            self.preview_cache
            and self.preview_cache.enabled
            and (self.config.presentation_hud or self.config.pointer_mode)
        )
        self.notify_state_changed(
            invalidate_preview=wants_preview,
            delay_preview_s=0.05 if wants_preview else 0.0,
        )
        return canonical

    def set_join_policy(self, policy: str) -> str:
        """Set default policy for new incoming LAN clients: allow, muted, or reject."""
        cleaned = policy.strip().lower()
        if cleaned not in VALID_JOIN_POLICIES:
            raise ValueError(
                f"Invalid join policy {policy!r}; expected one of {sorted(VALID_JOIN_POLICIES)}."
            )
        with self._ip_lock:
            self.join_policy = cleaned
        logger.info("Default client join policy set to %s by admin", cleaned)
        self.notify_state_changed(invalidate_preview=False)
        return cleaned

    def set_lock_ip(self, locked: bool) -> bool:
        """Enable or disable first-IP lock at runtime for multi-device sharing."""
        with self._ip_lock:
            self.config.lock_ip = bool(locked)
            if not locked:
                self.authorized_ip = None
        logger.info("IP lock %s by admin", "enabled" if locked else "disabled (multi-device)")
        self.notify_state_changed(invalidate_preview=False)
        return bool(locked)

    def trust_client(
        self, *, mac: str = "", ip: str = "", trusted: bool, label: str = ""
    ) -> dict[str, Any]:
        """Add or remove a client MAC in the persistent local TrustStore."""
        if self.trust_store is None:
            raise ValueError("Trust store is disabled on this server.")
        resolved_mac = mac.strip()
        target_ip = ip.strip()
        if not resolved_mac and target_ip:
            resolved_mac = self.client_resolver.resolve_mac_quick(target_ip) or ""
        if not resolved_mac:
            raise ValueError("MAC address is not available for this device yet.")

        resolved_label = label.strip()
        if trusted:
            clients = self.client_resolver.snapshot_all()
            if not resolved_label:
                for item in clients:
                    item_mac = str(item.get("mac") or "").lower()
                    if item_mac == resolved_mac.lower() or (
                        target_ip and str(item.get("ip", "")) == target_ip
                    ):
                        resolved_label = str(
                            item.get("hostname") or item.get("device") or item.get("ip") or ""
                        )
                        break
            entry = self.trust_store.trust(resolved_mac, label=resolved_label)
            norm_mac = entry.mac
            with self._ip_lock:
                for item in clients:
                    c_ip = str(item.get("ip", ""))
                    c_mac = str(item.get("mac") or "").lower()
                    if c_ip and (c_mac == norm_mac or (target_ip and c_ip == target_ip)):
                        self._muted_ips.discard(c_ip)
                        self._unmuted_ips.add(c_ip)
            logger.info(
                "Trusted MAC %s (%s) by admin", norm_mac, resolved_label or target_ip or "device"
            )
        else:
            self.trust_store.untrust(resolved_mac)
            logger.info("Untrusted MAC %s by admin", resolved_mac.lower())
        self.notify_state_changed(invalidate_preview=False)
        return self.get_admin_snapshot()

    def release_ip_lock(self) -> str | None:
        """Release the current first-IP lock so the next client can claim access."""
        with self._ip_lock:
            prev = self.authorized_ip
            self.authorized_ip = None
        if prev:
            logger.info("Released IP lock (was %s)", prev)
            self.notify_state_changed(invalidate_preview=False)
        return prev

    def _validate_admin_transfer_target(self, target_ip: str) -> str:
        if self.config.admin_mode != "first":
            raise ValueError("Admin transfer is only available in automatic first-join mode.")
        ip = target_ip.strip()
        if not ip or is_loopback_host(ip):
            raise ValueError("Admin role can only be transferred to a connected non-loopback IP.")
        with self._ws_lock:
            live_ips = self._live_ips_locked()
            is_left = ip in self._left_ips and ip not in live_ips
        if is_left or (ip not in live_ips and not self.client_resolver.has_client(ip)):
            raise ValueError("Cannot transfer Admin role: client is not connected.")
        with self._ip_lock:
            if ip in self._banned_ips:
                raise ValueError("Unban the client before transferring Admin role.")
        return ip

    def transfer_admin(self, target_ip: str) -> None:
        """Transfer automatic Admin role to another connected non-banned LAN client IP."""
        ip = self._validate_admin_transfer_target(target_ip)
        with self._ip_lock:
            self._muted_ips.discard(ip)
            self._unmuted_ips.discard(ip)
        with self._admin_lock:
            prev = self.admin_ip
            self.admin_ip = ip
        logger.info("Admin role transferred from %s to %s", prev or "none", ip)
        self.notify_state_changed(invalidate_preview=False)

    def _cancel_transfer_timer_locked(self) -> None:
        with self._timer_lock:
            if self._transfer_timer is not None:
                self._transfer_timer.cancel()
                self._transfer_timer = None

    def _expire_pending_transfer_locked(self, now: float) -> bool:
        if self._pending_transfer is not None and now >= self._pending_transfer.expires_at:
            target = self._pending_transfer.target_ip
            self._pending_transfer = None
            self._transfer_outcome = (now, "expired", target)
            self._cancel_transfer_timer_locked()
            logger.info("Admin transfer request to %s timed out", target)
            return True
        return False

    def _on_transfer_timeout(self, transfer_id: str) -> None:
        if self._stop_event.is_set():
            return
        expired = False
        with self._admin_lock:
            if self._pending_transfer and self._pending_transfer.transfer_id == transfer_id:
                expired = self._expire_pending_transfer_locked(time.monotonic())
        if expired:
            self.notify_state_changed(invalidate_preview=False)

    def get_pending_transfer_public(self, *, client_ip: str = "") -> dict[str, Any] | None:
        now = time.monotonic()
        expired = False
        res: dict[str, Any] | None = None
        with self._admin_lock:
            expired = self._expire_pending_transfer_locked(now)
            if self._pending_transfer is not None:
                pt = self._pending_transfer
                res = {
                    "id": pt.transfer_id,
                    "target_ip": pt.target_ip,
                    "from_ip": pt.from_ip,
                    "expires_in_s": max(1, round(pt.expires_at - now)),
                    "requires_password": bool(self.config.transfer_password),
                    "for_me": bool(client_ip and client_ip == pt.target_ip),
                }
        if expired:
            self.notify_state_changed(invalidate_preview=False)
        return res

    def request_admin_transfer(self, target_ip: str, *, from_ip: str) -> dict[str, Any]:
        """Initiate a timed confirmation request to transfer Admin role to *target_ip*."""
        ip = self._validate_admin_transfer_target(target_ip)

        now = time.monotonic()
        timeout_s = float(self.config.transfer_timeout)
        tid = secrets.token_urlsafe(8)
        with self._admin_lock:
            if self.admin_ip == ip:
                raise ValueError("Client is already the active Admin.")
            self._pending_transfer = PendingAdminTransfer(
                transfer_id=tid,
                target_ip=ip,
                from_ip=from_ip,
                created_at=now,
                expires_at=now + timeout_s,
            )
            self._transfer_outcome = None
        with self._timer_lock:
            if self._transfer_timer is not None:
                self._transfer_timer.cancel()
            timer = threading.Timer(timeout_s + 0.05, self._on_transfer_timeout, args=(tid,))
            timer.daemon = True
            self._transfer_timer = timer
            timer.start()

        logger.info(
            "Admin transfer requested for %s by %s (timeout=%ds)",
            ip,
            from_ip,
            self.config.transfer_timeout,
        )
        self.notify_state_changed(invalidate_preview=False)
        pending = self.get_pending_transfer_public()
        return (
            pending
            if pending is not None
            else {
                "id": tid,
                "target_ip": ip,
                "from_ip": from_ip,
                "expires_in_s": max(1, round(timeout_s)),
                "requires_password": bool(self.config.transfer_password),
                "for_me": False,
            }
        )

    def cancel_admin_transfer(self) -> None:
        now = time.monotonic()
        with self._admin_lock:
            if self._pending_transfer is None:
                return
            target = self._pending_transfer.target_ip
            self._pending_transfer = None
            self._transfer_outcome = (now, "cancelled", target)
            self._cancel_transfer_timer_locked()
        logger.info("Admin transfer request cancelled")
        self.notify_state_changed(invalidate_preview=False)

    def respond_admin_transfer(
        self, client_ip: str, *, accept: bool, password: str = ""
    ) -> tuple[bool, str]:
        """Target client accepts (with optional transfer password) or declines a pending transfer."""
        now = time.monotonic()
        with self._admin_lock:
            expired = self._expire_pending_transfer_locked(now)
            pt = self._pending_transfer
            if pt is None:
                msg = "Admin transfer request expired." if expired else "No pending admin transfer."
                raise ValueError(msg)
            if client_ip != pt.target_ip:
                raise PermissionError("This admin transfer request is for another device.")
            if not accept:
                self._pending_transfer = None
                self._transfer_outcome = (now, "declined", client_ip)
                self._cancel_transfer_timer_locked()
                accepted_flag = False
            else:
                expected = self.config.transfer_password
                if expected:
                    if _prune_window_failures(
                        self._transfer_failures, client_ip, now, MAX_ADMIN_FAILURES
                    ):
                        raise TransferRateLimitError(
                            "Too many wrong transfer password attempts. Wait 30 seconds before retrying."
                        )
                    if not secrets.compare_digest(password, expected):
                        _record_window_failure(self._transfer_failures, client_ip, now)
                        logger.warning("Wrong admin transfer password from %s", client_ip)
                        raise PermissionError("Incorrect transfer password.")
                    self._transfer_failures.pop(client_ip, None)
                self._pending_transfer = None
                self._transfer_outcome = (now, "accepted", client_ip)
                self._cancel_transfer_timer_locked()
                accepted_flag = True

        if not accepted_flag:
            logger.info("Client %s declined admin transfer", client_ip)
            self.notify_state_changed(invalidate_preview=False)
            return False, "Admin transfer declined."

        self.transfer_admin(client_ip)
        return True, "Admin rights accepted."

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
            self.record_pointer_activity()
        self.client_resolver.touch_fast(client_ip, action_id="mouse:move")

    def queue_mouse_scroll(self, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        dy = max(-20, min(20, dy))
        if dy:
            self.ensure_mouse_worker()
            with self._mouse_cond:
                self._pending_scroll = max(-60, min(60, self._pending_scroll + dy))
                self._mouse_cond.notify()
            self.record_pointer_activity()
        self.client_resolver.touch_fast(client_ip, action_id="mouse:scroll")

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
        self.record_pointer_activity()
        self.client_resolver.touch_fast(client_ip, action_id="mouse:move")

    def click_mouse(self, button: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        with self._input_lock:
            self._flush_pending_mouse_locked()
            self.backend.click_mouse(button)
        self.record_pointer_activity()
        identity = self.client_resolver.observe(
            client_ip, user_agent=user_agent, action_id=f"mouse:{button}"
        )
        logger.info("Mouse click %r triggered by %s", button, identity.format_log_tag())
        if self.config.pointer_mode and self.preview_cache and self.preview_cache.enabled:
            self.notify_state_changed(invalidate_preview=True, delay_preview_s=0.20)

    def scroll_mouse(self, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        with self._input_lock:
            self.backend.scroll_mouse(dy)
        self.record_pointer_activity()
        self.client_resolver.touch_fast(client_ip, action_id="mouse:scroll")

    def type_text(self, text: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        win = self.window_inspector.get_active_window()
        with self._input_lock:
            self.backend.set_terminal_focused(win.icon_key == "terminal")
            self.backend.type_text(text)
        self.record_pointer_activity()
        self.client_resolver.observe(client_ip, user_agent=user_agent, action_id="kbd:type")
        if self.config.pointer_mode and self.preview_cache and self.preview_cache.enabled:
            self.notify_state_changed(invalidate_preview=True, delay_preview_s=0.20)

    def press_keyboard_combo(
        self, keys: list[str], *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        with self._input_lock:
            self.backend.press_keys(keys)
        self.record_pointer_activity()
        self.client_resolver.observe(client_ip, user_agent=user_agent, action_id=f"kbd:{'+'.join(keys)}")
        if self.config.pointer_mode and self.preview_cache and self.preview_cache.enabled:
            self.notify_state_changed(invalidate_preview=True, delay_preview_s=0.20)

    def get_presentation_snapshot(
        self, *, force_window_refresh: bool = False, client_ip: str = ""
    ) -> dict[str, Any]:
        window = self.window_inspector.get_active_window(force_refresh=force_window_refresh)
        self._last_win_fp = _window_fingerprint(window)
        if self.config.presentation_hud and self.presentation is not None:
            self.presentation.sync_from_window(window)
            payload = self.presentation.to_public_dict(
                window=window,
                preview_available=bool(self.preview_cache and self.preview_cache.enabled),
                always_preview=bool(self.config.pointer_mode),
                prefer_live_preview=self._should_prefer_live_preview(window),
            )
        else:
            payload = {
                "is_presenting": False,
                "is_blacked": False,
                "current_slide": 1,
                "total_slides": None,
                "jump_mode": self.config.jump_mode,
                "deck_id": 0,
                "deck_name": None,
                "current_notes": "",
                "thumbs_ready": False,
                "thumbs_loading": False,
                "preview_available": bool(
                    self.preview_cache and self.preview_cache.enabled and self.config.pointer_mode
                ),
                "preview_source": "live",
                "slides": [],
                "window": window.to_public_dict(),
            }
        payload["profile"] = self.config.profile
        payload["state_version"] = self.event_bus.version
        payload["preview_version"] = self.preview_cache.version if self.preview_cache else 0
        payload["pending_transfer"] = self.get_pending_transfer_public(client_ip=client_ip)
        return payload

    def get_admin_snapshot(self) -> dict[str, Any]:
        window = self.window_inspector.get_active_window()
        now = time.monotonic()
        with self._ip_lock:
            banned_snapshot = set(self._banned_ips)
            muted_snapshot = set(self._muted_ips)
            unmuted_snapshot = set(self._unmuted_ips)
            all_muted = self.clients_muted
            policy = self.join_policy
            lock_ip_enabled = self.config.lock_ip
            locked_ip = self.authorized_ip
        with self._ws_lock:
            ws_count = len(self._ws_sockets)
            ws_ips = {ip for ip in self._ws_sockets.values() if ip}
            live_ips = self._live_ips_locked(now)
            left_snapshot = set(self._left_ips)
        with self._admin_lock:
            current_admin_ip = self.admin_ip
            admin_sessions = sum(1 for exp in self._admin_sessions.values() if exp > now)
            self._expire_pending_transfer_locked(now)
            outcome = self._transfer_outcome
            recent_outcome = (
                {"status": outcome[1], "target_ip": outcome[2]}
                if outcome is not None and (now - outcome[0]) < 8.0
                else None
            )
        pending_transfer = self.get_pending_transfer_public()
        clients = self.client_resolver.snapshot_all()
        for entry in clients:
            c_ip = str(entry.get("ip", ""))
            entry["banned"] = c_ip in banned_snapshot
            entry["online"] = c_ip in live_ips
            entry["ws"] = c_ip in ws_ips
            entry["left"] = (c_ip in left_snapshot) and (c_ip not in live_ips)
            entry["trusted"] = self.is_mac_trusted(entry.get("mac"))
            if is_loopback_host(c_ip):
                entry["role"] = "host"
            elif self.config.admin_mode == "first" and current_admin_ip and c_ip == current_admin_ip:
                entry["role"] = "admin"
            else:
                entry["role"] = "client"
            if entry["role"] == "client":
                entry["muted"] = (
                    (c_ip not in unmuted_snapshot) if all_muted else (c_ip in muted_snapshot)
                )
            else:
                entry["muted"] = False

        def _ip_sort_key(item: dict[str, Any]) -> tuple[int, int, str]:
            raw_ip = str(item.get("ip", ""))
            try:
                addr = ipaddress.ip_address(raw_ip)
                return (0, addr.version, f"{int(addr):039d}")
            except ValueError:
                return (1, 0, raw_ip)

        clients.sort(key=_ip_sort_key)
        muted_count = sum(1 for entry in clients if entry["muted"])
        trusted_devices = self.trust_store.list_devices() if self.trust_store is not None else []
        payload: dict[str, Any] = {
            "version": __version__,
            "platform": sys.platform,
            "profile": self.config.profile,
            "available_profiles": list(PROFILES.keys()),
            "backend": self.backend.name,
            "admin_mode": self.config.admin_mode,
            "admin_ip": current_admin_ip,
            "admin_sessions": admin_sessions,
            "lock_ip": lock_ip_enabled,
            "authorized_ip": locked_ip,
            "clients_muted": all_muted,
            "join_policy": policy,
            "trust_store_enabled": self.trust_store is not None,
            "trusted_devices": trusted_devices,
            "trusted_count": len(trusted_devices),
            "invite_available": True,
            "uptime_s": round(max(0.0, time.time() - self.started_at), 1),
            "sse_subscribers": self.event_bus.subscriber_count,
            "ws_clients": ws_count,
            "banned_count": len(banned_snapshot),
            "muted_count": muted_count,
            "pending_transfer": pending_transfer,
            "transfer_outcome": recent_outcome,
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
        if self.config.pointer_mode:
            payload["pointer"] = {"scroll_mode": self.config.scroll_mode}
        if self.hotspot_info:
            payload["hotspot"] = self.hotspot_info
        return payload
