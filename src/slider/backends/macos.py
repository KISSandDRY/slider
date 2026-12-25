"""macOS input backend using CoreGraphics ``CGEvent`` via ``ctypes`` (plus ``osascript`` for media keys)."""

from __future__ import annotations

from collections.abc import Sequence
import ctypes
import ctypes.util
import logging
import sys
from typing import Any, cast

from .base import MODIFIER_KEYS, BackendError, InputBackend, normalize_combo, run_input_command

logger = logging.getLogger(__name__)

# Carbon/CoreGraphics virtual keycodes (<HIToolbox/Events.h>)
MACOS_KEYCODES: dict[str, int] = {
    "a": 0x00,
    "s": 0x01,
    "d": 0x02,
    "f": 0x03,
    "h": 0x04,
    "g": 0x05,
    "z": 0x06,
    "x": 0x07,
    "c": 0x08,
    "v": 0x09,
    "b": 0x0B,
    "q": 0x0C,
    "w": 0x0D,
    "e": 0x0E,
    "r": 0x0F,
    "y": 0x10,
    "t": 0x11,
    "1": 0x12,
    "2": 0x13,
    "3": 0x14,
    "4": 0x15,
    "6": 0x16,
    "5": 0x17,
    "9": 0x19,
    "7": 0x1A,
    "8": 0x1C,
    "0": 0x1D,
    "equal": 0x18,
    "minus": 0x1B,
    "o": 0x1F,
    "u": 0x20,
    "i": 0x22,
    "p": 0x23,
    "enter": 0x24,
    "l": 0x25,
    "j": 0x26,
    "k": 0x28,
    "n": 0x2D,
    "m": 0x2E,
    "tab": 0x30,
    "space": 0x31,
    "backspace": 0x33,
    "escape": 0x35,
    "insert": 0x72,
    "delete": 0x75,
    "super": 0x37,
    "shift": 0x38,
    "alt": 0x3A,
    "ctrl": 0x3B,
    "f5": 0x60,
    "f6": 0x61,
    "f7": 0x62,
    "f3": 0x63,
    "f8": 0x64,
    "f9": 0x65,
    "f11": 0x67,
    "f10": 0x6D,
    "f12": 0x6F,
    "home": 0x73,
    "page_up": 0x74,
    "end": 0x77,
    "f4": 0x76,
    "f2": 0x78,
    "page_down": 0x79,
    "f1": 0x7A,
    "left": 0x7B,
    "right": 0x7C,
    "down": 0x7D,
    "up": 0x7E,
}

# CGEventFlags masks
MACOS_MODIFIER_FLAGS: dict[str, int] = {
    "shift": 0x00020000,  # kCGEventFlagMaskShift
    "ctrl": 0x00040000,  # kCGEventFlagMaskControl
    "alt": 0x00080000,  # kCGEventFlagMaskAlternate
    "super": 0x00100000,  # kCGEventFlagMaskCommand
}


def _build_hid_media_jxa(nx_keytype: int) -> str:
    """Build a JXA script dispatching genuine macOS HID NSSystemDefined media events."""
    return (
        'ObjC.import("AppKit");'
        'ObjC.import("CoreGraphics");'
        f"var k={nx_keytype};"
        "[0x0A,0x0B].forEach(function(st){"
        "var d1=(k<<16)|(st<<8);"
        "var ev=$.NSEvent.otherEventWithTypeLocationModifierFlagsTimestampWindowNumberContextSubtypeData1Data2("
        "14,$.NSZeroPoint,st<<8,0,0,null,8,d1,-1);"
        "$.CGEventPost(0,ev.CGEvent);"
        "});"
    )


# Media / volume keys handled via AppleScript (volume) or JXA HID NSSystemDefined events (transport).
MACOS_MEDIA_SCRIPTS: dict[str, str] = {
    "volume_up": "set volume output volume ((output volume of (get volume settings)) + 6) --",
    "volume_down": "set volume output volume ((output volume of (get volume settings)) - 6) --",
    "mute": "set volume output muted (not (output muted of (get volume settings)))",
    "media_play_pause": _build_hid_media_jxa(16),  # NX_KEYTYPE_PLAY
    "media_next": _build_hid_media_jxa(17),  # NX_KEYTYPE_NEXT
    "media_prev": _build_hid_media_jxa(18),  # NX_KEYTYPE_PREVIOUS
}


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


