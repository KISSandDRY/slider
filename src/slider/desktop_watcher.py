"""Background desktop window watcher, adaptive pointer preview stream, and slide visual sync."""

from __future__ import annotations

from collections.abc import Callable
import logging
import sys
import threading
import time
from typing import TYPE_CHECKING, Any

from .events import EventBus
from .presence import PresenceHub
from .presentation import PresentationState
from .preview import (
    PREVIEW_TIERS,
    PreviewCache,
    PreviewFrame,
    RemoteTileStreamEncoder,
    resize_rgb_for_max_width,
)
from .window_info import WindowInfo, WindowInspector

if TYPE_CHECKING:
    from .state import _ModeSnapshot
    from .telemetry import TelemetryTracker

logger = logging.getLogger(__name__)

POINTER_BOOST_WINDOW_S = 2.5
POINTER_STREAM_INTERVAL_S = 0.045  # ~22 FPS active remote streaming
POINTER_IDLE_STREAM_INTERVAL_S = 0.10  # 10 Hz lightweight background diff while watching remote
POINTER_SSE_FALLBACK_INTERVAL_S = 0.11  # ~9 FPS SSE-only remote fallback when WS unavailable
POINTER_REFINE_DELAY_S = 0.35  # High-clarity JPEG refinement after touch motion settles


def _window_fingerprint(win: WindowInfo) -> tuple[str, str, int | None, int | None]:
    return (win.app_id, win.title, win.parsed_slide, win.parsed_total)


