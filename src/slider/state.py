"""Thread-safe shared server coordinator delegating auth, presence, and pointer subsystems."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
import gzip
from importlib import resources
import ipaddress
import logging
from pathlib import Path
import secrets
import socket
import sys
import threading
import time
from typing import Any

from . import __commit__, __version__, format_version
from ._security import TokenRedactingFilter, const_eq, extract_cookie_value
from .admin_policy import (
    ADMIN_SESSION_TTL_S,
    MAX_ADMIN_FAILURES,
    AdminAuthPolicy,
    PendingAdminTransfer,
    TransferRateLimitError,
    _record_window_failure,
)
from .backends.base import InputBackend
from .client_info import ClientResolver
from .config import (
    MODE_ALIASES,
    MODES,
    VALID_JOIN_POLICIES,
    ActionConfig,
    ConfigError,
    RemoteConfig,
    get_mode,
)
from .events import EventBus, Subscription
from .log_buffer import LogBufferHandler
from .network import is_local_host_ip, is_loopback_host
from .pointer_worker import PointerCoalescer
from .presence import HTTP_PRESENCE_TTL_S, PresenceHub, encode_binary_preview_packet
from .presentation import PresentationState
from .preview import PreviewCache, PreviewFrame
from .trust_store import TrustStore, normalize_mac
from .window_info import WindowInfo, WindowInspector

__all__ = [
    "ADMIN_SESSION_TTL_S",
    "HTTP_PRESENCE_TTL_S",
    "MAX_ADMIN_FAILURES",
    "WEB_ASSET_FILES",
    "PendingAdminTransfer",
    "ServerState",
    "TransferRateLimitError",
    "_record_window_failure",
    "encode_binary_preview_packet",
]

logger = logging.getLogger(__name__)

POINTER_BOOST_WINDOW_S = 2.2
POINTER_STREAM_INTERVAL_S = 0.11
MAX_ADMITTED_IPS = 512

WEB_ASSET_FILES: tuple[str, ...] = (
    "index.html",
    "tokens.css",
    "style.css",
    "presenter.css",
    "admin.css",
    "app.js",
    "remote_pad.js",
    "presenter.js",
    "admin.js",
    "admin_status.js",
    "admin_clients.js",
    "admin_logs.js",
    "favicon.svg",
)


def _load_web_asset(filename: str) -> bytes:
    try:
        return resources.files("slider.web").joinpath(filename).read_bytes()
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        meipass = getattr(sys, "_MEIPASS", None)
        if isinstance(meipass, str | Path):
            candidate = Path(meipass) / "slider" / "web" / filename
            if candidate.is_file():
                return candidate.read_bytes()
        raise


def _window_fingerprint(win: WindowInfo) -> tuple[str, str, int | None, int | None]:
    return (win.app_id, win.title, win.parsed_slide, win.parsed_total)


@dataclass(frozen=True, slots=True)
class _ModeSnapshot:
    """Immutable snapshot of active mode fields replaced atomically on live switches."""

    mode: str
    title: str | None
    actions: tuple[ActionConfig, ...]
    actions_by_id: dict[str, ActionConfig]
    swipe_left_action: str | None
    swipe_right_action: str | None
    presentation_hud: bool
    pointer_mode: bool

    @classmethod
    def from_config(cls, config: RemoteConfig) -> _ModeSnapshot:
        return cls(
            mode=config.mode,
            title=config.title,
            actions=tuple(config.actions),
            actions_by_id=config.action_map(),
            swipe_left_action=config.swipe_left_action,
            swipe_right_action=config.swipe_right_action,
            presentation_hud=bool(config.presentation_hud),
            pointer_mode=bool(config.pointer_mode),
        )


@dataclass
class ServerState:
    """Thread-safe shared coordinator across HTTP/SSE/WebSocket handler threads."""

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
    tls_sha256: str = ""
    ctl_secret: str = ""
    on_shutdown_requested: Callable[[], None] | None = None
    hotspot_info: dict[str, Any] | None = None
    authorized_ip: str | None = None
    started_at: float = field(default_factory=time.time)
    _started_monotonic: float = field(default_factory=time.monotonic)
    log_buffer: LogBufferHandler = field(default_factory=LogBufferHandler)
    _ip_lock: threading.Lock = field(default_factory=threading.Lock)
    _input_lock: threading.Lock = field(default_factory=threading.Lock)
    _timer_lock: threading.Lock = field(default_factory=threading.Lock)
    _watcher_lock: threading.Lock = field(default_factory=threading.Lock)
    _preview_timer: threading.Timer | None = None
    _stop_event: threading.Event = field(default_factory=threading.Event)
    _mode_wake_event: threading.Event = field(default_factory=threading.Event)
    _watcher_started: bool = False
    _stream_started: bool = False
    _pointer_activity_event: threading.Event = field(default_factory=threading.Event)
    _last_pointer_activity: float = 0.0
    _last_sse_stream_push: float = 0.0
    _last_win_fp: tuple[str, str, int | None, int | None] | None = None
    _last_watcher_grid: tuple[float, ...] | None = None
    _actions_by_id: dict[str, ActionConfig] = field(init=False)
    _mode_snapshot: _ModeSnapshot = field(init=False)
    _token_filter: TokenRedactingFilter = field(init=False)
    _filtered_targets: list[logging.Filterer] = field(default_factory=list, init=False)
    _assets: dict[str, bytes] = field(init=False)
    _assets_gz: dict[str, bytes] = field(init=False)
    _admitted_ips: OrderedDict[str, None] = field(default_factory=OrderedDict)
    _client_cookies: OrderedDict[str, str] = field(default_factory=OrderedDict)
    _ip_to_cookie: dict[str, str] = field(default_factory=dict)
    _banned_client_cookies: set[str] = field(default_factory=set)
    _authorized_client_cookie: str | None = None
    _authorized_mac: str = ""
    _admin_client_cookie: str | None = None
    _admin_mac: str = ""
    _banned_ips: set[str] = field(default_factory=set)
    _muted_ips: set[str] = field(default_factory=set)
    _unmuted_ips: set[str] = field(default_factory=set)
    clients_muted: bool = False
    join_policy: str = field(init=False)
    admin_policy: AdminAuthPolicy = field(init=False)
    presence: PresenceHub = field(init=False)
    pointer: PointerCoalescer = field(init=False)

    def __post_init__(self) -> None:
        if not self.ctl_secret:
            self.ctl_secret = secrets.token_urlsafe(32)
        self._mode_snapshot = _ModeSnapshot.from_config(self.config)
        self._actions_by_id = self._mode_snapshot.actions_by_id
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
        self.admin_policy = AdminAuthPolicy(
            config=self.config,
            stop_event=self._stop_event,
            notify_change=lambda: self.notify_state_changed(invalidate_preview=False),
        )
        self.presence = PresenceHub(
            on_notify=lambda: self.notify_state_changed(invalidate_preview=False),
            on_client_offline=self._handle_client_went_offline,
        )
        self.pointer = PointerCoalescer(
            backend=self.backend,
            client_resolver=self.client_resolver,
            window_inspector=self.window_inspector,
            input_lock=self._input_lock,
            stop_event=self._stop_event,
            on_activity=self.record_pointer_activity,
            on_delayed_preview=self._notify_pointer_preview,
        )
        pkg_logger = logging.getLogger("slider")
        self.log_buffer.set_redacted_token(self.config.token)
        if self.log_buffer not in pkg_logger.handlers:
            pkg_logger.addHandler(self.log_buffer)
        self._token_filter = TokenRedactingFilter(self.config.token)
        filter_targets: list[logging.Filterer] = [pkg_logger]
        for handler in list(pkg_logger.handlers) + list(logging.getLogger().handlers):
            if handler is not self.log_buffer and handler not in filter_targets:
                filter_targets.append(handler)
        for target in filter_targets:
            target.addFilter(self._token_filter)
        self._filtered_targets = filter_targets

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    def is_stopping(self) -> bool:
        return self._stop_event.is_set()

    def can_accept_ws(self, client_ip: str = "") -> bool:
        return self.presence.can_accept_ws(client_ip)

    def can_accept_sse(self, client_ip: str = "") -> bool:
        return self.presence.can_accept_sse(client_ip)

    def get_web_asset(self, filename: str) -> tuple[bytes, bytes]:
        return self._assets[filename], self._assets_gz[filename]

    def can_visual_sync(
        self,
        win: WindowInfo,
        *,
        require_match: bool = True,
        allow_blacked: bool = False,
    ) -> bool:
        """Return True when *win* supports visual NCC slide matching against the active deck."""
        snap = self._mode_snapshot
        if not snap.presentation_hud or self.presentation is None:
            return False
        if not allow_blacked and self.presentation.is_blacked:
            return False
        if win.parsed_slide is not None or self._is_powerpoint_com_window(win):
            return False
        return not (require_match and not self.presentation.matches_active_window(win))

    # Compatibility properties preserving internal accessors used by tests and subcomponents.
    @property
    def _ws_lock(self) -> threading.Lock:
        return self.presence._ws_lock

    @property
    def _ws_sockets(self) -> dict[socket.socket, str]:
        return self.presence._ws_sockets

    @property
    def _http_last_seen(self) -> dict[str, tuple[float, int]]:
        return self.presence._http_last_seen

    @property
    def _left_ips(self) -> OrderedDict[str, None]:
        return self.presence._left_ips

    @property
    def _admin_lock(self) -> threading.Lock:
        return self.admin_policy._admin_lock

    @property
    def admin_ip(self) -> str | None:
        return self.admin_policy.admin_ip

    @admin_ip.setter
    def admin_ip(self, value: str | None) -> None:
        self.admin_policy.admin_ip = value

    @property
    def _pending_transfer(self) -> PendingAdminTransfer | None:
        return self.admin_policy._pending_transfer

    @_pending_transfer.setter
    def _pending_transfer(self, value: PendingAdminTransfer | None) -> None:
        self.admin_policy._pending_transfer = value

    @property
    def _admin_failures(self) -> dict[str, list[float]]:
        return self.admin_policy._admin_failures

    @property
    def _token_failures(self) -> dict[str, list[float]]:
        return self.admin_policy._token_failures

    @property
    def _admin_sessions(self) -> dict[str, float]:
        return self.admin_policy._admin_sessions

    def _wants_desktop_watcher(self) -> bool:
        snap = self._mode_snapshot
        return bool(snap.presentation_hud or (snap.pointer_mode and self.config.enable_preview))

    def _notify_pointer_preview(self) -> None:
        if self._mode_snapshot.pointer_mode and self.preview_cache and self.preview_cache.enabled:
            self.notify_state_changed(invalidate_preview=True, delay_preview_s=0.20)

    def ensure_desktop_watcher(self) -> None:
        """Start the lightweight desktop metadata watcher (and adaptive remote stream) when needed."""
        if not self._wants_desktop_watcher() or self._stop_event.is_set():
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
        self._mode_wake_event.set()
        if start_watcher:
            threading.Thread(
                target=self._desktop_watcher_loop,
                name="slider-watcher",
                daemon=True,
            ).start()
        if start_stream:
            threading.Thread(
                target=self._pointer_stream_loop,
                name="slider-preview-stream",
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
        try:
            while not self._stop_event.is_set():
                if not self._pointer_activity_event.wait(timeout=1.0):
                    continue
                self._pointer_activity_event.clear()
                while not self._stop_event.is_set():
                    now = time.monotonic()
                    if (now - self._last_pointer_activity) >= POINTER_BOOST_WINDOW_S:
                        break
                    if (
                        not self.presence.has_listeners()
                        or not self.config.pointer_mode
                        or self.preview_cache is None
                        or not self.preview_cache.enabled
                    ):
                        break
                    win = self.window_inspector.get_active_window()
                    t0 = time.monotonic()
                    with self._watcher_lock:
                        prev_grid = self._last_watcher_grid
                    frame, changed, new_grid = self.preview_cache.store_if_changed(
                        win, prev_grid=prev_grid
                    )
                    if new_grid is not None:
                        with self._watcher_lock:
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
        except Exception:
            logger.exception("Pointer preview stream loop crashed unexpectedly")
        finally:
            with self._timer_lock:
                self._stream_started = False

    @staticmethod
    def _is_powerpoint_com_window(win: WindowInfo) -> bool:
        return sys.platform == "win32" and win.icon_key == "powerpoint"

    def _should_prefer_live_preview(self, win: WindowInfo) -> bool:
        if self._mode_snapshot.pointer_mode:
            return True
        return bool(
            self.preview_cache is not None
            and self.preview_cache.enabled
            and self.can_visual_sync(win, require_match=False, allow_blacked=True)
            and self.presentation is not None
            and self.presentation.needs_visual_sync
        )

    def _should_invalidate_preview(self, win: WindowInfo, *, use_deck_thumb: bool = False) -> bool:
        snap = self._mode_snapshot
        if snap.pointer_mode:
            return True
        if snap.presentation_hud and self.presentation is not None:
            effective_deck = use_deck_thumb and not self._should_prefer_live_preview(win)
            return self.presentation.is_active_presentation(win) and not effective_deck
        return False

    def _resync_slide_from_capture(self, win: WindowInfo) -> bool:
        """Capture one frame and visually match it to restore ``current_slide``."""
        if (
            self.presentation is None
            or self.preview_cache is None
            or not self.preview_cache.enabled
            or not self.can_visual_sync(win, allow_blacked=True)
        ):
            return False
        frame, _changed, new_grid = self.preview_cache.store_if_changed(win, prev_grid=None)
        if new_grid is not None:
            with self._watcher_lock:
                self._last_watcher_grid = new_grid
        if frame is None:
            return False
        return self.presentation.identify_slide_from_image(frame.data, frame.content_type) is not None

    def _poll_host_visual_update(self, win: WindowInfo, *, now_presenting: bool) -> None:
        if self.preview_cache is None or not self.preview_cache.enabled:
            return
        with self._watcher_lock:
            prev_grid = self._last_watcher_grid
        frame, changed, new_grid = self.preview_cache.store_if_changed(win, prev_grid=prev_grid)
        if new_grid is not None:
            with self._watcher_lock:
                self._last_watcher_grid = new_grid
        if frame is None:
            return

        slide_changed = False
        sync_changed = False
        now_matched = False
        if (
            now_presenting
            and self.presentation is not None
            and self.can_visual_sync(win, allow_blacked=True)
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
        """Sleep with zero wakeups while idle; poll at 1.0s only when active UI clients watch."""
        while not self._stop_event.is_set():
            if not self._wants_desktop_watcher():
                self._mode_wake_event.clear()
                if self._stop_event.is_set():
                    return
                if not self._wants_desktop_watcher():
                    self._mode_wake_event.wait()
                continue
            if self.event_bus.subscriber_count == 0:
                self.event_bus.wait_for_subscribers()
                continue
            if self._stop_event.wait(1.0):
                return
            if not self._wants_desktop_watcher() or self.event_bus.subscriber_count == 0:
                continue

            win = self.window_inspector.get_active_window(force_refresh=True)
            fp = _window_fingerprint(win)
            with self._watcher_lock:
                fp_unchanged = fp == self._last_win_fp
                if not fp_unchanged:
                    self._last_win_fp = fp
                    self._last_watcher_grid = None
            if fp_unchanged:
                now_presenting = False
                if self.presentation is not None and self.config.presentation_hud:
                    now_presenting = self.presentation.is_active_presentation(win)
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
            now_presenting = False
            now_matched = False
            if self.presentation is not None and self.config.presentation_hud:
                now_presenting = self.presentation.is_active_presentation(win)
                if now_presenting or win.icon_key == "browser":
                    self.presentation.sync_from_window(win)
                now_presenting = self.presentation.is_active_presentation(win)
                if now_presenting:
                    now_matched = self.presentation.matches_active_window(win)
                    if now_matched and self.can_visual_sync(win, allow_blacked=True):
                        self._resync_slide_from_capture(win)
                else:
                    self.presentation.is_blacked = False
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
        if matched and self.can_visual_sync(win, allow_blacked=True):
            self._resync_slide_from_capture(win)
        self.notify_state_changed(
            invalidate_preview=self._should_invalidate_preview(win, use_deck_thumb=matched),
            delay_preview_s=0.05,
        )

    def _state_event_payload(self, win: WindowInfo, preview_ver: int) -> dict[str, Any]:
        pres = self.presentation
        snap = self._mode_snapshot
        hud = snap.presentation_hud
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
        current_admin_ip = self.admin_policy.get_admin_ip()
        return {
            "mode": snap.mode,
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
            "thumbs_loading": bool(matched_deck and matched_deck.thumbs_loading),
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
            with self._watcher_lock:
                fp_changed = fp != self._last_win_fp
                if fp_changed:
                    self._last_win_fp = fp
                    self._last_watcher_grid = None
            if fp_changed and self.presentation is not None and self.config.presentation_hud:
                self.presentation.sync_from_window(latest_win)
            is_presenting = bool(
                self.presentation is not None and self.presentation.is_active_presentation(latest_win)
            )
            if not self.config.pointer_mode and self.presentation is not None and not is_presenting:
                if self.presentation.is_blacked or fp_changed:
                    self.presentation.is_blacked = False
                    ver = self.preview_cache.version
                    self.event_bus.publish("state", self._state_event_payload(latest_win, ver))
                return

            if (
                verify_slide_on_timer
                and is_presenting
                and self.presentation is not None
                and self.can_visual_sync(latest_win)
            ):
                frame, changed, new_grid = self.preview_cache.store_if_changed(
                    latest_win, prev_grid=None
                )
                if new_grid is not None:
                    with self._watcher_lock:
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
            if self._stop_event.is_set():
                return
            if self._preview_timer is not None:
                self._preview_timer.cancel()
            timer = threading.Timer(delay_preview_s, _invalidate)
            timer.daemon = True
            self._preview_timer = timer
            timer.start()

    def close(self) -> None:
        """Stop background watcher/timers, wake SSE subscribers, and free caches."""
        self._stop_event.set()
        self._mode_wake_event.set()
        self._pointer_activity_event.set()
        logging.getLogger("slider").removeHandler(self.log_buffer)
        for target in self._filtered_targets:
            target.removeFilter(self._token_filter)
        self._filtered_targets.clear()
        self.log_buffer.close()
        self.pointer.wake_all()
        self.presence.close()
        self.admin_policy.close()
        with self._timer_lock:
            if self._preview_timer is not None:
                self._preview_timer.cancel()
                self._preview_timer = None
        self.event_bus.close()
        if self.preview_cache is not None:
            self.preview_cache.clear()
        if self.presentation is not None:
            self.presentation.close()

    def record_client_activity(self, client_ip: str) -> None:
        self.presence.record_client_activity(client_ip)

    def register_ws(
        self,
        sock: socket.socket,
        client_ip: str = "",
        send_frame: Callable[[int, bytes], None] | None = None,
    ) -> None:
        self.presence.register_ws(sock, client_ip, send_frame=send_frame)

    def broadcast_ws_preview(self, frame: PreviewFrame) -> int:
        return self.presence.broadcast_ws_preview(frame)

    def unregister_ws(self, sock: socket.socket) -> None:
        self.presence.unregister_ws(sock)

    def register_sse(
        self, sub: Subscription, client_ip: str, *, sock: socket.socket | None = None
    ) -> None:
        self.presence.register_sse(sub, client_ip, sock=sock)

    def unregister_sse(self, sub: Subscription) -> None:
        self.presence.unregister_sse(sub)

    def _handle_client_went_offline(self, client_ip: str) -> None:
        if self._stop_event.is_set():
            return
        self.admin_policy.cancel_on_client_offline(client_ip)
        self.notify_state_changed(invalidate_preview=False)

    def ensure_mouse_worker(self) -> None:
        self.pointer.ensure_worker()

    def has_valid_token(self, candidate: str) -> bool:
        return bool(candidate and const_eq(candidate, self.config.token))

    def get_admin_ip(self) -> str | None:
        return self.admin_policy.get_admin_ip()

    def is_token_rate_limited(self, client_ip: str) -> bool:
        return self.admin_policy.is_token_rate_limited(client_ip)

    def record_token_failure(self, client_ip: str) -> None:
        self.admin_policy.record_token_failure(client_ip)

    def is_mac_trusted(self, mac: str | None) -> bool:
        return bool(self.trust_store is not None and self.trust_store.is_trusted(mac))

    def is_ip_trusted(self, client_ip: str) -> bool:
        if is_local_host_ip(client_ip):
            return True
        if self.trust_store is None:
            return False
        mac = self.client_resolver.resolve_mac_quick(client_ip)
        return self.trust_store.is_trusted(mac)

    @staticmethod
    def _normalize_roam_mac(raw_mac: str | None) -> str:
        if not raw_mac:
            return ""
        try:
            return normalize_mac(raw_mac)
        except ValueError:
            return ""

    def _find_cookie_locked(self, candidate: str) -> str | None:
        if not candidate:
            return None
        matched: str | None = None
        for tok in self._client_cookies:
            if const_eq(candidate, tok):
                matched = tok
        return matched

    def _is_cookie_banned_locked(self, candidate: str) -> bool:
        if not candidate:
            return False
        banned = False
        for tok in self._banned_client_cookies:
            if const_eq(candidate, tok):
                banned = True
        return banned

    def _bind_client_cookie_locked(self, client_ip: str, existing_cookie: str | None = None) -> str:
        tok = existing_cookie or self._ip_to_cookie.get(client_ip)
        if not tok:
            tok = secrets.token_urlsafe(24)
        self._client_cookies[tok] = client_ip
        self._client_cookies.move_to_end(tok)
        self._ip_to_cookie[client_ip] = tok
        while len(self._client_cookies) > MAX_ADMITTED_IPS:
            evicted_tok, evicted_ip = next(iter(self._client_cookies.items()))
            if evicted_tok in (self._authorized_client_cookie, self._admin_client_cookie):
                self._client_cookies.move_to_end(evicted_tok)
                if len(self._client_cookies) <= 2:
                    break
                continue
            self._client_cookies.pop(evicted_tok, None)
            if self._ip_to_cookie.get(evicted_ip) == evicted_tok:
                self._ip_to_cookie.pop(evicted_ip, None)
        return tok

    def get_client_cookie_for_ip(self, client_ip: str) -> str:
        """Return the bound ``slider_client`` cookie token for *client_ip*, if any."""
        if not client_ip or is_local_host_ip(client_ip):
            return ""
        with self._ip_lock:
            return self._ip_to_cookie.get(client_ip, "")

    def authorize(
        self,
        token_segment: str,
        client_ip: str,
        *,
        user_agent: str = "",
        ctl_header: str = "",
        cookie_header: str = "",
    ) -> bool:
        """Verify URL token, ban list, join policy, IP lock, and first-admin role.

        Recognizes roaming devices (Wi-Fi handoff / DHCP IP change) via their bound
        ``HttpOnly`` ``slider_client`` session cookie (or matching non-placeholder MAC),
        migrating ``authorized_ip`` and first-join ``admin_ip`` seamlessly without
        allowing unauthorized devices or banned clients through.
        """
        if not token_segment or not const_eq(token_segment, self.config.token):
            return False

        is_loopback = is_loopback_host(client_ip)
        if (
            is_loopback
            and ctl_header
            and self.ctl_secret
            and const_eq(ctl_header.strip(), self.ctl_secret)
        ):
            return True

        is_host_client = is_local_host_ip(client_ip)
        incoming_cookie = "" if is_host_client else extract_cookie_value(cookie_header, "slider_client")
        with self._ip_lock:
            if client_ip in self._banned_ips:
                return False
            already_admitted = client_ip in self._admitted_ips
            policy = self.join_policy

        candidate_mac = ""
        if not is_host_client and (
            not already_admitted or not self._authorized_mac or not self._admin_mac
        ):
            candidate_mac = self._normalize_roam_mac(self.client_resolver.resolve_mac_quick(client_ip))

        trusted = False
        if not already_admitted and not is_host_client and policy != "allow":
            trusted = self.is_ip_trusted(client_ip)

        rejected_by_policy = False
        muted_by_policy = False
        newly_locked = False
        assigned_admin = False
        roamed_from_ip: str | None = None
        roam_reason = ""
        migrated_lock = False
        migrated_admin = False
        with self._ip_lock, self._admin_lock:
            if client_ip in self._banned_ips:
                return False
            if incoming_cookie and self._is_cookie_banned_locked(incoming_cookie):
                return False

            matched_cookie = self._find_cookie_locked(incoming_cookie) if incoming_cookie else None
            already_admitted = client_ip in self._admitted_ips

            if not is_host_client:
                prev_ip_from_cookie = (
                    self._client_cookies.get(matched_cookie) if matched_cookie is not None else None
                )
                matches_auth_cookie = bool(
                    matched_cookie is not None
                    and self._authorized_client_cookie is not None
                    and matched_cookie == self._authorized_client_cookie
                )
                matches_admin_cookie = bool(
                    matched_cookie is not None
                    and self._admin_client_cookie is not None
                    and matched_cookie == self._admin_client_cookie
                )
                matches_auth_mac = bool(
                    matched_cookie is None
                    and candidate_mac
                    and self._authorized_mac
                    and candidate_mac == self._authorized_mac
                    and self.authorized_ip
                    and self.authorized_ip != client_ip
                )
                matches_admin_mac = bool(
                    matched_cookie is None
                    and candidate_mac
                    and self._admin_mac
                    and candidate_mac == self._admin_mac
                    and self.admin_ip
                    and self.admin_ip != client_ip
                )

                if prev_ip_from_cookie and prev_ip_from_cookie != client_ip:
                    roamed_from_ip = prev_ip_from_cookie
                    roam_reason = "session cookie"
                elif matches_auth_mac and self.authorized_ip:
                    roamed_from_ip = self.authorized_ip
                    roam_reason = "MAC address"
                elif matches_admin_mac and self.admin_ip:
                    roamed_from_ip = self.admin_ip
                    roam_reason = "MAC address"

                if roamed_from_ip is not None:
                    if roamed_from_ip in self._banned_ips:
                        return False
                    already_admitted = True
                    if roamed_from_ip in self._muted_ips:
                        self._muted_ips.add(client_ip)
                    if roamed_from_ip in self._unmuted_ips:
                        self._unmuted_ips.add(client_ip)
                    if matches_auth_cookie or matches_auth_mac or self.authorized_ip == roamed_from_ip:
                        self.authorized_ip = client_ip
                        if candidate_mac:
                            self._authorized_mac = candidate_mac
                        migrated_lock = True
                    if self.config.admin_mode == "first" and (
                        matches_admin_cookie or matches_admin_mac or self.admin_ip == roamed_from_ip
                    ):
                        self.admin_ip = client_ip
                        self._muted_ips.discard(client_ip)
                        if candidate_mac:
                            self._admin_mac = candidate_mac
                        migrated_admin = True
                    if matched_cookie is not None:
                        if self._ip_to_cookie.get(roamed_from_ip) == matched_cookie:
                            self._ip_to_cookie.pop(roamed_from_ip, None)
                    else:
                        carried_cookie = self._ip_to_cookie.pop(roamed_from_ip, None)
                        if carried_cookie is not None:
                            matched_cookie = carried_cookie

            can_claim_first_admin = (
                self.config.admin_mode == "first" and not is_host_client and self.admin_ip is None
            )
            if not already_admitted and not is_host_client and not can_claim_first_admin and not trusted:
                if self.join_policy == "reject":
                    rejected_by_policy = True
                elif self.join_policy == "muted":
                    self._muted_ips.add(client_ip)
                    self._unmuted_ips.discard(client_ip)
                    muted_by_policy = True

            if rejected_by_policy:
                return False

            if self.config.lock_ip and not is_host_client:
                if self.authorized_ip is None:
                    self.authorized_ip = client_ip
                    newly_locked = True
                allowed = client_ip == self.authorized_ip
            else:
                allowed = True

            if not allowed:
                return False

            self._admitted_ips[client_ip] = None
            self._admitted_ips.move_to_end(client_ip)
            while len(self._admitted_ips) > MAX_ADMITTED_IPS:
                self._admitted_ips.popitem(last=False)

            if can_claim_first_admin:
                self.admin_ip = client_ip
                self._muted_ips.discard(client_ip)
                assigned_admin = True

            if not is_host_client:
                bound_tok = self._bind_client_cookie_locked(client_ip, existing_cookie=matched_cookie)
                if self.authorized_ip == client_ip:
                    self._authorized_client_cookie = bound_tok
                    if candidate_mac:
                        self._authorized_mac = candidate_mac
                if self.config.admin_mode == "first" and self.admin_ip == client_ip:
                    self._admin_client_cookie = bound_tok
                    if candidate_mac:
                        self._admin_mac = candidate_mac

        if roamed_from_ip is not None:
            self.presence.drop_ws_for_ip(roamed_from_ip)
            self.presence.drop_sse_for_ip(roamed_from_ip)

        needs_identity = bool(
            muted_by_policy or newly_locked or assigned_admin or roamed_from_ip is not None
        )
        if (
            already_admitted
            and not needs_identity
            and self.client_resolver.is_enriched(client_ip, user_agent=user_agent)
        ):
            self.client_resolver.touch_fast(client_ip)
            self.record_client_activity(client_ip)
            return True

        identity = self.client_resolver.observe(client_ip, user_agent=user_agent)
        observed_mac = self._normalize_roam_mac(identity.mac)
        if observed_mac and not is_host_client:
            with self._ip_lock, self._admin_lock:
                if self.authorized_ip == client_ip:
                    self._authorized_mac = observed_mac
                if self.config.admin_mode == "first" and self.admin_ip == client_ip:
                    self._admin_mac = observed_mac
        self.record_client_activity(client_ip)
        if roamed_from_ip is not None:
            migrated_parts = []
            if migrated_lock:
                migrated_parts.append("ip_lock")
            if migrated_admin:
                migrated_parts.append("admin")
            suffix = f" ({', '.join(migrated_parts)})" if migrated_parts else ""
            logger.info(
                "Client IP roamed %s -> %s via %s%s: %s",
                roamed_from_ip,
                client_ip,
                roam_reason,
                suffix,
                identity.format_log_tag(),
            )
            self.notify_state_changed(invalidate_preview=False)
        if muted_by_policy:
            logger.info("Client %s joined muted by default join policy", identity.format_log_tag())
        if newly_locked:
            logger.info("Remote locked to device: %s", identity.format_log_tag())
            if self.on_client_locked is not None:
                self.on_client_locked(identity.format_log_tag())
        if assigned_admin:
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
        return self._mode_snapshot.actions_by_id.get(action_id)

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
            should_inv = not self.presentation.is_blacked and self._should_invalidate_preview(
                win, use_deck_thumb=use_deck_thumb
            )
            should_verify = (
                is_presenting
                and action.id not in ("blank", "exit")
                and self.can_visual_sync(win, require_match=False)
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
        win = self.window_inspector.get_active_window()
        is_presenting = self.presentation.is_active_presentation(win)
        use_deck_thumb = is_presenting and self.presentation.matches_active_window(win)
        should_verify = is_presenting and self.can_visual_sync(win, require_match=False)
        self.notify_state_changed(
            invalidate_preview=self._should_invalidate_preview(win, use_deck_thumb=use_deck_thumb),
            verify_slide_on_timer=should_verify,
            delay_preview_s=0.22 if should_verify else 0.18,
        )
        return new_slide

    def is_admin_request(
        self,
        client_ip: str,
        cookie_header: str = "",
        ctl_header: str = "",
    ) -> bool:
        """Return True when the caller is authorized to access Admin Console endpoints."""
        with self._ip_lock:
            if client_ip in self._banned_ips:
                return False
        if (
            ctl_header
            and self.ctl_secret
            and is_loopback_host(client_ip)
            and const_eq(ctl_header.strip(), self.ctl_secret)
        ):
            return True
        return self.admin_policy.is_admin_request(client_ip, cookie_header)

    def request_shutdown(self) -> None:
        """Initiate server shutdown from an authenticated local control request."""
        self._stop_event.set()
        cb = self.on_shutdown_requested
        if cb is not None:
            threading.Thread(
                target=cb,
                name="slider-ctl-shutdown",
                daemon=True,
            ).start()

    def attempt_admin_login(self, client_ip: str, password: str) -> tuple[bool, int, str]:
        return self.admin_policy.attempt_admin_login(client_ip, password)

    def revoke_admin_session(self, cookie_header: str) -> None:
        self.admin_policy.revoke_admin_session(cookie_header)

    def _validate_target_client(self, target_ip: str, *, verb: str) -> str:
        ip = target_ip.strip()
        if not ip:
            raise ValueError("Target client IP is required.")
        if is_local_host_ip(ip):
            raise ValueError(f"Cannot {verb} the host address.")
        current_admin = self.admin_policy.get_admin_ip()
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
                self._admitted_ips.pop(ip, None)
                revoked_cookie = self._ip_to_cookie.pop(ip, None)
                if revoked_cookie:
                    self._client_cookies.pop(revoked_cookie, None)
                    self._banned_client_cookies.add(revoked_cookie)
                if self.authorized_ip == ip:
                    self.authorized_ip = None
                    self._authorized_client_cookie = None
                    self._authorized_mac = ""
            else:
                self._banned_ips.discard(ip)
        if banned:
            self.presence.drop_ws_for_ip(ip)
            self.presence.drop_sse_for_ip(ip)
            self.admin_policy.cancel_transfer_for_ip(ip, reason="banned")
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
                    self._muted_ips.add(ip)
                else:
                    self._muted_ips.discard(ip)
                    self._unmuted_ips.add(ip)
            else:
                if muted:
                    self._muted_ips.add(ip)
                    self._unmuted_ips.discard(ip)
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

    def set_mode(self, mode_name: str) -> str:
        """Switch the active remote layout mode live across all connected clients."""
        cleaned = mode_name.strip().lower()
        try:
            mode_def = get_mode(cleaned)
        except ConfigError as exc:
            raise ValueError(str(exc)) from exc
        canonical = MODE_ALIASES.get(cleaned, cleaned)
        prev_mode = self.config.mode
        prev_def = MODES.get(prev_mode)

        with self._timer_lock:
            if self._preview_timer is not None:
                self._preview_timer.cancel()
                self._preview_timer = None
            self.config.mode = canonical
            if prev_def is None or self.config.title == prev_def.title:
                self.config.title = mode_def.title
            self.config.actions = mode_def.actions
            self.config.swipe_left_action = mode_def.swipe_left_action
            self.config.swipe_right_action = mode_def.swipe_right_action
            self.config.presentation_hud = canonical == "presentation"
            self.config.pointer_mode = canonical == "remote"
            next_snapshot = _ModeSnapshot.from_config(self.config)
            self._mode_snapshot = next_snapshot
            self._actions_by_id = next_snapshot.actions_by_id
        with self._watcher_lock:
            self._last_win_fp = None
            self._last_watcher_grid = None

        if not self.config.presentation_hud and self.presentation is not None:
            self.presentation.is_blacked = False
        if self.config.pointer_mode:
            self.ensure_mouse_worker()
        self._mode_wake_event.set()
        if self._wants_desktop_watcher():
            self.ensure_desktop_watcher()
        if self.config.presentation_hud and self.presentation is not None:
            win = self.window_inspector.get_active_window(force_refresh=True)
            self.presentation.sync_from_window(win)

        logger.info(
            "Mode switched live from %r to %r (hud=%s, pointer=%s)",
            prev_mode,
            canonical,
            self.config.presentation_hud,
            self.config.pointer_mode,
        )
        self.event_bus.publish(
            "config",
            {
                "mode": canonical,
                "presentation_hud": bool(self.config.presentation_hud),
                "pointer_mode": bool(self.config.pointer_mode),
            },
        )
        wants_preview = bool(
            self.preview_cache and self.preview_cache.enabled and self._wants_desktop_watcher()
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
                self._authorized_client_cookie = None
                self._authorized_mac = ""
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
            norm_mac = normalize_mac(resolved_mac)
            self.trust_store.untrust(norm_mac)
            clients = self.client_resolver.snapshot_all()
            current_admin = self.admin_policy.get_admin_ip()
            with self._ip_lock:
                matching_ips: set[str] = set()
                for item in clients:
                    c_ip = str(item.get("ip", ""))
                    c_mac = str(item.get("mac") or "").lower()
                    if c_ip and (c_mac == norm_mac or (target_ip and c_ip == target_ip)):
                        matching_ips.add(c_ip)
                if target_ip:
                    matching_ips.add(target_ip)
                for c_ip in matching_ips:
                    self._unmuted_ips.discard(c_ip)
                    if (
                        self.join_policy == "muted"
                        and not is_local_host_ip(c_ip)
                        and c_ip != current_admin
                    ):
                        self._muted_ips.add(c_ip)
            logger.info("Untrusted MAC %s by admin", norm_mac)
        self.notify_state_changed(invalidate_preview=False)
        return self.get_admin_snapshot()

    def release_ip_lock(self) -> str | None:
        """Release the current first-IP lock so the next client can claim access."""
        with self._ip_lock:
            prev = self.authorized_ip
            self.authorized_ip = None
            self._authorized_client_cookie = None
            self._authorized_mac = ""
        if prev:
            logger.info("Released IP lock (was %s)", prev)
            self.notify_state_changed(invalidate_preview=False)
        return prev

    def _validate_admin_transfer_target(self, target_ip: str) -> str:
        if self.config.admin_mode != "first":
            raise ValueError("Admin transfer is only available in automatic first-join mode.")
        ip = target_ip.strip()
        if not ip or is_local_host_ip(ip):
            raise ValueError("Admin role can only be transferred to a connected remote client IP.")
        is_left, is_live = self.presence.is_ip_left_or_unknown(ip)
        if is_left or (not is_live and not self.client_resolver.has_client(ip)):
            raise ValueError("Cannot transfer Admin role: client is not connected.")
        with self._ip_lock:
            if ip in self._banned_ips:
                raise ValueError("Unban the client before transferring Admin role.")
        return ip

    def transfer_admin(self, target_ip: str) -> None:
        """Transfer automatic Admin role to another connected non-banned LAN client IP."""
        ip = self._validate_admin_transfer_target(target_ip)
        target_mac = self._normalize_roam_mac(self.client_resolver.resolve_mac_quick(ip))
        with self._ip_lock, self._admin_lock:
            self._muted_ips.discard(ip)
            self._unmuted_ips.discard(ip)
            prev = self.admin_ip
            self.admin_ip = ip
            self._admin_client_cookie = self._ip_to_cookie.get(ip)
            self._admin_mac = target_mac
        logger.info("Admin role transferred from %s to %s", prev or "none", ip)
        self.notify_state_changed(invalidate_preview=False)

    def get_pending_transfer_public(self, *, client_ip: str = "") -> dict[str, Any] | None:
        return self.admin_policy.get_pending_transfer_public(client_ip=client_ip)

    def request_admin_transfer(self, target_ip: str, *, from_ip: str) -> dict[str, Any]:
        """Initiate a timed confirmation request to transfer Admin role to *target_ip*."""
        ip = self._validate_admin_transfer_target(target_ip)
        return self.admin_policy.request_transfer(ip, from_ip=from_ip)

    def cancel_admin_transfer(self) -> None:
        self.admin_policy.cancel_transfer()

    def respond_admin_transfer(
        self, client_ip: str, *, accept: bool, password: str = ""
    ) -> tuple[bool, str]:
        """Target client accepts (with optional transfer password) or declines a pending transfer."""
        try:
            accepted = self.admin_policy.respond_transfer(client_ip, accept=accept, password=password)
        except (TransferRateLimitError, PermissionError, ValueError):
            raise
        if not accepted:
            logger.info("Client %s declined admin transfer", client_ip)
            self.notify_state_changed(invalidate_preview=False)
            return False, "Admin transfer declined."
        self.transfer_admin(client_ip)
        return True, "Admin rights accepted."

    def queue_mouse_move(
        self, dx: int, dy: int, *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        self.pointer.queue_move(dx, dy, client_ip=client_ip)

    def queue_mouse_scroll(self, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self.pointer.queue_scroll(dy, client_ip=client_ip)

    def move_mouse(self, dx: int, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self.pointer.move(dx, dy, client_ip=client_ip)

    def click_mouse(self, button: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self.pointer.click(button, client_ip=client_ip, user_agent=user_agent)

    def scroll_mouse(self, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self.pointer.scroll(dy, client_ip=client_ip)

    def type_text(self, text: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self.pointer.type_text(text, client_ip=client_ip, user_agent=user_agent)

    def press_keyboard_combo(
        self, keys: list[str], *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        self.pointer.press_keyboard_combo(keys, client_ip=client_ip, user_agent=user_agent)

    def get_presentation_snapshot(
        self, *, force_window_refresh: bool = False, client_ip: str = ""
    ) -> dict[str, Any]:
        window = self.window_inspector.get_active_window(force_refresh=force_window_refresh)
        snap = self._mode_snapshot
        if snap.presentation_hud and self.presentation is not None:
            self.presentation.sync_from_window(window)
            payload = self.presentation.to_public_dict(
                window=window,
                preview_available=bool(self.preview_cache and self.preview_cache.enabled),
                always_preview=snap.pointer_mode,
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
                    self.preview_cache and self.preview_cache.enabled and snap.pointer_mode
                ),
                "preview_source": "live",
                "slides": [],
                "window": window.to_public_dict(),
            }
        payload["mode"] = snap.mode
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
        ws_count, ws_ips, live_ips, left_snapshot = self.presence.snapshot(now)
        current_admin_ip, admin_sessions, recent_outcome = self.admin_policy.snapshot_stats()
        pending_transfer = self.get_pending_transfer_public()
        clients = self.client_resolver.snapshot_all()
        for entry in clients:
            c_ip = str(entry.get("ip", ""))
            entry["banned"] = c_ip in banned_snapshot
            entry["online"] = c_ip in live_ips
            entry["ws"] = c_ip in ws_ips
            entry["left"] = (c_ip in left_snapshot) and (c_ip not in live_ips)
            entry["trusted"] = self.is_mac_trusted(entry.get("mac"))
            if is_local_host_ip(c_ip):
                entry["role"] = "host"
            elif self.config.admin_mode == "first" and current_admin_ip and c_ip == current_admin_ip:
                entry["role"] = "admin"
            else:
                entry["role"] = "client"
            if entry["role"] == "client":
                entry["muted"] = (c_ip in muted_snapshot) or (all_muted and c_ip not in unmuted_snapshot)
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
            "commit": __commit__,
            "version_full": format_version(),
            "platform": sys.platform,
            "invite_url": self.invite_url,
            "tls_sha256": self.tls_sha256,
            "mode": self.config.mode,
            "available_modes": list(MODES.keys()),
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
            "uptime_s": round(max(0.0, time.monotonic() - self._started_monotonic), 1),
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
            payload["presentation"] = self.presentation.admin_summary(
                preview_version=self.preview_cache.version if self.preview_cache else 0,
            )
        if self.config.pointer_mode:
            payload["pointer"] = {"scroll_mode": self.config.scroll_mode}
        if self.hotspot_info:
            payload["hotspot"] = self.hotspot_info
        return payload
