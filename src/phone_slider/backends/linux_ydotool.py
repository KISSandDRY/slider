"""Linux Wayland/universal input backend using ``ydotool`` with managed ``ydotoold``."""

from __future__ import annotations

import atexit
from collections.abc import Sequence
import errno
import logging
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time

from .base import (
    BackendError,
    InputBackend,
    normalize_combo,
    run_input_command,
    try_linux_mpris_media,
)

logger = logging.getLogger(__name__)

# Linux evdev keycodes from <linux/input-event-codes.h>
LINUX_KEYCODES: dict[str, int] = {
    "escape": 1,
    "1": 2,
    "2": 3,
    "3": 4,
    "4": 5,
    "5": 6,
    "6": 7,
    "7": 8,
    "8": 9,
    "9": 10,
    "0": 11,
    "backspace": 14,
    "tab": 15,
    "q": 16,
    "w": 17,
    "e": 18,
    "r": 19,
    "t": 20,
    "y": 21,
    "u": 22,
    "i": 23,
    "o": 24,
    "p": 25,
    "enter": 28,
    "ctrl": 29,
    "a": 30,
    "s": 31,
    "d": 32,
    "f": 33,
    "g": 34,
    "h": 35,
    "j": 36,
    "k": 37,
    "l": 38,
    "shift": 42,
    "z": 44,
    "x": 45,
    "c": 46,
    "v": 47,
    "b": 48,
    "n": 49,
    "m": 50,
    "alt": 56,
    "space": 57,
    "f1": 59,
    "f2": 60,
    "f3": 61,
    "f4": 62,
    "f5": 63,
    "f6": 64,
    "f7": 65,
    "f8": 66,
    "f9": 67,
    "f10": 68,
    "f11": 87,
    "f12": 88,
    "home": 102,
    "up": 103,
    "page_up": 104,
    "left": 105,
    "right": 106,
    "end": 107,
    "down": 108,
    "page_down": 109,
    "delete": 111,
    "mute": 113,
    "volume_down": 114,
    "volume_up": 115,
    "super": 125,
    "media_next": 163,
    "media_play_pause": 164,
    "media_prev": 165,
}


def is_unix_socket_alive(path: Path) -> bool:
    """Return True if a Unix domain socket exists and accepts a connection."""
    if not path.exists():
        return False
    for sock_type in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
        try:
            with socket.socket(socket.AF_UNIX, sock_type) as sock:
                sock.connect(str(path))
                return True
        except OSError as exc:
            if exc.errno == errno.EPROTOTYPE:
                continue
            return False
    return False


def candidate_ydotool_sockets() -> list[Path]:
    """Return candidate paths where an existing ``ydotoold`` socket might live."""
    candidates: list[Path] = []
    env_sock = os.environ.get("YDOTOOL_SOCKET")
    if env_sock:
        candidates.append(Path(env_sock))
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR")
    if xdg_runtime:
        candidates.append(Path(xdg_runtime) / ".ydotool_socket")
    candidates.append(Path("/tmp/.ydotool_socket"))
    return candidates


def resolve_ydotool_keycodes(keys: Sequence[str]) -> list[str]:
    """Convert canonical key names into ``ydotool key`` press/release arguments."""
    normalized = normalize_combo(keys)
    codes: list[int] = []
    for key in normalized:
        try:
            codes.append(LINUX_KEYCODES[key])
        except KeyError as exc:
            raise BackendError(f"Unsupported key for ydotool backend: {key!r}") from exc

    events = [f"{code}:1" for code in codes]
    events.extend(f"{code}:0" for code in reversed(codes))
    return events


_YDOTOOL_MOUSE_BUTTONS: dict[str, str] = {
    "left": "0xC0",
    "right": "0xC1",
    "middle": "0xC2",
}


