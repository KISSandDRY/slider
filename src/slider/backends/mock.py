"""Mock/dry-run input backend for testing without emitting OS keystrokes."""

from __future__ import annotations

from collections.abc import Sequence
import logging

from .base import InputBackend, normalize_combo

logger = logging.getLogger(__name__)


class MockBackend(InputBackend):
    """Records pressed keys and mouse actions in memory instead of controlling the OS."""

    name = "mock"

    def __init__(self) -> None:
        self.history: list[list[str]] = []
        self.mouse_moves: list[tuple[int, int]] = []
        self.abs_moves: list[tuple[float, float]] = []
        self.mouse_clicks: list[str] = []
        self.mouse_downs: list[str] = []
        self.mouse_ups: list[str] = []
        self.mouse_scrolls: list[int] = []
        self.mouse_scrolls_2d: list[tuple[int, int]] = []
        self.zoom_deltas: list[int] = []
        self.pinch_events: list[tuple[str, float]] = []
        self.typed_texts: list[str] = []

    def press_keys(self, keys: Sequence[str]) -> None:
        combo = normalize_combo(keys)
        self.history.append(combo)
        logger.info("[mock] key press: %s", "+".join(combo))

    def move_mouse(self, dx: int, dy: int) -> None:
        self.mouse_moves.append((dx, dy))

    def move_mouse_abs(
        self,
        norm_x: float,
        norm_y: float,
        *,
        bounds: tuple[int, int, int, int] | None = None,
    ) -> None:
        _ = bounds
        nx = min(1.0, max(0.0, float(norm_x)))
        ny = min(1.0, max(0.0, float(norm_y)))
        self.abs_moves.append((round(nx, 5), round(ny, 5)))

    def click_mouse(self, button: str = "left") -> None:
        self.mouse_clicks.append(button)
        logger.info("[mock] mouse click: %s", button)

    def mouse_down(self, button: str = "left") -> None:
        self.mouse_downs.append(button)
        logger.info("[mock] mouse down: %s", button)

    def mouse_up(self, button: str = "left") -> None:
        self.mouse_ups.append(button)
        logger.info("[mock] mouse up: %s", button)

    def scroll_mouse(self, dy: int, dx: int = 0) -> None:
        if dy:
            self.mouse_scrolls.append(dy)
        self.mouse_scrolls_2d.append((dx, dy))

    def zoom(self, delta: int) -> None:
        self.zoom_deltas.append(delta)
        logger.info("[mock] zoom: %+d", delta)

    def pinch_zoom(self, phase: str, scale: float = 1.0) -> None:
        self.pinch_events.append((phase, round(float(scale), 4)))

    def type_text(self, text: str) -> None:
        self.typed_texts.append(text)
        logger.info("[mock] type_text: %d chars", len(text))
