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
    try_linux_clipboard_type,
    try_linux_mpris_media,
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


_XDOTOOL_MOUSE_BUTTONS: dict[str, str] = {
    "left": "1",
    "middle": "2",
    "right": "3",
}


class XdotoolBackend(InputBackend):
    """Linux X11 input backend powered by ``xdotool``."""

    name = "xdotool"

    def __init__(self) -> None:
        self._xdotool_bin: str | None = None
        self._paste_keys: tuple[str, ...] = ("ctrl", "v")

    def set_terminal_focused(self, active: bool) -> None:
        self._paste_keys = ("ctrl", "shift", "v") if active else ("ctrl", "v")

    def start(self) -> None:
        self._xdotool_bin = shutil.which("xdotool")
        if not self._xdotool_bin:
            raise BackendError("'xdotool' binary not found in PATH. Install xdotool for X11 sessions.")

    def _ensure_ready(self) -> str:
        if self._xdotool_bin is None:
            self.start()
        if self._xdotool_bin is None:
            raise BackendError("xdotool backend failed to initialize.")
        return self._xdotool_bin

    def press_keys(self, keys: Sequence[str]) -> None:
        if try_linux_mpris_media(keys):
            return
        xdotool_bin = self._ensure_ready()
        combo = format_xdotool_combo(keys)
        run_input_command([xdotool_bin, "key", combo], tool_name="xdotool")

    def type_text(self, text: str) -> None:
        if not text:
            return
        if not text.isascii() and try_linux_clipboard_type(
            text, self.press_keys, paste_keys=self._paste_keys
        ):
            return
        xdotool_bin = self._ensure_ready()
        run_input_command(
            [xdotool_bin, "type", "--clearmodifiers", "--delay", "0", "--file", "-"],
            tool_name="xdotool",
            input_text=text,
        )

    def move_mouse(self, dx: int, dy: int) -> None:
        if dx == 0 and dy == 0:
            return
        xdotool_bin = self._ensure_ready()
        run_input_command(
            [xdotool_bin, "mousemove_relative", "--", str(dx), str(dy)],
            tool_name="xdotool",
        )

    def move_mouse_abs(
        self,
        norm_x: float,
        norm_y: float,
        *,
        bounds: tuple[int, int, int, int] | None = None,
    ) -> None:
        xdotool_bin = self._ensure_ready()
        nx = min(1.0, max(0.0, float(norm_x)))
        ny = min(1.0, max(0.0, float(norm_y)))
        if bounds is not None and bounds[2] > 0 and bounds[3] > 0:
            bx, by, bw, bh = bounds
            px = round(bx + nx * max(1, bw - 1))
            py = round(by + ny * max(1, bh - 1))
        else:
            px = round(nx * 1919)
            py = round(ny * 1079)
        run_input_command(
            [xdotool_bin, "mousemove", "--sync", str(px), str(py)],
            tool_name="xdotool",
        )

    def click_mouse(self, button: str = "left") -> None:
        xdotool_bin = self._ensure_ready()
        try:
            btn = _XDOTOOL_MOUSE_BUTTONS[button]
        except KeyError as exc:
            raise BackendError(f"Unsupported mouse button {button!r}.") from exc
        run_input_command([xdotool_bin, "click", btn], tool_name="xdotool")

    def mouse_down(self, button: str = "left") -> None:
        xdotool_bin = self._ensure_ready()
        try:
            btn = _XDOTOOL_MOUSE_BUTTONS[button]
        except KeyError as exc:
            raise BackendError(f"Unsupported mouse button {button!r}.") from exc
        run_input_command([xdotool_bin, "mousedown", btn], tool_name="xdotool")

    def mouse_up(self, button: str = "left") -> None:
        xdotool_bin = self._ensure_ready()
        try:
            btn = _XDOTOOL_MOUSE_BUTTONS[button]
        except KeyError as exc:
            raise BackendError(f"Unsupported mouse button {button!r}.") from exc
        run_input_command([xdotool_bin, "mouseup", btn], tool_name="xdotool")

    def scroll_mouse(self, dy: int, dx: int = 0) -> None:
        if dy == 0 and dx == 0:
            return
        xdotool_bin = self._ensure_ready()
        if dy:
            v_btn = "4" if dy > 0 else "5"
            run_input_command(
                [xdotool_bin, "click", "--repeat", str(abs(dy)), v_btn],
                tool_name="xdotool",
            )
        if dx:
            h_btn = "7" if dx > 0 else "6"
            run_input_command(
                [xdotool_bin, "click", "--repeat", str(abs(dx)), h_btn],
                tool_name="xdotool",
            )

    def zoom(self, delta: int) -> None:
        if delta == 0:
            return
        xdotool_bin = self._ensure_ready()
        btn = "4" if delta > 0 else "5"
        run_input_command([xdotool_bin, "keydown", "ctrl"], tool_name="xdotool")
        try:
            run_input_command(
                [xdotool_bin, "click", "--repeat", str(abs(delta)), btn],
                tool_name="xdotool",
            )
        finally:
            run_input_command([xdotool_bin, "keyup", "ctrl"], tool_name="xdotool")
