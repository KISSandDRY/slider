"""Base abstractions and canonical key normalization for input backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

KEY_ALIASES: dict[str, str] = {
    "esc": "escape",
    "return": "enter",
    "pgup": "page_up",
    "pgdn": "page_down",
    "pageup": "page_up",
    "pagedown": "page_down",
    "control": "ctrl",
    "win": "super",
    "meta": "super",
    "cmd": "super",
    "play": "media_play_pause",
    "play_pause": "media_play_pause",
    "pause": "media_play_pause",
    "next_track": "media_next",
    "prev_track": "media_prev",
    "vol_up": "volume_up",
    "vol_down": "volume_down",
    "volume_mute": "mute",
}

MODIFIER_KEYS = frozenset({"ctrl", "shift", "alt", "super"})


class BackendError(RuntimeError):
    """Raised when an input backend cannot initialize or dispatch a key event."""


def normalize_key(key: str) -> str:
    """Normalize a key name or alias into its canonical form."""
    cleaned = key.strip().lower().replace("-", "_")
    return KEY_ALIASES.get(cleaned, cleaned)


def normalize_combo(keys: Sequence[str]) -> list[str]:
    """Normalize and validate a non-empty sequence of keys."""
    if not keys:
        raise BackendError("Key sequence cannot be empty.")
    normalized = [normalize_key(k) for k in keys]
    if any(not k for k in normalized):
        raise BackendError(f"Key sequence contains empty key: {keys!r}")
    return normalized


class InputBackend(ABC):
    """Abstract interface for OS-specific keyboard/media input dispatchers."""

    name: str = "base"

    def start(self) -> None:
        """Initialize resources or helper daemons needed by the backend."""

    def stop(self) -> None:
        """Release resources or stop managed helper processes."""

    @abstractmethod
    def press_keys(self, keys: Sequence[str]) -> None:
        """Press and release a single key or key combination (e.g. ['ctrl', 'f5'])."""

    def __enter__(self) -> InputBackend:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()
