"""Coalesced mouse/scroll/keyboard OS input dispatcher for Desktop Remote and Laser mode."""

from __future__ import annotations

from collections.abc import Callable
import logging
import threading

from ._security import MAX_MOUSE_DELTA, MAX_SCROLL_DELTA
from .backends.base import BackendError, InputBackend
from .client_info import ClientResolver
from .window_info import WindowInspector

logger = logging.getLogger(__name__)


class PointerCoalescer:
    """Serializes OS input injection and coalesces high-frequency pointer/scroll deltas."""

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
        self._pending_scroll = 0
        self._mouse_worker_started = False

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
                        and self._pending_scroll == 0
                        and not self._stop_event.is_set()
                    ):
                        self._mouse_cond.wait(timeout=0.5)
                    if self._stop_event.is_set():
                        return
                try:
                    # Acquire _input_lock before draining pending deltas so click() cannot overtake a popped move.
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
            scroll = self._pending_scroll
            self._pending_dx = 0
            self._pending_dy = 0
            self._pending_scroll = 0
        if dx or dy:
            self._backend.move_mouse(dx, dy)
        if scroll:
            self._backend.scroll_mouse(scroll)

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

    def queue_scroll(self, dy: int, *, client_ip: str = "unknown") -> None:
        dy = max(-MAX_SCROLL_DELTA, min(MAX_SCROLL_DELTA, dy))
        if dy:
            self.ensure_worker()
            with self._mouse_cond:
                self._pending_scroll = max(-60, min(60, self._pending_scroll + dy))
                self._mouse_cond.notify()
            self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id="mouse:scroll")

    def move(self, dx: int, dy: int, *, client_ip: str = "unknown") -> None:
        with self._input_lock:
            self._backend.move_mouse(dx, dy)
        self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id="mouse:move")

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

    def scroll(self, dy: int, *, client_ip: str = "unknown") -> None:
        with self._input_lock:
            self._backend.scroll_mouse(dy)
        self._on_activity()
        self._client_resolver.touch_fast(client_ip, action_id="mouse:scroll")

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
