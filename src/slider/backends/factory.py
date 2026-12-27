"""Backend auto-detection and factory functions."""

from __future__ import annotations

from collections.abc import Callable
import os
import shutil
import sys

from .base import BackendError, InputBackend
from .linux_wtype import WtypeBackend
from .linux_xdotool import XdotoolBackend
from .linux_ydotool import YdotoolBackend
from .macos import MacOSBackend
from .mock import MockBackend
from .windows import WindowsSendInputBackend

AVAILABLE_BACKENDS = ("auto", "windows", "macos", "ydotool", "xdotool", "wtype", "mock")


def detect_backend_name(
    *,
    platform: str | None = None,
    session_type: str | None = None,
    wayland_display: str | None = None,
    x11_display: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> str:
    """Select the best backend name for the current OS and display server."""
    plat = platform if platform is not None else sys.platform
    if plat == "win32":
        return "windows"
    if plat == "darwin":
        return "macos"

    if plat.startswith("linux"):
        sess = (
            session_type if session_type is not None else os.environ.get("XDG_SESSION_TYPE", "")
        ).lower()
        wl = wayland_display if wayland_display is not None else os.environ.get("WAYLAND_DISPLAY", "")
        disp = x11_display if x11_display is not None else os.environ.get("DISPLAY", "")

        is_wayland = sess == "wayland" or bool(wl)
        if is_wayland:
            if which("ydotool"):
                return "ydotool"
            if which("wtype"):
                return "wtype"
            return "ydotool"

        if sess == "x11" or bool(disp):
            if which("xdotool"):
                return "xdotool"
            if which("ydotool"):
                return "ydotool"
            return "xdotool"

        if which("ydotool"):
            return "ydotool"
        if which("xdotool"):
            return "xdotool"
        return "ydotool"

    raise BackendError(
        f"Unsupported platform {plat!r} for auto-detection. Use '--backend mock' for dry-run testing."
    )


def create_backend(
    name: str = "auto",
    *,
    auto_start_daemon: bool = True,
    auto_ydotoold: bool | None = None,
) -> InputBackend:
    """Instantiate an input backend by name or auto-detect it."""
    auto_daemon = auto_start_daemon if auto_ydotoold is None else bool(auto_ydotoold)
    selected = detect_backend_name() if name == "auto" else name
    if selected == "windows":
        return WindowsSendInputBackend()
    if selected == "macos":
        return MacOSBackend()
    if selected == "ydotool":
        return YdotoolBackend(auto_start_daemon=auto_daemon)
    if selected == "xdotool":
        return XdotoolBackend()
    if selected == "wtype":
        return WtypeBackend()
    if selected == "mock":
        return MockBackend()

    raise BackendError(f"Unknown backend {name!r}. Choose from: {', '.join(AVAILABLE_BACKENDS)}.")
