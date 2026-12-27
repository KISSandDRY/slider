"""Smart terminal vs desktop launcher detection for CLI/TUI vs PySide6 GUI startup."""

from __future__ import annotations

import contextlib
import os
import stat
import sys
from typing import Any


def _win32_console_process_count() -> int | None:
    """Return how many processes share the current Windows console (1 = freshly spawned on double-click)."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetConsoleProcessList.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD)
        kernel32.GetConsoleProcessList.restype = wintypes.DWORD
        buf = (wintypes.DWORD * 4)()
        count = int(kernel32.GetConsoleProcessList(buf, 4))
        return count
    except Exception:
        return None


def hide_own_win32_console_window() -> bool:
    """Hide a freshly spawned Windows console window when auto-launching the Qt GUI on double-click."""
    if sys.platform != "win32":
        return False
    count = _win32_console_process_count()
    if count != 1:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32.GetConsoleWindow.argtypes = ()
        kernel32.GetConsoleWindow.restype = wintypes.HWND
        user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.ShowWindow.restype = wintypes.BOOL
        hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return False
        sw_hide = 0
        user32.ShowWindow(hwnd, sw_hide)
        return True
    except Exception:
        return False


def _stream_is_pipe_or_file(stream: Any) -> bool:
    """Return True when *stream* is redirected to a pipe or regular file (e.g. shell pipe / test capture)."""
    if stream is None:
        return False
    fileno = getattr(stream, "fileno", None)
    if not callable(fileno):
        # In-memory StringIO / test capture wrapper
        return True
    try:
        fd = fileno()
        mode = os.fstat(fd).st_mode
    except (OSError, ValueError):
        return True
    return bool(stat.S_ISFIFO(mode) or stat.S_ISREG(mode))


def _has_controlling_tty() -> bool:
    """Return True on POSIX when the process is attached to a controlling terminal."""
    if sys.platform == "win32":
        return False
    try:
        fd = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
        os.close(fd)
        return True
    except OSError:
        return False


def _stdin_is_devnull(stream: Any) -> bool:
    """Return True on POSIX when *stream* points to ``/dev/null`` (desktop file-manager launch)."""
    if sys.platform == "win32" or stream is None:
        return False
    fileno = getattr(stream, "fileno", None)
    if not callable(fileno):
        return False
    try:
        st_in = os.fstat(fileno())
        st_null = os.stat("/dev/null")
        return bool(stat.S_ISCHR(st_in.st_mode) and st_in.st_rdev == st_null.st_rdev)
    except (OSError, ValueError):
        return False


def _is_foreground_tty_pgrp() -> bool:
    """Return True on POSIX when this process belongs to a terminal's foreground process group."""
    if sys.platform == "win32":
        return False
    for fd in (0, 1, 2):
        try:
            if os.isatty(fd) and os.tcgetpgrp(fd) == os.getpgrp():
                return True
        except OSError:
            continue
    return False


def _launched_from_terminal_auto(
    *,
    platform: str,
    is_tty: bool,
    frozen: bool,
    win_console_procs: int | None,
    stdin_stream: Any,
    stdout_stream: Any,
    has_ctty: bool | None = None,
    fg_tty: bool | None = None,
) -> bool:
    """Return True when the process appears to have been launched from an interactive terminal or script."""
    if platform == "win32":
        if win_console_procs is not None:
            # Count == 1 means Explorer/Start Menu spawned a brand-new console exclusively for this exe.
            # Count == 0 means pythonw / --windowed subsystem with no console attached.
            return win_console_procs > 1
        return is_tty

    if is_tty:
        return True
    if frozen:
        # Standalone Linux/macOS binary launched from a file manager (Thunar, Dolphin, Nautilus)
        # or .desktop entry has non-TTY stdio. Note that Wayland/X11 sessions started from a Linux
        # VT (e.g. Hyprland/Sway from tty1) still inherit /dev/tty AND pipe stdout to journald or
        # ~/.xsession-errors, so we must NOT misclassify /dev/null stdin or background non-TTY
        # desktop launches as terminal pipelines.
        if _stdin_is_devnull(stdin_stream):
            return False
        ctty = _has_controlling_tty() if has_ctty is None else bool(has_ctty)
        if not ctty:
            return False
        in_fg = _is_foreground_tty_pgrp() if fg_tty is None else bool(fg_tty)
        if not in_fg:
            return False
        return _stream_is_pipe_or_file(stdout_stream)
    # Non-frozen Python invocation without TTY: treat redirected pipes/files/tests as CLI;
    # treat detached desktop launchers (/dev/null or closed stdio with no terminal) as non-terminal.
    return bool(_stream_is_pipe_or_file(stdin_stream) or _stream_is_pipe_or_file(stdout_stream))


def detect_launch_mode(
    args: Any,
    *,
    has_display: bool,
    has_pyside6: bool,
    is_tty: bool | None = None,
    platform: str | None = None,
    frozen: bool | None = None,
    win_console_procs: int | None = None,
    stdin_stream: Any = None,
    stdout_stream: Any = None,
    has_ctty: bool | None = None,
    fg_tty: bool | None = None,
) -> str:
    """Decide interface mode: ``'gui'``, ``'tui'``, or ``'plain'``.

    Rules:
    1. Explicit flags always win: ``--gui`` -> ``'gui'``; ``--tui`` -> ``'tui'``;
       ``--no-gui``/``--_daemon-child`` -> CLI.
    2. Started from a terminal -> CLI (``'tui'`` if TTY else ``'plain'``).
    3. Started outside a terminal (e.g. double-clicked ``.exe`` or file manager / desktop launcher)
       -> ``'gui'`` when a desktop display and PySide6 are available, else ``'plain'``.
    """
    plat = platform if platform is not None else sys.platform
    in_stream = sys.stdin if stdin_stream is None else stdin_stream
    out_stream = sys.stdout if stdout_stream is None else stdout_stream
    if is_tty is None:
        with contextlib.suppress(Exception):
            is_tty = bool(in_stream and out_stream and in_stream.isatty() and out_stream.isatty())
        if is_tty is None:
            is_tty = False
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen

    if getattr(args, "daemon_child", False):
        return "plain"
    if getattr(args, "gui", False):
        return "gui"
    if getattr(args, "no_gui", False):
        return "tui" if (getattr(args, "tui", False) or is_tty) else "plain"
    if getattr(args, "tui", False):
        return "tui"

    # Explicit environment override for headless CI / scripting
    env_mode = os.environ.get("SLIDER_LAUNCH_MODE", "").strip().lower()
    if env_mode in ("gui", "tui", "plain"):
        return env_mode

    console_procs = (
        win_console_procs
        if win_console_procs is not None
        else (_win32_console_process_count() if plat == "win32" else None)
    )
    from_terminal = _launched_from_terminal_auto(
        platform=plat,
        is_tty=is_tty,
        frozen=is_frozen,
        win_console_procs=console_procs,
        stdin_stream=in_stream,
        stdout_stream=out_stream,
        has_ctty=has_ctty,
        fg_tty=fg_tty,
    )
    if not from_terminal and has_display and has_pyside6:
        return "gui"
    return "tui" if is_tty else "plain"
