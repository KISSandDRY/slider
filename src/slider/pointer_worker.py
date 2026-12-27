"""Coalesced mouse/scroll/drag/zoom/keyboard OS input dispatcher for Desktop Remote and Laser."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import logging
import math
import threading
import time

from ._security import MAX_MOUSE_DELTA, MAX_SCROLL_DELTA
from .backends.base import BackendError, InputBackend
from .client_info import ClientResolver
from .window_info import WindowInspector

logger = logging.getLogger(__name__)

MAX_ZOOM_DELTA = 12


class PointerCoalescer:
    """Serializes OS input injection and coalesces high-frequency pointer/2D-scroll deltas."""

    def __init__(
        self,
        *,
        backend: InputBackend,
        client_resolver: ClientResolver,
        window_inspector: WindowInspector,
        input_lock: threading.Lock,
        stop_event: threading.Event,
        on_activity: Callable[[], None],
        on_delayed_preview: Callable[[], None],
    ) -> None:
        self._backend = backend
        self._client_resolver = client_resolver
        self._window_inspector = window_inspector
        self._input_lock = input_lock
        self._stop_event = stop_event
        self._on_activity = on_activity
        self._on_delayed_preview = on_delayed_preview
        self._mouse_cond = threading.Condition()
        self._pending_dx = 0
        self._pending_dy = 0
        self._pending_scroll_x = 0
        self._pending_scroll_y = 0
        self._mouse_worker_started = False
        self._held_lock = threading.Lock()
        self._held_buttons: dict[str, set[str]] = {}
        self._pinch_owner: str | None = None

    def ensure_worker(self) -> None:
        """Start the coalescing mouse/scroll dispatcher thread once on demand."""
        with self._mouse_cond:
            if self._mouse_worker_started or self._stop_event.is_set():
                return
            self._mouse_worker_started = True
            threading.Thread(
                target=self._worker_loop,
                name="slider-mouse",
                daemon=True,
            ).start()

    def _worker_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                with self._mouse_cond:
                    while (
                        self._pending_dx == 0
                        and self._pending_dy == 0
                        and self._pending_scroll_x == 0
                        and self._pending_scroll_y == 0
                        and not self._stop_event.is_set()
                    ):
                        self._mouse_cond.wait(timeout=0.5)
                    if self._stop_event.is_set():
                        return
                try:
                    # Acquire _input_lock before draining pending deltas so click/down/up cannot overtake a move.
                    with self._input_lock:
                        self._flush_pending_locked()
                except BackendError as exc:
                    logger.warning("Coalesced mouse/scroll error: %s", exc)
                except Exception:
                    logger.exception("Unexpected error in pointer worker loop")
        finally:
            with self._mouse_cond:
                self._mouse_worker_started = False

    def _flush_pending_locked(self) -> None:
        with self._mouse_cond:
            dx = self._pending_dx
            dy = self._pending_dy
            sx = self._pending_scroll_x
            sy = self._pending_scroll_y
            self._pending_dx = 0
            self._pending_dy = 0
            self._pending_scroll_x = 0
            self._pending_scroll_y = 0
        if dx or dy:
            self._backend.move_mouse(dx, dy)
        if sy or sx:
            self._backend.scroll_mouse(sy, sx)

    def queue_move(self, dx: int, dy: int, *, client_ip: str = "unknown") -> None:
        dx = max(-MAX_MOUSE_DELTA, min(MAX_MOUSE_DELTA, dx))
        dy = max(-MAX_MOUSE_DELTA, min(MAX_MOUSE_DELTA, dy))
        if dx or dy:
            self.ensure_worker()
            with self._mouse_cond:
                self._pending_dx = max(-2000, min(2000, self._pending_dx + dx))
                self._pending_dy = max(-2000, min(2000, self._pending_dy + dy))
                self._mouse_cond.notify()
            self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id="mouse:move")

    def queue_scroll(self, dy: int, dx: int = 0, *, client_ip: str = "unknown") -> None:
        dy = max(-MAX_SCROLL_DELTA, min(MAX_SCROLL_DELTA, dy))
        dx = max(-MAX_SCROLL_DELTA, min(MAX_SCROLL_DELTA, dx))
        if dy or dx:
            self.ensure_worker()
            with self._mouse_cond:
                self._pending_scroll_y = max(-60, min(60, self._pending_scroll_y + dy))
                self._pending_scroll_x = max(-60, min(60, self._pending_scroll_x + dx))
                self._mouse_cond.notify()
            self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id="mouse:scroll")

    def move(self, dx: int, dy: int, *, client_ip: str = "unknown") -> None:
        with self._input_lock:
            self._backend.move_mouse(dx, dy)
        self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id="mouse:move")

    def move_abs(
        self,
        norm_x: float,
        norm_y: float,
        *,
        bounds: tuple[int, int, int, int] | None = None,
        client_ip: str = "unknown",
    ) -> None:
        nx = min(1.0, max(0.0, float(norm_x)))
        ny = min(1.0, max(0.0, float(norm_y)))
        with self._input_lock:
            self._flush_pending_locked()
            self._backend.move_mouse_abs(nx, ny, bounds=bounds)
        self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id="mouse:move_abs")

    def tap_click(
        self,
        norm_x: float,
        norm_y: float,
        button: str = "left",
        *,
        bounds: tuple[int, int, int, int] | None = None,
        client_ip: str = "unknown",
        user_agent: str = "",
    ) -> None:
        nx = min(1.0, max(0.0, float(norm_x)))
        ny = min(1.0, max(0.0, float(norm_y)))
        with self._input_lock:
            self._flush_pending_locked()
            self._backend.move_mouse_abs(nx, ny, bounds=bounds)
            # Brief settle lets Wayland/X11/Win32 compositors update pointer hover focus before click.
            if self._backend.name != "mock":
                time.sleep(0.012)
            self._backend.click_mouse(button)
        self._on_activity()
        identity = self._client_resolver.observe(
            client_ip, user_agent=user_agent, action_id=f"mouse:tap:{button}"
        )
        logger.info(
            "Mouse tap-click %r at (%.3f, %.3f) triggered by %s",
            button,
            nx,
            ny,
            identity.format_log_tag(),
        )
        self._on_delayed_preview()

    def click(self, button: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        with self._input_lock:
            self._flush_pending_locked()
            self._backend.click_mouse(button)
        self._on_activity()
        identity = self._client_resolver.observe(
            client_ip, user_agent=user_agent, action_id=f"mouse:{button}"
        )
        logger.info("Mouse click %r triggered by %s", button, identity.format_log_tag())
        self._on_delayed_preview()

    def mouse_down(self, button: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        with self._input_lock:
            self._flush_pending_locked()
            self._backend.mouse_down(button)
            with self._held_lock:
                self._held_buttons.setdefault(client_ip, set()).add(button)
        self._on_activity()
        self._client_resolver.observe(client_ip, user_agent=user_agent, action_id=f"mouse:down:{button}")

    def mouse_up(
        self,
        button: str,
        *,
        client_ip: str = "unknown",
        user_agent: str = "",
        require_held: bool = False,
    ) -> None:
        with self._input_lock:
            with self._held_lock:
                held = self._held_buttons.get(client_ip)
                was_held = bool(held is not None and button in held)
                if require_held and not was_held:
                    return
                if held is not None:
                    held.discard(button)
                    if not held:
                        self._held_buttons.pop(client_ip, None)
            self._flush_pending_locked()
            self._backend.mouse_up(button)
        self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id=f"mouse:up:{button}")
        self._on_delayed_preview()

    def release_held_buttons(self, client_ip: str | None = None) -> int:
        """Release any mouse buttons or active pinch gestures held by *client_ip* (or all)."""
        released = 0
        with self._input_lock:
            to_release: list[str] = []
            end_pinch = False
            with self._held_lock:
                if client_ip is None:
                    for btns in self._held_buttons.values():
                        to_release.extend(btns)
                    self._held_buttons.clear()
                    if self._pinch_owner is not None:
                        self._pinch_owner = None
                        end_pinch = True
                else:
                    btns = self._held_buttons.pop(client_ip, set())
                    to_release.extend(btns)
                    if self._pinch_owner == client_ip:
                        self._pinch_owner = None
                        end_pinch = True
            for btn in to_release:
                with contextlib.suppress(BackendError, OSError):
                    self._backend.mouse_up(btn)
                    released += 1
            if end_pinch:
                with contextlib.suppress(BackendError, OSError):
                    self._backend.pinch_zoom("end", 1.0)
        return released

    def scroll(self, dy: int, dx: int = 0, *, client_ip: str = "unknown") -> None:
        with self._input_lock:
            self._backend.scroll_mouse(dy, dx)
        self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id="mouse:scroll")

    def zoom(self, delta: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        clamped = max(-MAX_ZOOM_DELTA, min(MAX_ZOOM_DELTA, delta))
        if clamped == 0:
            return
        with self._input_lock:
            self._flush_pending_locked()
            self._backend.zoom(clamped)
        self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id="mouse:zoom")
        self._on_delayed_preview()

    def pinch_zoom(
        self,
        phase: str,
        scale: float = 1.0,
        *,
        client_ip: str = "unknown",
        user_agent: str = "",
        require_owner: bool = False,
    ) -> None:
        if phase not in ("begin", "update", "end"):
            raise BackendError(f"Unsupported pinch phase: {phase!r}")
        raw_f = float(scale)
        if not math.isfinite(raw_f):
            raise BackendError(f"Pinch scale must be finite, got {scale!r}")
        clamped = min(5.0, max(0.2, raw_f))
        with self._input_lock:
            with self._held_lock:
                if require_owner and self._pinch_owner != client_ip:
                    return
                if phase == "end":
                    if self._pinch_owner == client_ip:
                        self._pinch_owner = None
                else:
                    self._pinch_owner = client_ip
            self._flush_pending_locked()
            self._backend.pinch_zoom(phase, clamped)
        self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id="mouse:pinch")
        if phase == "end":
            self._on_delayed_preview()

    def type_text(self, text: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        win = self._window_inspector.get_active_window()
        with self._input_lock:
            self._backend.set_terminal_focused(win.icon_key == "terminal")
            self._backend.type_text(text)
        self._on_activity()
        self._client_resolver.observe(client_ip, user_agent=user_agent, action_id="kbd:type")
        self._on_delayed_preview()

    def press_keyboard_combo(
        self, keys: list[str], *, client_ip: str = "unknown", user_agent: str = ""
    ) -> None:
        with self._input_lock:
            self._backend.press_keys(keys)
        self._on_activity()
        self._client_resolver.observe(
            client_ip, user_agent=user_agent, action_id=f"kbd:{'+'.join(keys)}"
        )
        self._on_delayed_preview()

    def wake_all(self) -> None:
        with self._mouse_cond:
            self._mouse_cond.notify_all()
