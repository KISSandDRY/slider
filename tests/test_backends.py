"""Tests for cross-platform input backends and auto-detection."""

from __future__ import annotations

import ctypes
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.backends.base import BackendError, normalize_combo, run_input_command  # noqa: E402
from phone_slider.backends.factory import detect_backend_name  # noqa: E402
from phone_slider.backends.linux_wtype import build_wtype_args  # noqa: E402
from phone_slider.backends.linux_xdotool import format_xdotool_combo  # noqa: E402
from phone_slider.backends.linux_ydotool import (  # noqa: E402
    is_unix_socket_alive,
    resolve_ydotool_keycodes,
)
from phone_slider.backends.macos import MacOSBackend, resolve_macos_events  # noqa: E402
from phone_slider.backends.mock import MockBackend  # noqa: E402
from phone_slider.backends.windows import (  # noqa: E402
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_WHEEL,
    WindowsSendInputBackend,
    build_key_events,
    build_mouse_click_events,
    build_mouse_move_event,
    build_mouse_scroll_event,
)


class _FakeUser32:
    def __init__(self, return_value: int | None = None) -> None:
        self.calls: list[tuple[int, list[INPUT], int]] = []
        self.return_value = return_value

    def MapVirtualKeyW(self, vk: int, map_type: int) -> int:
        return vk + 100

    def SendInput(self, n_inputs: int, p_inputs: object, cb_size: int) -> int:
        captured = [p_inputs[i] for i in range(n_inputs)]  # type: ignore[index]
        self.calls.append((n_inputs, captured, cb_size))
        return n_inputs if self.return_value is None else self.return_value


