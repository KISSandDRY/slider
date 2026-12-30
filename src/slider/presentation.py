"""Presentation slide counter, visual NCC slide matching, and app discovery coordinator."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import logging
from pathlib import Path
import sys
import threading
import time
from typing import Any

from .backends.base import InputBackend
from .config import VALID_JUMP_MODES
from .deck_discovery import (
    _BROWSER_PRESENTATION_RE,
    _DECK_FILENAME_RE,
    AppSlideProbe,
    _strip_browser_suffix,
    _title_matches_candidate,
    find_open_deck_for_browser,
    find_open_deck_in_linux_proc,
    probe_windows_powerpoint,
)
from .deck_parsers import (
    DeckError,
    PresentationDeck,
    SlideInfo,
    _deck_file_stamp,
    _find_soffice,
    compute_slide_diff,
    load_deck,
)
from .preview import (
    CaptureSignatures,
    compute_capture_signatures,
    decode_grayscale_grid,
    ncc_similarity,
)
from .window_info import WindowInfo, classify_presentation_window_role, is_presenter_console_window

__all__ = [
    "AppSlideProbe",
    "DeckError",
    "PresentationDeck",
    "PresentationState",
    "SlideInfo",
    "_find_soffice",
    "find_open_deck_for_browser",
    "find_open_deck_in_linux_proc",
    "load_deck",
    "probe_windows_powerpoint",
]

logger = logging.getLogger(__name__)

_PRESENTATION_APP_ICONS = frozenset({"powerpoint", "impress", "onlyoffice", "keynote", "pdf", "slides"})
_EDITOR_SLIDESHOW_ICONS = frozenset({"powerpoint", "impress", "onlyoffice", "keynote"})
ADVANCE_GRACE_S = 1.15
MEDIA_ACTIVITY_GRACE_S = 3.0
DECK_RELOAD_DEBOUNCE_S = 0.30


@dataclass
class PresentationState:
    """Thread-safe presentation slide counter, app auto-discovery, and jump controller."""

    total_slides: int | None = None
    current_slide: int = 1
    jump_mode: str = "digits_enter"
    jump_mode_auto: bool = False
    deck: PresentationDeck | None = None
    auto_discover: bool = True
    use_disk_cache: bool = True
    on_change: Callable[[], None] | None = None
    on_deck_reloaded: Callable[[int, int, int], None] | None = None
    is_blacked: bool = False
    _last_reload_diff: dict[str, Any] | None = None
    _locked_total: bool = False
    _needs_visual_sync: bool = False
    _auto_deck_path: Path | None = None
    _deck_stamp: tuple[int, int] = (0, 0)
    _deck_cache: dict[Path, tuple[tuple[int, int], PresentationDeck]] = field(default_factory=dict)
    _last_probe_at: float = 0.0
    _last_stamp_check_at: float = 0.0
    _reload_timer: threading.Timer | None = None
    _last_probe_win_key: tuple[str, int | None] | None = None
    _pending_probe_window: WindowInfo | None = None
    _pending_probe_plat: str = ""
    _unmatched_win_key: tuple[str, str] | None = None
    _miss_probe_cache: dict[tuple[str, int | None], float] = field(default_factory=dict)
    _probing: bool = False
    _reloading_deck: bool = False
    _closed: bool = False
    _probe_in_slideshow: bool | None = None
    _last_advance_at: float = 0.0
    _advance_gen: int = 0
    _pending_from_slide: int | None = None
    _pending_target_slide: int | None = None
    _pending_origin_slides: set[int] = field(default_factory=set)
    _pending_same_count: int = 0
    _animation_step: int = 0
    _is_animating: bool = False
    _media_active_until: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        if self.jump_mode not in VALID_JUMP_MODES:
            raise DeckError(
                f"Invalid jump_mode {self.jump_mode!r}; expected one of {sorted(VALID_JUMP_MODES)}."
            )
        if self.deck is not None:
            self.total_slides = self.deck.total_slides
            self._locked_total = True
            self._deck_stamp = _deck_file_stamp(self.deck.source_path)
            self.deck.on_thumbs_ready = self._notify_thumbs_ready
            if self.jump_mode_auto and self.deck.deck_type == "pdf":
                self.jump_mode = "relative_steps"
        elif self.total_slides is not None:
            self.total_slides = max(1, min(self.total_slides, 9999))
            self._locked_total = True

        self.current_slide = max(1, self.current_slide)
        if self.total_slides is not None:
            self.current_slide = min(self.current_slide, self.total_slides)

    def _notify_thumbs_ready(self) -> None:
        if self.on_change is not None:
            self.on_change()

    @property
    def advance_gen(self) -> int:
        with self._lock:
            return self._advance_gen

    def _begin_pending_transition_locked(self, prev_slide: int, target_slide: int, now: float) -> None:
        self._advance_gen += 1
        if prev_slide != target_slide:
            self._pending_origin_slides.add(prev_slide)
        if self._pending_target_slide is not None and self._pending_target_slide != target_slide:
            self._pending_origin_slides.add(self._pending_target_slide)
        self._pending_origin_slides.discard(target_slide)
        self._last_advance_at = now
        self._pending_from_slide = prev_slide
        self._pending_target_slide = target_slide
        self._pending_same_count = 0
        self._is_animating = False

    def apply_action(self, action_id: str) -> int:
        """Update tracked slide number in response to a remote button trigger."""
        with self._lock:
            now = time.monotonic()
            prev_slide = self.current_slide
            if action_id == "next":
                if self.total_slides is None or self.current_slide < self.total_slides:
                    self.current_slide += 1
                self._begin_pending_transition_locked(prev_slide, self.current_slide, now)
            elif action_id == "prev":
                if self.current_slide > 1:
                    self.current_slide -= 1
                if self._animation_step > 0:
                    self._animation_step -= 1
                self._begin_pending_transition_locked(prev_slide, self.current_slide, now)
            elif action_id in ("start", "home", "first"):
                self.current_slide = 1
                self._animation_step = 0
                if prev_slide != 1:
                    self._begin_pending_transition_locked(prev_slide, 1, now)
                else:
                    self._advance_gen += 1
                    self._clear_advance_pending_locked()
            elif action_id in ("end", "last") and self.total_slides is not None:
                self.current_slide = self.total_slides
                self._animation_step = 0
                if prev_slide != self.total_slides:
                    self._begin_pending_transition_locked(prev_slide, self.total_slides, now)
                else:
                    self._advance_gen += 1
                    self._clear_advance_pending_locked()
            elif action_id == "blank":
                self.is_blacked = not self.is_blacked
            elif action_id == "exit":
                self.is_blacked = False
                self._advance_gen += 1
                self._clear_advance_pending_locked()
            return self.current_slide

    def _clear_advance_pending_locked(self) -> None:
        self._pending_from_slide = None
        self._pending_target_slide = None
        self._pending_origin_slides.clear()
        self._pending_same_count = 0
        self._is_animating = False
        self._animation_step = 0

    def note_media_action(self, action_name: str) -> None:
        """Mark transient embedded-media playback activity so visual sync avoids false rollbacks."""
        with self._lock:
            if action_name in ("play_pause", "seek_back", "seek_fwd"):
                self._media_active_until = time.monotonic() + MEDIA_ACTIVITY_GRACE_S

    def is_in_advance_grace(self, now: float | None = None) -> bool:
        """Return True while a recent next/prev transition or animation grace window is active."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            if self._pending_from_slide is None:
                return False
            return (ts - self._last_advance_at) < ADVANCE_GRACE_S

    def is_media_active(self, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        with self._lock:
            return ts < self._media_active_until

    def should_suppress_blank_action(self, window: WindowInfo | None) -> bool:
        """Return True when pressing Black (B) would type into an editor instead of blanking."""
        if window is None or window.source == "unavailable":
            return False
        phase = self.presentation_phase(window)
        return phase != "presenting"

    def should_suppress_slideshow_action(self, action_id: str, window: WindowInfo | None) -> bool:
        """Return True in Presentation mode when *action_id* should be a no-op outside a live slideshow."""
        if action_id not in ("next", "prev", "blank", "exit"):
            return False
        if window is None or window.source == "unavailable":
            return False
        return self.presentation_phase(window) != "presenting"

    def check_deck_reload_if_needed(self) -> bool:
        """Schedule a debounced reload if the active deck file changed on disk."""
        with self._lock:
            reload_req = self._maybe_schedule_deck_reload_locked()
        if reload_req is not None:
            self._schedule_debounced_reload(reload_req[0], reload_req[1])
            return True
        return False

    def should_suppress_boundary_key(
        self,
        action_id: str,
        window: WindowInfo | None,
        *,
        platform: str | None = None,
    ) -> bool:
        """Guard Windows slide-1 Prev keypresses to prevent the system alert ding."""
        plat = sys.platform if platform is None else platform
        if plat != "win32" or action_id != "prev":
            return False
        if not self.is_in_slideshow(window):
            return False
        with self._lock:
            if self.is_blacked or self.current_slide > 1 or self._animation_step > 0:
                return False
            verified_first = (
                (window is not None and window.parsed_slide == 1)
                or (self.deck is not None and not self._needs_visual_sync)
                or (self._probe_in_slideshow is True)
            )
            return verified_first

    def _reconcile_observed_slide_locked(
        self,
        observed: int,
        *,
        now: float | None = None,
        observed_started_at: float | None = None,
        observed_at_gen: int | None = None,
    ) -> bool:
        """Reconcile an observed slide index without rolling back active transitions/animations."""
        ts = time.monotonic() if now is None else now
        if observed_at_gen is not None and observed_at_gen != self._advance_gen:
            return False
        if (
            observed_started_at is not None
            and self._last_advance_at > 0.0
            and observed_started_at < self._last_advance_at
        ):
            return False
        if self._pending_from_slide is not None:
            in_grace = (ts - self._last_advance_at) < ADVANCE_GRACE_S or ts < self._media_active_until
            if observed == self._pending_target_slide:
                self.current_slide = observed
                self._needs_visual_sync = False
                self._clear_advance_pending_locked()
                return True
            if observed == self._pending_from_slide or observed in self._pending_origin_slides:
                if in_grace:
                    self._is_animating = True
                    return False
                self._pending_same_count += 1
                if self._pending_same_count < 2:
                    self._is_animating = True
                    return False
                if (
                    self._pending_target_slide is not None
                    and self._pending_target_slide > self._pending_from_slide
                ):
                    self._animation_step += 1
                self.current_slide = observed
                self._needs_visual_sync = False
                self._pending_from_slide = None
                self._pending_target_slide = None
                self._pending_origin_slides.clear()
                self._pending_same_count = 0
                self._is_animating = True
                return True
            if in_grace:
                # Ignore transient/misidentified slide frames while an explicit slide transition is settling.
                return False
            self._clear_advance_pending_locked()
        changed = observed != self.current_slide or self._needs_visual_sync
        self.current_slide = observed
        self._needs_visual_sync = False
        return changed

    def _sync_auto_jump_mode(self, window: WindowInfo | None) -> None:
        if not self.jump_mode_auto or window is None:
            return
        deck_is_pdf = (
            self.deck is not None
            and self.deck.deck_type == "pdf"
            and self._window_matches_deck_context(self.deck, self._auto_deck_path, window)
        )
        if window.icon_key == "pdf" or deck_is_pdf:
            self.jump_mode = "relative_steps"
        elif window.icon_key in ("powerpoint", "impress", "onlyoffice", "keynote", "slides"):
            self.jump_mode = "digits_enter"

    def _maybe_schedule_deck_reload_locked(self) -> tuple[Path, tuple[int, int]] | None:
        if (
            self.deck is None
            or self._reloading_deck
            or self._reload_timer is not None
            or self._closed
            or self._deck_stamp == (0, 0)
        ):
            return None
        now_check = time.monotonic()
        if (now_check - self._last_stamp_check_at) < 1.0:
            return None
        self._last_stamp_check_at = now_check
        cur_stamp = _deck_file_stamp(self.deck.source_path)
        if cur_stamp == (0, 0) or cur_stamp == self._deck_stamp:
            return None
        return self.deck.source_path, cur_stamp

    def _schedule_debounced_reload(
        self, deck_path: Path, expected_stamp: tuple[int, int], *, attempt: int = 0
    ) -> None:
        def _fire() -> None:
            with self._lock:
                self._reload_timer = None
                if self._closed or self._reloading_deck or self.deck is None:
                    return
                if self.deck.source_path != deck_path:
                    return
                cur_stamp = _deck_file_stamp(deck_path)
                if cur_stamp == (0, 0) or cur_stamp == self._deck_stamp:
                    return
                if cur_stamp != expected_stamp and attempt < 4:
                    # File still being written; wait another settle window.
                    pass
                else:
                    self._reloading_deck = True
                    threading.Thread(
                        target=self._reload_modified_deck_async,
                        args=(deck_path,),
                        daemon=True,
                    ).start()
                    return
            self._schedule_debounced_reload(deck_path, cur_stamp, attempt=attempt + 1)

        with self._lock:
            if self._closed or self._reloading_deck:
                return
            if self._reload_timer is not None:
                self._reload_timer.cancel()
            timer = threading.Timer(DECK_RELOAD_DEBOUNCE_S, _fire)
            timer.daemon = True
            self._reload_timer = timer
            timer.start()

    def sync_from_window(
        self,
        window: WindowInfo,
        *,
        platform: str | None = None,
    ) -> None:
        """Incorporate title slide numbers and trigger non-blocking app/deck discovery."""
        is_browser_candidate = window.icon_key == "browser" and bool(_strip_browser_suffix(window.title))
        is_presenting = self.is_active_presentation(window)
        if not is_presenting and not is_browser_candidate:
            return
        plat = platform if platform is not None else sys.platform
        win_key = (window.title, window.pid)
        reload_req: tuple[Path, tuple[int, int]] | None = None
        should_discover = False
        with self._lock:
            self._sync_auto_jump_mode(window)
            deck_matches = self.deck is not None and self._window_matches_deck_context(
                self.deck, self._auto_deck_path, window
            )
            if is_presenting:
                if window.parsed_slide is not None:
                    self._reconcile_observed_slide_locked(window.parsed_slide)
                if window.parsed_total is not None and not self._locked_total:
                    self.total_slides = window.parsed_total
                    self.current_slide = min(self.current_slide, self.total_slides)

                if deck_matches and self.deck is not None:
                    self.total_slides = self.deck.total_slides
                    if window.parsed_slide is None:
                        self.current_slide = max(1, min(self.current_slide, self.total_slides))
                    self._unmatched_win_key = None
                    reload_req = self._maybe_schedule_deck_reload_locked()
                elif not deck_matches and (self.deck is not None or self._unmatched_win_key is not None):
                    unmatched_key = (window.title, window.app_id)
                    if unmatched_key != self._unmatched_win_key:
                        self._unmatched_win_key = unmatched_key
                        if window.parsed_slide is None:
                            self.current_slide = 1
                        if not self._locked_total:
                            self.total_slides = window.parsed_total
                        self._needs_visual_sync = False

            is_win_ppt = plat == "win32" and window.icon_key == "powerpoint"
            explicit_deck = (
                self._locked_total
                and self.deck is not None
                and self._auto_deck_path is None
                and not is_win_ppt
            )
            if self.auto_discover and not explicit_deck:
                now = time.monotonic()
                recent_miss = (
                    not is_win_ppt
                    and win_key in self._miss_probe_cache
                    and (now - self._miss_probe_cache[win_key]) < 10.0
                )
                window_switched = win_key != self._last_probe_win_key or (
                    is_presenting and not deck_matches and not recent_miss
                )
                if self._probing:
                    if win_key != self._last_probe_win_key:
                        self._pending_probe_window = window
                        self._pending_probe_plat = plat
                elif (
                    not recent_miss
                    and (window_switched or (now - self._last_probe_at) >= 0.8)
                    and (is_presenting or window_switched)
                ):
                    self._probing = True
                    self._last_probe_at = now
                    self._last_probe_win_key = win_key
                    self._pending_probe_window = None
                    should_discover = True

        if reload_req is not None:
            self._schedule_debounced_reload(reload_req[0], reload_req[1])
        if should_discover:
            threading.Thread(
                target=self._discover_async,
                args=(window, plat),
                daemon=True,
            ).start()

    def _reload_modified_deck_async(self, deck_path: Path) -> None:
        try:
            with self._lock:
                old_deck = self.deck
                old_deck_id = old_deck.deck_id if old_deck is not None else 0
            new_deck, swapped_from_cache = self._load_or_cached_deck(deck_path)
            if new_deck is None:
                return
            diff_info: dict[str, Any] | None = None
            if old_deck is not None and old_deck is not new_deck:
                diff_info = compute_slide_diff(old_deck, new_deck)
            installed, evicted_decks = self._install_probed_deck(
                deck_path,
                new_deck,
                current_slide=None,
                allow_explicit_reload=True,
                reload_diff=diff_info,
            )
            for evicted in evicted_decks:
                if evicted is not self.deck:
                    evicted.close()
            if not installed and not swapped_from_cache:
                new_deck.close()
                return
            if installed and not self._closed:
                if self.on_deck_reloaded is not None and old_deck_id > 0:
                    self.on_deck_reloaded(old_deck_id, new_deck.deck_id, new_deck.total_slides)
                if self.on_change is not None:
                    changed_cnt = len(diff_info.get("changed_slides", [])) if diff_info else 0
                    added_cnt = len(diff_info.get("added_slides", [])) if diff_info else 0
                    logger.info(
                        "Reloaded modified presentation deck %s (%d slides; changed=%d, added=%d)",
                        deck_path.name,
                        new_deck.total_slides,
                        changed_cnt,
                        added_cnt,
                    )
                    self.on_change()
        finally:
            with self._lock:
                self._reloading_deck = False

    def _discover_async(self, window: WindowInfo, plat: str) -> None:
        next_req: tuple[WindowInfo, str] | None = None
        try:
            probe: AppSlideProbe | None = None
            probe_started_at = time.monotonic()
            with self._lock:
                probe_gen = self._advance_gen
                search_dirs = tuple(
                    dict.fromkeys(
                        [
                            *(p.parent for p in self._deck_cache),
                            *([self._auto_deck_path.parent] if self._auto_deck_path else []),
                        ]
                    )
                )
            if plat == "win32" and window.icon_key == "powerpoint":
                probe = probe_windows_powerpoint()
            elif window.icon_key in ("pdf", "browser"):
                found = find_open_deck_for_browser(
                    window,
                    platform=plat,
                    search_dirs=search_dirs,
                )
                if found is not None:
                    probe = AppSlideProbe(deck_path=found)
            elif plat.startswith("linux") and window.pid:
                found = find_open_deck_in_linux_proc(
                    window.pid,
                    preferred_title=window.title,
                    search_dirs=search_dirs,
                )
                if found is not None:
                    probe = AppSlideProbe(deck_path=found)

            if probe is not None:
                with self._lock:
                    self._miss_probe_cache.pop((window.title, window.pid), None)
                self._apply_probe(
                    probe,
                    observed_started_at=probe_started_at,
                    observed_at_gen=probe_gen,
                )
            elif not (plat == "win32" and window.icon_key == "powerpoint"):
                with self._lock:
                    if len(self._miss_probe_cache) >= 64:
                        self._miss_probe_cache.clear()
                    self._miss_probe_cache[(window.title, window.pid)] = time.monotonic()
        finally:
            with self._lock:
                self._probing = False
                if self._pending_probe_window is not None:
                    pw = self._pending_probe_window
                    pp = self._pending_probe_plat or plat
                    self._pending_probe_window = None
                    self._pending_probe_plat = ""
                    self._probing = True
                    self._last_probe_at = time.monotonic()
                    self._last_probe_win_key = (pw.title, pw.pid)
                    next_req = (pw, pp)
        if next_req is not None:
            threading.Thread(
                target=self._discover_async,
                args=next_req,
                daemon=True,
            ).start()

    def _load_or_cached_deck(self, deck_path: Path) -> tuple[PresentationDeck | None, bool]:
        stamp = _deck_file_stamp(deck_path)
        with self._lock:
            if self._closed:
                return None, False
            cached = self._deck_cache.get(deck_path)
            if (
                cached is not None
                and stamp != (0, 0)
                and cached[0] == stamp
                and not cached[1].is_closed()
            ):
                return cached[1], True
        try:
            return (
                load_deck(
                    deck_path,
                    use_disk_cache=self.use_disk_cache,
                    on_thumbs_ready=self._notify_thumbs_ready,
                ),
                False,
            )
        except DeckError:
            return None, False

    def _install_probed_deck(
        self,
        deck_path: Path,
        new_deck: PresentationDeck,
        *,
        current_slide: int | None,
        allow_explicit_reload: bool = False,
        reload_diff: dict[str, Any] | None = None,
    ) -> tuple[bool, list[PresentationDeck]]:
        stamp = _deck_file_stamp(deck_path)
        evicted: list[PresentationDeck] = []
        with self._lock:
            is_explicit_deck = self.deck is not None and self._auto_deck_path is None
            same_explicit = (
                is_explicit_deck and self.deck is not None and self.deck.source_path == deck_path
            )
            if self._closed or (is_explicit_deck and not (allow_explicit_reload and same_explicit)):
                return False, evicted
            prev_deck = self.deck
            same_path = prev_deck is not None and prev_deck.source_path == deck_path
            old_entry = self._deck_cache.get(deck_path)
            if old_entry is not None and old_entry[1] is not new_deck:
                evicted.append(old_entry[1])
            if prev_deck is not None and prev_deck is not new_deck and same_path:
                evicted.append(prev_deck)
            self._deck_cache.pop(deck_path, None)
            self._deck_cache[deck_path] = (stamp, new_deck)
            while len(self._deck_cache) > 4:
                oldest_path, (_st, oldest_deck) = next(iter(self._deck_cache.items()))
                if oldest_deck is self.deck or oldest_deck is new_deck:
                    break
                self._deck_cache.pop(oldest_path)
                evicted.append(oldest_deck)
            new_deck.on_thumbs_ready = self._notify_thumbs_ready
            self.deck = new_deck
            self._deck_stamp = stamp
            if reload_diff is not None:
                self._last_reload_diff = reload_diff
            elif not same_path:
                self._last_reload_diff = None
            if not same_explicit:
                self._auto_deck_path = deck_path
            self.total_slides = new_deck.total_slides
            if current_slide is not None and current_slide >= 1:
                self.current_slide = max(1, min(current_slide, self.total_slides))
                self._needs_visual_sync = False
            elif same_path:
                self.current_slide = max(1, min(self.current_slide, self.total_slides))
                self._needs_visual_sync = True
            else:
                self.current_slide = 1
                self._needs_visual_sync = True
            self._unmatched_win_key = None
            return True, evicted

    def _apply_probe(
        self,
        probe: AppSlideProbe,
        *,
        observed_started_at: float | None = None,
        observed_at_gen: int | None = None,
    ) -> None:
        with self._lock:
            if self._closed:
                return
            prev_deck_id = self.deck.deck_id if self.deck is not None else 0
            prev_state = (self.current_slide, self.total_slides, self._auto_deck_path, prev_deck_id)
            same_auto_modified = (
                probe.deck_path is not None
                and probe.deck_path == self._auto_deck_path
                and self._deck_stamp != (0, 0)
                and _deck_file_stamp(probe.deck_path) not in ((0, 0), self._deck_stamp)
            )
            deck_changed = probe.deck_path is not None and (
                probe.deck_path != self._auto_deck_path or same_auto_modified
            )
            need_deck = (
                probe.deck_path is not None
                and deck_changed
                and (self.deck is None or self._auto_deck_path is not None)
            )
            if probe.in_slideshow is not None:
                self._probe_in_slideshow = probe.in_slideshow
            if probe.total_slides is not None and (
                not self._locked_total or self._auto_deck_path is not None
            ):
                self.total_slides = max(1, probe.total_slides)
            probe_slide_fresh = (observed_at_gen is None or observed_at_gen == self._advance_gen) and (
                observed_started_at is None
                or self._last_advance_at <= 0.0
                or observed_started_at >= self._last_advance_at
            )
            if probe.current_slide is not None and probe.current_slide >= 1:
                self._reconcile_observed_slide_locked(
                    probe.current_slide,
                    observed_started_at=observed_started_at,
                    observed_at_gen=observed_at_gen,
                )

        if need_deck and probe.deck_path is not None:
            with self._lock:
                old_deck = (
                    self.deck
                    if (self.deck is not None and self.deck.source_path == probe.deck_path)
                    else None
                )
            new_deck, swapped_from_cache = self._load_or_cached_deck(probe.deck_path)
            if new_deck is not None:
                diff_info = (
                    compute_slide_diff(old_deck, new_deck)
                    if (old_deck is not None and old_deck is not new_deck)
                    else None
                )
                installed, evicted_decks = self._install_probed_deck(
                    probe.deck_path,
                    new_deck,
                    current_slide=probe.current_slide if probe_slide_fresh else None,
                    reload_diff=diff_info,
                )
                for evicted in evicted_decks:
                    if evicted is not self.deck:
                        evicted.close()
                if not installed and not swapped_from_cache:
                    new_deck.close()
                elif (
                    installed
                    and not self._closed
                    and old_deck is not None
                    and old_deck is not new_deck
                    and self.on_deck_reloaded is not None
                    and old_deck.deck_id > 0
                ):
                    self.on_deck_reloaded(old_deck.deck_id, new_deck.deck_id, new_deck.total_slides)

        with self._lock:
            cur_deck_id = self.deck.deck_id if self.deck is not None else 0
            changed = (
                not self._closed
                and (self.current_slide, self.total_slides, self._auto_deck_path, cur_deck_id)
                != prev_state
            )
        if changed and self.on_change is not None:
            self.on_change()

    def update_bounds(
        self, *, current_slide: int | None = None, total_slides: int | None = None
    ) -> None:
        """Allow manual slide count / current slide resync from the remote UI."""
        if total_slides is not None and (total_slides < 1 or total_slides > 9999):
            raise DeckError(f"total_slides out of range (1..9999): {total_slides}")
        if current_slide is not None and (current_slide < 1 or current_slide > 9999):
            raise DeckError(f"current_slide out of range (1..9999): {current_slide}")
        with self._lock:
            if total_slides is not None:
                self.total_slides = total_slides
                self._locked_total = True
            if current_slide is not None:
                self.current_slide = (
                    min(current_slide, self.total_slides) if self.total_slides else current_slide
                )
                self._needs_visual_sync = False

    def set_jump_mode(self, jump_mode: str, *, lock: bool = True) -> None:
        if jump_mode not in VALID_JUMP_MODES:
            raise DeckError(f"Invalid jump_mode: {jump_mode!r}")
        with self._lock:
            self.jump_mode = jump_mode
            if lock:
                self.jump_mode_auto = False

    def jump_to_slide(self, target: int, backend: InputBackend) -> int:
        """Inject keystrokes to jump directly to slide *target* and update tracked state."""
        if target < 1 or target > 9999:
            raise DeckError(f"Slide number out of range (1..9999): {target}")

        with self._lock:
            mode = self.jump_mode
            current = self.current_slide

        if mode == "digits_enter":
            for digit in str(target):
                backend.press_keys([digit])
            backend.press_keys(["enter"])
        else:
            delta = target - current
            if abs(delta) > 200:
                raise DeckError(
                    f"Relative jump of {abs(delta)} slides exceeds 200-step limit; switch to 'digits_enter'."
                )
            key = "right" if delta > 0 else "left"
            for _ in range(abs(delta)):
                backend.press_keys([key])

        with self._lock:
            prev_slide = self.current_slide
            if self.total_slides is not None and target > self.total_slides and not self._locked_total:
                self.total_slides = target
            self.current_slide = target
            self._begin_pending_transition_locked(prev_slide, target, time.monotonic())
            if mode == "digits_enter":
                self._needs_visual_sync = False
            return self.current_slide

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._pending_probe_window = None
            if self._reload_timer is not None:
                self._reload_timer.cancel()
                self._reload_timer = None
            deck = self.deck
            self.deck = None
            cached_decks = [d for _mt, d in self._deck_cache.values()]
            self._deck_cache.clear()
        seen_ids: set[int] = set()
        for item in [deck, *cached_decks]:
            if item is not None and id(item) not in seen_ids:
                seen_ids.add(id(item))
                item.close()

    def window_matches_loaded_deck(self, window: WindowInfo | None) -> bool:
        """Return True if *self.deck* corresponds to the currently focused presentation window."""
        with self._lock:
            deck = self.deck
            auto_path = self._auto_deck_path
        if deck is None:
            return False
        return self._window_matches_deck_context(deck, auto_path, window)

    @staticmethod
    def _window_matches_deck_context(
        deck: PresentationDeck,
        auto_path: Path | None,
        window: WindowInfo | None,
    ) -> bool:
        if window is None:
            return True
        title_lower = (window.title or "").lower()
        stem_lower = deck.source_path.stem.lower()
        named = _DECK_FILENAME_RE.search(window.title or "")
        if named:
            found_stem = Path(named.group(1)).stem.lower()
            if found_stem != stem_lower and stem_lower not in title_lower:
                return False
        tab_lower = _strip_browser_suffix(window.title or "").lower()
        if deck.deck_title and tab_lower and _title_matches_candidate(tab_lower, deck.deck_title):
            return True
        if window.icon_key in _PRESENTATION_APP_ICONS:
            return True
        if window.icon_key == "browser":
            return stem_lower in title_lower or deck.source_path.name.lower() in title_lower
        return bool(
            window.source == "unavailable"
            and not window.title
            and not window.app_id
            and auto_path is None
        )

    def is_active_presentation(self, window: WindowInfo | None) -> bool:
        """Return True only when a genuine presentation app or deck tab is in focus."""
        if window is None:
            return False
        if is_presenter_console_window(window.title, window.app_id, window.window_class):
            return False
        title = window.title or ""
        title_lower = title.lower()
        if window.icon_key == "browser" and any(
            k in title_lower
            for k in (
                "presentation remote",
                "desktop remote",
                "media remote",
                "navigation remote",
                "slider admin",
                "admin console",
            )
        ):
            return False
        if window.icon_key in _PRESENTATION_APP_ICONS:
            return True
        if window.icon_key in ("browser", "window"):
            if _DECK_FILENAME_RE.search(title) or _BROWSER_PRESENTATION_RE.search(title):
                return True
            if window.icon_key == "window" and window.parsed_slide is not None:
                return True
            with self._lock:
                deck = self.deck
            if deck is not None:
                tab_lower = _strip_browser_suffix(title).lower()
                if (
                    deck.deck_title
                    and tab_lower
                    and _title_matches_candidate(tab_lower, deck.deck_title)
                ):
                    return True
                return (
                    deck.source_path.stem.lower() in title_lower
                    or deck.source_path.name.lower() in title_lower
                )
        return False

    def presentation_phase(self, window: WindowInfo | None) -> str:
        """Distinguish ``'presenting'`` (active slideshow), ``'deck_open'`` (editor), or ``'idle'``."""
        if not self.is_active_presentation(window):
            return "idle"
        if window is None or window.source == "unavailable":
            return "presenting"
        role = window.window_role or classify_presentation_window_role(window)
        if role == "presenter_console":
            return "idle"
        if role == "audience_slideshow":
            return "presenting"
        if window.icon_key == "powerpoint":
            with self._lock:
                probe_show = self._probe_in_slideshow
            if probe_show is True:
                return "presenting"
            return "deck_open"
        if window.icon_key in _EDITOR_SLIDESHOW_ICONS or role == "deck_editor":
            return "deck_open"
        return "presenting"

    def is_in_slideshow(self, window: WindowInfo | None) -> bool:
        """Return True only when an active slideshow (not merely an editor window) is running."""
        return self.presentation_phase(window) == "presenting"

    def matches_active_window(self, window: WindowInfo | None) -> bool:
        """Return True when the focused desktop window still matches our rendered deck slides."""
        if not self.is_active_presentation(window):
            return False
        with self._lock:
            deck = self.deck
            cur = self.current_slide
            auto_path = self._auto_deck_path
        if deck is None or not deck.thumbs_ready or deck.get_thumbnail_bytes(cur) is None:
            return False
        return self._window_matches_deck_context(deck, auto_path, window)

    def should_track_action(self, window: WindowInfo | None) -> bool:
        """Return True only when a genuine presentation (matching loaded deck, if any) is focused."""
        if not self.is_active_presentation(window):
            return False
        with self._lock:
            deck = self.deck
            auto_path = self._auto_deck_path
        if deck is not None:
            return self._window_matches_deck_context(deck, auto_path, window)
        return True

    @property
    def needs_visual_sync(self) -> bool:
        with self._lock:
            return self._needs_visual_sync

    def mark_visual_sync_needed(self) -> None:
        with self._lock:
            self._needs_visual_sync = True

    def get_deck_aspect(self) -> float | None:
        """Return the aspect ratio (w/h) of the active deck's thumbnails, cached per deck."""
        with self._lock:
            deck = self.deck
            cached = getattr(self, "_deck_aspect_cache", None)
            if deck is None or not deck.thumbs_ready:
                return None
            if cached is not None and cached[0] == deck.deck_id:
                return float(cached[1]) if cached[1] is not None else None
        thumb = deck.get_thumbnail_bytes(1)
        ar: float | None = None
        if thumb:
            decoded = decode_grayscale_grid(thumb, "image/jpeg")
            if decoded is not None and decoded[0] > 0 and decoded[1] > 0:
                ar = float(decoded[0]) / float(decoded[1])
        with self._lock:
            if self.deck is deck:
                self._deck_aspect_cache: tuple[int, float | None] | None = (deck.deck_id, ar)
        return ar

    @staticmethod
    def _score_slide_pair(
        cap: CaptureSignatures,
        slide_pair: tuple[tuple[float, ...], tuple[float, ...]],
        *,
        is_slideshow: bool = False,
    ) -> float:
        slide_full, slide_center = slide_pair
        if is_slideshow:
            # In a fullscreen slideshow, never allow editor/presenter sub-crops to match a wrong slide.
            full_s = ncc_similarity(cap.full, slide_full)
            center_s = ncc_similarity(cap.center, slide_center)
            best = 0.60 * full_s + 0.40 * center_s
            if cap.fitted_full is not None and cap.fitted_center is not None:
                fit_full = ncc_similarity(cap.fitted_full, slide_full)
                fit_center = ncc_similarity(cap.fitted_center, slide_center)
                best = max(best, 0.60 * fit_full + 0.40 * fit_center)
            return best
        scores = [
            ncc_similarity(cap.full, slide_full),
            ncc_similarity(cap.center, slide_center),
            ncc_similarity(cap.edit_wide, slide_full),
            ncc_similarity(cap.edit_sidebar, slide_full),
            ncc_similarity(cap.presenter_left, slide_full),
        ]
        if cap.fitted_full is not None:
            scores.append(ncc_similarity(cap.fitted_full, slide_full))
        if cap.fitted_center is not None:
            scores.append(ncc_similarity(cap.fitted_center, slide_center))
        return max(scores)

    def looks_like_current_slide(
        self,
        data: bytes,
        content_type: str = "",
        *,
        capture_sigs: CaptureSignatures | None = None,
        is_slideshow: bool = False,
    ) -> bool:
        """Return True when *data* reasonably resembles ``current_slide`` (or deck sigs are absent)."""
        with self._lock:
            deck = self.deck
            cur = self.current_slide
        if deck is None or not deck.thumbs_ready:
            return True
        sigs = deck.get_signatures()
        if not (1 <= cur <= len(sigs)) or sigs[cur - 1] is None:
            return True
        cap = (
            capture_sigs
            if capture_sigs is not None
            else compute_capture_signatures(
                data, content_type, content_aspect=self.get_deck_aspect() if is_slideshow else None
            )
        )
        if cap is None:
            return True
        slide_pair = sigs[cur - 1]
        if slide_pair is None:
            return True
        return self._score_slide_pair(cap, slide_pair, is_slideshow=is_slideshow) >= 0.58

    def identify_slide_from_image(
        self,
        data: bytes,
        content_type: str = "",
        *,
        capture_sigs: CaptureSignatures | None = None,
        observed_started_at: float | None = None,
        observed_at_gen: int | None = None,
        is_slideshow: bool = False,
    ) -> int | None:
        """Visually match a live window capture against deck thumbnails to restore current_slide."""
        with self._lock:
            deck = self.deck
            cur_slide = self.current_slide
            needs_sync = self._needs_visual_sync
        if deck is None or not deck.thumbs_ready:
            return None
        sigs = deck.get_signatures()
        cap = (
            capture_sigs
            if capture_sigs is not None
            else compute_capture_signatures(
                data, content_type, content_aspect=self.get_deck_aspect() if is_slideshow else None
            )
        )
        if cap is None:
            return None

        scores: list[tuple[float, int]] = []
        cur_score = -1.0
        for idx, slide_pair in enumerate(sigs, start=1):
            if slide_pair is None:
                continue
            sim = self._score_slide_pair(cap, slide_pair, is_slideshow=is_slideshow)
            scores.append((sim, idx))
            if idx == cur_slide:
                cur_score = sim
        if not scores:
            return None
        scores.sort(reverse=True)
        best_score, best_slide = scores[0]
        second_score = scores[1][0] if len(scores) > 1 else -1.0
        if best_score < 0.68:
            return None
        if len(scores) > 1 and (best_score - second_score) < 0.03 and best_score < 0.90:
            return None
        # When current_slide is already tracked and synced, require a decisive win over both
        # current_slide and runner-up so similarly-themed slides never hijack the slide counter.
        if not needs_sync and best_slide != cur_slide:
            if best_score < 0.76:
                return None
            if cur_score >= 0.55 and (best_score - cur_score) < 0.08:
                return None
            if len(scores) > 1 and (best_score - second_score) < 0.04 and best_score < 0.94:
                return None

        with self._lock:
            if self.deck is not deck:
                return None
            applied = self._reconcile_observed_slide_locked(
                best_slide,
                observed_started_at=observed_started_at,
                observed_at_gen=observed_at_gen,
            )
        if not applied:
            return None
        logger.info(
            "Restored current slide to #%d via visual match (score=%.3f)", best_slide, best_score
        )
        return best_slide

    def get_slide_diff(self) -> dict[str, Any] | None:
        """Return the latest deck hot-reload slide diff when aligned with the active deck."""
        with self._lock:
            if self.deck is None or self._last_reload_diff is None:
                return None
            if int(self._last_reload_diff.get("deck_id") or 0) != self.deck.deck_id:
                return None
            return dict(self._last_reload_diff)

    def to_public_dict(
        self,
        *,
        window: WindowInfo | None = None,
        preview_available: bool = False,
        always_preview: bool = False,
        prefer_live_preview: bool = False,
        include_notes: bool = True,
    ) -> dict[str, Any]:
        is_presenting = self.is_active_presentation(window)
        phase = self.presentation_phase(window)
        in_slideshow = phase == "presenting"
        preview_source = (
            "deck"
            if (
                not always_preview
                and not prefer_live_preview
                and is_presenting
                and self.matches_active_window(window)
            )
            else "live"
        )
        with self._lock:
            self._sync_auto_jump_mode(window)
            deck_matches_win = self.deck is not None and self._window_matches_deck_context(
                self.deck, self._auto_deck_path, window
            )
            active_diff = (
                dict(self._last_reload_diff)
                if (
                    self.deck is not None
                    and self._last_reload_diff is not None
                    and int(self._last_reload_diff.get("deck_id") or 0) == self.deck.deck_id
                )
                else None
            )
            changed_set = set(active_diff.get("changed_slides") or []) if active_diff else set()
            added_set = set(active_diff.get("added_slides") or []) if active_diff else set()
            current_notes = ""
            if not is_presenting:
                slides: list[dict[str, Any]] = []
                deck_id = 0
                deck_name = None
                thumbs_ready = False
                thumbs_loading = False
                known_total = (
                    self.deck.total_slides
                    if (self.deck is not None and deck_matches_win)
                    else self.total_slides
                )
            elif self.deck is not None and deck_matches_win:
                thumbs_ready = self.deck.thumbs_ready
                slides = [
                    s.to_public_dict(
                        thumbs_ready=thumbs_ready,
                        include_notes=include_notes,
                        changed=(s.number in changed_set),
                        added=(s.number in added_set),
                    )
                    for s in self.deck.slides
                ]
                deck_id = self.deck.deck_id
                deck_name = self.deck.source_path.name
                thumbs_loading = self.deck.thumbs_loading
                known_total = self.deck.total_slides
                if include_notes and 1 <= self.current_slide <= len(self.deck.slides):
                    current_notes = self.deck.slides[self.current_slide - 1].notes
            elif self.total_slides is not None:
                slides = [
                    {"number": i, "title": f"Slide {i}", "has_thumbnail": False, "notes": ""}
                    for i in range(1, min(self.total_slides, 9999) + 1)
                ]
                deck_id = 0
                deck_name = None
                thumbs_ready = False
                thumbs_loading = False
                known_total = self.total_slides
            else:
                display_count = min(9999, max(12, self.current_slide + 4))
                slides = [
                    {"number": i, "title": f"Slide {i}", "has_thumbnail": False, "notes": ""}
                    for i in range(1, display_count + 1)
                ]
                deck_id = 0
                deck_name = None
                thumbs_ready = False
                thumbs_loading = False
                known_total = None

            return {
                "is_presenting": is_presenting,
                "in_slideshow": in_slideshow,
                "presentation_phase": phase,
                "is_animating": self._is_animating,
                "is_blacked": bool(self.is_blacked and is_presenting),
                "slide_diff": active_diff if is_presenting else None,
                "current_slide": self.current_slide,
                "total_slides": known_total,
                "jump_mode": self.jump_mode,
                "deck_id": deck_id,
                "deck_name": deck_name,
                "deck_info": self.deck.to_info_dict()
                if (is_presenting and self.deck is not None and deck_matches_win)
                else None,
                "thumbs_ready": thumbs_ready,
                "thumbs_loading": thumbs_loading,
                "current_notes": current_notes,
                "preview_available": preview_available and (always_preview or in_slideshow),
                "preview_source": preview_source,
                "slides": slides,
                "window": window.to_public_dict()
                if window is not None
                else WindowInfo().to_public_dict(),
            }

    def get_current_notes(self, window: WindowInfo | None = None) -> str:
        """Return speaker notes for the active matched slide, or ``""``."""
        if not self.is_active_presentation(window):
            return ""
        with self._lock:
            if self.deck is None or not self._window_matches_deck_context(
                self.deck, self._auto_deck_path, window
            ):
                return ""
            if 1 <= self.current_slide <= len(self.deck.slides):
                return self.deck.slides[self.current_slide - 1].notes
            return ""

    def admin_summary(
        self, *, preview_version: int = 0, window: WindowInfo | None = None
    ) -> dict[str, Any]:
        """Return a thread-safe presentation summary for the Admin Console."""
        phase = self.presentation_phase(window) if window is not None else "idle"
        with self._lock:
            deck = self.deck
            return {
                "current_slide": self.current_slide,
                "total_slides": self.total_slides,
                "jump_mode": self.jump_mode,
                "presentation_phase": phase,
                "in_slideshow": phase == "presenting",
                "is_animating": self._is_animating,
                "deck": deck.source_path.name if deck is not None else None,
                "thumbs_ready": deck.thumbs_ready if deck is not None else False,
                "preview_version": preview_version,
            }

    def get_thumbnail_for_window(
        self,
        slide_num: int,
        *,
        requested_deck_id: int | None = None,
        window: WindowInfo | None = None,
    ) -> tuple[bytes, str] | None:
        """Return ``(jpeg_bytes, etag)`` for *slide_num* if it matches the active deck & window."""
        with self._lock:
            deck = self.deck
            auto_path = self._auto_deck_path
        if deck is None:
            return None
        if requested_deck_id is not None and requested_deck_id > 0 and requested_deck_id != deck.deck_id:
            return None
        if auto_path is not None and not self._window_matches_deck_context(deck, auto_path, window):
            return None
        thumb = deck.get_thumbnail_bytes(slide_num)
        if thumb is None:
            return None
        deck_tag = hashlib.sha256(str(deck.source_path).encode("utf-8")).hexdigest()[:12]
        etag = f'"{deck_tag}-{deck.deck_id}-{slide_num}"'
        return thumb, etag