class DesktopWatcher:
    """Zero-idle desktop watcher, adaptive pointer preview broadcaster, and visual slide resync."""

    def __init__(
        self,
        *,
        get_mode_snapshot: Callable[[], _ModeSnapshot],
        is_preview_enabled: Callable[[], bool],
        window_inspector: WindowInspector,
        get_presentation: Callable[[], PresentationState | None],
        get_preview_cache: Callable[[], PreviewCache | None],
        event_bus: EventBus,
        presence: PresenceHub,
        get_stop_event: Callable[[], threading.Event],
        get_admin_ip: Callable[[], str | None],
        get_clients_muted: Callable[[], bool],
        get_has_muted_clients: Callable[[], bool] | None = None,
        get_pending_transfer: Callable[[], dict[str, Any] | None],
        on_slide_observed: Callable[[int, int, str, bool], None] | None = None,
        telemetry: TelemetryTracker | None = None,
        get_preview_params: Callable[..., tuple[int, float]] | None = None,
        get_tier_preview_params: Callable[..., tuple[int, int]] | None = None,
        get_media_playing: Callable[[], bool] | None = None,
        get_target_monitor: Callable[[], str] | None = None,
        get_allow_unfocused_presentation: Callable[[], bool] | None = None,
        get_host_audio_status: Callable[..., dict[str, Any]] | None = None,
        on_presentation_window: Callable[[WindowInfo], None] | None = None,
        has_active_annotations: Callable[[], bool] | None = None,
    ) -> None:
        self._get_mode_snapshot = get_mode_snapshot
        self._is_preview_enabled = is_preview_enabled
        self._window_inspector = window_inspector
        self._get_presentation = get_presentation
        self._get_preview_cache = get_preview_cache
        self._event_bus = event_bus
        self._presence = presence
        self._get_stop_event = get_stop_event
        self._get_admin_ip = get_admin_ip
        self._get_clients_muted = get_clients_muted
        self._get_has_muted_clients = get_has_muted_clients or get_clients_muted
        self._get_pending_transfer = get_pending_transfer
        self._on_slide_observed = on_slide_observed
        self._telemetry = telemetry
        self._get_preview_params = get_preview_params
        self._get_tier_preview_params = get_tier_preview_params
        self._get_media_playing = get_media_playing
        self._get_target_monitor = get_target_monitor
        self._get_allow_unfocused_presentation = get_allow_unfocused_presentation
        self._get_host_audio_status = get_host_audio_status
        self._on_presentation_window = on_presentation_window
        self._has_active_annotations = has_active_annotations

        self._timer_lock = threading.Lock()
        self._watcher_lock = threading.Lock()
        self._preview_timer: threading.Timer | None = None
        self._mode_wake_event = threading.Event()
        self._pointer_activity_event = threading.Event()
        self._watcher_started = False
        self._stream_started = False
        self._last_pointer_activity = 0.0
        self._last_visual_change = 0.0
        self._last_sse_stream_push = 0.0
        self._last_win_fp: tuple[str, str, int | None, int | None] | None = None
        self._last_watcher_grid: tuple[float, ...] | None = None
        self._last_audio_fp: tuple[Any, ...] | None = None
        self._last_audio_poll_at = 0.0
        self._tile_encoder = RemoteTileStreamEncoder()
        self._tier_encoders: dict[str, RemoteTileStreamEncoder] = {
            "med": self._tile_encoder,
        }

    @property
    def _presentation(self) -> PresentationState | None:
        return self._get_presentation()

    @property
    def _preview_cache(self) -> PreviewCache | None:
        return self._get_preview_cache()

    @property
    def _stop_event(self) -> threading.Event:
        return self._get_stop_event()

    @staticmethod
    def is_powerpoint_com_window(win: WindowInfo) -> bool:
        return sys.platform == "win32" and win.icon_key == "powerpoint"

    def _inspect_window(self, *, force_refresh: bool = False) -> WindowInfo:
        snap = self._get_mode_snapshot()
        if snap.presentation_hud:
            mon = self._get_target_monitor() if self._get_target_monitor is not None else "auto"
            allow_unfocused = (
                bool(self._get_allow_unfocused_presentation())
                if self._get_allow_unfocused_presentation is not None
                else True
            )
            find_fn = getattr(self._window_inspector, "find_presentation_window", None)
            if callable(find_fn):
                found = find_fn(
                    target_monitor=mon,
                    force_refresh=force_refresh,
                    allow_unfocused=allow_unfocused,
                )
                if isinstance(found, WindowInfo):
                    if self._on_presentation_window is not None:
                        self._on_presentation_window(found)
                    return found
        active = self._window_inspector.get_active_window(force_refresh=force_refresh)
        if snap.presentation_hud and self._on_presentation_window is not None:
            self._on_presentation_window(active)
        return active

    def wants_desktop_watcher(self) -> bool:
        snap = self._get_mode_snapshot()
        return bool(
            snap.presentation_hud
            or snap.mode == "media"
            or (snap.pointer_mode and self._is_preview_enabled())
        )

    def can_visual_sync(
        self,
        win: WindowInfo,
        *,
        require_match: bool = True,
        allow_blacked: bool = False,
    ) -> bool:
        """Return True when *win* supports visual NCC slide matching against the active deck."""
        snap = self._get_mode_snapshot()
        if not snap.presentation_hud or self._presentation is None:
            return False
        if not allow_blacked and self._presentation.is_blacked:
            return False
        if win.parsed_slide is not None or self.is_powerpoint_com_window(win):
            return False
        return not (require_match and not self._presentation.matches_active_window(win))

    def should_prefer_live_preview(self, win: WindowInfo) -> bool:
        if self._get_mode_snapshot().pointer_mode:
            return True
        return bool(
            self._preview_cache is not None
            and self._preview_cache.enabled
            and self.can_visual_sync(win, require_match=False, allow_blacked=True)
            and self._presentation is not None
            and self._presentation.needs_visual_sync
        )

    def should_invalidate_preview(self, win: WindowInfo, *, use_deck_thumb: bool = False) -> bool:
        snap = self._get_mode_snapshot()
        if snap.pointer_mode:
            return True
        if snap.presentation_hud and self._presentation is not None:
            effective_deck = use_deck_thumb and not self.should_prefer_live_preview(win)
            return self._presentation.is_in_slideshow(win) and not effective_deck
        return False

    def reset_for_mode_switch(self) -> None:
        with self._timer_lock:
            if self._preview_timer is not None:
                self._preview_timer.cancel()
                self._preview_timer = None
        with self._watcher_lock:
            self._last_win_fp = None
            self._last_watcher_grid = None
        self._tile_encoder.reset()
        for enc in self._tier_encoders.values():
            enc.reset()
        self._mode_wake_event.set()

    def ensure_started(self) -> None:
        """Start the lightweight desktop metadata watcher (and adaptive remote stream) when needed."""
        if not self.wants_desktop_watcher() or self._stop_event.is_set():
            return
        start_watcher = False
        start_stream = False
        snap = self._get_mode_snapshot()
        with self._timer_lock:
            if not self._watcher_started:
                self._watcher_started = True
                start_watcher = True
            if (
                snap.pointer_mode
                and self._preview_cache is not None
                and self._preview_cache.enabled
                and not self._stream_started
            ):
                self._stream_started = True
                start_stream = True
        self._mode_wake_event.set()
        if start_watcher:
            threading.Thread(target=self.watcher_loop, name="slider-watcher", daemon=True).start()
        if start_stream:
            threading.Thread(
                target=self._pointer_stream_loop, name="slider-preview-stream", daemon=True
            ).start()

    def record_pointer_activity(self) -> None:
        if (
            self._stop_event.is_set()
            or not self._get_mode_snapshot().pointer_mode
            or self._preview_cache is None
            or not self._preview_cache.enabled
        ):
            return
        self._last_pointer_activity = time.monotonic()
        self._pointer_activity_event.set()

    def notify_pointer_preview(self) -> None:
        if (
            self._get_mode_snapshot().pointer_mode
            and self._preview_cache
            and self._preview_cache.enabled
        ):
            self._last_pointer_activity = time.monotonic()
            self._pointer_activity_event.set()
            if not self._presence.has_ws_clients():
                self.notify_state_changed(invalidate_preview=True, delay_preview_s=0.16)

    def request_keyframe_pulse(self) -> None:
        """Wake the remote preview stream immediately after a client requests a keyframe."""
        self._last_pointer_activity = time.monotonic()
        self._pointer_activity_event.set()

    def reset_preview_stream(self) -> None:
        """Reset delta encoder and cached preview grids when switching remote/presentation modes."""
        self._tile_encoder.reset()
        for enc in self._tier_encoders.values():
            enc.reset()
        with self._watcher_lock:
            self._last_watcher_grid = None
        cache = self._preview_cache
        if cache is not None:
            cache.invalidate(urgent=True)
        self._pointer_activity_event.set()

    def _get_tier_encoder(self, tier: str) -> RemoteTileStreamEncoder:
        enc = self._tier_encoders.get(tier)
        if enc is None:
            enc = RemoteTileStreamEncoder()
            self._tier_encoders[tier] = enc
        return enc

    def _resolve_tier_q_width(
        self,
        tier: str,
        *,
        want_motion: bool,
        want_refine: bool = False,
        is_congested: bool = False,
    ) -> tuple[int, int]:
        if self._get_tier_preview_params is not None:
            return self._get_tier_preview_params(
                tier,
                congested=is_congested,
                motion=want_motion and not want_refine,
            )
        spec = PREVIEW_TIERS.get(tier, PREVIEW_TIERS["med"])
        max_w = int(spec["max_width"])
        if want_refine:
            return int(spec["quality"]), max_w
        if is_congested:
            return int(spec["congested_quality"]), max_w
        if want_motion:
            return int(spec["motion_quality"]), max_w
        return int(spec["quality"]), max_w

    def _broadcast_ws_tiers(
        self,
        frame: PreviewFrame,
        active_tiers: list[str],
        tier_params: dict[str, tuple[int, int, bool]],
        *,
        fast_resize: bool,
        force_keyframe: bool,
    ) -> bool:
        """Encode and fan out *frame* once per active preview quality tier."""
        for stale_t in list(self._tier_encoders.keys()):
            if stale_t != "med" and stale_t not in active_tiers:
                self._tier_encoders.pop(stale_t, None)

        sent_change = False
        for t_name in active_tiers:
            tq, tw, t_congested = tier_params[t_name]
            t_need_kf = force_keyframe or self._presence.needs_any_ws_keyframe(tier=t_name)
            t_frame = frame
            if frame.rgb_image is not None and frame.rgb_image.width > tw:
                scaled_rgb = resize_rgb_for_max_width(
                    frame.rgb_image, tw, fast_resize=t_congested or fast_resize
                )
                t_frame = PreviewFrame(
                    data=b"",
                    content_type=frame.content_type,
                    captured_at=frame.captured_at,
                    version=frame.version,
                    rgb_image=scaled_rgb,
                    tier=t_name,
                )
            enc = self._get_tier_encoder(t_name)
            enc_t0 = time.monotonic()
            encoded = enc.encode_frame(
                t_frame,
                tile_quality=tq,
                force_keyframe=force_keyframe,
                include_keyframe=t_need_kf,
            )
            enc_ms = (time.monotonic() - enc_t0) * 1000.0
            if encoded is not None:
                delta_pkt, kf_pkt = encoded
                if delta_pkt is None:
                    if self._telemetry is not None:
                        self._telemetry.record_encode(enc_ms, skipped=True)
                    continue
                sent_change = True
                if self._telemetry is not None:
                    self._telemetry.record_encode(
                        enc_ms,
                        is_keyframe=bool(kf_pkt and delta_pkt == kf_pkt),
                        packet_bytes=len(delta_pkt),
                    )
                self._presence.broadcast_ws_preview(
                    t_frame,
                    delta_packet=delta_pkt,
                    keyframe_packet=kf_pkt or None,
                    tier=t_name,
                )
            elif frame.data:
                sent_change = True
                if self._telemetry is not None:
                    self._telemetry.record_encode(enc_ms, is_keyframe=True, packet_bytes=len(frame.data))
                self._presence.broadcast_ws_preview(frame, tier=t_name)
        return sent_change

    def _push_remote_frame(
        self,
        win: WindowInfo,
        *,
        quality: int,
        scale: float,
        fast_resize: bool = True,
        force_keyframe: bool = False,
        want_motion: bool = False,
        want_refine: bool = False,
    ) -> bool:
        if self._preview_cache is None or not self._preview_cache.enabled:
            return False
        has_ws = self._presence.has_ws_clients()
        active_tiers = self._presence.active_ws_tiers() if has_ws else []
        if not active_tiers and has_ws:
            active_tiers = ["med"]

        tier_params: dict[str, tuple[int, int, bool]] = {}
        max_capture_w = 0
        for t_name in active_tiers:
            t_max_q, _t_drop = self._presence.ws_queue_pressure(tier=t_name)
            t_congested = t_max_q >= 2
            if t_congested and self._telemetry is not None:
                self._telemetry.record_backpressure()
            tq, tw = self._resolve_tier_q_width(
                t_name,
                want_motion=want_motion,
                want_refine=want_refine,
                is_congested=t_congested,
            )
            tier_params[t_name] = (tq, tw, t_congested)
            if tw > max_capture_w:
                max_capture_w = tw

        need_any_kf = force_keyframe or self._presence.needs_any_ws_keyframe()
        now_push = time.monotonic()
        sse_interval = 0.35 if has_ws else POINTER_SSE_FALLBACK_INTERVAL_S
        wants_sse_push = (now_push - self._last_sse_stream_push) >= sse_interval
        frame = self._preview_cache.capture_remote_rgb_frame(
            win,
            quality=quality,
            scale=scale,
            max_width=max_capture_w if max_capture_w > 0 else None,
            fast_resize=fast_resize,
            encode_jpeg_data=need_any_kf or wants_sse_push or not has_ws,
            blocking=False,
        )
        if frame is None:
            return False

        if has_ws and active_tiers:
            sent_change = self._broadcast_ws_tiers(
                frame,
                active_tiers,
                tier_params,
                fast_resize=fast_resize,
                force_keyframe=force_keyframe,
            )
        else:
            sent_change = bool(frame.data)

        if wants_sse_push and frame.data and (sent_change or force_keyframe):
            self._last_sse_stream_push = now_push
            self._event_bus.publish("preview", {"preview_version": frame.version})
        return sent_change

    def _resolve_remote_q_scale(
        self,
        *,
        want_motion: bool,
        want_refine: bool = False,
        is_congested: bool = False,
    ) -> tuple[int, float]:
        if self._get_preview_params is not None:
            return self._get_preview_params(
                congested=is_congested, motion=want_motion and not want_refine
            )
        if want_refine:
            return 80, 0.65
        if want_motion:
            return (50 if is_congested else 66), 0.65
        return (62 if is_congested else 76), 0.65

    def _pointer_stream_loop(self) -> None:
        try:
            needs_refine = False
            while not self._stop_event.is_set():
                in_remote = bool(
                    self._get_mode_snapshot().pointer_mode
                    and self._preview_cache is not None
                    and self._preview_cache.enabled
                )
                if not in_remote or not self._presence.has_listeners():
                    needs_refine = False
                    if self._pointer_activity_event.wait(timeout=0.5):
                        self._pointer_activity_event.clear()
                    continue

                now = time.monotonic()
                since_pointer = now - self._last_pointer_activity
                active_motion = since_pointer < POINTER_BOOST_WINDOW_S
                active_video = (now - self._last_visual_change) < POINTER_BOOST_WINDOW_S
                max_q, _dropped = self._presence.ws_queue_pressure()
                congested = max_q >= 2
                if congested and self._telemetry is not None:
                    self._telemetry.record_backpressure()

                if active_motion or active_video:
                    needs_refine = active_motion
                    t0 = time.monotonic()
                    win = self._window_inspector.get_active_window()
                    q, sc = self._resolve_remote_q_scale(want_motion=True, is_congested=congested)
                    if self._presence.has_ws_clients():
                        interval = 0.08 if congested else POINTER_STREAM_INTERVAL_S
                    else:
                        interval = POINTER_SSE_FALLBACK_INTERVAL_S
                    if self._push_remote_frame(
                        win,
                        quality=q,
                        scale=sc,
                        fast_resize=congested,
                        want_motion=True,
                    ):
                        self._last_visual_change = time.monotonic()
                    if self._stop_event.wait(max(0.016, interval - (time.monotonic() - t0))):
                        return
                    continue

                if needs_refine and since_pointer >= POINTER_REFINE_DELAY_S:
                    needs_refine = False
                    win = self._window_inspector.get_active_window()
                    q_ref, sc_ref = self._resolve_remote_q_scale(
                        want_motion=False, want_refine=True, is_congested=congested
                    )
                    self._push_remote_frame(
                        win,
                        quality=q_ref,
                        scale=sc_ref,
                        fast_resize=False,
                        force_keyframe=True,
                        want_refine=True,
                    )
                    continue

                # Idle background delta stream while any WS or SSE client watches remote desktop
                t0 = time.monotonic()
                win = self._window_inspector.get_active_window()
                q_idle, sc_idle = self._resolve_remote_q_scale(want_motion=False, is_congested=congested)
                if self._push_remote_frame(
                    win,
                    quality=q_idle,
                    scale=sc_idle,
                    fast_resize=congested,
                    want_motion=False,
                ):
                    self._last_visual_change = time.monotonic()
                idle_interval = (
                    POINTER_IDLE_STREAM_INTERVAL_S if self._presence.has_ws_clients() else 0.18
                )
                wait_s = max(0.04, idle_interval - (time.monotonic() - t0))
                if self._pointer_activity_event.wait(timeout=wait_s):
                    self._pointer_activity_event.clear()
        except Exception:
            logger.exception("Pointer preview stream loop crashed unexpectedly")
        finally:
            with self._timer_lock:
                self._stream_started = False

    def resync_slide_from_capture(self, win: WindowInfo) -> bool:
        ink_active = bool(self._has_active_annotations is not None and self._has_active_annotations())
        if (
            ink_active
            or self._presentation is None
            or self._preview_cache is None
            or not self._preview_cache.enabled
            or not self.can_visual_sync(win, allow_blacked=True)
        ):
            return False
        cap_started = time.monotonic()
        cap_gen = self._presentation.advance_gen
        in_slideshow = self._presentation.is_in_slideshow(win)
        deck_aspect = self._presentation.get_deck_aspect() if in_slideshow else None
        frame, _changed, new_grid, cap_sigs = self._preview_cache.store_if_changed_with_sigs(
            win, prev_grid=None, compute_sigs=True, content_aspect=deck_aspect
        )
        if new_grid is not None:
            with self._watcher_lock:
                self._last_watcher_grid = new_grid
        if frame is None or self._presentation.advance_gen != cap_gen:
            return False
        return (
            self._presentation.identify_slide_from_image(
                frame.data,
                frame.content_type,
                capture_sigs=cap_sigs,
                observed_started_at=cap_started,
                observed_at_gen=cap_gen,
                is_slideshow=in_slideshow,
            )
            is not None
        )

    def poll_host_visual_update(self, win: WindowInfo, *, now_presenting: bool) -> None:
        if self._preview_cache is None or not self._preview_cache.enabled:
            return
        is_remote = self._get_mode_snapshot().pointer_mode
        ink_active = bool(self._has_active_annotations is not None and self._has_active_annotations())
        can_sync = bool(
            now_presenting
            and not ink_active
            and self._presentation is not None
            and self.can_visual_sync(win, allow_blacked=True)
        )
        cap_started = time.monotonic()
        cap_gen = self._presentation.advance_gen if self._presentation is not None else 0
        with self._watcher_lock:
            prev_grid = self._last_watcher_grid
        deck_aspect = (
            self._presentation.get_deck_aspect()
            if (can_sync and self._presentation is not None)
            else None
        )
        frame, changed, new_grid, cap_sigs = self._preview_cache.store_if_changed_with_sigs(
            win,
            prev_grid=prev_grid,
            full_screen=is_remote,
            include_cursor=is_remote,
            skip_visual_dedup=is_remote,
            compute_sigs=can_sync,
            content_aspect=deck_aspect,
        )
        if new_grid is not None:
            with self._watcher_lock:
                self._last_watcher_grid = new_grid
        if frame is None:
            return
        if (
            not is_remote
            and self._presentation is not None
            and self._presentation.advance_gen != cap_gen
        ):
            # A newer Next/Prev/Jump occurred while this capture was in-flight; discard stale frame.
            return

        slide_changed = False
        sync_changed = False
        now_matched = False
        if can_sync and self._presentation is not None:
            now_matched = True
            if changed or self._presentation.needs_visual_sync:
                prev_slide = self._presentation.current_slide
                prev_needed = self._presentation.needs_visual_sync
                matched = self._presentation.identify_slide_from_image(
                    frame.data,
                    frame.content_type,
                    capture_sigs=cap_sigs,
                    observed_started_at=cap_started,
                    observed_at_gen=cap_gen,
                    is_slideshow=now_presenting,
                )
                if matched is not None:
                    slide_changed = matched != prev_slide
                    sync_changed = prev_needed
                elif (
                    changed
                    and not self._presentation.is_in_advance_grace()
                    and not self._presentation.is_media_active()
                    and not self._presentation.looks_like_current_slide(
                        frame.data,
                        frame.content_type,
                        capture_sigs=cap_sigs,
                        is_slideshow=now_presenting,
                    )
                ):
                    self._presentation.mark_visual_sync_needed()
                    sync_changed = not prev_needed

        if not (changed or slide_changed or sync_changed):
            return
        self._event_bus.publish("state", self.state_event_payload(win, frame.version))
        if self.should_invalidate_preview(win, use_deck_thumb=now_matched):
            self._event_bus.publish("preview", {"preview_version": frame.version})

    def _handle_unchanged_window_tick(self, win: WindowInfo) -> None:
        snap = self._get_mode_snapshot()
        now_presenting = False
        in_slideshow = False
        if self._presentation is not None and snap.presentation_hud:
            now_presenting = self._presentation.is_active_presentation(win)
            in_slideshow = self._presentation.is_in_slideshow(win)
            if now_presenting:
                self._presentation.sync_from_window(win)
            else:
                self._presentation.check_deck_reload_if_needed()
        wants_visual_poll = bool(
            self._preview_cache is not None
            and self._preview_cache.enabled
            and (
                (snap.pointer_mode and not self._presence.has_ws_clients())
                or (
                    snap.presentation_hud
                    and in_slideshow
                    and self._presentation is not None
                    and not self._presentation.is_blacked
                    and win.parsed_slide is None
                    and not (
                        self.is_powerpoint_com_window(win)
                        and self._presentation.matches_active_window(win)
                    )
                )
            )
        )
        if wants_visual_poll:
            self.poll_host_visual_update(win, now_presenting=in_slideshow)

    def _handle_changed_window_tick(self, win: WindowInfo) -> None:
        snap = self._get_mode_snapshot()
        now_matched = False
        if self._presentation is not None and snap.presentation_hud:
            now_presenting = self._presentation.is_active_presentation(win)
            if now_presenting or win.icon_key == "browser":
                self._presentation.sync_from_window(win)
            in_slideshow = self._presentation.is_in_slideshow(win)
            if in_slideshow:
                now_matched = self._presentation.matches_active_window(win)
                ink_active = bool(
                    self._has_active_annotations is not None and self._has_active_annotations()
                )
                if now_matched and not ink_active and self.can_visual_sync(win, allow_blacked=True):
                    self.resync_slide_from_capture(win)
            else:
                self._presentation.is_blacked = False
        self.notify_state_changed(
            invalidate_preview=self.should_invalidate_preview(win, use_deck_thumb=now_matched),
            delay_preview_s=0.0,
        )

    def watcher_loop(self) -> None:
        """Sleep with zero wakeups while idle; poll at 1.0s only when active UI clients watch."""
        while not self._stop_event.is_set():
            if not self.wants_desktop_watcher():
                self._mode_wake_event.clear()
                if self._stop_event.is_set():
                    return
                if not self.wants_desktop_watcher():
                    self._mode_wake_event.wait()
                continue
            if self._event_bus.subscriber_count == 0:
                self._event_bus.wait_for_subscribers()
                continue
            if self._stop_event.wait(1.0):
                return
            if not self.wants_desktop_watcher() or self._event_bus.subscriber_count == 0:
                continue

            snap = self._get_mode_snapshot()
            if snap.mode == "media":
                now_m = time.monotonic()
                if self._get_host_audio_status is not None and (now_m - self._last_audio_poll_at) >= 1.8:
                    self._last_audio_poll_at = now_m
                    try:
                        ast = self._get_host_audio_status(force=True)
                    except Exception:
                        ast = None
                    if isinstance(ast, dict) and ast.get("supported"):
                        afp = (
                            ast.get("volume"),
                            ast.get("muted"),
                            ast.get("sink_type"),
                            ast.get("sink_name"),
                            ast.get("stream_enabled"),
                        )
                        if afp != self._last_audio_fp:
                            self._last_audio_fp = afp
                            self._event_bus.publish("media_audio", ast)
                continue

            win = self._inspect_window(force_refresh=True)
            fp = _window_fingerprint(win)
            with self._watcher_lock:
                fp_unchanged = fp == self._last_win_fp
                if not fp_unchanged:
                    self._last_win_fp = fp
                    self._last_watcher_grid = None
            if fp_unchanged:
                self._handle_unchanged_window_tick(win)
            else:
                self._handle_changed_window_tick(win)

    def on_presentation_async_update(self) -> None:
        win = self._inspect_window(force_refresh=True)
        is_presenting = bool(self._presentation and self._presentation.is_active_presentation(win))
        matched = bool(
            is_presenting and self._presentation and self._presentation.matches_active_window(win)
        )
        if (
            matched
            and self._presentation is not None
            and not self._presentation.is_blacked
            and self.can_visual_sync(win, allow_blacked=False)
        ):
            self.resync_slide_from_capture(win)
        self.notify_state_changed(
            invalidate_preview=self.should_invalidate_preview(win, use_deck_thumb=matched),
            delay_preview_s=0.05,
        )

    def state_event_payload(self, win: WindowInfo, preview_ver: int) -> dict[str, Any]:
        pres = self._presentation
        snap = self._get_mode_snapshot()
        hud = snap.presentation_hud
        is_presenting = bool(hud and pres and pres.is_active_presentation(win))
        phase = pres.presentation_phase(win) if (hud and pres is not None) else "idle"
        in_slideshow = phase == "presenting"
        deck_matches = bool(is_presenting and pres is not None and pres.window_matches_loaded_deck(win))
        matched_deck = pres.deck if (deck_matches and pres is not None) else None
        preview_source = (
            "deck"
            if (
                is_presenting
                and pres
                and pres.matches_active_window(win)
                and not self.should_prefer_live_preview(win)
            )
            else "live"
        )
        deck_id = matched_deck.deck_id if matched_deck is not None else 0
        cur_slide = pres.current_slide if (hud and pres) else 1
        if self._on_slide_observed is not None:
            slide_title = ""
            if matched_deck is not None and 1 <= cur_slide <= len(matched_deck.slides):
                slide_title = matched_deck.slides[cur_slide - 1].title
            self._on_slide_observed(deck_id, cur_slide, slide_title, in_slideshow)
        return {
            "protocol_version": 2,
            "mode": snap.mode,
            "seq": self._event_bus.version + 1,
            "state_version": self._event_bus.version + 1,
            "is_presenting": is_presenting,
            "in_slideshow": in_slideshow,
            "presentation_phase": phase,
            "is_animating": bool(hud and pres is not None and pres._is_animating),
            "is_blacked": bool(hud and pres and pres.is_blacked and is_presenting),
            "slide_diff": (pres.get_slide_diff() if (is_presenting and pres is not None) else None),
            "admin_ip": self._get_admin_ip(),
            "clients_muted": self._get_clients_muted(),
            "pending_transfer": self._get_pending_transfer(),
            "preview_version": preview_ver,
            "preview_source": preview_source,
            "deck_id": deck_id,
            "deck_name": matched_deck.source_path.name if matched_deck is not None else None,
            "annotation_slide_key": f"{deck_id}:{cur_slide}",
            "current_notes": (
                ""
                if self._get_has_muted_clients()
                else (pres.get_current_notes(win) if (hud and pres is not None) else "")
            ),
            "thumbs_ready": bool(matched_deck and matched_deck.thumbs_ready),
            "thumbs_loading": bool(matched_deck and matched_deck.thumbs_loading),
            "current_slide": cur_slide,
            "total_slides": pres.total_slides if (hud and pres) else None,
            "media_playing": bool(self._get_media_playing()) if self._get_media_playing else False,
        }

    def _run_delayed_invalidation(
        self, *, invalidate_preview: bool, verify_slide_on_timer: bool
    ) -> None:
        if self._stop_event.is_set() or self._preview_cache is None:
            return
        cap_started = time.monotonic()
        cap_gen = self._presentation.advance_gen if self._presentation is not None else 0
        latest_win = self._inspect_window(force_refresh=True)
        fp = _window_fingerprint(latest_win)
        with self._watcher_lock:
            fp_changed = fp != self._last_win_fp
            if fp_changed:
                self._last_win_fp = fp
                self._last_watcher_grid = None
        snap = self._get_mode_snapshot()
        if fp_changed and self._presentation is not None and snap.presentation_hud:
            self._presentation.sync_from_window(latest_win)
        is_presenting = bool(
            self._presentation is not None and self._presentation.is_active_presentation(latest_win)
        )
        if not snap.pointer_mode and self._presentation is not None and not is_presenting:
            if self._presentation.is_blacked or fp_changed:
                self._presentation.is_blacked = False
                ver = self._preview_cache.version
                self._event_bus.publish("state", self.state_event_payload(latest_win, ver))
            return

        in_slideshow = bool(
            self._presentation is not None and self._presentation.is_in_slideshow(latest_win)
        )
        ink_active = bool(self._has_active_annotations is not None and self._has_active_annotations())
        if (
            verify_slide_on_timer
            and is_presenting
            and not ink_active
            and self._presentation is not None
            and self.can_visual_sync(latest_win)
        ):
            deck_aspect = self._presentation.get_deck_aspect() if in_slideshow else None
            frame, changed, new_grid, cap_sigs = self._preview_cache.store_if_changed_with_sigs(
                latest_win, prev_grid=None, compute_sigs=True, content_aspect=deck_aspect
            )
            if new_grid is not None:
                with self._watcher_lock:
                    self._last_watcher_grid = new_grid
            if self._presentation.advance_gen != cap_gen:
                return
            slide_changed = False
            if frame is not None:
                prev_slide = self._presentation.current_slide
                prev_needed = self._presentation.needs_visual_sync
                matched = self._presentation.identify_slide_from_image(
                    frame.data,
                    frame.content_type,
                    capture_sigs=cap_sigs,
                    observed_started_at=cap_started,
                    observed_at_gen=cap_gen,
                    is_slideshow=in_slideshow,
                )
                if matched is not None:
                    slide_changed = matched != prev_slide or prev_needed
            if invalidate_preview or slide_changed or (changed and self._presentation.needs_visual_sync):
                ver = frame.version if frame is not None else self._preview_cache.version
                self._event_bus.publish("state", self.state_event_payload(latest_win, ver))
                if invalidate_preview or self.should_prefer_live_preview(latest_win):
                    self._event_bus.publish("preview", {"preview_version": ver})
            return

        if invalidate_preview:
            if (
                not snap.pointer_mode
                and self._presentation is not None
                and self._presentation.advance_gen != cap_gen
            ):
                return
            new_ver = self._preview_cache.invalidate(urgent=True)
            self._event_bus.publish("state", self.state_event_payload(latest_win, new_ver))
            self._event_bus.publish("preview", {"preview_version": new_ver})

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
        preview_ver = self._preview_cache.version if self._preview_cache else 0
        win = self._inspect_window()
        self._event_bus.publish("state", self.state_event_payload(win, preview_ver))
        if (
            (not invalidate_preview and not verify_slide_on_timer)
            or self._preview_cache is None
            or not self._preview_cache.enabled
        ):
            return

        if delay_preview_s <= 0:
            if invalidate_preview:
                new_ver = self._preview_cache.invalidate(urgent=True)
                self._event_bus.publish("preview", {"preview_version": new_ver})
            return

        with self._timer_lock:
            if self._stop_event.is_set():
                return
            if self._preview_timer is not None:
                self._preview_timer.cancel()
            timer = threading.Timer(
                delay_preview_s,
                self._run_delayed_invalidation,
                kwargs={
                    "invalidate_preview": invalidate_preview,
                    "verify_slide_on_timer": verify_slide_on_timer,
                },
            )
            timer.daemon = True
            self._preview_timer = timer
            timer.start()

    def close(self) -> None:
        self._mode_wake_event.set()
        self._pointer_activity_event.set()
        with self._timer_lock:
            if self._preview_timer is not None:
                self._preview_timer.cancel()
                self._preview_timer = None
