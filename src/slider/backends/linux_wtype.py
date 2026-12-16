"""Linux Wayland input backend using ``wtype`` (for wlroots/virtual-keyboard compositors)."""

from __future__ import annotations

from collections.abc import Sequence
import shutil

from .base import (
    MODIFIER_KEYS,
    X11_KEYSYMS,
    BackendError,
    InputBackend,
    normalize_combo,
    run_input_command,
    try_linux_mpris_media,
)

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
            args.extend(["-k", X11_KEYSYMS[key]])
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
            raise BackendError("'wtype' binary not found in PATH. Install wtype or use ydotool.")

    def _ensure_ready(self) -> str:
        if self._wtype_bin is None:
            self.start()
        if self._wtype_bin is None:
            raise BackendError("wtype backend failed to initialize.")
        return self._wtype_bin

    def press_keys(self, keys: Sequence[str]) -> None:
        if try_linux_mpris_media(keys):
            return
        wtype_bin = self._ensure_ready()
        args = build_wtype_args(keys)
        run_input_command([wtype_bin, *args], tool_name="wtype")

    def type_text(self, text: str) -> None:
        if not text:
            return
        wtype_bin = self._ensure_ready()
        run_input_command([wtype_bin, "-"], tool_name="wtype", input_text=text)
