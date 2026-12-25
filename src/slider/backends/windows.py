"""Pure-Python Win32 SendInput backend (no external dependencies required on Windows)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import contextlib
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

PT_TOUCH = 0x00000002
TOUCH_FEEDBACK_NONE = 0x00000003
POINTER_FLAG_INRANGE = 0x00000002
POINTER_FLAG_INCONTACT = 0x00000004
POINTER_FLAG_DOWN = 0x00010000
POINTER_FLAG_UPDATE = 0x00020000
POINTER_FLAG_UP = 0x00040000
TOUCH_MASK_CONTACTAREA = 0x00000001
TOUCH_MASK_ORIENTATION = 0x00000002
TOUCH_MASK_PRESSURE = 0x00000004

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


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_int32),
        ("top", ctypes.c_int32),
        ("right", ctypes.c_int32),
        ("bottom", ctypes.c_int32),
    ]


class POINTER_INFO(ctypes.Structure):
    _fields_ = [
        ("pointerType", ctypes.c_uint32),
        ("pointerId", ctypes.c_uint32),
        ("frameId", ctypes.c_uint32),
        ("pointerFlags", ctypes.c_uint32),
        ("sourceDevice", ctypes.c_void_p),
        ("hwndTarget", ctypes.c_void_p),
        ("ptPixelLocation", _POINT),
        ("ptHimetricLocation", _POINT),
        ("ptPixelLocationRaw", _POINT),
        ("ptHimetricLocationRaw", _POINT),
        ("dwTime", ctypes.c_uint32),
        ("historyCount", ctypes.c_uint32),
        ("InputData", ctypes.c_int32),
        ("dwKeyStates", ctypes.c_uint32),
        ("PerformanceCount", ctypes.c_uint64),
        ("ButtonChangeType", ctypes.c_int32),
    ]


class POINTER_TOUCH_INFO(ctypes.Structure):
    _fields_ = [
        ("pointerInfo", POINTER_INFO),
        ("touchFlags", ctypes.c_uint32),
        ("touchMask", ctypes.c_uint32),
        ("rcContact", _RECT),
        ("rcContactRaw", _RECT),
        ("orientation", ctypes.c_uint32),
        ("pressure", ctypes.c_uint32),
    ]


def build_touch_pinch_contacts(
    cx: int,
    cy: int,
    half_span: int,
    flags: int,
) -> tuple[POINTER_TOUCH_INFO, POINTER_TOUCH_INFO]:
    """Build two symmetric Win32 ``POINTER_TOUCH_INFO`` contacts around ``(cx, cy)``."""
    contacts: list[POINTER_TOUCH_INFO] = []
    for idx, x_pos in enumerate((cx - half_span, cx + half_span)):
        contact = POINTER_TOUCH_INFO()
        contact.pointerInfo.pointerType = PT_TOUCH
        contact.pointerInfo.pointerId = idx
        contact.pointerInfo.pointerFlags = flags
        contact.pointerInfo.ptPixelLocation = _POINT(x_pos, cy)
        contact.touchMask = TOUCH_MASK_CONTACTAREA | TOUCH_MASK_ORIENTATION | TOUCH_MASK_PRESSURE
        contact.rcContact = _RECT(x_pos - 2, cy - 2, x_pos + 2, cy + 2)
        contact.orientation = 90
        contact.pressure = 32000
        contacts.append(contact)
    return (contacts[0], contacts[1])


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


def build_mouse_abs_event(abs_x: int, abs_y: int) -> INPUT:
    """Build an absolute virtual-desktop Win32 ``INPUT_MOUSE`` move event (0..65535)."""
    return INPUT(
        type=INPUT_MOUSE,
        mi=MOUSEINPUT(
            dx=max(0, min(65535, int(abs_x))),
            dy=max(0, min(65535, int(abs_y))),
            mouseData=0,
            dwFlags=MOUSEEVENTF_MOVE | 0x8000 | 0x4000,
            time=0,
            dwExtraInfo=0,
        ),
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
        self._touch_ready: bool | None = None
        self._pinch_active = False
        self._pinch_center = (500, 500)
        self._pinch_half = 70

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
            if hasattr(user32, "GetCursorPos"):
                user32.GetCursorPos.argtypes = (ctypes.POINTER(_POINT),)
                user32.GetCursorPos.restype = ctypes.c_int
            if hasattr(user32, "InitializeTouchInjection"):
                user32.InitializeTouchInjection.argtypes = (ctypes.c_uint32, ctypes.c_uint32)
                user32.InitializeTouchInjection.restype = ctypes.c_int
            if hasattr(user32, "InjectTouchInput"):
                user32.InjectTouchInput.argtypes = (
                    ctypes.c_uint32,
                    ctypes.POINTER(POINTER_TOUCH_INFO),
                )
                user32.InjectTouchInput.restype = ctypes.c_int
            self._user32 = user32

    def stop(self) -> None:
        if self._pinch_active:
            with contextlib.suppress(Exception):
                self.pinch_zoom("end", 1.0)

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

    def move_mouse_abs(
        self,
        norm_x: float,
        norm_y: float,
        *,
        bounds: tuple[int, int, int, int] | None = None,
    ) -> None:
        if self._user32 is None:
            self.start()
        nx = min(1.0, max(0.0, float(norm_x)))
        ny = min(1.0, max(0.0, float(norm_y)))
        if bounds is not None and bounds[2] > 0 and bounds[3] > 0 and self._user32 is not None:
            vx = int(self._user32.GetSystemMetrics(76))
            vy = int(self._user32.GetSystemMetrics(77))
            vw = max(1, int(self._user32.GetSystemMetrics(78)))
            vh = max(1, int(self._user32.GetSystemMetrics(79)))
            px = bounds[0] + nx * max(1, bounds[2] - 1)
            py = bounds[1] + ny * max(1, bounds[3] - 1)
            ax = round(((px - vx) / max(1, vw - 1)) * 65535.0)
            ay = round(((py - vy) / max(1, vh - 1)) * 65535.0)
        else:
            ax = round(nx * 65535.0)
            ay = round(ny * 65535.0)
        self._dispatch_inputs([build_mouse_abs_event(ax, ay)])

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

    def _ensure_touch_injection(self) -> bool:
        if self._touch_ready is not None:
            return self._touch_ready
        if self._user32 is None:
            self.start()
        u32 = self._user32
        if u32 is None or not (
            hasattr(u32, "InitializeTouchInjection")
            and hasattr(u32, "InjectTouchInput")
            and hasattr(u32, "GetCursorPos")
        ):
            self._touch_ready = False
            return False
        try:
            self._touch_ready = bool(u32.InitializeTouchInjection(2, TOUCH_FEEDBACK_NONE))
        except Exception:
            self._touch_ready = False
        return self._touch_ready

    def _inject_pinch_frame(self, half_span: int, flags: int) -> bool:
        u32 = self._user32
        if u32 is None:
            return False
        cx, cy = self._pinch_center
        c0, c1 = build_touch_pinch_contacts(cx, cy, half_span, flags)
        arr = (POINTER_TOUCH_INFO * 2)(c0, c1)
        try:
            return bool(u32.InjectTouchInput(2, arr))
        except Exception:
            return False

    def pinch_zoom(self, phase: str, scale: float = 1.0) -> None:
        """Inject native 2-finger Win32 touch pinch for smooth visual-viewport zoom."""
        if not self._ensure_touch_injection():
            super().pinch_zoom(phase, scale)
            return
        u32 = self._user32
        if u32 is None:
            return
        clamped_scale = min(5.0, max(0.2, float(scale)))
        if phase == "begin":
            pt = _POINT(500, 500)
            with contextlib.suppress(Exception):
                u32.GetCursorPos(ctypes.byref(pt))
            self._pinch_center = (max(120, int(pt.x)), max(120, int(pt.y)))
            self._pinch_half = 70
            ok = self._inject_pinch_frame(
                self._pinch_half,
                POINTER_FLAG_DOWN | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT,
            )
            self._pinch_active = ok
            if not ok:
                super().pinch_zoom(phase, scale)
            return
        if phase == "update":
            if not self._pinch_active:
                self.pinch_zoom("begin", 1.0)
                if not self._pinch_active:
                    super().pinch_zoom(phase, scale)
                    return
            self._pinch_half = max(16, min(360, round(70.0 * clamped_scale)))
            if not self._inject_pinch_frame(
                self._pinch_half,
                POINTER_FLAG_UPDATE | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT,
            ):
                self._pinch_active = False
            return
        if phase == "end" and self._pinch_active:
            self._inject_pinch_frame(self._pinch_half, POINTER_FLAG_UP)
            self._pinch_active = False

    def zoom(self, delta: int) -> None:
        if delta == 0:
            return
        if self._user32 is None:
            self.start()
        self._dispatch_inputs(build_zoom_events(delta, scancode_lookup=self._lookup_scancode))
