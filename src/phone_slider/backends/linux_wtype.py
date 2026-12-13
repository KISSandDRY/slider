"""Linux Wayland input backend using ``wtype`` (for wlroots/virtual-keyboard compositors)."""

from __future__ import annotations

from collections.abc import Sequence
import shutil
import subprocess

from .base import MODIFIER_KEYS, BackendError, InputBackend, normalize_combo

WTYPE_KEYS: dict[str, str] = {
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

WTYPE_MODIFIERS: dict[str, str] = {
    "ctrl": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "super": "logo",
}


def build_wtype_args(keys: Sequence[str]) -> list[str]:
    """Build ``wtype`` CLI arguments for pressing and releasing a key combo."""
    normalized = normalize_combo(keys)
    modifiers = [k for k in normalized if k in MODIFIER_KEYS]
    non_modifiers = [k for k in normalized if k not in MODIFIER_KEYS]
    if not non_modifiers:
        raise BackendError(f"wtype requires at least one non-modifier key: {keys!r}")

    args: list[str] = []
    for mod in modifiers:
        args.extend(["-M", WTYPE_MODIFIERS[mod]])
    for key in non_modifiers:
        try:
            args.extend(["-k", WTYPE_KEYS[key]])
        except KeyError as exc:
            raise BackendError(f"Unsupported key for wtype backend: {key!r}") from exc
    for mod in reversed(modifiers):
        args.extend(["-m", WTYPE_MODIFIERS[mod]])
    return args


class WtypeBackend(InputBackend):
    """Wayland input backend powered by ``wtype`` (no daemon required)."""

    name = "wtype"

    def __init__(self) -> None:
        self._wtype_bin: str | None = None

    def start(self) -> None:
        self._wtype_bin = shutil.which("wtype")
        if not self._wtype_bin:
            raise BackendError(
                "'wtype' binary not found in PATH. Install wtype or use ydotool."
            )

    def press_keys(self, keys: Sequence[str]) -> None:
        if self._wtype_bin is None:
            self.start()
        assert self._wtype_bin is not None

        args = build_wtype_args(keys)
        try:
            subprocess.run(
                [self._wtype_bin, *args],
                check=True,
                capture_output=True,
                text=True,
                timeout=5.0,
            )
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or exc.stdout or "").strip()
            raise BackendError(f"wtype failed: {err or exc}") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise BackendError(f"Failed to execute wtype: {exc}") from exc
