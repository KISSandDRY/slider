"""Thread-safe shared server coordinator delegating auth, access, presence, pointer, and watcher."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass, field
import gzip
import hashlib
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
from ._security import TokenRedactingFilter, const_eq
from .admin_policy import (
    MAX_ADMIN_FAILURES,
    AdminAuthPolicy,
    PendingAdminTransfer,
    TransferRateLimitError,
    _record_window_failure,
)
from .annotations import AnnotationState, make_slide_key
from .audio_control import HostAudioController
from .audio_stream import HostAudioStreamer
from .backends.base import (
    BackendError,
    InputBackend,
    copy_text_to_clipboard,
    probe_media_playback_state,
    read_text_from_clipboard,
)
from .client_access import ClientAccessManager
from .client_info import ClientResolver
from .config import (
    MODE_ALIASES,
    MODES,
    ActionConfig,
    ConfigError,
    RemoteConfig,
    get_mode,
)
from .desktop_watcher import DesktopWatcher
from .events import EventBus, Subscription
from .join_security import (
    JoinSecurityManager,
    ShortLivedInvite,
    generate_join_pin,
)
from .log_buffer import LogBufferHandler
from .network import is_local_host_ip
from .overlay import ScreenOverlayController
from .pointer_worker import PointerCoalescer
from .presence import HTTP_PRESENCE_TTL_S, PresenceHub
from .presentation import PresentationState
from .preview import PreviewCache, PreviewFrame, list_available_monitors
from .privacy_guard import PrivacyGuardController
from .qa import QaInbox
from .reactions import ReactionHub
from .rehearsal import RehearsalTracker
from .reports import (
    ModerationAuditLog,
    build_session_report,
    export_report_csv,
    export_report_json,
    export_report_markdown,
)
from .retention import RetentionManager, RetentionPolicy
from .stage_handoff import StageHandoffManager
from .telemetry import TelemetryTracker
from .trust_store import TrustStore
from .webhooks import WebhookDispatcher
from .window_info import WindowInfo, WindowInspector

__all__ = [
    "HTTP_PRESENCE_TTL_S",
    "MAX_ADMIN_FAILURES",
    "WEB_ASSET_FILES",
    "PendingAdminTransfer",
    "ServerState",
    "TransferRateLimitError",
    "_record_window_failure",
]

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 2

WEB_ASSET_FILES: tuple[str, ...] = (
    "index.html",
    "tokens.css",
    "style.css",
    "presenter.css",
    "admin.css",
    "app.js",
    "dom_utils.js",
    "search_utils.js",
    "i18n.js",
    "stage_ui.js",
    "media_nav_ui.js",
    "fullscreen.js",
    "minimap.js",
    "remote_pad.js",
    "presenter.js",
    "presenter_stage.js",
    "presenter_drawer.js",
    "presenter_annotate.js",
    "presenter_qa_rehearsal.js",
    "admin.js",
    "admin_status.js",
    "admin_charts.js",
    "admin_clients.js",
    "admin_logs.js",
    "admin_log_panel.js",
    "admin_modals.js",
    "tab_meta.js",
    "favicon.svg",
    "sw.js",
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
    annotations: AnnotationState = field(default_factory=AnnotationState)
    overlay: ScreenOverlayController | None = None
    rehearsal: RehearsalTracker = field(init=False)
    qa: QaInbox = field(init=False)
    reactions: ReactionHub = field(init=False)
    stage_handoff: StageHandoffManager = field(init=False)
    audio_streamer: HostAudioStreamer = field(init=False)
    audio_controller: HostAudioController = field(init=False)
    telemetry: TelemetryTracker = field(init=False)
    join_security: JoinSecurityManager = field(init=False)
    retention: RetentionManager = field(init=False)
    webhooks: WebhookDispatcher = field(init=False)
    _overtime_emitted: bool = field(default=False, init=False)
    privacy_guard: PrivacyGuardController = field(default_factory=PrivacyGuardController)
    _mdns_responder: Any = field(default=None, init=False, repr=False)
    invite_url: str = ""
    mdns_url: str = ""
    tls_sha256: str = ""
    tls_cert_info: dict[str, Any] = field(default_factory=dict)
    tls_ca_cert_path: Path | None = None
    ctl_secret: str = ""
    on_shutdown_requested: Callable[[], None] | None = None
    shutdown_enters_standby: bool = field(default=False, init=False)
    on_hot_reload_requested: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    on_token_rotated: Callable[[str, str], None] | None = None
    _media_playing: bool = field(default=False, init=False)
    _media_state_probed_at: float = field(default=0.0, init=False)
    _auto_overlay_monitor: str = field(default="auto", init=False)
    _auto_overlay_rect: tuple[int, int, int, int] | None = field(default=None, init=False)
    _cached_deck_ar: tuple[int, float | None] = field(default=(0, None), init=False)
    _initial_authorized_ip: str | None = field(default=None, repr=False)
    started_at: float = field(default_factory=time.time)
    boot_epoch: int = field(default_factory=lambda: int(time.time() * 1000))
    _started_monotonic: float = field(default_factory=time.monotonic)
    log_buffer: LogBufferHandler = field(default_factory=LogBufferHandler)
    _input_lock: threading.Lock = field(default_factory=threading.Lock)
    _mode_lock: threading.Lock = field(default_factory=threading.Lock)
    _close_lock: threading.Lock = field(default_factory=threading.Lock)
    _closed: bool = field(default=False, init=False)
    _stop_event: threading.Event = field(default_factory=threading.Event)
    _mode_snapshot: _ModeSnapshot = field(init=False)
    _token_filter: TokenRedactingFilter = field(init=False)
    _filtered_targets: list[logging.Filterer] = field(default_factory=list, init=False)
    _laser_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _laser_owner_ip: str | None = field(default=None, init=False)
    client_paint_enabled: bool = field(default=False, init=False)
    clipboard_enabled: bool = field(default=False, init=False)
    selected_monitor: str = field(default="auto", init=False)
    preview_quality_mode: str = field(default="auto", init=False)
    preview_quality: int = field(default=78, init=False)
    _ping_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _ping_hits: dict[str, list[float]] = field(default_factory=dict, init=False)
    _last_append_broadcast_at: float = field(default=0.0, init=False)
    _health_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _health_cached: dict[str, Any] = field(default_factory=dict, init=False)
    _health_cached_at: float = field(default=0.0, init=False)
    _prev_cpu_totals: tuple[int, int] | None = field(default=None, init=False)
    _assets: dict[str, bytes] = field(init=False)
    _assets_gz: dict[str, bytes] = field(init=False)
    _asset_etags: dict[str, str] = field(init=False)
    admin_policy: AdminAuthPolicy = field(init=False)
    presence: PresenceHub = field(init=False)
    access: ClientAccessManager = field(init=False)
    watcher: DesktopWatcher = field(init=False)
    pointer: PointerCoalescer = field(init=False)

    def __post_init__(self) -> None:
        if not self.ctl_secret:
            self.ctl_secret = secrets.token_urlsafe(32)
        self._mode_snapshot = _ModeSnapshot.from_config(self.config)
        if self.presentation is None:
            self.presentation = PresentationState(
                total_slides=self.config.total_slides,
                current_slide=self.config.initial_slide,
                jump_mode=self.config.jump_mode,
                jump_mode_auto=self.config.jump_mode_auto,
                use_disk_cache=not self.config.ephemeral,
            )
        if self.preview_cache is None:
            self.preview_cache = PreviewCache(enabled=self.config.enable_preview)
        self.selected_monitor = (self.config.target_monitor or "auto").strip() or "auto"
        self.is_standby: bool = False
        self.firewall_status: dict[str, Any] = {
            "state": "unknown",
            "opened": False,
            "failed": False,
            "manager": "",
            "port": 0,
            "reason": "",
            "command": "",
            "message": "",
        }
        if self.overlay is None:
            self.overlay = ScreenOverlayController(
                enabled=self.config.enable_overlay,
                on_status_change=lambda: self.notify_state_changed(invalidate_preview=False),
                on_panic_clear=lambda: self.panic_clear_overlay(),
            )
        if self.selected_monitor and self.selected_monitor != "auto":
            self.overlay.set_target_monitor(self.selected_monitor)
        self._monitors_cache: list[dict[str, Any]] | None = None
        self._monitors_cache_at: float = 0.0
        self.rehearsal = RehearsalTracker(
            enabled=bool(self.config.rehearsal_mode),
            target_minutes=self.config.target_minutes,
            initial_slide=self.config.initial_slide,
        )
        self.qa = QaInbox(
            enabled=bool(self.config.qa_enabled),
            moderation_required=bool(self.config.qa_moderation),
        )
        self.reactions = ReactionHub(enabled=False)
        self.stage_handoff = StageHandoffManager(enabled=False)
        self.audio_streamer = HostAudioStreamer(enabled=False)
        self.audio_controller = HostAudioController()
        self.telemetry = TelemetryTracker()
        self.moderation_log = ModerationAuditLog()
        self.join_security = JoinSecurityManager(
            initial_token=self.config.token,
            initial_pin=self.config.join_pin,
        )
        self.retention = RetentionManager(
            policy=RetentionPolicy(
                purge_on_exit=self.config.purge_on_exit,
                ephemeral=self.config.ephemeral,
            ),
            purge_callback=self.purge_session_data,
            stop_event=self._stop_event,
        )
        self.webhooks = WebhookDispatcher(
            secret=self.local_api_secret,
            initial_urls=self.config.webhooks,
        )
        self.client_paint_enabled = bool(self.config.client_paint_enabled)
        self.clipboard_enabled = bool(self.config.clipboard_enabled)
        if self.preview_cache is not None and self.selected_monitor != "auto":
            self.preview_cache.set_target_monitor(self.selected_monitor)
        self._assets = {name: _load_web_asset(name) for name in WEB_ASSET_FILES}
        self._assets_gz = {
            name: gzip.compress(raw, compresslevel=6) for name, raw in self._assets.items()
        }
        self._asset_etags = {
            name: f'"slider-{__version__}-{hashlib.sha256(raw).hexdigest()[:10]}"'
            for name, raw in self._assets.items()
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
        self.access = ClientAccessManager(
            config=self.config,
            admin_policy=self.admin_policy,
            client_resolver=self.client_resolver,
            presence=self.presence,
            get_trust_store=lambda: self.trust_store,
            ctl_secret=self.ctl_secret,
            on_client_locked=self.on_client_locked,
            on_notify=lambda: self.notify_state_changed(invalidate_preview=False),
            is_local_host_fn=lambda ip: is_local_host_ip(ip),
            initial_authorized_ip=self._initial_authorized_ip,
            token_validator=self.join_security.validate_url_token,
        )
        self.watcher = DesktopWatcher(
            get_mode_snapshot=lambda: self._mode_snapshot,
            is_preview_enabled=lambda: bool(self.config.enable_preview),
            window_inspector=self.window_inspector,
            get_presentation=lambda: self.presentation,
            get_preview_cache=lambda: self.preview_cache,
            event_bus=self.event_bus,
            presence=self.presence,
            get_stop_event=lambda: self._stop_event,
            get_admin_ip=self.admin_policy.get_admin_ip,
            get_clients_muted=lambda: self.access.clients_muted,
            get_has_muted_clients=self.access.has_muted_clients,
            get_pending_transfer=self.get_pending_transfer_public,
            on_slide_observed=self._on_slide_observed,
            telemetry=self.telemetry,
            get_preview_params=self.effective_preview_params,
            get_tier_preview_params=self.effective_tier_preview_params,
            get_media_playing=self.get_media_playing,
            get_target_monitor=lambda: self.selected_monitor,
            get_allow_unfocused_presentation=self.allows_unfocused_presentation,
            get_host_audio_status=self.get_host_audio_status,
            on_presentation_window=self._sync_auto_overlay_monitor,
            has_active_annotations=self.annotations.has_active_content,
        )
        self.presentation.on_change = self.watcher.on_presentation_async_update
        self.presentation.on_deck_reloaded = self._on_deck_reloaded
        self.pointer = PointerCoalescer(
            backend=self.backend,
            client_resolver=self.client_resolver,
            window_inspector=self.window_inspector,
            input_lock=self._input_lock,
            stop_event=self._stop_event,
            on_activity=self.watcher.record_pointer_activity,
            on_delayed_preview=self.watcher.notify_pointer_preview,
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
    def mode_snapshot(self) -> _ModeSnapshot:
        return self._mode_snapshot

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    @property
    def _ip_lock(self) -> threading.Lock:
        return self.access._ip_lock

    @property
    def authorized_ip(self) -> str | None:
        return self.access.authorized_ip

    @authorized_ip.setter
    def authorized_ip(self, value: str | None) -> None:
        self.access.authorized_ip = value

    @property
    def _authorized_client_cookie(self) -> str | None:
        return self.access._authorized_client_cookie

    @property
    def _muted_ips(self) -> set[str]:
        return self.access._muted_ips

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
    def _admin_lock(self) -> threading.Lock:
        return self.admin_policy._admin_lock

    @property
    def admin_ip(self) -> str | None:
        return self.admin_policy.admin_ip

    @property
    def _pending_transfer(self) -> PendingAdminTransfer | None:
        return self.admin_policy._pending_transfer

    @property
    def _admin_failures(self) -> dict[str, list[float]]:
        return self.admin_policy._admin_failures

    @property
    def _token_failures(self) -> dict[str, list[float]]:
        return self.admin_policy._token_failures

    @property
    def _admin_sessions(self) -> dict[str, float]:
        return self.admin_policy._admin_sessions

    def is_stopping(self) -> bool:
        return self._stop_event.is_set()

    def can_accept_ws(self, client_ip: str = "") -> bool:
        return self.presence.can_accept_ws(client_ip)

    def can_accept_sse(self, client_ip: str = "") -> bool:
        return self.presence.can_accept_sse(client_ip)

    def get_web_asset(self, filename: str) -> tuple[bytes, bytes]:
        return self._assets[filename], self._assets_gz[filename]

    def get_web_asset_etag(self, filename: str) -> str:
        return self._asset_etags.get(filename, "")

    def _on_deck_reloaded(self, old_deck_id: int, new_deck_id: int, max_slides: int) -> None:
        """Recover valid ink strokes, monitor selection, and black-screen state on hot-reload."""
        self.annotations.migrate_deck_strokes(old_deck_id, new_deck_id, max_slides)
        if self.preview_cache is not None and self.selected_monitor:
            self.preview_cache.set_target_monitor(self.selected_monitor)
        snap = self.annotations.snapshot()
        if self.overlay is not None and self.overlay.can_render:
            self.overlay.push_snapshot(snap)
        self.event_bus.publish("annotation", snap)

    def get_public_config(self, *, client_ip: str = "", is_admin: bool | None = None) -> dict[str, Any]:
        """Serialize UI-facing configuration atomically from the active ``_ModeSnapshot``."""
        snap = self._mode_snapshot
        payload = self.config.to_public_dict(client_ip=client_ip, is_admin=is_admin)
        payload["is_host_client"] = is_local_host_ip(client_ip) if client_ip else False
        payload["title"] = snap.title
        payload["auto_title_mode"] = self.config.auto_title_mode
        payload["mode"] = snap.mode
        payload["presentation_hud"] = snap.presentation_hud
        payload["pointer_mode"] = snap.pointer_mode
        payload["actions"] = [action.to_public_dict() for action in snap.actions]
        payload["swipe"] = {"left": snap.swipe_left_action, "right": snap.swipe_right_action}
        payload["protocol_version"] = PROTOCOL_VERSION
        payload["epoch"] = self.boot_epoch
        payload["selected_monitor"] = self.selected_monitor
        payload["media_playing"] = self.get_media_playing()
        if client_ip:
            payload["client_ip"] = client_ip
        return payload

    def get_media_playing(self, *, force_probe: bool = False) -> bool:
        """Return synced host media playback state (probing OS media session when available)."""
        now = time.monotonic()
        mode = self._mode_snapshot.mode
        if mode in ("media", "remote") and (force_probe or (now - self._media_state_probed_at) >= 1.5):
            self._media_state_probed_at = now
            probed = probe_media_playback_state()
            if probed == "playing":
                self._media_playing = True
            elif probed == "paused":
                self._media_playing = False
        return bool(self._media_playing)

    def _schedule_media_state_confirm(self) -> None:
        """Verify actual OS media playback state ~300ms after dispatching play/pause."""

        def _confirm() -> None:
            if self._stop_event.wait(timeout=0.3):
                return
            prev = self._media_playing
            cur = self.get_media_playing(force_probe=True)
            if cur != prev:
                self.notify_state_changed(invalidate_preview=False)

        threading.Thread(target=_confirm, name="slider-media-probe", daemon=True).start()

    def can_visual_sync(
        self, win: WindowInfo, *, require_match: bool = True, allow_blacked: bool = False
    ) -> bool:
        return self.watcher.can_visual_sync(
            win, require_match=require_match, allow_blacked=allow_blacked
        )

    def ensure_desktop_watcher(self) -> None:
        self.watcher.ensure_started()

    def _on_presentation_async_update(self) -> None:
        self.watcher.on_presentation_async_update()

    def _poll_host_visual_update(self, win: WindowInfo, *, now_presenting: bool) -> None:
        self.watcher.poll_host_visual_update(win, now_presenting=now_presenting)

    def _desktop_watcher_loop(self) -> None:
        self.watcher.watcher_loop()

    def notify_state_changed(
        self,
        *,
        invalidate_preview: bool = False,
        verify_slide_on_timer: bool = False,
        delay_preview_s: float = 0.15,
    ) -> None:
        self.watcher.notify_state_changed(
            invalidate_preview=invalidate_preview,
            verify_slide_on_timer=verify_slide_on_timer,
            delay_preview_s=delay_preview_s,
        )

    @property
    def local_api_secret(self) -> str:
        """Shared HMAC-SHA256 secret for local REST endpoints and outgoing webhooks."""
        return self.config.webhook_secret or self.ctl_secret

    def uptime_seconds(self) -> float:
        """Return elapsed server uptime in seconds."""
        return max(0.0, time.monotonic() - self._started_monotonic)

    def close(self) -> None:
        """Stop background watcher/timers, wake SSE subscribers, and free caches (idempotent)."""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self._stop_event.set()
        self.retention.on_session_end()
        self.webhooks.close()
        self.watcher.close()
        logging.getLogger("slider").removeHandler(self.log_buffer)
        for target in self._filtered_targets:
            target.removeFilter(self._token_filter)
        self._filtered_targets.clear()
        self.log_buffer.close()
        self.pointer.release_held_buttons()
        self.pointer.wake_all()
        if self.overlay is not None:
            self.overlay.stop()
        self.audio_streamer.close()
        self.privacy_guard.restore()
        self.presence.close()
        self.admin_policy.close()
        self.event_bus.close()
        if self.preview_cache is not None:
            self.preview_cache.clear()
        if self.presentation is not None:
            self.presentation.close()

    def register_ws(
        self,
        sock: socket.socket,
        client_ip: str = "",
        send_frame: Callable[[int, bytes], None] | None = None,
        enqueue_preview: Callable[[bytes], bool] | None = None,
    ) -> None:
        self.presence.register_ws(
            sock, client_ip, send_frame=send_frame, enqueue_preview=enqueue_preview
        )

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
        self.access.note_client_offline(client_ip)
        self.admin_policy.cancel_on_client_offline(client_ip)
        existing_name = self.client_resolver.peek_display_name(client_ip)
        if existing_name is not None:
            self.webhooks.emit(
                "on_client_leave",
                {"ip": client_ip, "name": existing_name},
            )
        self.notify_state_changed(invalidate_preview=False)

    def request_ws_keyframe(self, sock: socket.socket) -> None:
        """Mark *sock* as needing a fresh PSF2 keyframe and wake the remote stream immediately."""
        if self.presence.request_keyframe_for_ws(sock):
            self.watcher.request_keyframe_pulse()

    def update_ws_viewport(
        self,
        sock: socket.socket,
        *,
        width: object = None,
        height: object = None,
        dpr: object = None,
        zoom: object = None,
        tier: str | None = None,
    ) -> str:
        """Update a connected WebSocket client's preview quality tier based on screen size/zoom."""
        from .preview import classify_preview_tier, normalize_preview_tier

        if tier:
            resolved = normalize_preview_tier(tier)
        else:
            w = float(width) if isinstance(width, int | float) and not isinstance(width, bool) else 0.0
            h = (
                float(height)
                if isinstance(height, int | float) and not isinstance(height, bool)
                else 0.0
            )
            d = float(dpr) if isinstance(dpr, int | float) and not isinstance(dpr, bool) else 1.0
            z = float(zoom) if isinstance(zoom, int | float) and not isinstance(zoom, bool) else 1.0
            resolved = classify_preview_tier(width=w, height=h, dpr=d, zoom=z)
        if self.presence.set_ws_preview_tier(sock, resolved):
            self.watcher.request_keyframe_pulse()
        return resolved

    def ensure_mouse_worker(self) -> None:
        self.pointer.ensure_worker()

    def has_valid_token(self, candidate: str) -> bool:
        status, _rem = self.join_security.validate_url_token(candidate)
        return status != "invalid"

    def validate_url_token(self, candidate: str) -> tuple[str, int]:
        return self.join_security.validate_url_token(candidate)

    def is_pin_verified(self, client_ip: str, cookie_header: str = "", ctl_header: str = "") -> bool:
        is_host = is_local_host_ip(client_ip)
        is_ctl = bool(
            ctl_header and self.ctl_secret and is_host and const_eq(ctl_header.strip(), self.ctl_secret)
        )
        return self.join_security.is_pin_verified(
            client_ip, cookie_header, is_host=is_host, is_ctl=is_ctl
        )

    def verify_join_pin(self, client_ip: str, candidate: str) -> tuple[bool, str, int]:
        ok, val, rem = self.join_security.verify_pin(client_ip, candidate)
        if ok:
            logger.info("Client %s verified Join PIN", client_ip)
        return ok, val, rem

    def set_join_pin(
        self,
        *,
        enabled: bool,
        pin: str | None = None,
        caller_ip: str = "",
    ) -> dict[str, Any]:
        cur_status = self.join_security.pin_status()
        cur_enabled = bool(cur_status.get("enabled"))
        cur_pin = str(self.config.join_pin or "")
        if not enabled:
            if not cur_enabled and not cur_pin:
                return cur_status
            self.join_security.set_pin(None)
            self.config.join_pin = None
            logger.info("Join PIN gating disabled by admin")
            self.moderation_log.record("pin_disabled", detail="Join PIN disabled")
        else:
            req_pin = pin.strip() if (isinstance(pin, str) and pin.strip()) else ""
            if cur_enabled and req_pin and req_pin == cur_pin:
                return cur_status
            target_pin = req_pin or generate_join_pin()
            exempt: set[str] = set()
            adm_ip = self.admin_policy.get_admin_ip()
            if adm_ip:
                exempt.add(adm_ip)
            if caller_ip:
                exempt.add(caller_ip)
            applied = self.join_security.set_pin(target_pin, exempt_ips=exempt)
            self.config.join_pin = applied
            admin_pin_cookie = ""
            if caller_ip and not is_local_host_ip(caller_ip):
                admin_pin_cookie = self.join_security.grant_pin_for_ip(caller_ip)
            elif adm_ip and not is_local_host_ip(adm_ip):
                self.join_security.grant_pin_for_ip(adm_ip)
            logger.info("Join PIN gating enabled by admin (length=%d)", len(applied or ""))
            self.moderation_log.record(
                "pin_enabled", detail=f"Join PIN enabled ({len(applied or '')} chars)"
            )
            self.notify_state_changed(invalidate_preview=False)
            status = self.join_security.pin_status()
            if admin_pin_cookie:
                status["admin_pin_cookie"] = admin_pin_cookie
            return status
        self.notify_state_changed(invalidate_preview=False)
        return self.join_security.pin_status()

    def reset_admin_claim(self) -> str | None:
        return self.access.reset_admin_claim()

    def diagnose_rejection_reason(
        self,
        token_segment: str,
        client_ip: str,
        *,
        cookie_header: str = "",
        role_invite_code: str = "",
    ) -> tuple[str, str]:
        return self.access.diagnose_rejection_reason(
            token_segment,
            client_ip,
            cookie_header=cookie_header,
            role_invite_code=role_invite_code,
        )

    def rotate_session_token(
        self,
        *,
        grace_seconds: float = 60.0,
        kick_guests: bool = False,
        caller_ip: str = "",
        new_token: str | None = None,
    ) -> dict[str, Any]:
        """Rotate the active URL token with a grace window and update log redaction & URLs.

        With *kick_guests*, the grace window is forced to 0, prior grace tokens are cleared,
        and every non-admin guest is disconnected immediately (clean hand-over between talks).
        """
        old_tok, new_tok, grace = self.join_security.rotate_token(
            grace_seconds=0.0 if kick_guests else grace_seconds,
            new_token=new_token,
            clear_grace=kick_guests,
        )
        self.config.token = new_tok
        self.log_buffer.set_redacted_token(new_tok)
        self._token_filter.set_token(new_tok)
        if self.invite_url and old_tok in self.invite_url:
            self.invite_url = self.invite_url.replace(f"/{old_tok}", f"/{new_tok}")
        if self.mdns_url and old_tok in self.mdns_url:
            self.mdns_url = self.mdns_url.replace(f"/{old_tok}", f"/{new_tok}")
        if self.on_token_rotated is not None:
            with contextlib.suppress(Exception):
                self.on_token_rotated(new_tok, self.invite_url)
        kicked_ips: list[str] = []
        if kick_guests:
            kicked_ips = self.access.kick_all_guests(exclude_ip=caller_ip)
            self.join_security.revoke_pin_for_ips(kicked_ips)
            for ip in kicked_ips:
                self.stage_handoff.clear_client(ip)
        kicked = len(kicked_ips)
        self.moderation_log.record(
            "token_rotated",
            actor_ip=caller_ip,
            detail=f"grace={int(grace)}s, kicked_guests={kicked}",
        )
        logger.info("Session URL token rotated (grace=%.0fs, kicked_guests=%d)", grace, kicked)
        self.event_bus.publish(
            "token_rotated",
            {
                "new_base_path": f"/{new_tok}",
                "grace_seconds": int(grace),
                "rotation_count": self.join_security.token_status()["rotation_count"],
            },
        )
        self.notify_state_changed(invalidate_preview=False)
        return {
            "new_base_path": f"/{new_tok}",
            "invite_url": self.invite_url,
            "mdns_url": self.mdns_url,
            "grace_seconds": int(grace),
            "kicked_guests": kicked,
            "token_status": self.join_security.token_status(),
        }

    def create_short_lived_invite(
        self,
        *,
        ttl_seconds: float = 120.0,
        max_uses: int = 1,
        role: str = "presenter",
        view: str = "presenter",
        label: str = "",
        bypass_pin: bool = True,
    ) -> ShortLivedInvite:
        inv = self.join_security.create_invite(
            ttl_seconds=ttl_seconds,
            max_uses=max_uses,
            role=role,
            view=view,
            label=label,
            bypass_pin=bypass_pin,
        )
        logger.info(
            "Created short-lived QR invite id=%s role=%s view=%s max_uses=%d ttl=%.0fs",
            inv.id,
            inv.role,
            inv.view,
            inv.max_uses,
            ttl_seconds,
        )
        self.notify_state_changed(invalidate_preview=False)
        return inv

    def redeem_short_lived_invite(
        self,
        invite_token: str,
        client_ip: str,
        *,
        user_agent: str = "",
        cookie_header: str = "",
    ) -> tuple[ShortLivedInvite, str, str]:
        if self.access.is_banned_request(client_ip, cookie_header=cookie_header):
            raise PermissionError("This device is banned.")
        inv, pin_cookie = self.join_security.redeem_invite(invite_token, client_ip)
        client_cookie = self.access.admit_from_short_lived_invite(
            client_ip, role=inv.role, user_agent=user_agent, cookie_header=cookie_header
        )
        logger.info(
            "Client %s redeemed QR invite id=%s (role=%s, uses=%d/%d)",
            client_ip,
            inv.id,
            inv.role,
            inv.uses,
            inv.max_uses,
        )
        return inv, client_cookie, pin_cookie

    def revoke_short_lived_invite(self, invite_id: str = "", *, revoke_all: bool = False) -> int:
        count = self.join_security.revoke_invite(invite_id, revoke_all=revoke_all)
        self.notify_state_changed(invalidate_preview=False)
        return count

    def export_session_report(
        self,
        *,
        fmt: str = "md",
        scope: str = "combined",
        redact_pii: bool = True,
    ) -> tuple[bytes, str, str]:
        """Build an exportable Q&A + Rehearsal report (``md``, ``json``, or ``csv``)."""
        admin_snap = self.get_admin_snapshot()
        pres = admin_snap.get("presentation") or {}
        report = build_session_report(
            qa_snapshot=self.qa.snapshot(include_client_ids=True, include_pending=True, is_admin=True),
            rehearsal_snapshot=self.get_rehearsal_snapshot(),
            clients=list(admin_snap.get("clients") or []),
            moderation_events=self.moderation_log.snapshot(),
            redact_pii=redact_pii,
            session_meta={
                "title": self._mode_snapshot.title or "Slider Session",
                "mode": self._mode_snapshot.mode,
                "deck": pres.get("deck") or "",
                "version": __version__,
            },
        )
        norm_fmt = fmt.strip().lower()
        if norm_fmt in ("md", "markdown"):
            return (
                export_report_markdown(report, scope=scope).encode("utf-8"),
                "text/markdown; charset=utf-8",
                "md",
            )
        if norm_fmt == "json":
            return (
                export_report_json(report, scope=scope).encode("utf-8"),
                "application/json; charset=utf-8",
                "json",
            )
        if norm_fmt == "csv":
            return (
                export_report_csv(report, scope=scope).encode("utf-8"),
                "text/csv; charset=utf-8",
                "csv",
            )
        raise ValueError(f"Unsupported report format {fmt!r}; expected md, json, or csv.")

    def get_admin_ip(self) -> str | None:
        return self.admin_policy.get_admin_ip()

    def is_token_rate_limited(self, client_ip: str) -> bool:
        return self.admin_policy.is_token_rate_limited(client_ip)

    def record_token_failure(self, client_ip: str) -> None:
        self.admin_policy.record_token_failure(client_ip)

    def is_mac_trusted(self, mac: str | None) -> bool:
        return self.access.is_mac_trusted(mac)

    def is_ip_lock_allowed(self, client_ip: str) -> bool:
        return self.access.is_ip_lock_allowed(client_ip)

    def get_client_cookie_for_ip(self, client_ip: str) -> str:
        return self.access.get_client_cookie_for_ip(client_ip)

    def authorize(
        self,
        token_segment: str,
        client_ip: str,
        *,
        user_agent: str = "",
        ctl_header: str = "",
        cookie_header: str = "",
        role_invite_code: str = "",
    ) -> bool:
        if not self.is_pin_verified(client_ip, cookie_header, ctl_header):
            # PIN gate first: never admit / IP-lock / grant first-join Admin before the PIN.
            return self.access.check_pre_admission(token_segment, client_ip)
        was_known = self.client_resolver.has_client(client_ip)
        allowed = self.access.authorize(
            token_segment,
            client_ip,
            user_agent=user_agent,
            ctl_header=ctl_header,
            cookie_header=cookie_header,
            role_invite_code=role_invite_code,
        )
        if allowed and not was_known and not is_local_host_ip(client_ip):
            self.webhooks.emit(
                "on_client_join",
                {
                    "ip": client_ip,
                    "name": self.get_client_display_name(client_ip),
                    "role": self.get_client_role(client_ip, cookie_header),
                },
            )
        return allowed

    def resolve_role_invite_code(self, code: str) -> str | None:
        return self.access.resolve_role_invite_code(code)

    def get_role_invite_codes(self) -> dict[str, str]:
        return self.access.get_role_invite_codes()

    def is_client_muted(self, client_ip: str, cookie_header: str = "") -> bool:
        return self.access.is_client_muted(client_ip, cookie_header)

    def is_client_explicitly_muted(self, client_ip: str, cookie_header: str = "") -> bool:
        return self.access.is_client_explicitly_muted(client_ip, cookie_header)

    def is_client_viewer(self, client_ip: str, cookie_header: str = "") -> bool:
        return self.access.is_client_viewer(client_ip, cookie_header)

    def get_client_role(self, client_ip: str, cookie_header: str = "") -> str:
        return self.access.get_client_role(client_ip, cookie_header)

    def get_client_capabilities(self, client_ip: str, cookie_header: str = "") -> dict[str, bool]:
        return self.access.get_client_capabilities(client_ip, cookie_header)

    def is_moderator_or_admin_request(
        self, client_ip: str, cookie_header: str = "", ctl_header: str = ""
    ) -> bool:
        return self.access.is_moderator_or_admin_request(client_ip, cookie_header, ctl_header)

    def can_moderate_clients_request(
        self, client_ip: str, cookie_header: str = "", ctl_header: str = ""
    ) -> bool:
        return self.access.can_moderate_clients_request(client_ip, cookie_header, ctl_header)

    def set_client_role(self, target_ip: str, role: str, *, caller_is_host: bool = False) -> str:
        applied = self.access.set_client_role(target_ip, role, caller_is_host=caller_is_host)
        self.moderation_log.record(
            "role_changed",
            target_ip=target_ip.strip(),
            target_name=self.get_client_display_name(target_ip.strip()),
            detail=f"role={applied}",
        )
        return applied

    def set_moderator_delegation(self, enabled: bool) -> bool:
        return self.access.set_moderator_delegation(enabled)

    def get_client_display_name(self, client_ip: str) -> str:
        if is_local_host_ip(client_ip):
            return "Host"
        return self.client_resolver.get_display_name(client_ip)

    def can_client_paint(self, client_ip: str, cookie_header: str = "") -> bool:
        if is_local_host_ip(client_ip):
            return True
        if self.access.is_client_paint_blocked(client_ip, cookie_header):
            return False
        if self.is_admin_request(client_ip, cookie_header):
            return True
        if self.is_client_muted(client_ip, cookie_header):
            return False
        return bool(self.client_paint_enabled)

    def allow_ping_probe(self, client_ip: str) -> tuple[bool, int]:
        """Per-IP sliding-window rate limiter for ``/api/ping`` (max 10 probes / 5s)."""
        ip = (client_ip or "unknown").strip()
        now = time.monotonic()
        window_s = 5.0
        limit = 10
        with self._ping_lock:
            hits = [ts for ts in self._ping_hits.get(ip, ()) if (now - ts) < window_s]
            if len(hits) >= limit:
                retry_s = max(1, int(window_s - (now - hits[0])) + 1)
                self._ping_hits[ip] = hits
                self.telemetry.record_rate_limit("ping")
                return False, retry_s
            hits.append(now)
            self._ping_hits[ip] = hits
            if len(self._ping_hits) > 128:
                self._ping_hits = {
                    k: v for k, v in self._ping_hits.items() if v and (now - v[-1]) < window_s
                }
        return True, 0

    def _sample_host_health(self) -> dict[str, Any]:
        """Return lightweight zero-dep host CPU % and RAM usage cached for 2s."""
        now = time.monotonic()
        with self._health_lock:
            if self._health_cached and (now - self._health_cached_at) < 2.0:
                return dict(self._health_cached)

        cpu_pct: float | None = None
        ram_pct: float | None = None
        ram_used_gb: float | None = None
        ram_total_gb: float | None = None

        if sys.platform.startswith("linux"):
            with contextlib.suppress(OSError, ValueError):
                stat_line = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0]
                parts = [int(x) for x in stat_line.split()[1:9]]
                if len(parts) >= 4:
                    idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
                    total = sum(parts)
                    with self._health_lock:
                        prev = self._prev_cpu_totals
                        self._prev_cpu_totals = (idle, total)
                    if prev is not None and total > prev[1]:
                        d_tot = total - prev[1]
                        d_idle = max(0, idle - prev[0])
                        cpu_pct = round(max(0.0, min(100.0, (1.0 - d_idle / d_tot) * 100.0)), 1)
            with contextlib.suppress(OSError, ValueError):
                mem: dict[str, int] = {}
                for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                    if ":" in line:
                        k, rest = line.split(":", 1)
                        tok = rest.strip().split()
                        if tok and tok[0].isdigit():
                            mem[k] = int(tok[0])
                tot_kb = mem.get("MemTotal", 0)
                avail_kb = mem.get("MemAvailable", mem.get("MemFree", 0))
                if tot_kb > 0:
                    used_kb = max(0, tot_kb - avail_kb)
                    ram_total_gb = round(tot_kb / (1024 * 1024), 1)
                    ram_used_gb = round(used_kb / (1024 * 1024), 1)
                    ram_pct = round((used_kb / tot_kb) * 100.0, 1)
        elif sys.platform == "win32":
            with contextlib.suppress(Exception):
                import ctypes

                class _MEMSTAT(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                ms = _MEMSTAT()
                ms.dwLength = ctypes.sizeof(_MEMSTAT)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):  # type: ignore[attr-defined]
                    tot_b = int(ms.ullTotalPhys)
                    avail_b = int(ms.ullAvailPhys)
                    if tot_b > 0:
                        ram_total_gb = round(tot_b / (1024**3), 1)
                        ram_used_gb = round(max(0, tot_b - avail_b) / (1024**3), 1)
                        ram_pct = round(float(ms.dwMemoryLoad), 1)

        out = {
            "cpu_pct": cpu_pct,
            "ram_pct": ram_pct,
            "ram_used_gb": ram_used_gb,
            "ram_total_gb": ram_total_gb,
        }
        with self._health_lock:
            self._health_cached = dict(out)
            self._health_cached_at = now
        return out

    def set_preview_quality(
        self, *, mode: str | None = None, quality: int | None = None
    ) -> dict[str, Any]:
        """Configure smart-auto or manual remote preview quality (40-95)."""
        if mode is not None:
            norm = mode.strip().lower()
            if norm not in ("auto", "manual"):
                raise ValueError("Preview quality mode must be 'auto' or 'manual'.")
            self.preview_quality_mode = norm
        if quality is not None:
            self.preview_quality = max(40, min(95, int(quality)))
        self.watcher.request_keyframe_pulse()
        self.notify_state_changed(invalidate_preview=False)
        return self.get_preview_quality_state()

    def effective_tier_preview_params(
        self,
        tier: str,
        *,
        congested: bool = False,
        motion: bool = False,
    ) -> tuple[int, int]:
        """Compute ``(jpeg_quality, max_width)`` for *tier*, honoring Admin manual override."""
        from .preview import PREVIEW_TIERS, normalize_preview_tier

        norm = normalize_preview_tier(tier)
        spec = PREVIEW_TIERS[norm]
        tier_max_w = int(spec["max_width"])
        if self.preview_quality_mode == "manual":
            base_q = max(40, min(95, int(self.preview_quality)))
            q = max(40, base_q - (14 if congested else (6 if motion else 0)))
            manual_cap = 960 if base_q <= 55 else (1280 if base_q <= 75 else 1920)
            return q, min(tier_max_w, manual_cap) if norm != "high" else max(tier_max_w, manual_cap)
        if congested:
            return int(spec["congested_quality"]), tier_max_w
        if motion:
            return int(spec["motion_quality"]), tier_max_w
        return int(spec["quality"]), tier_max_w

    def effective_preview_params(
        self, *, congested: bool = False, motion: bool = False
    ) -> tuple[int, float]:
        """Compute ``(jpeg_quality, scale)`` adapting to client device classes in smart auto mode."""
        if self.preview_quality_mode == "manual":
            base_q = max(40, min(95, int(self.preview_quality)))
            q = max(40, base_q - (14 if congested else (6 if motion else 0)))
            scale = 0.55 if base_q <= 55 else (0.68 if base_q <= 75 else 0.82)
            return q, scale

        # Auto (Smart): inspect online non-host devices (desktop/laptop vs tablet vs phone)
        now = time.monotonic()
        _, _, live_ips, _ = self.presence.snapshot(now)
        has_desktop = False
        has_tablet = False
        for c in self.client_resolver.snapshot_all():
            ip = str(c.get("ip") or "")
            if ip not in live_ips or is_local_host_ip(ip):
                continue
            dev = str(c.get("device") or "").lower()
            if any(tok in dev for tok in ("ipad", "tablet")):
                has_tablet = True
            elif (
                any(tok in dev for tok in ("windows", "mac", "linux", "desktop", "chromeos"))
                and "android" not in dev
            ):
                has_desktop = True
        if has_desktop:
            base_q, scale = 84, 0.78
        elif has_tablet:
            base_q, scale = 78, 0.70
        else:
            base_q, scale = 72, 0.62
        if congested:
            return max(45, base_q - 22), scale
        if motion:
            return max(52, base_q - 10), scale
        return base_q, scale

    def get_preview_quality_state(self) -> dict[str, Any]:
        eff_q, eff_scale = self.effective_preview_params(congested=False, motion=False)
        return {
            "auto": self.preview_quality_mode == "auto",
            "mode": self.preview_quality_mode,
            "quality": self.preview_quality,
            "effective_quality": eff_q,
            "effective_scale": eff_scale,
        }

    def get_client_mute_remaining(self, client_ip: str) -> int:
        """Return remaining temporary mute seconds for *client_ip* (0 if not timed-muted)."""
        return self.access.get_mute_remaining_seconds(client_ip)

    def prune_expired_access_timers(self) -> bool:
        """Expire any elapsed temporary mutes/bans and broadcast SSE updates if changed."""
        return self.access.prune_expired()

    def get_paint_blocked_clients(self) -> list[dict[str, str]]:
        """Return currently drawing-blocked clients with their display names."""
        blocked = sorted(self.access.snapshot_paint_blocked())
        return [{"ip": ip, "name": self.get_client_display_name(ip)} for ip in blocked]

    def set_client_paint_blocked(
        self, target_ip: str, blocked: bool, *, caller_is_host: bool = False
    ) -> bool:
        clean = target_ip.strip()
        res = self.access.set_client_paint_blocked(target_ip, blocked, caller_is_host=caller_is_host)
        self.moderation_log.record(
            "paint_block" if res else "paint_unblock",
            target_ip=clean,
            target_name=self.get_client_display_name(clean) if clean else "",
            detail="Drawing blocked by admin" if res else "Drawing restored by admin",
        )
        self.notify_state_changed(invalidate_preview=False)
        return res

    def delete_annotation_stroke(self, stroke_id: str, *, slide_key: str | None = None) -> bool:
        deleted = self.annotations.delete_stroke(stroke_id, slide_key=slide_key)
        if deleted:
            snap = self.annotations.snapshot(slide_key)
            if self.overlay is not None and self.overlay.can_render:
                self.overlay.push_snapshot(self.annotations.snapshot())
            self.event_bus.publish("annotation", snap)
            self.moderation_log.record(
                "delete_stroke",
                target_name=f"Slide {slide_key}" if slide_key else "Active slide",
                detail=f"Removed stroke {stroke_id[:16]}",
            )
            self.notify_state_changed(invalidate_preview=False)
        return deleted

    def set_client_paint_enabled(self, enabled: bool) -> bool:
        self.client_paint_enabled = bool(enabled)
        self.config.client_paint_enabled = self.client_paint_enabled
        logger.info("Client painting %s by admin", "enabled" if enabled else "disabled")
        self.event_bus.publish(
            "config",
            {
                "mode": self._mode_snapshot.mode,
                "client_paint_enabled": self.client_paint_enabled,
            },
        )
        self.notify_state_changed(invalidate_preview=False)
        return self.client_paint_enabled

    def set_clipboard_enabled(self, enabled: bool) -> bool:
        self.clipboard_enabled = bool(enabled)
        self.config.clipboard_enabled = self.clipboard_enabled
        logger.info("Host clipboard sync %s by admin", "enabled" if enabled else "disabled")
        self.notify_state_changed(invalidate_preview=False)
        return self.clipboard_enabled

    def read_host_clipboard(self, client_ip: str, cookie_header: str = "", ctl_header: str = "") -> str:
        if not self.clipboard_enabled:
            raise PermissionError("Clipboard sync is disabled on this server.")
        if not self.is_admin_request(client_ip, cookie_header, ctl_header):
            raise PermissionError("Clipboard sync is restricted to Admin clients only.")
        text = read_text_from_clipboard()
        if text is None:
            raise RuntimeError("Host clipboard utility unavailable.")
        return text

    def write_host_clipboard(
        self,
        text: str,
        client_ip: str,
        cookie_header: str = "",
        ctl_header: str = "",
        *,
        paste: bool = False,
    ) -> None:
        if not self.clipboard_enabled:
            raise PermissionError("Clipboard sync is disabled on this server.")
        if not self.is_admin_request(client_ip, cookie_header, ctl_header):
            raise PermissionError("Clipboard sync is restricted to Admin clients only.")
        if not isinstance(text, str) or len(text) > 4096:
            raise ValueError("Clipboard text must be a string up to 4096 characters.")
        if not copy_text_to_clipboard(text):
            raise RuntimeError("Host clipboard utility unavailable.")
        if paste:
            paste_keys = ["meta", "v"] if sys.platform == "darwin" else ["ctrl", "v"]
            with self._input_lock:
                self.backend.press_keys(paste_keys)
        self.client_resolver.touch_fast(
            client_ip, action_id="clipboard:paste" if paste else "clipboard:write"
        )

    def list_monitors(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        cached = getattr(self, "_monitors_cache", None)
        cached_at = float(getattr(self, "_monitors_cache_at", 0.0))
        if not force_refresh and cached is not None and (now - cached_at) < 5.0:
            return list(cached)
        monitors = list_available_monitors()
        self._monitors_cache = list(monitors)
        self._monitors_cache_at = now
        return monitors

    def physical_monitor_count(self) -> int:
        """Return the number of detected physical displays (excluding synthetic placeholders)."""
        count = 0
        for m in self.list_monitors():
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or "").strip().lower()
            if mid in ("", "auto"):
                continue
            if mid == "primary" and int(m.get("width") or 0) <= 0:
                continue
            count += 1
        return count

    @staticmethod
    def _probe_jpeg_aspect(raw: bytes) -> float | None:
        """Parse JPEG SOF marker dimensions without Pillow to get slide aspect ratio."""
        if not raw or len(raw) < 4 or raw[0] != 0xFF or raw[1] != 0xD8:
            return None
        i = 2
        n = len(raw)
        while i + 9 < n:
            if raw[i] != 0xFF:
                i += 1
                continue
            while i < n and raw[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = raw[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            if i + 2 > n:
                break
            seg_len = (raw[i] << 8) | raw[i + 1]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if i + 7 <= n:
                    h = (raw[i + 3] << 8) | raw[i + 4]
                    w = (raw[i + 5] << 8) | raw[i + 6]
                    if w > 0 and h > 0:
                        return float(w) / float(h)
                return None
            i += seg_len
        return None

    def _sync_overlay_content_aspect(self, win: WindowInfo | None) -> None:
        """Align host overlay coordinates to the fitted deck slide rect when using deck thumbnails."""
        if self.overlay is None:
            return
        setter = getattr(self.overlay, "set_content_aspect", None)
        if not callable(setter):
            return
        pres = self.presentation
        snap = self._mode_snapshot
        if (
            not snap.presentation_hud
            or pres is None
            or pres.deck is None
            or not pres.deck.thumbs_ready
            or not pres.is_active_presentation(win)
        ):
            setter(None)
            return
        deck = pres.deck
        cached_id, cached_ar = self._cached_deck_ar
        if cached_id == deck.deck_id and cached_ar is not None:
            setter(cached_ar)
            return
        thumb = deck.get_thumbnail_bytes(pres.current_slide) or deck.get_thumbnail_bytes(1)
        ar = self._probe_jpeg_aspect(thumb) if thumb else None
        self._cached_deck_ar = (deck.deck_id, ar)
        setter(ar)

    def allows_unfocused_presentation(self) -> bool:
        """Allow unfocused presentation discovery only on multi-monitor setups (prevents single-screen leaks)."""
        return self.physical_monitor_count() >= 2

    def _sync_auto_overlay_monitor(self, win: WindowInfo | None) -> None:
        """Route click-through overlays to the audience slideshow display when monitor is ``auto``."""
        if self.overlay is None:
            return
        self._sync_overlay_content_aspect(win)
        if self.selected_monitor != "auto" or win is None:
            return
        if win.window_role != "audience_slideshow":
            return
        out = (win.output_name or "").strip()
        rect = win.rect
        if not out and rect is None:
            return
        eff_mon = out or "auto"
        if eff_mon != self._auto_overlay_monitor or rect != self._auto_overlay_rect:
            self._auto_overlay_monitor = eff_mon
            self._auto_overlay_rect = rect
            if rect is not None:
                try:
                    self.overlay.set_target_monitor(eff_mon, rect=rect)
                except TypeError:
                    self.overlay.set_target_monitor(eff_mon)
            else:
                self.overlay.set_target_monitor(eff_mon)

    def get_presentation_window(self, *, force_refresh: bool = False) -> WindowInfo:
        """Inspect the active presentation window, guarding single-monitor hosts when unfocused."""
        find_fn = getattr(self.window_inspector, "find_presentation_window", None)
        if callable(find_fn):
            found = find_fn(
                target_monitor=self.selected_monitor,
                force_refresh=force_refresh,
                allow_unfocused=self.allows_unfocused_presentation(),
            )
            if isinstance(found, WindowInfo):
                self._sync_auto_overlay_monitor(found)
                return found
        active = self.window_inspector.get_active_window(force_refresh=force_refresh)
        self._sync_auto_overlay_monitor(active)
        return active

    def set_target_monitor(self, monitor_id: str) -> str:
        clean = (monitor_id or "auto").strip()[:64] or "auto"
        self.selected_monitor = clean
        self._auto_overlay_monitor = clean
        self._auto_overlay_rect = None
        self._monitors_cache = None
        self._monitors_cache_at = 0.0
        if self.preview_cache is not None:
            self.preview_cache.set_target_monitor(clean)
        if self.overlay is not None:
            self.overlay.set_target_monitor(clean)
        logger.info("Target display monitor set to %s", clean)
        self.notify_state_changed(invalidate_preview=True, delay_preview_s=0.05)
        return clean

    def set_client_viewer(
        self, target_ip: str, is_viewer: bool, *, caller_is_host: bool = False
    ) -> None:
        self.access.set_client_viewer(target_ip, is_viewer, caller_is_host=caller_is_host)

    def set_auto_viewer(self, enabled: bool) -> bool:
        val = self.access.set_auto_viewer(enabled)
        self.config.auto_viewer_on_connect = val
        return val

    def kick_client(self, target_ip: str, *, caller_is_host: bool = False) -> None:
        clean = target_ip.strip()
        target_name = self.get_client_display_name(clean) if clean else ""
        self.stage_handoff.clear_client(target_ip)
        self.access.kick_client(target_ip, caller_is_host=caller_is_host)
        self.moderation_log.record("kick", target_ip=clean, target_name=target_name)

    def panic_clear_overlay(self) -> int:
        """Fail-safe host panic clear: wipe all strokes, turn off laser, and broadcast immediately."""
        removed = self.annotations.clear_all()
        self.annotations.set_laser(active=False)
        snap = self.annotations.snapshot()
        if self.overlay is not None and self.overlay.can_render:
            self.overlay.push_snapshot(snap)
        self.event_bus.publish("annotation", snap)
        self.moderation_log.record("panic_clear_overlay", target_name="all", detail=f"removed={removed}")
        logger.warning(
            "Host panic-cleared screen overlay and all slide annotations (removed=%d)", removed
        )
        return removed

    def clear_client_annotations(self, target_ip: str = "", *, clear_all: bool = False) -> int:
        if clear_all:
            had = self.annotations.clear_all()
            removed = 1 if had else 0
        else:
            ip = target_ip.strip()
            if not ip:
                raise ValueError("Target client IP is required.")
            removed = self.annotations.clear_client(ip)
        snap = self.annotations.snapshot()
        if self.overlay is not None and self.overlay.can_render:
            self.overlay.push_snapshot(snap)
        self.event_bus.publish("annotation", snap)
        self.moderation_log.record(
            "clear_paints",
            target_ip="" if clear_all else target_ip.strip(),
            target_name="all" if clear_all else self.get_client_display_name(target_ip.strip()),
            detail=f"removed={removed}",
        )
        logger.info(
            "Admin cleared %s annotations (removed=%d)",
            "all" if clear_all else target_ip,
            removed,
        )
        return removed

    def get_action(self, action_id: str) -> ActionConfig | None:
        return self._mode_snapshot.actions_by_id.get(action_id)

    def _ensure_not_stopping(self) -> None:
        if self._stop_event.is_set():
            raise BackendError("Server is shutting down.")

    @staticmethod
    def _is_same_window(a: WindowInfo | None, b: WindowInfo | None) -> bool:
        if a is None or b is None:
            return False
        if a.con_id and b.con_id:
            return a.con_id == b.con_id
        if a.wid and b.wid:
            return a.wid == b.wid
        return bool(
            a.title
            and b.title
            and a.title == b.title
            and a.app_id == b.app_id
            and (a.pid is None or b.pid is None or a.pid == b.pid)
        )

    def _try_direct_slideshow_control(
        self,
        action_id: str,
        keys: tuple[str, ...],
        target_win: WindowInfo,
    ) -> bool:
        """Deliver slide commands directly to an unfocused slideshow without stealing focus when supported."""
        if target_win.source == "x11" and target_win.wid and len(keys) == 1:
            x11_map = {
                "right": "Right",
                "left": "Left",
                "up": "Up",
                "down": "Down",
                "page_down": "Next",
                "page_up": "Prior",
                "space": "space",
                "enter": "Return",
                "esc": "Escape",
                "b": "b",
            }
            mapped = x11_map.get(keys[0].lower())
            send_fn = getattr(self.window_inspector, "send_x11_window_key", None)
            if mapped and callable(send_fn) and send_fn(target_win.wid, mapped):
                return True
        if sys.platform == "win32" and target_win.icon_key == "powerpoint":
            return self._try_win32_powerpoint_com(action_id)
        if sys.platform == "darwin" and target_win.icon_key in ("keynote", "powerpoint"):
            return self._try_macos_slideshow_script(action_id, target_win.icon_key)
        return False

    @staticmethod
    def _try_win32_powerpoint_com(action_id: str) -> bool:
        if sys.platform != "win32" or action_id not in ("next", "prev", "blank", "exit"):
            return False
        try:
            import win32com.client

            app = win32com.client.GetActiveObject("PowerPoint.Application")
            if int(app.SlideShowWindows.Count) < 1:
                return False
            view = app.SlideShowWindows(1).View
            if action_id == "next":
                view.Next()
            elif action_id == "prev":
                view.Previous()
            elif action_id == "blank":
                # 3 = ppSlideShowBlackScreen, 1 = ppSlideShowRunning
                view.State = 1 if int(view.State) == 3 else 3
            elif action_id == "exit":
                view.Exit()
            return True
        except Exception:
            return False

    def _try_macos_slideshow_script(self, action_id: str, icon_key: str) -> bool:
        if sys.platform != "darwin" or action_id not in ("next", "prev", "exit"):
            return False
        if icon_key == "keynote":
            verb = {"next": "show next", "prev": "show previous", "exit": "stop the front document"}
            script = f'tell application "Keynote" to {verb[action_id]}'
        else:
            verb = {
                "next": "go to next slide slide show view of slide show window 1",
                "prev": "go to previous slide slide show view of slide show window 1",
                "exit": "exit slide show slide show view of slide show window 1",
            }
            script = f'tell application "Microsoft PowerPoint" to {verb[action_id]}'
        runner = getattr(self.window_inspector, "_run_quiet", None)
        finder = getattr(self.window_inspector, "_find_tool", None)
        osascript = finder("osascript") if callable(finder) else None
        if not osascript or not callable(runner):
            return False
        return runner([osascript, "-e", script], timeout=0.8) is not None

    def _run_with_presentation_focus(
        self,
        target_win: WindowInfo | None,
        action_fn: Callable[[], Any],
        *,
        action_id: str = "",
        keys: tuple[str, ...] = (),
    ) -> Any:
        """Ensure slide keys reach an unfocused presentation window, restoring host focus afterward."""
        if target_win is None or not target_win.window_role:
            return action_fn()
        active = self.window_inspector.get_active_window()
        if self._is_same_window(active, target_win):
            return action_fn()
        if action_id and keys and self._try_direct_slideshow_control(action_id, keys, target_win):
            return None
        focus_fn = getattr(self.window_inspector, "focus_window", None)
        if not callable(focus_fn):
            return action_fn()
        attempted_suppress = False
        try:
            focused = bool(focus_fn(target_win, suppress_warp=True))
            attempted_suppress = target_win.source in ("sway", "hyprland")
        except TypeError:
            focused = bool(focus_fn(target_win))
        if focused:
            time.sleep(0.025)
        try:
            return action_fn()
        finally:
            if focused or attempted_suppress:
                if focused:
                    time.sleep(0.015)
                restore_fn = getattr(self.window_inspector, "restore_window_focus", None)
                if callable(restore_fn) and "focus_window" not in vars(self.window_inspector):
                    restore_fn(active if focused else None, target_win=target_win)
                elif focused and (active.con_id or active.wid or active.app_id):
                    focus_fn(active)

    def trigger_action(
        self,
        action: ActionConfig,
        *,
        client_ip: str = "unknown",
        user_agent: str = "",
    ) -> float:
        self._ensure_not_stopping()
        start = time.perf_counter()
        snap = self._mode_snapshot
        win: WindowInfo | None = None
        suppressed = False
        if snap.presentation_hud and self.presentation is not None:
            win = self.get_presentation_window()
            suppressed = self.presentation.should_suppress_boundary_key(action.id, win)
            if not suppressed and self.presentation.should_suppress_slideshow_action(action.id, win):
                suppressed = True
                logger.info(
                    "Suppressed presentation action %r outside active slideshow (phase=%s)",
                    action.id,
                    self.presentation.presentation_phase(win),
                )
        if not suppressed:
            with self._input_lock:
                if snap.presentation_hud and win is not None:
                    self._run_with_presentation_focus(
                        win,
                        lambda: self.backend.press_keys(action.keys),
                        action_id=action.id,
                        keys=action.keys,
                    )
                else:
                    self.backend.press_keys(action.keys)

        elapsed_ms = (time.perf_counter() - start) * 1000.0
        identity = self.client_resolver.observe(client_ip, user_agent=user_agent, action_id=action.id)
        slide_tag = ""
        if snap.presentation_hud and self.presentation is not None:
            prev_slide = self.presentation.current_slide
            prev_blacked = self.presentation.is_blacked
            if win is None:
                win = self.get_presentation_window()
            is_presenting = self.presentation.is_active_presentation(win)
            if is_presenting and not suppressed and self.presentation.should_track_action(win):
                cur = self.presentation.apply_action(action.id)
                tot = self.presentation.total_slides
                slide_tag = f" [slide={cur}/{tot}]" if tot else f" [slide={cur}]"
            else:
                if action.id in ("blank", "exit") and is_presenting and not suppressed:
                    self.presentation.apply_action(action.id)
                slide_tag = " [outside slideshow]" if suppressed else " [outside presentation]"
            if self.presentation.current_slide != prev_slide:
                new_s = self.presentation.current_slide
                deck = self.presentation.deck
                s_title = (
                    deck.slides[new_s - 1].title
                    if (deck is not None and 1 <= new_s <= len(deck.slides))
                    else ""
                )
                if self.rehearsal.on_slide_change(new_s, title=s_title) and self.rehearsal.enabled:
                    self.event_bus.publish(
                        "rehearsal",
                        self.rehearsal.snapshot(total_slides=self.presentation.total_slides),
                    )
                self.webhooks.emit(
                    "on_slide_change",
                    {
                        "previous_slide": prev_slide,
                        "slide": new_s,
                        "total_slides": self.presentation.total_slides,
                        "action": action.id,
                    },
                )
            if self.presentation.is_blacked != prev_blacked:
                self.webhooks.emit(
                    "on_black_screen",
                    {
                        "is_blacked": bool(self.presentation.is_blacked),
                        "slide": self.presentation.current_slide,
                    },
                )
            if suppressed:
                slide_tag += " [boundary-guard]"
            use_deck_thumb = is_presenting and self.presentation.matches_active_window(win)
            should_inv = (
                not suppressed
                and not self.presentation.is_blacked
                and self.watcher.should_invalidate_preview(win, use_deck_thumb=use_deck_thumb)
            )
            should_verify = (
                not suppressed
                and is_presenting
                and action.id not in ("blank", "exit")
                and self.can_visual_sync(win, require_match=False)
            )
            self.notify_state_changed(
                invalidate_preview=should_inv,
                verify_slide_on_timer=should_verify,
                delay_preview_s=0.22 if should_verify else 0.15,
            )
        elif snap.pointer_mode:
            if action.id == "play_pause":
                self._media_playing = not self._media_playing
                self._media_state_probed_at = time.monotonic()
                self._schedule_media_state_confirm()
            self.notify_state_changed(invalidate_preview=True, delay_preview_s=0.18)
        elif action.id == "play_pause":
            self._media_playing = not self._media_playing
            self._media_state_probed_at = time.monotonic()
            self.notify_state_changed(invalidate_preview=False)
            self._schedule_media_state_confirm()
        elif action.id in ("vol_up", "vol_down", "mute"):
            self._schedule_audio_status_publish()

        logger.info(
            "Action %r (%s) triggered by %s%s in %.1f ms",
            action.id,
            "+".join(action.keys),
            identity.format_log_tag(),
            slide_tag,
            elapsed_ms,
        )
        return elapsed_ms

    def trigger_media_action(
        self,
        media_action: str,
        *,
        client_ip: str = "unknown",
        user_agent: str = "",
    ) -> float:
        """Dispatch an explicit multimedia control (play/pause, seek, volume, mute)."""
        self._ensure_not_stopping()
        key_map: dict[str, tuple[str, ...]] = {
            "play_pause": ("media_play_pause",),
            "seek_back": ("media_prev",),
            "seek_fwd": ("media_next",),
            "vol_down": ("volume_down",),
            "vol_up": ("volume_up",),
            "mute": ("mute",),
        }
        keys = key_map.get(media_action)
        if keys is None:
            raise ValueError(f"Unknown media action: {media_action!r}")
        start = time.perf_counter()
        with self._input_lock:
            self.backend.press_keys(keys)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        if self.presentation is not None:
            self.presentation.note_media_action(media_action)
        if media_action == "play_pause":
            self._media_playing = not self._media_playing
            self._media_state_probed_at = time.monotonic()
            self.notify_state_changed(invalidate_preview=False)
            self._schedule_media_state_confirm()
        elif media_action in ("vol_up", "vol_down", "mute"):
            self._schedule_audio_status_publish()
        identity = self.client_resolver.observe(
            client_ip, user_agent=user_agent, action_id=f"media:{media_action}"
        )
        logger.info(
            "Media action %r (%s) triggered by %s in %.1f ms",
            media_action,
            "+".join(keys),
            identity.format_log_tag(),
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
        self._ensure_not_stopping()
        if self.presentation is None:
            raise RuntimeError("Presentation controller is not initialized.")
        start = time.perf_counter()
        prev_slide = self.presentation.current_slide
        target_win = self.get_presentation_window()
        if self.presentation.should_suppress_slideshow_action("next", target_win):
            logger.info(
                "Suppressed jump to slide %s outside active slideshow (phase=%s)",
                target,
                self.presentation.presentation_phase(target_win),
            )
            return prev_slide
        with self._input_lock:
            new_slide = int(
                self._run_with_presentation_focus(
                    target_win,
                    lambda: self.presentation.jump_to_slide(target, self.backend),  # type: ignore[union-attr]
                )
            )
        if new_slide != prev_slide:
            deck = self.presentation.deck
            s_title = (
                deck.slides[new_slide - 1].title
                if (deck is not None and 1 <= new_slide <= len(deck.slides))
                else ""
            )
            if self.rehearsal.on_slide_change(new_slide, title=s_title) and self.rehearsal.enabled:
                self.event_bus.publish(
                    "rehearsal",
                    self.rehearsal.snapshot(total_slides=self.presentation.total_slides),
                )
            self.webhooks.emit(
                "on_slide_change",
                {
                    "previous_slide": prev_slide,
                    "slide": new_slide,
                    "total_slides": self.presentation.total_slides,
                    "action": "jump",
                },
            )
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        identity = self.client_resolver.observe(
            client_ip, user_agent=user_agent, action_id=f"jump:{target}"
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
        win = self.get_presentation_window()
        is_presenting = self.presentation.is_active_presentation(win)
        use_deck_thumb = is_presenting and self.presentation.matches_active_window(win)
        should_verify = is_presenting and self.can_visual_sync(win, require_match=False)
        self.notify_state_changed(
            invalidate_preview=self.watcher.should_invalidate_preview(
                win, use_deck_thumb=use_deck_thumb
            ),
            verify_slide_on_timer=should_verify,
            delay_preview_s=0.22 if should_verify else 0.18,
        )
        return new_slide

    def is_admin_request(self, client_ip: str, cookie_header: str = "", ctl_header: str = "") -> bool:
        return self.access.is_admin_request(client_ip, cookie_header, ctl_header)

    def request_shutdown(self) -> None:
        if not self.shutdown_enters_standby:
            self._stop_event.set()
        cb = self.on_shutdown_requested
        if cb is not None:
            threading.Thread(target=cb, name="slider-ctl-shutdown", daemon=True).start()

    def attempt_admin_login(self, client_ip: str, password: str) -> tuple[bool, int, str]:
        return self.admin_policy.attempt_admin_login(client_ip, password)

    def revoke_admin_session(self, cookie_header: str) -> None:
        self.admin_policy.revoke_admin_session(cookie_header)

    def set_client_banned(
        self,
        target_ip: str,
        banned: bool,
        *,
        duration_s: float | None = None,
        caller_is_host: bool = False,
    ) -> None:
        clean = target_ip.strip()
        if banned:
            self.pointer.release_held_buttons(clean)
            self.clear_laser_if_owner(clean)
            self.stage_handoff.clear_client(clean)
        self.access.set_client_banned(
            target_ip, banned, duration_s=duration_s, caller_is_host=caller_is_host
        )
        self.moderation_log.record(
            "ban" if banned else "unban",
            target_ip=clean,
            target_name=self.get_client_display_name(clean) if clean else "",
            detail=f"duration={int(duration_s)}s" if (banned and duration_s) else "",
        )

    def set_client_muted(
        self,
        target_ip: str,
        muted: bool,
        *,
        duration_s: float | None = None,
        caller_is_host: bool = False,
    ) -> None:
        clean = target_ip.strip()
        if muted:
            self.pointer.release_held_buttons(clean)
            self.clear_laser_if_owner(clean)
        self.access.set_client_muted(
            target_ip, muted, duration_s=duration_s, caller_is_host=caller_is_host
        )
        self.moderation_log.record(
            "mute" if muted else "unmute",
            target_ip=clean,
            target_name=self.get_client_display_name(clean) if clean else "",
            detail=f"duration={int(duration_s)}s" if (muted and duration_s) else "",
        )

    def set_all_clients_muted(self, muted: bool) -> None:
        if muted:
            self.pointer.release_held_buttons()
            self.set_visual_laser(active=False, force_clear=True)
        self.access.set_all_clients_muted(muted)
        self.moderation_log.record("mute_all" if muted else "unmute_all")

    def set_mode(self, mode_name: str) -> str:
        """Switch the active remote layout mode live across all connected clients."""
        cleaned = mode_name.strip().lower()
        try:
            mode_def = get_mode(cleaned)
        except ConfigError as exc:
            raise ValueError(str(exc)) from exc
        canonical = MODE_ALIASES.get(cleaned, cleaned)
        with self._mode_lock:
            prev_mode = self.config.mode
            prev_def = MODES.get(prev_mode)

            self.watcher.reset_for_mode_switch()
            self.watcher.reset_preview_stream()
            if self.preview_cache is not None:
                self.preview_cache.clear()
            if canonical not in ("remote", "media") and self.audio_streamer.enabled:
                self.audio_streamer.set_enabled(False)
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

            if not next_snapshot.presentation_hud and self.presentation is not None:
                self.presentation.is_blacked = False
            if next_snapshot.pointer_mode:
                self.ensure_mouse_worker()
            if self.watcher.wants_desktop_watcher():
                self.ensure_desktop_watcher()
            if next_snapshot.presentation_hud and self.presentation is not None:
                win = self.get_presentation_window(force_refresh=True)
                self.presentation.sync_from_window(win)

        logger.info(
            "Mode switched live from %r to %r (hud=%s, pointer=%s)",
            prev_mode,
            canonical,
            next_snapshot.presentation_hud,
            next_snapshot.pointer_mode,
        )
        if canonical != prev_mode:
            self.webhooks.emit(
                "on_mode_change",
                {"previous_mode": prev_mode, "mode": canonical},
            )
        self.event_bus.publish(
            "config",
            {
                "mode": canonical,
                "presentation_hud": next_snapshot.presentation_hud,
                "pointer_mode": next_snapshot.pointer_mode,
            },
        )
        wants_preview = bool(
            self.preview_cache and self.preview_cache.enabled and self.watcher.wants_desktop_watcher()
        )
        self.notify_state_changed(
            invalidate_preview=wants_preview,
            delay_preview_s=0.05 if wants_preview else 0.0,
        )
        return canonical

    def set_session_title(self, title: str | None) -> str:
        """Update the live session title atomically and push a config update to connected browsers."""
        clean = str(title or "").strip()[:120]
        with self._input_lock:
            mode_def = MODES.get(self.config.mode)
            resolved = clean or (mode_def.title if mode_def is not None else "Slider")
            self.config.title = resolved
            self._mode_snapshot = _ModeSnapshot.from_config(self.config)
        logger.info("Session title set to %r", resolved)
        self.event_bus.publish(
            "config",
            {"title": resolved, "auto_title_mode": self.config.auto_title_mode},
        )
        self.notify_state_changed(invalidate_preview=False)
        return resolved

    def set_auto_title_mode(self, mode: str, *, custom_title: str | None = None) -> str:
        """Set browser tab auto-title mode ('off', 'deck', 'slide', 'auto', or 'custom') live."""
        from .config import VALID_AUTO_TITLE_MODES

        clean = (mode or "off").strip().lower()
        if clean not in VALID_AUTO_TITLE_MODES:
            raise ValueError(
                f"Invalid auto_title_mode {mode!r}; expected one of {sorted(VALID_AUTO_TITLE_MODES)}."
            )
        with self._input_lock:
            self.config.auto_title_mode = clean
            if custom_title is not None:
                trimmed = str(custom_title).strip()[:120]
                if trimmed:
                    self.config.title = trimmed
                    self._mode_snapshot = _ModeSnapshot.from_config(self.config)
            elif clean != "custom":
                mode_def = MODES.get(self.config.mode)
                if mode_def is not None:
                    self.config.title = mode_def.title
                    self._mode_snapshot = _ModeSnapshot.from_config(self.config)
            live_title = self._mode_snapshot.title
        logger.info("Automatic browser title mode set to %r", clean)
        self.event_bus.publish("config", {"auto_title_mode": clean, "title": live_title})
        self.notify_state_changed(invalidate_preview=False)
        return clean

    def set_join_policy(self, policy: str) -> str:
        return self.access.set_join_policy(policy)

    def set_lock_ip(self, locked: bool) -> bool:
        return self.access.set_lock_ip(locked)

    def trust_client(
        self, *, mac: str = "", ip: str = "", trusted: bool, label: str = ""
    ) -> dict[str, Any]:
        self.access.trust_client(mac=mac, ip=ip, trusted=trusted, label=label)
        return self.get_admin_snapshot()

    def release_ip_lock(self) -> str | None:
        return self.access.release_ip_lock()

    def swap_backend(self, new_backend: InputBackend) -> str:
        """Hot-swap the active OS input backend under ``_input_lock`` without restarting."""
        with contextlib.suppress(Exception):
            self.pointer.release_held_buttons(None)
        with self._input_lock:
            old_backend = self.backend
            if old_backend is new_backend:
                return new_backend.name
            self.backend = new_backend
            self.pointer._backend = new_backend
            self.config.backend = new_backend.name
            with contextlib.suppress(Exception):
                old_backend.stop()
        logger.info("Hot-swapped input backend live to %s", new_backend.name)
        self.notify_state_changed(invalidate_preview=False)
        return new_backend.name

    def _apply_live_session_fields(self, opts: dict[str, Any], applied: list[str]) -> None:
        if opts.get("mode"):
            self.set_mode(str(opts["mode"]))
            applied.append("mode")
        if opts.get("auto_title_mode"):
            custom_t = str(opts["title"]).strip() if opts.get("title") else None
            self.set_auto_title_mode(str(opts["auto_title_mode"]), custom_title=custom_t)
            applied.append("auto_title_mode")
            if custom_t:
                applied.append("title")
        elif "title" in opts:
            self.set_session_title(opts.get("title"))
            applied.append("title")
        if opts.get("join_policy"):
            self.set_join_policy(str(opts["join_policy"]))
            applied.append("join_policy")
        if opts.get("monitor"):
            self.set_target_monitor(str(opts["monitor"]))
            applied.append("monitor")
        if "no_ip_lock" in opts:
            self.set_lock_ip(not bool(opts["no_ip_lock"]))
            applied.append("lock_ip")
        if opts.get("jump_mode"):
            self.config.jump_mode = str(opts["jump_mode"])
            if self.presentation is not None:
                self.presentation.set_jump_mode(self.config.jump_mode)
            applied.append("jump_mode")
        if "no_preview" in opts:
            want_prev = not bool(opts["no_preview"])
            self.config.enable_preview = want_prev
            if self.preview_cache is not None:
                self.preview_cache.enabled = want_prev
            applied.append("preview")
        if "no_overlay" in opts:
            want_ov = not bool(opts["no_overlay"])
            self.config.enable_overlay = want_ov
            if self.overlay is not None:
                if not want_ov:
                    self.panic_clear_overlay()
                self.overlay.set_enabled(want_ov)
            elif not want_ov:
                self.panic_clear_overlay()
            applied.append("overlay")

    def _apply_live_security_fields(self, opts: dict[str, Any], applied: list[str]) -> None:
        if "qa" in opts:
            self.set_qa_enabled(bool(opts["qa"]))
            applied.append("qa")
        if "no_mdns" in opts:
            self.toggle_mdns(not bool(opts["no_mdns"]))
            applied.append("mdns")
        if "purge_on_exit" in opts:
            self.update_retention_policy(purge_on_exit=bool(opts["purge_on_exit"]))
            applied.append("retention")
        if "join_pin" in opts:
            pin_txt = str(opts["join_pin"] or "").strip() or None
            self.set_join_pin(enabled=bool(pin_txt), pin=pin_txt)
            applied.append("join_pin")
        if opts.get("admin_mode") in ("first", "password"):
            self.config.admin_mode = str(opts["admin_mode"])
            applied.append("admin_mode")
        if opts.get("admin_password"):
            self.config.admin_password = str(opts["admin_password"]).strip() or None
            applied.append("admin_password")
        if opts.get("transfer_password"):
            self.config.transfer_password = str(opts["transfer_password"]).strip() or None
            applied.append("transfer_password")
        if opts.get("transfer_timeout") is not None:
            self.config.transfer_timeout = max(5, min(300, int(opts["transfer_timeout"])))
            applied.append("transfer_timeout")
        if opts.get("trusted_proxies") is not None:
            raw_proxies = opts["trusted_proxies"]
            self.config.trusted_proxies = (
                tuple(str(p).strip() for p in raw_proxies if str(p).strip())
                if isinstance(raw_proxies, (list, tuple))
                else ()
            )
            applied.append("trusted_proxies")

    def apply_live_runtime_options(self, opts: dict[str, Any]) -> dict[str, Any]:
        """Apply hot-reloadable configuration options in-place on the live ServerState."""
        applied: list[str] = []
        self._apply_live_session_fields(opts, applied)
        self._apply_live_security_fields(opts, applied)
        if "rehearsal" in opts:
            want_reh = bool(opts.get("rehearsal"))
            self.config.rehearsal_mode = want_reh
            self.control_rehearsal("enable" if want_reh else "disable")
            applied.append("rehearsal")
        has_reh_cfg = any(
            k in opts
            for k in ("target_minutes", "slide_warn_seconds", "wrap_up_seconds", "freeze_during_qa")
        )
        if has_reh_cfg:
            target_m = opts.get("target_minutes")
            sw_s = opts.get("slide_warn_seconds")
            wu_s = opts.get("wrap_up_seconds")
            fr_qa = opts.get("freeze_during_qa")
            self.control_rehearsal(
                "configure",
                target_minutes=float(target_m) if isinstance(target_m, (int, float)) else None,
                has_target="target_minutes" in opts,
                slide_warn_seconds=float(sw_s) if isinstance(sw_s, (int, float)) else None,
                has_slide_warn="slide_warn_seconds" in opts,
                wrap_up_seconds=float(wu_s) if isinstance(wu_s, (int, float)) else None,
                freeze_during_qa=bool(fr_qa) if fr_qa is not None else None,
            )
            applied.append("rehearsal_config")
        if opts.get("token"):
            custom_tok = str(opts["token"]).strip()
            if custom_tok and custom_tok != self.config.token:
                self.rotate_session_token(
                    grace_seconds=60.0,
                    kick_guests=False,
                    caller_ip="127.0.0.1",
                    new_token=custom_tok,
                )
                applied.append("token")
        if opts.get("trace_events") is not None:
            logging.getLogger("slider.trace").setLevel(
                logging.INFO if bool(opts["trace_events"]) else logging.WARNING
            )
            applied.append("trace_events")
        if opts.get("log_level"):
            lvl = getattr(logging, str(opts["log_level"]).upper(), None)
            if isinstance(lvl, int):
                for h in logging.getLogger().handlers:
                    h.setLevel(lvl)
                applied.append("log_level")
        self.notify_state_changed(invalidate_preview=True)
        return {"ok": True, "applied": applied}

    def transfer_admin(self, target_ip: str) -> None:
        self.access.transfer_admin(target_ip)

    def get_pending_transfer_public(self, *, client_ip: str = "") -> dict[str, Any] | None:
        return self.admin_policy.get_pending_transfer_public(client_ip=client_ip)

    def request_admin_transfer(self, target_ip: str, *, from_ip: str) -> dict[str, Any]:
        ip = self.access.validate_admin_transfer_target(target_ip)
        return self.admin_policy.request_transfer(ip, from_ip=from_ip)

    def cancel_admin_transfer(self) -> None:
        self.admin_policy.cancel_transfer()

    def respond_admin_transfer(
        self, client_ip: str, *, accept: bool, password: str = ""
    ) -> tuple[bool, str]:
        accepted = self.admin_policy.respond_transfer(client_ip, accept=accept, password=password)
        if not accepted:
            logger.info("Client %s declined admin transfer", client_ip)
            self.notify_state_changed(invalidate_preview=False)
            return False, "Admin transfer declined."
        self.transfer_admin(client_ip)
        return True, "Admin rights accepted."

    def queue_mouse_move(
        self, dx: int, dy: int, *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        if self._stop_event.is_set():
            return
        self.pointer.queue_move(dx, dy, client_ip=client_ip)

    def queue_mouse_scroll(
        self, dy: int, dx: int = 0, *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        if self._stop_event.is_set():
            return
        self.pointer.queue_scroll(dy, dx, client_ip=client_ip)

    def _selected_monitor_bounds(self) -> tuple[int, int, int, int] | None:
        monitors = self.list_monitors()
        sel = self.selected_monitor
        picked = None
        for m in monitors:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or "")
            if sel and sel != "auto" and mid == sel:
                picked = m
                break
            if picked is None and m.get("primary"):
                picked = m
        if picked is None and monitors and isinstance(monitors[0], dict):
            picked = monitors[0]
        if not picked:
            return None
        try:
            bx = int(picked.get("x", 0))
            by = int(picked.get("y", 0))
            bw = int(picked.get("width", 0))
            bh = int(picked.get("height", 0))
            return (bx, by, bw, bh) if bw > 0 and bh > 0 else None
        except (TypeError, ValueError):
            return None

    def move_mouse(self, dx: int, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self._ensure_not_stopping()
        self.pointer.move(dx, dy, client_ip=client_ip)

    def move_mouse_abs(
        self,
        norm_x: float,
        norm_y: float,
        *,
        client_ip: str = "unknown",
        user_agent: str = "",
    ) -> None:
        self._ensure_not_stopping()
        _ = user_agent
        self.pointer.move_abs(
            norm_x, norm_y, bounds=self._selected_monitor_bounds(), client_ip=client_ip
        )

    def tap_click_mouse(
        self,
        norm_x: float,
        norm_y: float,
        button: str = "left",
        *,
        client_ip: str = "unknown",
        user_agent: str = "",
    ) -> None:
        self._ensure_not_stopping()
        self.pointer.tap_click(
            norm_x,
            norm_y,
            button=button,
            bounds=self._selected_monitor_bounds(),
            client_ip=client_ip,
            user_agent=user_agent,
        )

    def click_mouse(self, button: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self._ensure_not_stopping()
        self.pointer.click(button, client_ip=client_ip, user_agent=user_agent)

    def mouse_down(self, button: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self._ensure_not_stopping()
        self.pointer.mouse_down(button, client_ip=client_ip, user_agent=user_agent)

    def mouse_up(self, button: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self.pointer.mouse_up(button, client_ip=client_ip, user_agent=user_agent)

    def release_held_buttons(self, client_ip: str | None = None) -> int:
        return self.pointer.release_held_buttons(client_ip)

    def scroll_mouse(
        self, dy: int, dx: int = 0, *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        self._ensure_not_stopping()
        self.pointer.scroll(dy, dx, client_ip=client_ip)

    def zoom_view(self, delta: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self._ensure_not_stopping()
        self.pointer.zoom(delta, client_ip=client_ip, user_agent=user_agent)

    def pinch_zoom(
        self, phase: str, scale: float = 1.0, *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        if phase != "end":
            self._ensure_not_stopping()
        self.pointer.pinch_zoom(phase, scale, client_ip=client_ip, user_agent=user_agent)

    def type_text(self, text: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        self._ensure_not_stopping()
        self.pointer.type_text(text, client_ip=client_ip, user_agent=user_agent)

    def press_keyboard_combo(
        self, keys: list[str], *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        self._ensure_not_stopping()
        self.pointer.press_keyboard_combo(keys, client_ip=client_ip, user_agent=user_agent)

    def _on_slide_observed(
        self, deck_id: int, current_slide: int, slide_title: str, is_presenting: bool
    ) -> None:
        if self.rehearsal.running:
            self.rehearsal.on_presentation_phase_change(
                is_presenting, slide_num=current_slide, title=slide_title
            )
        if is_presenting:
            self.rehearsal.on_slide_change(current_slide, title=slide_title)
        key = make_slide_key(deck_id, current_slide)
        prev_had = self.annotations.has_active_content()
        if self.annotations.set_active_slide(key):
            snap = self.annotations.snapshot()
            if prev_had or snap["strokes"] or snap["laser"]["active"]:
                if self.overlay is not None:
                    self.overlay.push_snapshot(snap)
                self.event_bus.publish("annotation", snap)

    def clear_laser_if_owner(self, client_ip: str) -> None:
        with self._laser_lock:
            is_owner = bool(client_ip and self._laser_owner_ip == client_ip)
        if is_owner:
            self.set_visual_laser(active=False, client_ip=client_ip)

    def set_visual_laser(
        self,
        *,
        active: bool,
        x: float | None = None,
        y: float | None = None,
        color: str | None = None,
        size: float | str | None = None,
        trail_ms: int | float | bool | None = None,
        client_ip: str = "unknown",
        force_clear: bool = False,
    ) -> dict[str, Any]:
        with self._laser_lock:
            if not active and not force_clear:
                if (
                    self._laser_owner_ip is not None
                    and client_ip != "unknown"
                    and client_ip != self._laser_owner_ip
                ):
                    return dict(self.annotations.snapshot()["laser"])
                self._laser_owner_ip = None
            elif active:
                self._laser_owner_ip = client_ip
            else:
                self._laser_owner_ip = None
        laser = self.annotations.set_laser(
            active=active,
            x=x,
            y=y,
            color=color,
            size=size,
            trail_ms=trail_ms,
            client_id="" if client_ip == "unknown" else client_ip,
        )
        if self.overlay is not None and self.overlay.can_render:
            if self.selected_monitor == "auto":
                self._sync_auto_overlay_monitor(self.get_presentation_window())
            self.overlay.push_laser(laser, strokes_version=self.annotations.strokes_version)
        return laser

    def _apply_annotation_op(
        self,
        op: str,
        payload: dict[str, Any],
        key_str: str | None,
        *,
        client_ip: str,
        client_name: str,
        is_admin: bool,
    ) -> tuple[dict[str, Any] | None, bool]:
        if op == "begin":
            created = self.annotations.begin_stroke(
                slide_key=key_str,
                stroke_id=payload.get("id") if isinstance(payload.get("id"), str) else None,
                tool=str(payload.get("tool", "pen")),
                color=payload.get("color") if isinstance(payload.get("color"), str) else None,
                width=payload.get("width"),
                points=payload.get("points") or (),
                client_id=client_ip,
                client_name=client_name,
            )
            self.client_resolver.touch_fast(client_ip, action_id="paint")
            return {
                "delta": True,
                "op": "begin",
                "slide_key": key_str or self.annotations.active_slide_key,
                "active_slide_key": self.annotations.active_slide_key,
                "strokes_version": self.annotations.strokes_version,
                "stroke": created,
                "active_drawers": self.annotations.active_drawers_snapshot(),
            }, True
        if op == "append":
            from .annotations import MAX_BATCH_POINTS, sanitize_points

            raw_pts = payload.get("points") or ()
            clean_pts = sanitize_points(
                raw_pts if isinstance(raw_pts, list | tuple) else (),
                limit=MAX_BATCH_POINTS,
            )
            sid = str(payload.get("id", ""))
            appended = self.annotations.append_points(stroke_id=sid, points=clean_pts, slide_key=key_str)
            if not appended:
                return None, False
            now_ap = time.monotonic()
            bcast = (now_ap - self._last_append_broadcast_at) >= 0.05
            if bcast:
                self._last_append_broadcast_at = now_ap
            return {
                "delta": True,
                "op": "append",
                "slide_key": key_str or self.annotations.active_slide_key,
                "active_slide_key": self.annotations.active_slide_key,
                "strokes_version": self.annotations.strokes_version,
                "id": sid,
                "points": clean_pts,
                "active_drawers": self.annotations.active_drawers_snapshot(),
            }, bcast
        if op == "erase":
            raw_pts = payload.get("points") or []
            radius = payload.get("radius", 0.032)
            changed, _affected = self.annotations.erase_at(
                raw_pts if isinstance(raw_pts, list | tuple) else [],
                radius=float(radius) if isinstance(radius, int | float) else 0.032,
                slide_key=key_str,
                client_id=None if is_admin else client_ip,
            )
            return None, changed
        if op == "end":
            return None, True
        if op == "undo":
            self.annotations.undo(slide_key=key_str, client_id=None if is_admin else client_ip)
            return None, True
        if op == "clear_slide":
            if is_admin:
                self.annotations.clear_slide(slide_key=key_str)
            else:
                self.annotations.clear_client(
                    client_ip, slide_key=key_str or self.annotations.active_slide_key
                )
            return None, True
        if op == "clear_all":
            if is_admin:
                self.annotations.clear_all()
            else:
                self.annotations.clear_client(client_ip)
            return None, True
        raise ValueError(f"Unsupported annotation op: {op!r}")

    def handle_annotation_action(
        self,
        payload: dict[str, Any],
        *,
        client_ip: str = "unknown",
        cookie_header: str = "",
        broadcast: bool = True,
        need_snapshot: bool = True,
    ) -> dict[str, Any]:
        if self._stop_event.is_set():
            return self.annotations.snapshot() if need_snapshot else {}
        op = str(payload.get("op", "")).strip().lower()
        slide_key = payload.get("slide_key")
        key_str = str(slide_key) if isinstance(slide_key, str) and slide_key.strip() else None
        is_admin = self.is_admin_request(client_ip, cookie_header)

        if op == "laser":
            self.set_visual_laser(
                active=bool(payload.get("active", False)),
                x=payload.get("x"),
                y=payload.get("y"),
                color=payload.get("color") if isinstance(payload.get("color"), str) else None,
                size=payload.get("size"),
                trail_ms=payload.get("trail_ms"),
                client_ip=client_ip,
            )
            return self.annotations.snapshot(key_str) if need_snapshot else {}
        if not is_local_host_ip(client_ip) and (
            self.access.is_client_paint_blocked(client_ip, cookie_header)
            or (not is_admin and not self.client_paint_enabled)
        ):
            self.telemetry.record_dropped_stroke("disabled")
            raise PermissionError("Drawing is currently disabled for your device by the admin.")
        delta_payload, op_broadcast = self._apply_annotation_op(
            op,
            payload,
            key_str,
            client_ip=client_ip,
            client_name=self.get_client_display_name(client_ip),
            is_admin=is_admin,
        )
        should_broadcast = broadcast and op_broadcast
        active_key = self.annotations.active_slide_key
        if self.rehearsal.enabled and op in (
            "begin",
            "append",
            "end",
            "erase",
            "undo",
            "clear_slide",
            "clear_client",
        ):
            eff_key = key_str or active_key
            rec_slide = self.presentation.current_slide if self.presentation is not None else 1
            if ":" in eff_key:
                tail = eff_key.rsplit(":", 1)[1]
                if tail.isdigit():
                    rec_slide = max(1, int(tail))
            rec_snap = self.annotations.snapshot(eff_key)
            self.rehearsal.record_slide_strokes(rec_slide, list(rec_snap.get("strokes") or []))
        targets_active = key_str is None or key_str == active_key
        wants_overlay = bool(
            self.overlay is not None
            and self.overlay.can_render
            and (targets_active or op == "clear_all")
        )
        if wants_overlay and self.selected_monitor == "auto":
            self._sync_auto_overlay_monitor(self.get_presentation_window())
        if delta_payload is not None:
            if wants_overlay and targets_active and self.overlay is not None:
                self.overlay.push_delta(delta_payload)
            if should_broadcast:
                self.event_bus.publish("annotation", delta_payload)
            return self.annotations.snapshot(key_str) if need_snapshot else {}

        snap: dict[str, Any] = {}
        if need_snapshot or should_broadcast or (wants_overlay and targets_active):
            snap = self.annotations.snapshot(key_str)
        if wants_overlay and self.overlay is not None:
            overlay_snap = snap if targets_active else self.annotations.snapshot()
            self.overlay.push_snapshot(overlay_snap)
        if should_broadcast:
            self.event_bus.publish("annotation", snap)
        # Invalidate live preview quickly after destructive ink ops so strokes baked into the
        # captured host overlay screenshot disappear immediately without waiting for watcher poll.
        if (
            op in ("undo", "erase", "clear_slide", "clear_all", "clear_client")
            and self.preview_cache is not None
            and self.preview_cache.enabled
        ):
            self.preview_cache.invalidate(urgent=True)
            self.notify_state_changed(invalidate_preview=True, delay_preview_s=0.065)
        return snap

    def get_annotations_snapshot(self, slide_key: str | None = None) -> dict[str, Any]:
        return self.annotations.snapshot(slide_key)

    def get_slide_review_data(self, slide_num: int | None = None) -> dict[str, Any]:
        """Return slide thumbnail, title, and recorded/live ink drawings for Stage review."""
        pres = self.presentation
        target_slide = max(1, int(slide_num or (pres.current_slide if pres is not None else 1) or 1))
        deck = pres.deck if pres is not None else None
        thumb: bytes | None = None
        title = ""
        total_slides = int(pres.total_slides or 0) if pres is not None else 0
        if deck is not None:
            total_slides = max(total_slides, int(deck.total_slides or 0))
            if 1 <= target_slide <= deck.total_slides:
                raw_thumb = deck.get_thumbnail_bytes(target_slide)
                if raw_thumb:
                    thumb = bytes(raw_thumb)
                slides_meta = getattr(deck, "slides", None) or ()
                if target_slide - 1 < len(slides_meta):
                    title = str(getattr(slides_meta[target_slide - 1], "title", "") or "")
        deck_id = int(deck.deck_id) if deck is not None else 0
        live_strokes, ann_count = self.annotations.strokes_for_slide(
            target_slide, preferred_deck_id=deck_id
        )
        strokes = live_strokes if live_strokes else self.rehearsal.get_slide_strokes(target_slide)
        annotated_slides = max(ann_count, self.rehearsal.annotated_slide_count())
        return {
            "slide": target_slide,
            "total_slides": total_slides,
            "title": title,
            "thumbnail": thumb,
            "strokes": strokes,
            "annotated_slides": annotated_slides,
        }

    def _current_total_slides(self) -> int | None:
        return self.presentation.total_slides if self.presentation is not None else None

    def get_rehearsal_snapshot(self) -> dict[str, Any]:
        snap = self.rehearsal.snapshot(total_slides=self._current_total_slides())
        if snap.get("overtime") and not self._overtime_emitted:
            self._overtime_emitted = True
            self.webhooks.emit(
                "on_rehearsal_overtime",
                {
                    "elapsed_s": float(snap.get("elapsed_s") or 0.0),
                    "target_minutes": snap.get("target_minutes"),
                    "slide": self.presentation.current_slide if self.presentation is not None else 1,
                },
            )
        return snap

    def export_rehearsal_csv(self) -> str:
        return self.rehearsal.export_csv(total_slides=self._current_total_slides())

    def control_rehearsal(
        self,
        action: str,
        *,
        target_minutes: float | None = None,
        has_target: bool = False,
        slide_warn_seconds: float | None = None,
        has_slide_warn: bool = False,
        wrap_up_seconds: float | None = None,
        freeze_during_qa: bool | None = None,
        qa_frozen: bool | None = None,
    ) -> dict[str, Any]:
        act = action.strip().lower()
        cur_slide = self.presentation.current_slide if self.presentation is not None else 1
        if act == "start":
            self._overtime_emitted = False
            self.rehearsal.start(
                target_minutes=target_minutes if has_target else None,
                current_slide=cur_slide,
            )
        elif act == "pause":
            self.rehearsal.pause()
        elif act == "resume":
            self.rehearsal.resume()
        elif act == "stop":
            self.rehearsal.stop()
        elif act == "disable":
            self.rehearsal.set_enabled(False)
        elif act == "enable":
            self.rehearsal.set_enabled(True)
        elif act == "reset":
            self._overtime_emitted = False
            self.rehearsal.reset(current_slide=cur_slide, restart=False)
        elif act == "configure":
            if has_target:
                self.rehearsal.set_target_minutes(target_minutes)
            if has_slide_warn:
                self.rehearsal.set_slide_warn_seconds(slide_warn_seconds)
            if wrap_up_seconds is not None:
                self.rehearsal.set_wrap_up_seconds(wrap_up_seconds)
            if freeze_during_qa is not None:
                self.rehearsal.set_freeze_during_qa(freeze_during_qa)
            if qa_frozen is not None:
                self.rehearsal.set_qa_frozen(qa_frozen)
        elif act == "qa_freeze":
            self.rehearsal.set_qa_frozen(bool(qa_frozen) if qa_frozen is not None else True)
        else:
            raise ValueError(f"Unsupported rehearsal action: {action!r}")
        snap = self.get_rehearsal_snapshot()
        self.config.rehearsal_mode = bool(snap.get("enabled", False))
        self.config.target_minutes = snap.get("target_minutes")
        self.event_bus.publish("rehearsal", snap)
        return snap

    def get_qa_snapshot(
        self,
        *,
        client_id: str = "",
        include_client_ids: bool = False,
        include_pending: bool = False,
        sort: str = "votes",
        tag: str = "",
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.qa.snapshot(
            client_id=client_id,
            include_client_ids=include_client_ids,
            include_pending=include_pending,
            sort=sort,
            tag=tag,
            is_admin=is_admin,
        )

    def set_qa_enabled(self, enabled: bool) -> dict[str, Any]:
        self.qa.set_enabled(enabled)
        self.config.qa_enabled = bool(enabled)
        snap = self.qa.snapshot()
        self.event_bus.publish("qa", snap)
        self.notify_state_changed(invalidate_preview=False)
        return self.qa.snapshot(include_client_ids=True, include_pending=True, is_admin=True)

    def set_qa_moderation(self, required: bool) -> dict[str, Any]:
        self.qa.set_moderation_required(required)
        self.config.qa_moderation = bool(required)
        snap = self.qa.snapshot()
        self.event_bus.publish("qa", snap)
        return self.qa.snapshot(include_client_ids=True, include_pending=True, is_admin=True)

    def set_qa_anonymous_to_moderators(self, anonymous: bool) -> dict[str, Any]:
        self.qa.set_anonymous_to_moderators(anonymous)
        self.event_bus.publish("qa", self.qa.snapshot())
        return self.qa.snapshot(include_client_ids=True, include_pending=True, is_admin=True)

    def submit_qa_question(
        self,
        text: str,
        *,
        client_id: str,
        author: str = "",
        auto_approve: bool = False,
        role: str = "viewer",
        tags: list[str] | tuple[str, ...] = (),
        slide_num: int | None = None,
    ) -> dict[str, Any]:
        cur_slide = slide_num
        if cur_slide is None and self.presentation is not None and self._mode_snapshot.presentation_hud:
            cur_slide = self.presentation.current_slide
        item = self.qa.submit(
            text,
            client_id=client_id,
            author=author,
            auto_approve=auto_approve,
            role=role,
            tags=tags,
            slide_num=cur_slide,
        )
        if item.get("status") == "approved":
            self.webhooks.emit(
                "on_qa_approved",
                {
                    "id": item.get("id", ""),
                    "text": item.get("text", ""),
                    "author": item.get("author", ""),
                    "slide": item.get("slide_num"),
                },
            )
        self.event_bus.publish("qa", self.qa.snapshot())
        return item

    def upvote_qa_question(self, question_id: str, *, client_id: str) -> dict[str, Any]:
        item = self.qa.upvote(question_id, client_id=client_id)
        self.event_bus.publish("qa", self.qa.snapshot())
        return item

    def delete_own_qa_question(self, question_id: str, *, client_id: str) -> dict[str, Any]:
        removed = self.qa.delete_own(question_id, client_id=client_id)
        self.event_bus.publish("qa", self.qa.snapshot())
        return removed

    def moderate_qa_question(
        self,
        question_id: str,
        *,
        action: str,
        jump_slide: bool = False,
        client_ip: str = "unknown",
        user_agent: str = "",
        is_admin: bool = True,
    ) -> dict[str, Any]:
        updated = self.qa.moderate(question_id, action=action)
        self.moderation_log.record(
            f"qa_{action.strip().lower()}",
            actor_ip=client_ip,
            detail=f"question_id={question_id}",
        )
        if action.strip().lower() == "approve" and updated is not None:
            self.webhooks.emit(
                "on_qa_approved",
                {
                    "id": updated.get("id", question_id),
                    "text": updated.get("text", ""),
                    "author": updated.get("author", ""),
                    "slide": updated.get("slide_num"),
                },
            )
        if (
            jump_slide
            and updated is not None
            and isinstance(updated.get("slide_num"), int)
            and updated["slide_num"] >= 1
        ):
            self.jump_to_slide(int(updated["slide_num"]), client_ip=client_ip, user_agent=user_agent)
        snap = self.qa.snapshot(include_client_ids=is_admin, include_pending=True, is_admin=is_admin)
        self.event_bus.publish("qa", self.qa.snapshot())
        return snap

    def merge_qa_questions(
        self, source_id: str, target_id: str, *, is_admin: bool = True
    ) -> dict[str, Any]:
        self.qa.merge(source_id, target_id)
        self.moderation_log.record("qa_merge", detail=f"{source_id} -> {target_id}")
        snap = self.qa.snapshot(include_client_ids=is_admin, include_pending=True, is_admin=is_admin)
        self.event_bus.publish("qa", self.qa.snapshot())
        return snap

    def purge_session_data(self, reason: str = "manual") -> dict[str, int]:
        """Wipe Q&A items, ink annotations, and logs according to retention/zero-trace policy."""
        qa_removed = self.qa.clear(answered_only=False)
        strokes_removed = sum(self.annotations.stroke_counts_by_client().values())
        self.annotations.clear_all()
        logs_removed = self.log_buffer.count
        self.log_buffer.clear()
        self.moderation_log.clear()
        if self.overlay is not None and self.overlay.can_render:
            self.overlay.push_snapshot(self.annotations.snapshot())
        if not self._stop_event.is_set():
            self.event_bus.publish("qa", self.qa.snapshot())
            self.event_bus.publish(
                "annotation",
                {
                    "type": "clear",
                    "slide_key": self.annotations.active_slide_key,
                    "all": True,
                },
            )
            self.notify_state_changed(invalidate_preview=False)
        logger.info(
            "Purged session data (%s): qa=%d, strokes=%d, logs=%d",
            reason,
            qa_removed,
            strokes_removed,
            logs_removed,
        )
        return {
            "qa": qa_removed,
            "strokes": strokes_removed,
            "logs": logs_removed,
        }

    def update_retention_policy(
        self,
        *,
        purge_on_exit: bool | None = None,
    ) -> dict[str, Any]:
        status = self.retention.update_policy(
            purge_on_exit=purge_on_exit,
        )
        self.notify_state_changed(invalidate_preview=False)
        return status

    def clear_qa_questions(self, *, answered_only: bool = False) -> dict[str, Any]:
        removed = self.qa.clear(answered_only=answered_only)
        snap = self.qa.snapshot(include_client_ids=True, include_pending=True, is_admin=True)
        self.event_bus.publish("qa", self.qa.snapshot())
        return {"removed": removed, "qa": snap}

    def send_reaction(self, kind: str, *, client_ip: str, cookie_header: str = "") -> dict[str, Any]:
        role = self.get_client_role(client_ip, cookie_header)
        snap = self.reactions.send(kind, client_id=client_ip, role=role)
        self.event_bus.publish("reactions", snap)
        return snap

    def set_reactions_enabled(self, enabled: bool) -> dict[str, Any]:
        self.reactions.set_enabled(enabled)
        snap = self.reactions.snapshot()
        self.event_bus.publish("reactions", snap)
        self.notify_state_changed(invalidate_preview=False)
        return snap

    def set_remote_audio_enabled(self, enabled: bool) -> dict[str, Any]:
        self.audio_streamer.set_enabled(enabled)
        status = self.audio_streamer.status_dict()
        self.notify_state_changed(invalidate_preview=False)
        return status

    def get_host_audio_status(self, *, force: bool = False) -> dict[str, Any]:
        status = self.audio_controller.get_status(force=force)
        stream = self.audio_streamer.status_dict()
        status["stream_enabled"] = bool(stream.get("enabled", False))
        status["stream_available"] = bool(stream.get("available", False))
        return status

    def _schedule_audio_status_publish(self) -> None:
        if self._stop_event.is_set() or self.event_bus.subscriber_count == 0:
            return

        def _publish() -> None:
            if self._stop_event.is_set():
                return
            with contextlib.suppress(Exception):
                status = self.get_host_audio_status(force=True)
                if status.get("supported"):
                    self.event_bus.publish("media_audio", status)

        timer = threading.Timer(0.12, _publish)
        timer.daemon = True
        timer.start()

    def set_host_audio_volume(
        self, *, volume: int | None = None, muted: bool | None = None
    ) -> dict[str, Any]:
        status = self.audio_controller.set_volume(volume=volume, muted=muted)
        stream = self.audio_streamer.status_dict()
        status["stream_enabled"] = bool(stream.get("enabled", False))
        status["stream_available"] = bool(stream.get("available", False))
        self.event_bus.publish("media_audio", status)
        return status

    def set_stage_handoff_enabled(self, enabled: bool) -> dict[str, Any]:
        self.stage_handoff.set_enabled(enabled)
        snap = self.stage_handoff.snapshot()
        self.notify_state_changed(invalidate_preview=False)
        return snap

    def stage_handoff_blocker(self, client_ip: str, cookie_header: str = "") -> str | None:
        is_adm = self.is_admin_request(client_ip, cookie_header)
        return self.stage_handoff.blocking_holder_name(client_ip, is_admin=is_adm)

    def request_stage_control(self, client_ip: str, *, note: str = "") -> dict[str, Any]:
        if is_local_host_ip(client_ip):
            raise ValueError(
                "Host machine cannot join the stage handoff queue; handoff is between remote clients."
            )
        name = self.get_client_display_name(client_ip)
        snap = self.stage_handoff.request_control(client_ip, name, note=note)
        self.notify_state_changed(invalidate_preview=False)
        return snap

    def cancel_stage_request(self, client_ip: str) -> dict[str, Any]:
        snap = self.stage_handoff.cancel_request(client_ip)
        self.notify_state_changed(invalidate_preview=False)
        return snap

    def pass_stage_control(
        self, from_ip: str, target_ip: str, *, is_admin: bool = False
    ) -> dict[str, Any]:
        if is_local_host_ip(target_ip):
            raise ValueError(
                "Cannot pass stage control to the host machine; select a remote client instead."
            )
        target_name = self.get_client_display_name(target_ip)
        snap = self.stage_handoff.pass_control(
            from_ip, target_ip, target_name=target_name, is_admin=is_admin
        )
        # Ensure co-presenter laptops/decks receive a full state sync immediately.
        self.notify_state_changed(invalidate_preview=True, delay_preview_s=0.05)
        return snap

    def set_next_speaker(self, target_ip: str, *, target_name: str = "") -> dict[str, Any]:
        if target_ip and is_local_host_ip(target_ip):
            raise ValueError("Host machine cannot be queued as Next Speaker.")
        resolved_name = target_name or (self.get_client_display_name(target_ip) if target_ip else "")
        snap = self.stage_handoff.set_next_speaker(target_ip, target_name=resolved_name)
        self.notify_state_changed(invalidate_preview=False)
        return snap

    def set_mdns_responder(self, responder: Any | None, *, scheme: str = "http", port: int = 0) -> None:
        self._mdns_responder = responder
        if responder is not None:

            def _on_rename(new_hostname: str) -> None:
                p = port or responder.port
                self.mdns_url = f"{scheme}://{new_hostname}:{p}/{self.config.token}/"
                self.notify_state_changed(invalidate_preview=False)

            responder.set_hostname_callback(_on_rename)

    def get_mdns_status(self) -> dict[str, Any]:
        resp = self._mdns_responder
        if resp is not None:
            return dict(resp.status_dict())
        return {
            "active": False,
            "hostname": f"{self.config.mdns_name}.local",
            "requested_name": f"{self.config.mdns_name}.local",
            "conflict_count": 0,
            "ipv4": "",
            "port": self.config.port,
        }

    def toggle_mdns(self, enabled: bool) -> dict[str, Any]:
        resp = self._mdns_responder
        self.config.enable_mdns = bool(enabled)
        if resp is not None:
            if enabled:
                if resp.start():
                    scheme = "https" if resp.is_tls else "http"
                    self.mdns_url = f"{scheme}://{resp.hostname}:{resp.port}/{self.config.token}/"
            else:
                resp.stop()
                self.mdns_url = ""
        elif not enabled:
            self.mdns_url = ""
        self.notify_state_changed(invalidate_preview=False)
        return self.get_mdns_status()

    def get_telemetry_snapshot(self, *, include_client_ips: bool = True) -> dict[str, Any]:
        return self.telemetry.snapshot(
            queue_metrics=self.presence.queue_metrics(),
            include_client_ips=include_client_ips,
        )

    def set_privacy_guardrails(
        self, *, mute_audio: bool | None = None, dnd: bool | None = None
    ) -> dict[str, Any]:
        res = self.privacy_guard.set_guardrails(mute_audio=mute_audio, dnd=dnd)
        self.notify_state_changed(invalidate_preview=False)
        return res

    def get_presentation_snapshot(
        self,
        *,
        force_window_refresh: bool = False,
        client_ip: str = "",
        include_notes: bool = True,
    ) -> dict[str, Any]:
        snap = self._mode_snapshot
        # Read bus version BEFORE inspecting state so a stale snapshot never gets stamped with a newer seq.
        bus_version = self.event_bus.version
        window = (
            self.get_presentation_window(force_refresh=force_window_refresh)
            if snap.presentation_hud
            else self.window_inspector.get_active_window(force_refresh=force_window_refresh)
        )
        if snap.presentation_hud and self.presentation is not None:
            if force_window_refresh or not self.presentation.is_in_advance_grace():
                self.presentation.sync_from_window(window)
            payload = self.presentation.to_public_dict(
                window=window,
                preview_available=bool(self.preview_cache and self.preview_cache.enabled),
                always_preview=snap.pointer_mode,
                prefer_live_preview=self.watcher.should_prefer_live_preview(window),
                include_notes=include_notes,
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
        payload["pointer_mode"] = snap.pointer_mode
        payload["clipboard_enabled"] = self.clipboard_enabled
        payload["protocol_version"] = PROTOCOL_VERSION
        payload["seq"] = bus_version
        payload["epoch"] = self.boot_epoch
        payload["state_version"] = bus_version
        payload["preview_version"] = self.preview_cache.version if self.preview_cache else 0
        payload["selected_monitor"] = self.selected_monitor
        payload["overlay_status"] = (
            self.overlay.status_dict()
            if self.overlay is not None
            else {"enabled": False, "active": False, "backend": "disabled", "failed": False}
        )
        payload["annotation_slide_key"] = self.annotations.active_slide_key
        payload["rehearsal"] = self.get_rehearsal_snapshot()
        qa_snap = self.qa.snapshot()
        payload["qa_summary"] = {
            "enabled": qa_snap["enabled"],
            "moderation_required": qa_snap["moderation_required"],
            "anonymous_to_moderators": qa_snap["anonymous_to_moderators"],
            "open_count": qa_snap["open_count"],
            "pending_count": qa_snap["pending_count"],
            "starred_count": qa_snap["starred_count"],
        }
        payload["reactions"] = self.reactions.snapshot()
        sh_snap = self.stage_handoff.snapshot()
        _ws_c, _ws_ips, live_ips, _left = self.presence.snapshot()
        remote_live = [ip for ip in live_ips if not is_local_host_ip(ip)]
        sh_snap["peer_count"] = len(remote_live)
        payload["stage_handoff"] = sh_snap
        payload["remote_audio"] = self.audio_streamer.status_dict()
        payload["media_playing"] = self.get_media_playing()
        payload["client_paint_enabled"] = self.client_paint_enabled
        payload["lock_ip"] = bool(self.config.lock_ip)
        payload["single_client_mode"] = bool(self.config.lock_ip)
        if client_ip:
            payload["client_ip"] = client_ip
            payload["client_name"] = self.get_client_display_name(client_ip)
            payload["client_role"] = self.get_client_role(client_ip)
        payload["pending_transfer"] = self.get_pending_transfer_public(client_ip=client_ip)
        return payload

    def set_firewall_status(
        self,
        *,
        state: str,
        opened: bool,
        failed: bool,
        manager: str = "",
        port: int = 0,
        reason: str = "",
        command: str = "",
        message: str = "",
    ) -> None:
        self.firewall_status = {
            "state": state,
            "opened": bool(opened),
            "failed": bool(failed),
            "manager": str(manager or ""),
            "port": int(port or 0),
            "reason": str(reason or ""),
            "command": str(command or ""),
            "message": str(message or ""),
        }

    def get_admin_snapshot(self, *, caller_ip: str = "") -> dict[str, Any]:
        window = (
            self.get_presentation_window()
            if self._mode_snapshot.presentation_hud
            else self.window_inspector.get_active_window()
        )
        now = time.monotonic()
        (
            banned_snapshot,
            muted_snapshot,
            unmuted_snapshot,
            all_muted,
            policy,
            lock_ip_enabled,
            locked_ip,
        ) = self.access.snapshot_moderation()
        viewer_snapshot, auto_viewer, max_clients = self.access.snapshot_viewer_settings()
        (
            moderator_snapshot,
            _viewer_dup,
            mute_rem_map,
            ban_rem_map,
            mod_delegated,
        ) = self.access.snapshot_role_and_timers()
        stroke_counts = self.annotations.stroke_counts_by_client()
        paint_blocked_snapshot = self.access.snapshot_paint_blocked()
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
            entry["paint_strokes"] = stroke_counts.get(c_ip, 0)
            entry["paint_blocked"] = c_ip in paint_blocked_snapshot
            entry["mute_remaining_s"] = mute_rem_map.get(c_ip, 0)
            entry["ban_remaining_s"] = ban_rem_map.get(c_ip, 0)
            if is_local_host_ip(c_ip):
                entry["role"] = "host"
            elif self.config.admin_mode == "first" and current_admin_ip and c_ip == current_admin_ip:
                entry["role"] = "admin"
            elif c_ip in moderator_snapshot:
                entry["role"] = "moderator"
            elif c_ip in viewer_snapshot:
                entry["role"] = "viewer"
            else:
                entry["role"] = "presenter"
            if entry["role"] in ("presenter", "viewer", "moderator"):
                entry["muted"] = (
                    (entry["role"] in ("viewer", "moderator"))
                    or (c_ip in muted_snapshot)
                    or (all_muted and c_ip not in unmuted_snapshot)
                )
            elif entry["role"] == "admin":
                entry["muted"] = c_ip in muted_snapshot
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
        muted_count = sum(1 for entry in clients if entry["muted"] and entry["role"] != "host")
        remote_client_count = sum(1 for entry in clients if entry["role"] != "host")
        online_client_count = sum(1 for entry in clients if entry["online"] and entry["role"] != "host")
        trusted_devices = self.trust_store.list_devices() if self.trust_store is not None else []
        base_invite = self.invite_url.rstrip("/") if self.invite_url else ""
        role_codes = self.get_role_invite_codes()
        role_links = (
            {
                "admin": f"{base_invite}/join/{role_codes['admin']}"
                if "admin" in role_codes
                else f"{base_invite}/admin",
                "presenter": f"{base_invite}/join/{role_codes['presenter']}",
                "moderator": f"{base_invite}/join/{role_codes['moderator']}",
                "viewer": f"{base_invite}/join/{role_codes['viewer']}",
            }
            if base_invite
            else {}
        )
        snap = self._mode_snapshot
        payload: dict[str, Any] = {
            "version": __version__,
            "commit": __commit__,
            "version_full": format_version(),
            "platform": sys.platform,
            "invite_url": self.invite_url,
            "role_links": role_links,
            "mdns_url": self.mdns_url,
            "tls_sha256": self.tls_sha256,
            "tls_cert": dict(self.tls_cert_info) if self.tls_cert_info else None,
            "media_playing": self.get_media_playing(),
            "mode": snap.mode,
            "title": snap.title,
            "auto_title_mode": self.config.auto_title_mode,
            "available_modes": list(MODES.keys()),
            "backend": self.backend.name,
            "admin_mode": self.config.admin_mode,
            "admin_ip": current_admin_ip,
            "admin_claimed": bool(current_admin_ip),
            "admin_offline_s": self.access.admin_offline_seconds(),
            "admin_sessions": admin_sessions,
            "lock_ip": lock_ip_enabled,
            "single_client_mode": lock_ip_enabled,
            "authorized_ip": locked_ip,
            "clients_muted": all_muted,
            "join_policy": policy,
            "auto_viewer_on_connect": auto_viewer,
            "max_clients": max_clients,
            "moderator_can_moderate_clients": mod_delegated,
            "client_paint_enabled": self.client_paint_enabled,
            "preview_quality": self.get_preview_quality_state(),
            "host_health": self._sample_host_health(),
            "clipboard_enabled": self.clipboard_enabled,
            "reactions_enabled": self.reactions.enabled,
            "stage_handoff_enabled": self.stage_handoff.enabled,
            "remote_audio": self.audio_streamer.status_dict(),
            "mdns": self.get_mdns_status(),
            "privacy_guard": self.privacy_guard.status_dict(),
            "stage_handoff": self.stage_handoff.snapshot(),
            "telemetry": self.get_telemetry_snapshot(),
            "security": {
                "pin": self.join_security.pin_status(),
                "token_rotation": self.join_security.token_status(),
                "invites": self.join_security.list_invites(),
            },
            "retention": self.retention.status_dict(),
            "trust_store_enabled": self.trust_store is not None,
            "trusted_devices": trusted_devices,
            "trusted_count": len(trusted_devices),
            "invite_available": True,
            "uptime_s": round(max(0.0, time.monotonic() - self._started_monotonic), 1),
            "sse_subscribers": self.event_bus.subscriber_count,
            "ws_clients": ws_count,
            "remote_client_count": remote_client_count,
            "online_client_count": online_client_count,
            "banned_count": len(banned_snapshot),
            "muted_count": muted_count,
            "pending_transfer": pending_transfer,
            "transfer_outcome": recent_outcome,
            "log_count": self.log_buffer.count,
            "window_source": self.window_inspector.detect_source_name(),
            "window": window.to_public_dict(),
            "clients": clients,
        }
        if snap.presentation_hud and self.presentation is not None:
            payload["presentation"] = self.presentation.admin_summary(
                preview_version=self.preview_cache.version if self.preview_cache else 0,
                window=window,
            )
        if self.overlay is not None:
            payload["overlay"] = self.overlay.status_dict()
        payload["firewall"] = dict(self.firewall_status)
        payload["rehearsal"] = self.get_rehearsal_snapshot()
        payload["qa"] = self.get_qa_snapshot(
            include_client_ids=True, include_pending=True, is_admin=True
        )
        mod_events = self.moderation_log.snapshot()
        payload["moderation_count"] = len(mod_events)
        payload["moderation_events"] = list(reversed(mod_events))[:200]
        payload["selected_monitor"] = self.selected_monitor
        payload["monitors"] = self.list_monitors()
        if caller_ip:
            payload["client_ip"] = caller_ip
        return payload