class YdotoolBackend(InputBackend):
    """Linux input backend using ``ydotool`` and auto-managing ``ydotoold`` if needed."""

    name = "ydotool"

    def __init__(
        self,
        *,
        auto_start_daemon: bool = True,
        startup_timeout: float = 3.0,
    ) -> None:
        self._auto_start_daemon = auto_start_daemon
        self._startup_timeout = startup_timeout
        self._ydotool_bin: str | None = None
        self._socket_path: Path | None = None
        self._ydotool_env: dict[str, str] | None = None
        self._daemon_proc: subprocess.Popen[bytes] | None = None
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._atexit_registered = False

    @property
    def managed_daemon(self) -> bool:
        """Whether this backend spawned and owns the ``ydotoold`` process."""
        return self._daemon_proc is not None

    def start(self) -> None:
        self._ydotool_bin = shutil.which("ydotool")
        if not self._ydotool_bin:
            raise BackendError(
                "'ydotool' binary not found in PATH. Install ydotool (e.g. 'pacman -S ydotool' or 'apt install ydotool')."
            )

        for candidate in candidate_ydotool_sockets():
            if is_unix_socket_alive(candidate):
                self._set_socket(candidate)
                logger.info("Connected to existing ydotoold socket at %s", candidate)
                return

        if not self._auto_start_daemon:
            raise BackendError(
                "No running ydotoold socket found and auto-start is disabled. "
                "Start 'ydotoold' manually or remove '--no-ydotoold'."
            )

        self._start_managed_daemon()

    def _set_socket(self, socket_path: Path) -> None:
        self._socket_path = socket_path
        env = os.environ.copy()
        env["YDOTOOL_SOCKET"] = str(socket_path)
        self._ydotool_env = env

    def _start_managed_daemon(self) -> None:
        ydotoold_bin = shutil.which("ydotoold")
        if not ydotoold_bin:
            raise BackendError("No running ydotoold socket found and 'ydotoold' binary is not in PATH.")

        runtime_root = os.environ.get("XDG_RUNTIME_DIR")
        base_dir = runtime_root if runtime_root and os.access(runtime_root, os.W_OK) else None
        self._temp_dir = tempfile.TemporaryDirectory(prefix="phone-slider-", dir=base_dir)
        socket_path = Path(self._temp_dir.name) / "ydotool.sock"

        logger.info("Starting managed ydotoold daemon at %s", socket_path)
        proc = subprocess.Popen(
            [ydotoold_bin, "--socket-path", str(socket_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        self._daemon_proc = proc

        poll_delay = 0.01
        deadline = time.monotonic() + self._startup_timeout
        while time.monotonic() < deadline:
            if is_unix_socket_alive(socket_path):
                self._set_socket(socket_path)
                if not self._atexit_registered:
                    atexit.register(self.stop)
                    self._atexit_registered = True
                logger.info("Managed ydotoold daemon is ready (pid=%s).", proc.pid)
                return
            if proc.poll() is not None:
                break
            time.sleep(poll_delay)
            poll_delay = min(poll_delay * 2, 0.05)

        stderr_text = ""
        if proc.poll() is not None and proc.stderr is not None:
            stderr_text = proc.stderr.read().decode(errors="replace").strip()
        self.stop()
        hint = (
            "Ensure your user has write access to /dev/uinput (e.g. udev rule or 'input' group), "
            "or enable 'systemctl --user enable --now ydotool'."
        )
        detail = f" Details: {stderr_text}" if stderr_text else ""
        raise BackendError(f"Failed to start ydotoold automatically.{detail} {hint}")

    def stop(self) -> None:
        proc = self._daemon_proc
        self._daemon_proc = None
        if proc is not None and proc.poll() is None:
            logger.info("Stopping managed ydotoold daemon (pid=%s)", proc.pid)
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        if proc is not None and proc.stderr is not None:
            proc.stderr.close()

        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def _ensure_ready(self) -> str:
        if self._ydotool_bin is None:
            self.start()
        assert self._ydotool_bin is not None
        if self._daemon_proc is not None and self._daemon_proc.poll() is not None:
            raise BackendError("Managed ydotoold daemon exited unexpectedly.")
        return self._ydotool_bin

    def press_keys(self, keys: Sequence[str]) -> None:
        if try_linux_mpris_media(keys):
            return
        ydotool_bin = self._ensure_ready()
        args = resolve_ydotool_keycodes(keys)
        run_input_command(
            [ydotool_bin, "key", *args],
            tool_name="ydotool",
            env=self._ydotool_env,
        )

    def type_text(self, text: str) -> None:
        if not text:
            return
        if not text.isascii():
            wtype_bin = shutil.which("wtype")
            if wtype_bin:
                run_input_command([wtype_bin, "-"], tool_name="wtype", input_text=text)
                return
        ydotool_bin = self._ensure_ready()
        run_input_command(
            [ydotool_bin, "type", "-d", "4", "-f", "-"],
            tool_name="ydotool",
            env=self._ydotool_env,
            input_text=text,
        )

    def move_mouse(self, dx: int, dy: int) -> None:
        if dx == 0 and dy == 0:
            return
        ydotool_bin = self._ensure_ready()
        run_input_command(
            [ydotool_bin, "mousemove", "-x", str(dx), "-y", str(dy)],
            tool_name="ydotool",
            env=self._ydotool_env,
        )

    def click_mouse(self, button: str = "left") -> None:
        ydotool_bin = self._ensure_ready()
        try:
            code = _YDOTOOL_MOUSE_BUTTONS[button]
        except KeyError as exc:
            raise BackendError(f"Unsupported mouse button {button!r}.") from exc
        run_input_command(
            [ydotool_bin, "click", code],
            tool_name="ydotool",
            env=self._ydotool_env,
        )

    def scroll_mouse(self, dy: int) -> None:
        if dy == 0:
            return
        ydotool_bin = self._ensure_ready()
        run_input_command(
            [ydotool_bin, "mousemove", "-w", "-x", "0", "-y", str(dy)],
            tool_name="ydotool",
            env=self._ydotool_env,
        )
