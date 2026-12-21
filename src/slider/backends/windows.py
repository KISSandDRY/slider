"""Pure-Python Win32 SendInput backend (no external dependencies required on Windows)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import ctypes
import logging
import sys
from typing import Any

from .base import BackendError, InputBackend, normalize_combo

logger = logging.getLogger(__name__)

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MAPVK_VK_TO_VSC = 0

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000
WHEEL_DELTA = 120

_MOUSE_BUTTON_FLAGS: dict[str, tuple[int, int]] = {
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
}

EXTENDED_VKS = frozenset(
    {
        0x21,  # VK_PRIOR (Page Up)
        0x22,  # VK_NEXT (Page Down)
        0x23,  # VK_END
        0x24,  # VK_HOME
        0x25,  # VK_LEFT
        0x26,  # VK_UP
        0x27,  # VK_RIGHT
        0x28,  # VK_DOWN
        0x2D,  # VK_INSERT
        0x2E,  # VK_DELETE
        0x5B,  # VK_LWIN
        0xAD,  # VK_VOLUME_MUTE
        0xAE,  # VK_VOLUME_DOWN
        0xAF,  # VK_VOLUME_UP
        0xB0,  # VK_MEDIA_NEXT_TRACK
        0xB1,  # VK_MEDIA_PREV_TRACK
        0xB3,  # VK_MEDIA_PLAY_PAUSE
    }
)

WIN32_VK_CODES: dict[str, int] = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "escape": 0x1B,
    "space": 0x20,
    "page_up": 0x21,
    "page_down": 0x22,
    "end": 0x23,
    "home": 0x24,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "insert": 0x2D,
    "delete": 0x2E,
    "super": 0x5B,
    "mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_play_pause": 0xB3,
    "equal": 0xBB,
    "minus": 0xBD,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    **{chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)},
}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_int32),
        ("dy", ctypes.c_int32),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_input",)
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("_input", _INPUT_UNION),
    ]


def resolve_vk(key: str) -> int:
    """Resolve a canonical key name to a Win32 Virtual-Key code."""
    try:
        return WIN32_VK_CODES[key]
    except KeyError as exc:
        raise BackendError(f"Unsupported key for Windows SendInput backend: {key!r}") from exc


def build_key_events(
    keys: Sequence[str],
    *,
    scancode_lookup: Callable[[int], int] | None = None,
) -> list[INPUT]:
    """Build Win32 INPUT press/release structs for a key or combination."""
    normalized = normalize_combo(keys)
    vks = [resolve_vk(k) for k in normalized]

    events: list[INPUT] = []

    def _append_event(vk: int, key_up: bool) -> None:
        flags = KEYEVENTF_KEYUP if key_up else 0
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        scan = scancode_lookup(vk) if scancode_lookup is not None else 0
        events.append(
            INPUT(
                type=INPUT_KEYBOARD,
                ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0),
            )
        )

    for vk in vks:
        _append_event(vk, key_up=False)
    for vk in reversed(vks):
        _append_event(vk, key_up=True)
    return events


def build_unicode_events(text: str) -> list[INPUT]:
    """Build Win32 ``KEYEVENTF_UNICODE`` down+up ``INPUT`` structures for arbitrary UTF-16 text."""
    encoded = text.encode("utf-16-le")
    events: list[INPUT] = []
    for idx in range(0, len(encoded), 2):
        code_unit = int.from_bytes(encoded[idx : idx + 2], "little")
        events.extend(
            INPUT(
                type=INPUT_KEYBOARD,
                ki=KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=flags, time=0, dwExtraInfo=0),
            )
            for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
        )
    return events


def build_mouse_move_event(dx: int, dy: int) -> INPUT:
    """Build a relative Win32 ``INPUT_MOUSE`` move event."""
    return INPUT(
        type=INPUT_MOUSE,
        mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=0),
    )


def build_mouse_button_event(button: str, *, is_down: bool) -> INPUT:
    """Build a single Win32 ``INPUT_MOUSE`` button press or release event."""
    try:
        down_flag, up_flag = _MOUSE_BUTTON_FLAGS[button]
    except KeyError as exc:
        raise BackendError(f"Unsupported mouse button {button!r}.") from exc
    return INPUT(
        type=INPUT_MOUSE,
        mi=MOUSEINPUT(
            dx=0,
            dy=0,
            mouseData=0,
            dwFlags=down_flag if is_down else up_flag,
            time=0,
            dwExtraInfo=0,
        ),
    )


def build_mouse_click_events(button: str) -> list[INPUT]:
    """Build Win32 ``INPUT_MOUSE`` down+up events for *button*."""
    return [
        build_mouse_button_event(button, is_down=True),
        build_mouse_button_event(button, is_down=False),
    ]


def build_mouse_scroll_event(dy: int) -> INPUT:
    """Build a vertical Win32 ``MOUSEEVENTF_WHEEL`` event."""
    wheel_data = ctypes.c_uint32(dy * WHEEL_DELTA).value
    return INPUT(
        type=INPUT_MOUSE,
        mi=MOUSEINPUT(
            dx=0, dy=0, mouseData=wheel_data, dwFlags=MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=0
        ),
    )


def build_mouse_scroll_events(dy: int, dx: int = 0) -> list[INPUT]:
    """Build vertical and/or horizontal Win32 wheel events."""
    events: list[INPUT] = []
    if dy:
        events.append(build_mouse_scroll_event(dy))
    if dx:
        # Win32 MOUSEEVENTF_HWHEEL: positive tilts/scrolls right, negative left.
        hwheel_data = ctypes.c_uint32(dx * WHEEL_DELTA).value
        events.append(
            INPUT(
                type=INPUT_MOUSE,
                mi=MOUSEINPUT(
                    dx=0,
                    dy=0,
                    mouseData=hwheel_data,
                    dwFlags=MOUSEEVENTF_HWHEEL,
                    time=0,
                    dwExtraInfo=0,
                ),
            )
        )
    return events


def build_zoom_events(
    delta: int,
    *,
    scancode_lookup: Callable[[int], int] | None = None,
) -> list[INPUT]:
    """Build an atomic ``Ctrl + Wheel`` Win32 zoom sequence."""
    ctrl_vk = WIN32_VK_CODES["ctrl"]
    scan = scancode_lookup(ctrl_vk) if scancode_lookup is not None else 0
    return [
        INPUT(
            type=INPUT_KEYBOARD,
            ki=KEYBDINPUT(wVk=ctrl_vk, wScan=scan, dwFlags=0, time=0, dwExtraInfo=0),
        ),
        build_mouse_scroll_event(delta),
        INPUT(
            type=INPUT_KEYBOARD,
            ki=KEYBDINPUT(wVk=ctrl_vk, wScan=scan, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0),
        ),
    ]


class WindowsSendInputBackend(InputBackend):
    """Windows input backend using ``user32.SendInput`` via ``ctypes``."""

    name = "windows"

    def __init__(self, user32: Any | None = None) -> None:
        self._user32 = user32

    def start(self) -> None:
        if self._user32 is None:
            if sys.platform != "win32":
                raise BackendError("Windows SendInput backend can only run on Windows.")
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.SendInput.argtypes = (
                ctypes.c_uint,
                ctypes.POINTER(INPUT),
                ctypes.c_int,
            )
            user32.SendInput.restype = ctypes.c_uint
            user32.MapVirtualKeyW.argtypes = (ctypes.c_uint, ctypes.c_uint)
            user32.MapVirtualKeyW.restype = ctypes.c_uint
            self._user32 = user32

    def _lookup_scancode(self, vk: int) -> int:
        if self._user32 is None:
            return 0
        return int(self._user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC))

    def _dispatch_inputs(self, events: Sequence[INPUT]) -> int:
        if self._user32 is None:
            self.start()
        if self._user32 is None:
            raise BackendError("Windows SendInput backend is not initialized.")
        array_type = INPUT * len(events)
        payload = array_type(*events)
        sent = int(self._user32.SendInput(len(events), payload, ctypes.sizeof(INPUT)))
        if sent != len(events):
            err = getattr(ctypes, "get_last_error", lambda: 0)() if sys.platform == "win32" else 0
            raise BackendError(f"SendInput dispatched {sent}/{len(events)} events (WinError={err}).")
        return sent

    def press_keys(self, keys: Sequence[str]) -> None:
        if self._user32 is None:
            self.start()
        events = build_key_events(keys, scancode_lookup=self._lookup_scancode)
        sent = self._dispatch_inputs(events)
        logger.debug("SendInput dispatched %d events for keys=%s", sent, list(keys))

    def type_text(self, text: str) -> None:
        if not text:
            return
        events = build_unicode_events(text)
        if events:
            self._dispatch_inputs(events)

    def move_mouse(self, dx: int, dy: int) -> None:
        if dx == 0 and dy == 0:
            return
        self._dispatch_inputs([build_mouse_move_event(dx, dy)])

    def click_mouse(self, button: str = "left") -> None:
        self._dispatch_inputs(build_mouse_click_events(button))

    def mouse_down(self, button: str = "left") -> None:
        self._dispatch_inputs([build_mouse_button_event(button, is_down=True)])

    def mouse_up(self, button: str = "left") -> None:
        self._dispatch_inputs([build_mouse_button_event(button, is_down=False)])

    def scroll_mouse(self, dy: int, dx: int = 0) -> None:
        events = build_mouse_scroll_events(dy, dx)
        if events:
            self._dispatch_inputs(events)

    def zoom(self, delta: int) -> None:
        if delta == 0:
            return
        if self._user32 is None:
            self.start()
        self._dispatch_inputs(build_zoom_events(delta, scancode_lookup=self._lookup_scancode))