_K_CG_HID_EVENT_TAP = 0
_K_CG_EVENT_LEFT_MOUSE_DOWN = 1
_K_CG_EVENT_LEFT_MOUSE_UP = 2
_K_CG_EVENT_RIGHT_MOUSE_DOWN = 3
_K_CG_EVENT_RIGHT_MOUSE_UP = 4
_K_CG_EVENT_MOUSE_MOVED = 5
_K_CG_EVENT_LEFT_MOUSE_DRAGGED = 6
_K_CG_EVENT_RIGHT_MOUSE_DRAGGED = 7
_K_CG_EVENT_OTHER_MOUSE_DOWN = 25
_K_CG_EVENT_OTHER_MOUSE_UP = 26
_K_CG_EVENT_OTHER_MOUSE_DRAGGED = 27
_K_CG_SCROLL_EVENT_UNIT_LINE = 1

_MACOS_MOUSE_BUTTONS: dict[str, tuple[int, int, int, int]] = {
    "left": (_K_CG_EVENT_LEFT_MOUSE_DOWN, _K_CG_EVENT_LEFT_MOUSE_UP, _K_CG_EVENT_LEFT_MOUSE_DRAGGED, 0),
    "right": (
        _K_CG_EVENT_RIGHT_MOUSE_DOWN,
        _K_CG_EVENT_RIGHT_MOUSE_UP,
        _K_CG_EVENT_RIGHT_MOUSE_DRAGGED,
        1,
    ),
    "middle": (
        _K_CG_EVENT_OTHER_MOUSE_DOWN,
        _K_CG_EVENT_OTHER_MOUSE_UP,
        _K_CG_EVENT_OTHER_MOUSE_DRAGGED,
        2,
    ),
}


def resolve_macos_events(keys: Sequence[str]) -> tuple[list[tuple[int, bool, int]], list[str]]:
    """Convert canonical keys into ``(keycode, key_down, flags)`` steps or media AppleScripts."""
    normalized = normalize_combo(keys)
    if len(normalized) == 1 and normalized[0] in MACOS_MEDIA_SCRIPTS:
        return [], [MACOS_MEDIA_SCRIPTS[normalized[0]]]

    modifiers = [k for k in normalized if k in MODIFIER_KEYS]
    non_modifiers = [k for k in normalized if k not in MODIFIER_KEYS]
    if not non_modifiers:
        raise BackendError(f"macOS backend requires at least one non-modifier key: {keys!r}")

    flags = 0
    for mod in modifiers:
        flags |= MACOS_MODIFIER_FLAGS[mod]

    steps: list[tuple[int, bool, int]] = []
    for key in non_modifiers:
        try:
            keycode = MACOS_KEYCODES[key]
        except KeyError as exc:
            raise BackendError(f"Unsupported key for macOS backend: {key!r}") from exc
        steps.append((keycode, True, flags))
        steps.append((keycode, False, flags))
    return steps, []


def is_macos_accessibility_trusted() -> bool:
    """Return True if the current process holds macOS Accessibility permission."""
    if sys.platform != "darwin":
        return False
    lib_path = ctypes.util.find_library("ApplicationServices")
    if not lib_path:
        return True
    try:
        app_services = ctypes.CDLL(lib_path)
        app_services.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(app_services.AXIsProcessTrusted())
    except OSError:
        return True