class BackendTests(unittest.TestCase):
    def test_normalize_aliases(self) -> None:
        self.assertEqual(normalize_combo(["Control", "PgDn", "Esc"]), ["ctrl", "page_down", "escape"])

    def test_ydotool_keycode_sequence(self) -> None:
        self.assertEqual(resolve_ydotool_keycodes(["right"]), ["106:1", "106:0"])
        self.assertEqual(
            resolve_ydotool_keycodes(["ctrl", "f5"]),
            ["29:1", "63:1", "63:0", "29:0"],
        )

    def test_unix_socket_liveness_dgram_and_stale(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "test.sock"
            self.assertFalse(is_unix_socket_alive(sock_path))

            srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            try:
                srv.bind(str(sock_path))
                self.assertTrue(is_unix_socket_alive(sock_path))
            finally:
                srv.close()

            # Stale socket file left on disk after server closed
            self.assertFalse(is_unix_socket_alive(sock_path))

    def test_xdotool_and_wtype_formatting(self) -> None:
        self.assertEqual(format_xdotool_combo(["ctrl", "f5"]), "ctrl+F5")
        self.assertEqual(
            build_wtype_args(["ctrl", "f5"]),
            ["-M", "ctrl", "-k", "F5", "-m", "ctrl"],
        )

    def test_windows_input_struct_size_and_events(self) -> None:
        expected_size = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        self.assertEqual(ctypes.sizeof(INPUT), expected_size)

        events = build_key_events(["ctrl", "right"])
        self.assertEqual(len(events), 4)
        self.assertEqual(events[0].type, INPUT_KEYBOARD)
        self.assertEqual(events[0].ki.wVk, 0x11)
        self.assertEqual(events[0].ki.dwFlags, 0)
        self.assertEqual(events[1].ki.wVk, 0x27)
        self.assertEqual(events[1].ki.dwFlags, KEYEVENTF_EXTENDEDKEY)
        self.assertEqual(events[2].ki.wVk, 0x27)
        self.assertEqual(events[2].ki.dwFlags, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP)
        self.assertEqual(events[3].ki.wVk, 0x11)
        self.assertEqual(events[3].ki.dwFlags, KEYEVENTF_KEYUP)

    def test_windows_backend_dispatch_and_error(self) -> None:
        fake = _FakeUser32()
        backend = WindowsSendInputBackend(user32=fake)
        backend.press_keys(["left"])
        self.assertEqual(len(fake.calls), 1)
        n_inputs, captured, cb_size = fake.calls[0]
        self.assertEqual(n_inputs, 2)
        self.assertEqual(cb_size, ctypes.sizeof(INPUT))
        self.assertEqual(captured[0].ki.wScan, 0x25 + 100)

        failing = WindowsSendInputBackend(user32=_FakeUser32(return_value=0))
        with self.assertRaises(BackendError):
            failing.press_keys(["left"])

    def test_windows_mouse_events(self) -> None:
        mv = build_mouse_move_event(15, -20)
        self.assertEqual(mv.type, INPUT_MOUSE)
        self.assertEqual((mv.mi.dx, mv.mi.dy, mv.mi.dwFlags), (15, -20, MOUSEEVENTF_MOVE))

        clicks = build_mouse_click_events("left")
        self.assertEqual(len(clicks), 2)
        self.assertEqual(clicks[0].mi.dwFlags, MOUSEEVENTF_LEFTDOWN)

        wh = build_mouse_scroll_event(-2)
        self.assertEqual(wh.mi.dwFlags, MOUSEEVENTF_WHEEL)

        fake = _FakeUser32()
        backend = WindowsSendInputBackend(user32=fake)
        backend.move_mouse(5, 10)
        backend.click_mouse("right")
        backend.scroll_mouse(1)
        self.assertEqual(len(fake.calls), 3)

    def test_backend_auto_detection(self) -> None:
        self.assertEqual(detect_backend_name(platform="win32"), "windows")
        self.assertEqual(detect_backend_name(platform="darwin"), "macos")
        self.assertEqual(
            detect_backend_name(
                platform="linux",
                session_type="wayland",
                wayland_display="wayland-0",
                x11_display=":0",
                which=lambda name: f"/usr/bin/{name}" if name == "ydotool" else None,
            ),
            "ydotool",
        )
        self.assertEqual(
            detect_backend_name(
                platform="linux",
                session_type="wayland",
                wayland_display="wayland-0",
                x11_display="",
                which=lambda name: f"/usr/bin/{name}" if name == "wtype" else None,
            ),
            "wtype",
        )
        self.assertEqual(
            detect_backend_name(
                platform="linux",
                session_type="x11",
                wayland_display="",
                x11_display=":0",
                which=lambda name: f"/usr/bin/{name}" if name == "xdotool" else None,
            ),
            "xdotool",
        )

    def test_mock_backend_records_history(self) -> None:
        mock = MockBackend()
        mock.press_keys(["Left"])
        mock.press_keys(["ctrl", "f5"])
        self.assertEqual(mock.history, [["left"], ["ctrl", "f5"]])

    def test_run_input_command_maps_subprocess_errors(self) -> None:
        with patch(
            "phone_slider.backends.base.subprocess.run",
            side_effect=subprocess.CalledProcessError(1, ["xdotool"], stderr="bad display"),
        ):
            with self.assertRaises(BackendError) as ctx:
                run_input_command(["xdotool", "key", "Left"], tool_name="xdotool")
            self.assertIn("bad display", str(ctx.exception))

    def test_macos_backend_events_and_dispatch(self) -> None:
        steps, scripts = resolve_macos_events(["super", "left"])
        self.assertEqual(scripts, [])
        self.assertEqual(steps, [(0x7B, True, 0x00100000), (0x7B, False, 0x00100000)])

        _, media = resolve_macos_events(["volume_up"])
        self.assertEqual(len(media), 1)

        class _FakeCG:
            def __init__(self) -> None:
                self.posted: list[tuple[int, int]] = []
                self.released = 0

            def CGEventCreateKeyboardEvent(self, _src: object, keycode: int, is_down: bool) -> int:
                return (keycode << 1) | int(is_down) + 1

            def CGEventSetFlags(self, _ev: int, flags: int) -> None:
                pass

            def CGEventPost(self, tap: int, ev: int) -> None:
                self.posted.append((tap, ev))

            def CFRelease(self, _ev: int) -> None:
                self.released += 1

        cg = _FakeCG()
        backend = MacOSBackend(cg=cg, check_accessibility=False)
        backend.press_keys(["right"])
        self.assertEqual(len(cg.posted), 2)
        self.assertEqual(cg.released, 2)


if __name__ == "__main__":
    unittest.main()
