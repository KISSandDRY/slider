"""Base abstractions, shared key tables, and command helpers for input backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
import logging
import subprocess
import time

logger = logging.getLogger(__name__)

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

# Shared X11/Wayland keysym names used by xdotool and wtype
X11_KEYSYMS: dict[str, str] = {
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
    "space": "space",
    "enter": "Return",
    "escape": "Escape",
    "tab": "Tab",
    "backspace": "BackSpace",
    "home": "Home",
    "end": "End",
    "page_up": "Prior",
    "page_down": "Next",
    "media_play_pause": "XF86AudioPlay",
    "media_next": "XF86AudioNext",
    "media_prev": "XF86AudioPrev",
    "volume_up": "XF86AudioRaiseVolume",
    "volume_down": "XF86AudioLowerVolume",
    "mute": "XF86AudioMute",
    **{f"f{i}": f"F{i}" for i in range(1, 13)},
    **{chr(c): chr(c) for c in range(ord("0"), ord("9") + 1)},
    **{chr(c): chr(c) for c in range(ord("a"), ord("z") + 1)},
}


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


def run_input_command(
    cmd: Sequence[str],
    *,
    tool_name: str,
    env: Mapping[str, str] | None = None,
    timeout: float = 5.0,
) -> None:
    """Execute an external input tool with uniform error handling and debug logging."""
    start = time.perf_counter()
    logger.debug("Running %s command: %s", tool_name, cmd)
    try:
        subprocess.run(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.CalledProcessError as exc:
        err = (exc.stderr or exc.stdout or "").strip()
        raise BackendError(f"{tool_name} failed: {err or exc}") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise BackendError(f"Failed to execute {tool_name}: {exc}") from exc
    logger.debug("%s completed in %.1f ms", tool_name, (time.perf_counter() - start) * 1000.0)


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

    def move_mouse(self, dx: int, dy: int) -> None:
        """Move the mouse cursor by relative pixel offsets *(dx, dy)*."""
        raise BackendError(f"Backend {self.name!r} does not support relative mouse movement.")

    def click_mouse(self, button: str = "left") -> None:
        """Click a mouse button ('left', 'right', or 'middle')."""
        raise BackendError(f"Backend {self.name!r} does not support mouse clicks.")

    def scroll_mouse(self, dy: int) -> None:
        """Scroll vertically by *dy* wheel steps (positive = up, negative = down)."""
        raise BackendError(f"Backend {self.name!r} does not support mouse wheel scrolling.")

    def __enter__(self) -> InputBackend:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()
