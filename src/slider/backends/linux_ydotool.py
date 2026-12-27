"""Linux Wayland/universal input backend using ``ydotool`` with managed ``ydotoold``."""

from __future__ import annotations

import atexit
from collections.abc import Callable, Sequence
import contextlib
import ctypes
import errno
import logging
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import IO

from .base import (
    BackendError,
    InputBackend,
    normalize_combo,
    run_input_command,
    try_linux_clipboard_type,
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
    "minus": 12,
    "equal": 13,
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
    "insert": 110,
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
    """Return True if a trusted Unix domain socket exists and accepts a connection."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    # Reject symlinked or untrusted-user sockets (especially in world-writable /tmp).
    if path.parent == Path("/tmp") and hasattr(os, "getuid") and st.st_uid not in (0, os.getuid()):
        return False
    af_unix = getattr(socket, "AF_UNIX", None)
    if af_unix is None:  # Windows Python builds without Unix domain sockets
        return False
    for sock_type in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
        try:
            with socket.socket(af_unix, sock_type) as sock:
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
_YDOTOOL_MOUSE_DOWN: dict[str, str] = {
    "left": "0x40",
    "right": "0x41",
    "middle": "0x42",
}
_YDOTOOL_MOUSE_UP: dict[str, str] = {
    "left": "0x80",
    "right": "0x81",
    "middle": "0x82",
}

_EV_SYN = 0x00
_EV_KEY = 0x01
_EV_REL = 0x02
_EV_ABS = 0x03
_SYN_REPORT = 0x00
_REL_X = 0x00
_REL_Y = 0x01
_REL_HWHEEL = 0x06
_REL_WHEEL = 0x08
_ABS_X = 0x00
_ABS_Y = 0x01
_ABS_MT_SLOT = 0x2F
_ABS_MT_POSITION_X = 0x35
_ABS_MT_POSITION_Y = 0x36
_ABS_MT_TRACKING_ID = 0x39
_BTN_TOOL_FINGER = 0x145
_BTN_TOUCH = 0x14A
_BTN_TOOL_DOUBLETAP = 0x14D
_INPUT_PROP_POINTER = 0x00
_INPUT_PROP_BUTTONPAD = 0x02
_KEY_LEFTCTRL = 29
_UINPUT_MOUSE_BTNS: dict[str, int] = {
    "left": 0x110,
    "right": 0x111,
    "middle": 0x112,
}
_UI_DEV_CREATE = 0x5501
_UI_DEV_DESTROY = 0x5502
_UI_DEV_SETUP = 0x405C5503
_UI_ABS_SETUP = 0x401C5504
_UI_SET_EVBIT = 0x40045564
_UI_SET_KEYBIT = 0x40045565
_UI_SET_RELBIT = 0x40045566
_UI_SET_ABSBIT = 0x40045567
_UI_SET_PROPBIT = 0x4004556E


class _InputEvent(ctypes.Structure):
    _fields_ = [
        ("tv_sec", ctypes.c_long),
        ("tv_usec", ctypes.c_long),
        ("type", ctypes.c_uint16),
        ("code", ctypes.c_uint16),
        ("value", ctypes.c_int32),
    ]


class _UInputUserDev(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char * 80),
        ("bustype", ctypes.c_uint16),
        ("vendor", ctypes.c_uint16),
        ("product", ctypes.c_uint16),
        ("version", ctypes.c_uint16),
        ("ff_effects_max", ctypes.c_uint32),
        ("absmax", ctypes.c_int32 * 64),
        ("absmin", ctypes.c_int32 * 64),
        ("absfuzz", ctypes.c_int32 * 64),
        ("absflat", ctypes.c_int32 * 64),
    ]


class _UInputMouse:
    """Direct ``/dev/uinput`` virtual mouse avoiding per-event ``ydotool`` subprocess spawns."""

    def __init__(self, fd: int) -> None:
        self._fd: int | None = fd

    @classmethod
    def try_open(cls) -> _UInputMouse | None:
        if not sys.platform.startswith("linux"):
            return None
        try:
            import fcntl
        except ImportError:
            return None
        fd: int | None = None
        try:
            fd = os.open("/dev/uinput", os.O_WRONLY)
            for evbit in (_EV_SYN, _EV_KEY, _EV_REL):
                fcntl.ioctl(fd, _UI_SET_EVBIT, evbit)
            for btn in (*_UINPUT_MOUSE_BTNS.values(), _KEY_LEFTCTRL):
                fcntl.ioctl(fd, _UI_SET_KEYBIT, btn)
            for relbit in (_REL_X, _REL_Y, _REL_WHEEL, _REL_HWHEEL):
                fcntl.ioctl(fd, _UI_SET_RELBIT, relbit)

            dev = _UInputUserDev(
                name=b"Slider Virtual Mouse",
                bustype=0x03,  # BUS_USB
                vendor=0x1234,
                product=0x5678,
                version=1,
            )
            os.write(fd, bytes(dev))
            fcntl.ioctl(fd, _UI_DEV_CREATE)
            # Brief one-time settle so compositor/libinput attaches before first event.
            time.sleep(0.05)
            logger.info("Using direct /dev/uinput mouse device for low-latency pointer control.")
            return cls(fd)
        except OSError as exc:
            logger.debug("Direct /dev/uinput mouse unavailable (%s); falling back to ydotool.", exc)
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
            return None

    def _emit(self, events: list[tuple[int, int, int]]) -> None:
        if self._fd is None:
            raise OSError("uinput device is closed")
        buf = bytearray()
        for ev_type, code, value in (*events, (_EV_SYN, _SYN_REPORT, 0)):
            buf.extend(bytes(_InputEvent(0, 0, ev_type, code, value)))
        view = memoryview(buf)
        written = 0
        while written < len(view):
            try:
                n = os.write(self._fd, view[written:])
            except BlockingIOError:
                time.sleep(0.001)
                continue
            if n <= 0:
                raise OSError("short write to /dev/uinput")
            written += n

    def move(self, dx: int, dy: int) -> None:
        events: list[tuple[int, int, int]] = []
        if dx:
            events.append((_EV_REL, _REL_X, dx))
        if dy:
            events.append((_EV_REL, _REL_Y, dy))
        if events:
            self._emit(events)

    def click(self, button: str) -> None:
        code = _UINPUT_MOUSE_BTNS[button]
        self._emit([(_EV_KEY, code, 1)])
        self._emit([(_EV_KEY, code, 0)])

    def down(self, button: str) -> None:
        self._emit([(_EV_KEY, _UINPUT_MOUSE_BTNS[button], 1)])

    def up(self, button: str) -> None:
        self._emit([(_EV_KEY, _UINPUT_MOUSE_BTNS[button], 0)])

    def scroll(self, dy: int, dx: int = 0) -> None:
        events: list[tuple[int, int, int]] = []
        if dy:
            events.append((_EV_REL, _REL_WHEEL, dy))
        if dx:
            events.append((_EV_REL, _REL_HWHEEL, dx))
        if events:
            self._emit(events)

    def zoom(self, delta: int) -> None:
        if not delta:
            return
        self._emit([(_EV_KEY, _KEY_LEFTCTRL, 1)])
        try:
            self._emit([(_EV_REL, _REL_WHEEL, delta)])
        finally:
            self._emit([(_EV_KEY, _KEY_LEFTCTRL, 0)])

    def close(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is None:
            return
        try:
            import fcntl

            fcntl.ioctl(fd, _UI_DEV_DESTROY)
        except OSError:
            pass
        with contextlib.suppress(OSError):
            os.close(fd)


class _UInputTouchpad:
    """Direct ``/dev/uinput`` precision touchpad emitting native libinput 2-finger pinch gestures."""

    _CENTER_X = 500
    _CENTER_Y = 500
    _BASE_HALF = 150

    def __init__(self, fd: int) -> None:
        self._fd: int | None = fd
        self._pinch_active = False
        self._tracking_seq = 1

    @classmethod
    def try_open(cls) -> _UInputTouchpad | None:
        if not sys.platform.startswith("linux"):
            return None
        try:
            import fcntl
        except ImportError:
            return None
        fd: int | None = None
        try:
            fd = os.open("/dev/uinput", os.O_WRONLY)
            for evbit in (_EV_SYN, _EV_KEY, _EV_ABS):
                fcntl.ioctl(fd, _UI_SET_EVBIT, evbit)
            for keybit in (
                _UINPUT_MOUSE_BTNS["left"],
                _BTN_TOUCH,
                _BTN_TOOL_FINGER,
                _BTN_TOOL_DOUBLETAP,
            ):
                fcntl.ioctl(fd, _UI_SET_KEYBIT, keybit)
            for prop in (_INPUT_PROP_POINTER, _INPUT_PROP_BUTTONPAD):
                fcntl.ioctl(fd, _UI_SET_PROPBIT, prop)
            abs_specs = (
                (_ABS_X, 0, 1000, 10),
                (_ABS_Y, 0, 1000, 10),
                (_ABS_MT_SLOT, 0, 1, 0),
                (_ABS_MT_POSITION_X, 0, 1000, 10),
                (_ABS_MT_POSITION_Y, 0, 1000, 10),
                (_ABS_MT_TRACKING_ID, 0, 65535, 0),
            )
            for code, lo, hi, res in abs_specs:
                fcntl.ioctl(fd, _UI_SET_ABSBIT, code)
                fcntl.ioctl(fd, _UI_ABS_SETUP, struct.pack("=HHiiiiii", code, 0, 0, lo, hi, 0, 0, res))
            setup = struct.pack("=HHHH80sI", 0x03, 0x1234, 0x5679, 1, b"Slider Virtual Touchpad", 0)
            fcntl.ioctl(fd, _UI_DEV_SETUP, setup)
            fcntl.ioctl(fd, _UI_DEV_CREATE)
            time.sleep(0.08)
            logger.info("Using direct /dev/uinput precision touchpad for optical pinch-to-zoom.")
            return cls(fd)
        except OSError as exc:
            logger.debug("Direct /dev/uinput touchpad unavailable (%s).", exc)
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
            return None

    def _emit(self, events: list[tuple[int, int, int]]) -> None:
        if self._fd is None:
            raise OSError("uinput touchpad is closed")
        buf = bytearray()
        for ev_type, code, value in (*events, (_EV_SYN, _SYN_REPORT, 0)):
            buf.extend(bytes(_InputEvent(0, 0, ev_type, code, value)))
        view = memoryview(buf)
        written = 0
        while written < len(view):
            n = os.write(self._fd, view[written:])
            if n <= 0:
                raise OSError("short write to /dev/uinput touchpad")
            written += n

    def _next_tid(self) -> int:
        self._tracking_seq = (self._tracking_seq % 60000) + 1
        return self._tracking_seq

    def pinch(self, phase: str, scale: float = 1.0) -> None:
        clamped = min(5.0, max(0.2, float(scale)))
        if phase == "begin":
            if self._pinch_active:
                self.pinch("end", 1.0)
            x0 = self._CENTER_X - self._BASE_HALF
            x1 = self._CENTER_X + self._BASE_HALF
            self._emit(
                [
                    (_EV_ABS, _ABS_MT_SLOT, 0),
                    (_EV_ABS, _ABS_MT_TRACKING_ID, self._next_tid()),
                    (_EV_ABS, _ABS_MT_POSITION_X, x0),
                    (_EV_ABS, _ABS_MT_POSITION_Y, self._CENTER_Y),
                    (_EV_ABS, _ABS_MT_SLOT, 1),
                    (_EV_ABS, _ABS_MT_TRACKING_ID, self._next_tid()),
                    (_EV_ABS, _ABS_MT_POSITION_X, x1),
                    (_EV_ABS, _ABS_MT_POSITION_Y, self._CENTER_Y),
                    (_EV_KEY, _BTN_TOUCH, 1),
                    (_EV_KEY, _BTN_TOOL_DOUBLETAP, 1),
                    (_EV_ABS, _ABS_X, x0),
                    (_EV_ABS, _ABS_Y, self._CENTER_Y),
                ]
            )
            self._pinch_active = True
            return
        if phase == "update":
            if not self._pinch_active:
                self.pinch("begin", 1.0)
            half = max(25, min(480, round(self._BASE_HALF * clamped)))
            x0 = self._CENTER_X - half
            x1 = self._CENTER_X + half
            self._emit(
                [
                    (_EV_ABS, _ABS_MT_SLOT, 0),
                    (_EV_ABS, _ABS_MT_POSITION_X, x0),
                    (_EV_ABS, _ABS_MT_SLOT, 1),
                    (_EV_ABS, _ABS_MT_POSITION_X, x1),
                    (_EV_ABS, _ABS_X, x0),
                ]
            )
            return
        if phase == "end" and self._pinch_active:
            self._emit(
                [
                    (_EV_ABS, _ABS_MT_SLOT, 0),
                    (_EV_ABS, _ABS_MT_TRACKING_ID, -1),
                    (_EV_ABS, _ABS_MT_SLOT, 1),
                    (_EV_ABS, _ABS_MT_TRACKING_ID, -1),
                    (_EV_KEY, _BTN_TOUCH, 0),
                    (_EV_KEY, _BTN_TOOL_DOUBLETAP, 0),
                ]
            )
            self._pinch_active = False

    def close(self) -> None:
        if self._pinch_active and self._fd is not None:
            with contextlib.suppress(OSError):
                self.pinch("end", 1.0)
        fd = self._fd
        self._fd = None
        if fd is None:
            return
        try:
            import fcntl

            fcntl.ioctl(fd, _UI_DEV_DESTROY)
        except OSError:
            pass
        with contextlib.suppress(OSError):
            os.close(fd)


class _UInputAbsPointer:
    """Direct ``/dev/uinput`` absolute virtual tablet for pixel-accurate Wayland tap-to-click."""

    _MAX_ABS = 32767
    _INPUT_PROP_DIRECT = 0x01

    def __init__(self, fd: int) -> None:
        self._fd: int | None = fd

    @classmethod
    def try_open(cls) -> _UInputAbsPointer | None:
        if not sys.platform.startswith("linux"):
            return None
        try:
            import fcntl
        except ImportError:
            return None
        fd: int | None = None
        try:
            fd = os.open("/dev/uinput", os.O_WRONLY)
            for evbit in (_EV_SYN, _EV_KEY, _EV_ABS):
                fcntl.ioctl(fd, _UI_SET_EVBIT, evbit)
            for keybit in (
                _UINPUT_MOUSE_BTNS["left"],
                _UINPUT_MOUSE_BTNS["right"],
                _UINPUT_MOUSE_BTNS["middle"],
            ):
                fcntl.ioctl(fd, _UI_SET_KEYBIT, keybit)
            # Do NOT set INPUT_PROP_DIRECT without BTN_TOUCH/BTN_TOOL_PEN: Wayland libinput
            # ignores EV_ABS on DIRECT devices lacking touch/pen bits, whereas a standard
            # QEMU-style absolute pointer (ABS_X + ABS_Y + BTN_LEFT) maps cleanly to screen coords.
            for code in (_ABS_X, _ABS_Y):
                fcntl.ioctl(fd, _UI_SET_ABSBIT, code)
                fcntl.ioctl(
                    fd,
                    _UI_ABS_SETUP,
                    struct.pack("=HHiiiiii", code, 0, 0, 0, cls._MAX_ABS, 0, 0, 0),
                )
            setup = struct.pack("=HHHH80sI", 0x03, 0x1234, 0x567A, 1, b"Slider Absolute Pointer", 0)
            fcntl.ioctl(fd, _UI_DEV_SETUP, setup)
            fcntl.ioctl(fd, _UI_DEV_CREATE)
            time.sleep(0.06)
            logger.info("Using direct /dev/uinput absolute pointer for tap-to-click.")
            return cls(fd)
        except OSError as exc:
            logger.debug("Direct /dev/uinput absolute pointer unavailable (%s).", exc)
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
            return None

    def _emit_events(self, events: tuple[tuple[int, int, int], ...]) -> None:
        if self._fd is None:
            raise OSError("uinput absolute pointer is closed")
        buf = bytearray()
        for ev_type, code, value in events:
            buf.extend(bytes(_InputEvent(0, 0, ev_type, code, value)))
        view = memoryview(buf)
        written = 0
        while written < len(view):
            n = os.write(self._fd, view[written:])
            if n <= 0:
                raise OSError("short write to /dev/uinput absolute pointer")
            written += n

    def move_abs(self, norm_x: float, norm_y: float) -> None:
        ax = max(0, min(self._MAX_ABS, round(min(1.0, max(0.0, norm_x)) * self._MAX_ABS)))
        ay = max(0, min(self._MAX_ABS, round(min(1.0, max(0.0, norm_y)) * self._MAX_ABS)))
        self._emit_events(((_EV_ABS, _ABS_X, ax), (_EV_ABS, _ABS_Y, ay), (_EV_SYN, _SYN_REPORT, 0)))

    def click(self, button: str = "left") -> None:
        code = _UINPUT_MOUSE_BTNS.get(button, _UINPUT_MOUSE_BTNS["left"])
        self._emit_events(((_EV_KEY, code, 1), (_EV_SYN, _SYN_REPORT, 0)))
        self._emit_events(((_EV_KEY, code, 0), (_EV_SYN, _SYN_REPORT, 0)))

    def down(self, button: str = "left") -> None:
        code = _UINPUT_MOUSE_BTNS.get(button, _UINPUT_MOUSE_BTNS["left"])
        self._emit_events(((_EV_KEY, code, 1), (_EV_SYN, _SYN_REPORT, 0)))

    def up(self, button: str = "left") -> None:
        code = _UINPUT_MOUSE_BTNS.get(button, _UINPUT_MOUSE_BTNS["left"])
        self._emit_events(((_EV_KEY, code, 0), (_EV_SYN, _SYN_REPORT, 0)))

    def close(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is None:
            return
        try:
            import fcntl

            fcntl.ioctl(fd, _UI_DEV_DESTROY)
        except OSError:
            pass
        with contextlib.suppress(OSError):
            os.close(fd)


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
        self._uinput_mouse: _UInputMouse | None = None
        self._uinput_probed = False
        self._uinput_touchpad: _UInputTouchpad | None = None
        self._uinput_touchpad_probed = False
        self._uinput_abs: _UInputAbsPointer | None = None
        self._uinput_abs_probed = False
        self._paste_keys: tuple[str, ...] = ("ctrl", "v")

    def set_terminal_focused(self, active: bool) -> None:
        self._paste_keys = ("ctrl", "shift", "v") if active else ("ctrl", "v")

    def _get_uinput_mouse(self) -> _UInputMouse | None:
        if not self._uinput_probed:
            self._uinput_probed = True
            self._uinput_mouse = _UInputMouse.try_open()
            if self._uinput_mouse is not None and not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True
        return self._uinput_mouse

    def _get_uinput_touchpad(self) -> _UInputTouchpad | None:
        if not self._uinput_touchpad_probed:
            self._uinput_touchpad_probed = True
            self._uinput_touchpad = _UInputTouchpad.try_open()
            if self._uinput_touchpad is not None and not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True
        return self._uinput_touchpad

    def _get_uinput_abs(self) -> _UInputAbsPointer | None:
        if not self._uinput_abs_probed:
            self._uinput_abs_probed = True
            self._uinput_abs = _UInputAbsPointer.try_open()
            if self._uinput_abs is not None and not self._atexit_registered:
                atexit.register(self.stop)
                self._atexit_registered = True
        return self._uinput_abs

    def _run_uinput(self, fn: Callable[[_UInputMouse], None]) -> bool:
        uinput = self._get_uinput_mouse()
        if uinput is None:
            return False
        try:
            fn(uinput)
            return True
        except OSError:
            uinput.close()
            self._uinput_mouse = None
            return False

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
                "Start 'ydotoold' manually or remove '--no-auto-daemon'."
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
        self._temp_dir = tempfile.TemporaryDirectory(prefix="slider-", dir=base_dir)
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
                if proc.stderr is not None:
                    self._start_stderr_drain(proc.stderr)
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

    @staticmethod
    def _start_stderr_drain(stream: IO[bytes]) -> None:
        def _drain() -> None:
            try:
                while stream.read(4096):
                    pass
            except (OSError, ValueError):
                pass
            finally:
                with contextlib.suppress(OSError, ValueError):
                    stream.close()

        threading.Thread(target=_drain, name="slider-ydotoold-stderr", daemon=True).start()

    def stop(self) -> None:
        if self._uinput_mouse is not None:
            self._uinput_mouse.close()
            self._uinput_mouse = None
        self._uinput_probed = False
        if self._uinput_touchpad is not None:
            self._uinput_touchpad.close()
            self._uinput_touchpad = None
        self._uinput_touchpad_probed = False
        if self._uinput_abs is not None:
            self._uinput_abs.close()
            self._uinput_abs = None
        self._uinput_abs_probed = False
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
            with contextlib.suppress(OSError, ValueError):
                proc.stderr.close()

        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None

    def _ensure_ready(self) -> str:
        if self._ydotool_bin is None:
            self.start()
        if self._ydotool_bin is None:
            raise BackendError("ydotool backend failed to initialize.")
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
            wtype_bin = shutil.which("wtype") if os.environ.get("WAYLAND_DISPLAY") else None
            if wtype_bin:
                try:
                    run_input_command([wtype_bin, "-"], tool_name="wtype", input_text=text)
                    return
                except BackendError as exc:
                    logger.debug("wtype failed for Unicode text (%s); trying clipboard fallback.", exc)
            if try_linux_clipboard_type(text, self.press_keys, paste_keys=self._paste_keys):
                return
            raise BackendError(
                "Typing non-ASCII characters on Linux requires 'wtype' or a clipboard utility "
                "('wl-copy' on Wayland, 'xclip'/'xsel' on X11)."
            )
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
        self._last_pointer_abs = False
        if self._run_uinput(lambda dev: dev.move(dx, dy)):
            return
        ydotool_bin = self._ensure_ready()
        run_input_command(
            [ydotool_bin, "mousemove", "-x", str(dx), "-y", str(dy)],
            tool_name="ydotool",
            env=self._ydotool_env,
        )

    @staticmethod
    def _resolve_abs_bounds(
        bounds: tuple[int, int, int, int] | None,
    ) -> tuple[int, int, int, int] | None:
        if bounds is not None and bounds[2] > 0 and bounds[3] > 0:
            return bounds
        try:
            from ..preview import list_available_monitors

            mons = list_available_monitors()
            primary = next(
                (
                    m
                    for m in mons
                    if m.get("primary")
                    and int(m.get("width") or 0) > 0
                    and int(m.get("height") or 0) > 0
                ),
                None,
            )
            chosen = primary or (
                mons[0]
                if mons and int(mons[0].get("width") or 0) > 0 and int(mons[0].get("height") or 0) > 0
                else None
            )
            if chosen is not None:
                return (
                    int(chosen.get("x") or 0),
                    int(chosen.get("y") or 0),
                    int(chosen.get("width") or 0),
                    int(chosen.get("height") or 0),
                )
        except Exception:
            return None
        return None

    @staticmethod
    def _run_warp_cmd(cmd: list[str]) -> bool:
        try:
            res = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=0.5,
                check=False,
            )
            return res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _try_compositor_move_abs(
        self,
        nx: float,
        ny: float,
        bounds: tuple[int, int, int, int] | None,
    ) -> bool:
        """Prefer compositor-native absolute cursor warp on Hyprland/Sway/X11 when available."""
        px_bounds = self._resolve_abs_bounds(bounds)
        if px_bounds is None:
            return False
        px = str(round(px_bounds[0] + nx * max(1, px_bounds[2] - 1)))
        py = str(round(px_bounds[1] + ny * max(1, px_bounds[3] - 1)))

        candidates: list[list[str]] = []
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            hyprctl = shutil.which("hyprctl")
            if hyprctl:
                candidates.append([hyprctl, "dispatch", "movecursor", px, py])
        if os.environ.get("SWAYSOCK"):
            swaymsg = shutil.which("swaymsg")
            if swaymsg:
                candidates.append([swaymsg, "seat", "-", "cursor", "set", px, py])
        if not os.environ.get("WAYLAND_DISPLAY") and os.environ.get("DISPLAY"):
            xdotool = shutil.which("xdotool")
            if xdotool:
                candidates.append([xdotool, "mousemove", "--sync", px, py])
        for cmd in candidates:
            if self._run_warp_cmd(cmd):
                self._last_pointer_abs = False
                return True
        return False

    def move_mouse_abs(
        self,
        norm_x: float,
        norm_y: float,
        *,
        bounds: tuple[int, int, int, int] | None = None,
    ) -> None:
        nx = min(1.0, max(0.0, float(norm_x)))
        ny = min(1.0, max(0.0, float(norm_y)))
        if self._try_compositor_move_abs(nx, ny, bounds):
            return
        abs_dev = self._get_uinput_abs()
        if abs_dev is not None:
            try:
                abs_dev.move_abs(nx, ny)
                self._last_pointer_abs = True
                return
            except OSError:
                abs_dev.close()
                self._uinput_abs = None
        self._last_pointer_abs = False
        ydotool_bin = self._ensure_ready()
        if bounds is not None and bounds[2] > 0 and bounds[3] > 0:
            px = round(bounds[0] + nx * max(1, bounds[2] - 1))
            py = round(bounds[1] + ny * max(1, bounds[3] - 1))
        else:
            px = round(nx * 1919)
            py = round(ny * 1079)
        run_input_command(
            [ydotool_bin, "mousemove", "--absolute", "-x", str(px), "-y", str(py)],
            tool_name="ydotool",
            env=self._ydotool_env,
        )

    def _run_uinput_abs_btn(self, op: Callable[[_UInputAbsPointer], None]) -> bool:
        if not getattr(self, "_last_pointer_abs", False):
            return False
        abs_dev = self._uinput_abs
        if abs_dev is None:
            return False
        try:
            op(abs_dev)
            return True
        except OSError:
            abs_dev.close()
            self._uinput_abs = None
            return False

    def click_mouse(self, button: str = "left") -> None:
        if button not in _YDOTOOL_MOUSE_BUTTONS:
            raise BackendError(f"Unsupported mouse button {button!r}.")
        if self._run_uinput_abs_btn(lambda dev: dev.click(button)):
            return
        if self._run_uinput(lambda dev: dev.click(button)):
            return
        ydotool_bin = self._ensure_ready()
        code = _YDOTOOL_MOUSE_BUTTONS[button]
        run_input_command(
            [ydotool_bin, "click", code],
            tool_name="ydotool",
            env=self._ydotool_env,
        )

    def mouse_down(self, button: str = "left") -> None:
        if button not in _YDOTOOL_MOUSE_DOWN:
            raise BackendError(f"Unsupported mouse button {button!r}.")
        if self._run_uinput_abs_btn(lambda dev: dev.down(button)):
            return
        if self._run_uinput(lambda dev: dev.down(button)):
            return
        ydotool_bin = self._ensure_ready()
        run_input_command(
            [ydotool_bin, "click", _YDOTOOL_MOUSE_DOWN[button]],
            tool_name="ydotool",
            env=self._ydotool_env,
        )

    def mouse_up(self, button: str = "left") -> None:
        if button not in _YDOTOOL_MOUSE_UP:
            raise BackendError(f"Unsupported mouse button {button!r}.")
        if self._run_uinput_abs_btn(lambda dev: dev.up(button)):
            return
        if self._run_uinput(lambda dev: dev.up(button)):
            return
        ydotool_bin = self._ensure_ready()
        run_input_command(
            [ydotool_bin, "click", _YDOTOOL_MOUSE_UP[button]],
            tool_name="ydotool",
            env=self._ydotool_env,
        )

    def scroll_mouse(self, dy: int, dx: int = 0) -> None:
        if dy == 0 and dx == 0:
            return
        if self._run_uinput(lambda dev: dev.scroll(dy, dx)):
            return
        ydotool_bin = self._ensure_ready()
        run_input_command(
            [ydotool_bin, "mousemove", "-w", "-x", str(dx), "-y", str(dy)],
            tool_name="ydotool",
            env=self._ydotool_env,
        )

    def pinch_zoom(self, phase: str, scale: float = 1.0) -> None:
        pad = self._get_uinput_touchpad()
        if pad is not None:
            try:
                pad.pinch(phase, scale)
                return
            except OSError:
                pad.close()
                self._uinput_touchpad = None
        super().pinch_zoom(phase, scale)

    def zoom(self, delta: int) -> None:
        if delta == 0:
            return
        if self._run_uinput(lambda dev: dev.zoom(delta)):
            return
        ydotool_bin = self._ensure_ready()
        run_input_command(
            [ydotool_bin, "key", f"{_KEY_LEFTCTRL}:1"],
            tool_name="ydotool",
            env=self._ydotool_env,
        )
        try:
            run_input_command(
                [ydotool_bin, "mousemove", "-w", "-x", "0", "-y", str(delta)],
                tool_name="ydotool",
                env=self._ydotool_env,
            )
        finally:
            run_input_command(
                [ydotool_bin, "key", f"{_KEY_LEFTCTRL}:0"],
                tool_name="ydotool",
                env=self._ydotool_env,
            )
