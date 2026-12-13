"""Linux X11 input backend using ``xdotool``."""

from __future__ import annotations

from collections.abc import Sequence
import shutil

from .base import (
    X11_KEYSYMS,
    BackendError,
    InputBackend,
    normalize_combo,
    run_input_command,
)

XDOTOOL_KEYS: dict[str, str] = {
    **X11_KEYSYMS,
    "ctrl": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "super": "super",
}


def format_xdotool_combo(keys: Sequence[str]) -> str:
    """Format a canonical key sequence into an ``xdotool key`` expression."""
    normalized = normalize_combo(keys)
    mapped: list[str] = []
    for key in normalized:
        try:
            mapped.append(XDOTOOL_KEYS[key])
        except KeyError as exc:
            raise BackendError(f"Unsupported key for xdotool backend: {key!r}") from exc
    return "+".join(mapped)


class XdotoolBackend(InputBackend):
    """Linux X11 input backend powered by ``xdotool``."""

    name = "xdotool"

    def __init__(self) -> None:
        self._xdotool_bin: str | None = None

    def start(self) -> None:
        self._xdotool_bin = shutil.which("xdotool")
        if not self._xdotool_bin:
            raise BackendError(
                "'xdotool' binary not found in PATH. Install xdotool for X11 sessions."
            )

    def press_keys(self, keys: Sequence[str]) -> None:
        if self._xdotool_bin is None:
            self.start()
        assert self._xdotool_bin is not None

        combo = format_xdotool_combo(keys)
        run_input_command([self._xdotool_bin, "key", combo], tool_name="xdotool")
