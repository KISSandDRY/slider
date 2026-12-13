"""Linux X11 input backend using ``xdotool``."""

from __future__ import annotations

from collections.abc import Sequence
import shutil
import subprocess

from .base import BackendError, InputBackend, normalize_combo

XDOTOOL_KEYS: dict[str, str] = {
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
    "ctrl": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "super": "super",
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
        try:
            subprocess.run(
                [self._xdotool_bin, "key", combo],
                check=True,
                capture_output=True,
                text=True,
                timeout=5.0,
            )
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or "").strip()
            raise BackendError(f"xdotool failed: {err or exc}") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise BackendError(f"Failed to execute xdotool: {exc}") from exc
