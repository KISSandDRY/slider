"""Mock/dry-run input backend for testing without emitting OS keystrokes."""

from __future__ import annotations

from collections.abc import Sequence
import logging

from .base import InputBackend, normalize_combo

logger = logging.getLogger(__name__)


class MockBackend(InputBackend):
    """Records pressed key combinations in memory instead of controlling the OS."""

    name = "mock"

    def __init__(self) -> None:
        self.history: list[list[str]] = []

    def press_keys(self, keys: Sequence[str]) -> None:
        combo = normalize_combo(keys)
        self.history.append(combo)
        logger.info("[mock] key press: %s", "+".join(combo))