class MacOSBackend(InputBackend):
    """macOS input backend using CoreGraphics ``CGEvent`` (with ``osascript`` for media keys)."""

    name = "macos"

    def __init__(self, cg: Any | None = None, *, check_accessibility: bool = True) -> None:
        self._cg = cg
        self._cg_scroll2: Any | None = None
        self._pressed_button: str | None = None
        self._check_accessibility = check_accessibility

    def start(self) -> None:
        if self._cg is not None:
            return
        if sys.platform != "darwin":
            raise BackendError("macOS backend can only run on macOS (darwin).")

        if self._check_accessibility and not is_macos_accessibility_trusted():
            raise BackendError(
                "macOS Accessibility permission is required for keyboard control. "
                "Grant access in System Settings -> Privacy & Security -> Accessibility."
            )

        cg_path = ctypes.util.find_library("CoreGraphics")
        if not cg_path:
            raise BackendError("Could not locate CoreGraphics framework on macOS.")
        cg = ctypes.CDLL(cg_path)
        cg.CGEventCreateKeyboardEvent.argtypes = (ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool)
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventSetFlags.argtypes = (ctypes.c_void_p, ctypes.c_uint64)
        cg.CGEventCreate.argtypes = (ctypes.c_void_p,)
        cg.CGEventCreate.restype = ctypes.c_void_p
        cg.CGEventGetLocation.argtypes = (ctypes.c_void_p,)
        cg.CGEventGetLocation.restype = _CGPoint
        cg.CGEventCreateMouseEvent.argtypes = (
            ctypes.c_void_p,
            ctypes.c_uint32,
            _CGPoint,
            ctypes.c_uint32,
        )
        cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
        cg.CGEventCreateScrollWheelEvent.argtypes = (
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_int32,
        )
        cg.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
        cg.CGEventPost.argtypes = (ctypes.c_uint32, ctypes.c_void_p)
        cg.CFRelease.argtypes = (ctypes.c_void_p,)
        if hasattr(cg, "CGEventKeyboardSetUnicodeString"):
            cg.CGEventKeyboardSetUnicodeString.argtypes = (
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.POINTER(ctypes.c_uint16),
            )
            cg.CGEventKeyboardSetUnicodeString.restype = None
        if hasattr(cg, "CGEventCreateScrollWheelEvent2"):
            cg.CGEventCreateScrollWheelEvent2.argtypes = (
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.c_uint32,
                ctypes.c_int32,
                ctypes.c_int32,
                ctypes.c_int32,
            )
            cg.CGEventCreateScrollWheelEvent2.restype = ctypes.c_void_p
            self._cg_scroll2 = cg.CGEventCreateScrollWheelEvent2
        else:
            self._cg_scroll2 = None
        self._cg = cg

    def _require_cg(self) -> Any:
        if self._cg is None:
            self.start()
        if self._cg is None:
            raise BackendError("macOS CoreGraphics backend is not initialized.")
        return self._cg

    def _current_mouse_location(self) -> _CGPoint:
        cg = self._require_cg()
        ev = cg.CGEventCreate(None)
        if not ev:
            return _CGPoint(0.0, 0.0)
        try:
            return cast(_CGPoint, cg.CGEventGetLocation(ev))
        finally:
            cg.CFRelease(ev)

    def move_mouse(self, dx: int, dy: int) -> None:
        if dx == 0 and dy == 0:
            return
        cg = self._require_cg()
        cur = self._current_mouse_location()
        target = _CGPoint(cur.x + dx, cur.y + dy)
        if self._pressed_button is not None and self._pressed_button in _MACOS_MOUSE_BUTTONS:
            _, _, drag_type, btn_idx = _MACOS_MOUSE_BUTTONS[self._pressed_button]
            ev = cg.CGEventCreateMouseEvent(None, drag_type, target, btn_idx)
        else:
            ev = cg.CGEventCreateMouseEvent(None, _K_CG_EVENT_MOUSE_MOVED, target, 0)
        if not ev:
            raise BackendError("CGEventCreateMouseEvent failed for move.")
        try:
            cg.CGEventPost(_K_CG_HID_EVENT_TAP, ev)
        finally:
            cg.CFRelease(ev)

    def move_mouse_abs(
        self,
        norm_x: float,
        norm_y: float,
        *,
        bounds: tuple[int, int, int, int] | None = None,
    ) -> None:
        cg = self._require_cg()
        nx = min(1.0, max(0.0, float(norm_x)))
        ny = min(1.0, max(0.0, float(norm_y)))
        if bounds is not None and bounds[2] > 0 and bounds[3] > 0:
            tx = float(bounds[0]) + nx * float(max(1, bounds[2] - 1))
            ty = float(bounds[1]) + ny * float(max(1, bounds[3] - 1))
        else:
            tx = nx * 1919.0
            ty = ny * 1079.0
        target = _CGPoint(tx, ty)
        if self._pressed_button is not None and self._pressed_button in _MACOS_MOUSE_BUTTONS:
            _, _, drag_type, btn_idx = _MACOS_MOUSE_BUTTONS[self._pressed_button]
            ev = cg.CGEventCreateMouseEvent(None, drag_type, target, btn_idx)
        else:
            ev = cg.CGEventCreateMouseEvent(None, _K_CG_EVENT_MOUSE_MOVED, target, 0)
        if not ev:
            raise BackendError("CGEventCreateMouseEvent failed for absolute move.")
        try:
            cg.CGEventPost(_K_CG_HID_EVENT_TAP, ev)
        finally:
            cg.CFRelease(ev)

    def _emit_mouse_button(self, button: str, *, is_down: bool) -> None:
        try:
            down_type, up_type, _drag_type, btn_idx = _MACOS_MOUSE_BUTTONS[button]
        except KeyError as exc:
            raise BackendError(f"Unsupported mouse button {button!r}.") from exc
        cg = self._require_cg()
        loc = self._current_mouse_location()
        ev_type = down_type if is_down else up_type
        ev = cg.CGEventCreateMouseEvent(None, ev_type, loc, btn_idx)
        if not ev:
            raise BackendError("CGEventCreateMouseEvent failed for mouse button.")
        try:
            cg.CGEventPost(_K_CG_HID_EVENT_TAP, ev)
        finally:
            cg.CFRelease(ev)

    def click_mouse(self, button: str = "left") -> None:
        self._emit_mouse_button(button, is_down=True)
        self._emit_mouse_button(button, is_down=False)

    def mouse_down(self, button: str = "left") -> None:
        self._emit_mouse_button(button, is_down=True)
        self._pressed_button = button

    def mouse_up(self, button: str = "left") -> None:
        self._emit_mouse_button(button, is_down=False)
        if self._pressed_button == button:
            self._pressed_button = None

    def scroll_mouse(self, dy: int, dx: int = 0) -> None:
        if dy == 0 and dx == 0:
            return
        cg = self._require_cg()
        if dx != 0 and self._cg_scroll2 is not None:
            # CoreGraphics wheel2 positive scrolls left; negate dx so positive = right.
            ev = self._cg_scroll2(None, _K_CG_SCROLL_EVENT_UNIT_LINE, 2, dy, -dx, 0)
        elif dx != 0:
            ev = cg.CGEventCreateScrollWheelEvent(None, _K_CG_SCROLL_EVENT_UNIT_LINE, 2, dy, -dx)
        else:
            ev = cg.CGEventCreateScrollWheelEvent(None, _K_CG_SCROLL_EVENT_UNIT_LINE, 1, dy)
        if not ev:
            raise BackendError("CGEventCreateScrollWheelEvent failed.")
        try:
            cg.CGEventPost(_K_CG_HID_EVENT_TAP, ev)
        finally:
            cg.CFRelease(ev)

    def zoom(self, delta: int) -> None:
        if delta == 0:
            return
        key = "equal" if delta > 0 else "minus"
        for _ in range(min(abs(delta), 6)):
            self.press_keys(["super", key])

    def press_keys(self, keys: Sequence[str]) -> None:
        steps, media_scripts = resolve_macos_events(keys)
        if media_scripts:
            for script in media_scripts:
                if script.startswith("ObjC.import("):
                    cmd = ["osascript", "-l", "JavaScript", "-e", script]
                else:
                    cmd = ["osascript", "-e", script]
                run_input_command(cmd, tool_name="osascript")
            return

        cg = self._require_cg()

        for keycode, is_down, flags in steps:
            event = cg.CGEventCreateKeyboardEvent(None, keycode, is_down)
            if not event:
                raise BackendError(f"CGEventCreateKeyboardEvent failed for keycode {keycode}.")
            try:
                cg.CGEventSetFlags(event, flags)
                cg.CGEventPost(_K_CG_HID_EVENT_TAP, event)
            finally:
                cg.CFRelease(event)
        logger.debug("CGEvent dispatched %d events for keys=%s", len(steps), list(keys))

    def type_text(self, text: str) -> None:
        if not text:
            return
        if self._cg is None:
            self.start()
        if (
            self._cg is not None
            and hasattr(self._cg, "CGEventKeyboardSetUnicodeString")
            and hasattr(self._cg, "CGEventCreateKeyboardEvent")
        ):
            encoded = text.encode("utf-16-le")
            units = [int.from_bytes(encoded[i : i + 2], "little") for i in range(0, len(encoded), 2)]
            # CGEventKeyboardSetUnicodeString supports up to 20 UTF-16 code units per event;
            # never split a UTF-16 surrogate pair across chunk boundaries.
            offset = 0
            while offset < len(units):
                end = min(offset + 20, len(units))
                if end < len(units) and 0xD800 <= units[end - 1] <= 0xDBFF and end > offset + 1:
                    end -= 1
                chunk = units[offset:end]
                offset = end
                arr = (ctypes.c_uint16 * len(chunk))(*chunk)
                for is_down in (True, False):
                    ev = self._cg.CGEventCreateKeyboardEvent(None, 0, is_down)
                    if not ev:
                        raise BackendError("CGEventCreateKeyboardEvent failed for Unicode text.")
                    try:
                        self._cg.CGEventKeyboardSetUnicodeString(ev, len(chunk), arr)
                        self._cg.CGEventPost(_K_CG_HID_EVENT_TAP, ev)
                    finally:
                        self._cg.CFRelease(ev)
            return
        script = 'on run argv\ntell application "System Events" to keystroke (item 1 of argv)\nend run'
        run_input_command(["osascript", "-e", script, "--", text], tool_name="osascript")
