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

from phone_slider.backends.base import (
    BackendError,
    InputBackend,
    normalize_combo,
    run_input_command,
    try_linux_clipboard_type,
    try_linux_mpris_media,
)
from phone_slider.backends.factory import create_backend, detect_backend_name
from phone_slider.backends.linux_wtype import WtypeBackend, build_wtype_args
from phone_slider.backends.linux_xdotool import XdotoolBackend, format_xdotool_combo
from phone_slider.backends.linux_ydotool import (
    YdotoolBackend,
    _UInputMouse,
    candidate_ydotool_sockets,
    is_unix_socket_alive,
    resolve_ydotool_keycodes,
)
from phone_slider.backends.macos import MacOSBackend, resolve_macos_events
from phone_slider.backends.mock import MockBackend
from phone_slider.backends.windows import (
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_WHEEL,
    WindowsSendInputBackend,
    build_key_events,
    build_mouse_click_events,
    build_mouse_move_event,
    build_mouse_scroll_event,
    build_unicode_events,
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

            if sys.platform != "win32" and hasattr(socket, "AF_UNIX"):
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

    def test_try_linux_mpris_media_prefers_playing_and_remembers_last(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if "metadata" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout="mpd\tPaused\nfirefox\tPlaying\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="")

        with patch.dict("phone_slider.backends.base._MPRIS_STATE", {"last_player": None}):
            handled = try_linux_mpris_media(
                ["media_play_pause"],
                which=lambda name: "/usr/bin/playerctl" if name == "playerctl" else None,
                run=fake_run,
            )
            self.assertTrue(handled)
            self.assertEqual(calls[-1], ["/usr/bin/playerctl", "--player", "firefox", "play-pause"])

            # Once firefox is paused, calling again should resume firefox instead of mpd.
            calls.clear()

            def fake_run_paused(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                calls.append(cmd)
                if "metadata" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, stdout="mpd\tPaused\nfirefox\tPaused\n")
                return subprocess.CompletedProcess(cmd, 0, stdout="")

            handled_again = try_linux_mpris_media(
                ["media_play_pause"],
                which=lambda name: "/usr/bin/playerctl" if name == "playerctl" else None,
                run=fake_run_paused,
            )
            self.assertTrue(handled_again)
            self.assertEqual(calls[-1], ["/usr/bin/playerctl", "--player", "firefox", "play-pause"])

        self.assertFalse(
            try_linux_mpris_media(["left"], which=lambda _n: "/usr/bin/playerctl", run=fake_run)
        )

    def test_try_linux_mpris_media_busctl_fallback(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if cmd[-1] == "list":
                return subprocess.CompletedProcess(
                    cmd,
                    0,
                    stdout="org.mpris.MediaPlayer2.mpd 123 mpd -\norg.mpris.MediaPlayer2.firefox.instance_1 456 firefox -\n",
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="")

        with patch.dict("phone_slider.backends.base._MPRIS_STATE", {"last_player": None}):
            handled = try_linux_mpris_media(
                ["media_next"],
                which=lambda name: "/usr/bin/busctl" if name == "busctl" else None,
                run=fake_run,
            )
        self.assertTrue(handled)
        self.assertEqual(
            calls[-1],
            [
                "/usr/bin/busctl",
                "--user",
                "call",
                "org.mpris.MediaPlayer2.firefox.instance_1",
                "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player",
                "Next",
            ],
        )

        # Returns False cleanly when no MPRIS service is running.
        with patch.dict("phone_slider.backends.base._MPRIS_STATE", {"last_player": None}):
            self.assertFalse(
                try_linux_mpris_media(
                    ["media_play_pause"],
                    which=lambda _name: None,
                )
            )

    def test_backends_type_text_dispatch(self) -> None:
        mock = MockBackend()
        mock.type_text("hello")
        self.assertEqual(mock.typed_texts, ["hello"])

        # Windows UTF-16LE KEYEVENTF_UNICODE events (including surrogate pair for emoji)
        unicode_events = build_unicode_events("Hi😀")
        self.assertEqual(len(unicode_events), 8)  # 4 UTF-16 code units * (down + up)
        self.assertEqual(unicode_events[0].ki.dwFlags, KEYEVENTF_UNICODE)
        self.assertEqual(unicode_events[0].ki.wScan, ord("H"))
        self.assertEqual(unicode_events[1].ki.dwFlags, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)

        fake_user32 = _FakeUser32()
        win_backend = WindowsSendInputBackend(user32=fake_user32)
        win_backend.type_text("ab")
        self.assertEqual(fake_user32.calls[0][0], 4)

        with patch("phone_slider.backends.linux_ydotool.run_input_command") as run_ydo:
            y_backend = YdotoolBackend(auto_start_daemon=False)
            y_backend._ensure_ready = lambda: "/usr/bin/ydotool"  # type: ignore[method-assign]
            y_backend.type_text("hello")
            run_ydo.assert_called_once()
            self.assertEqual(
                run_ydo.call_args.args[0], ["/usr/bin/ydotool", "type", "-d", "4", "-f", "-"]
            )
            self.assertEqual(run_ydo.call_args.kwargs["input_text"], "hello")

            with patch("phone_slider.backends.linux_ydotool.try_linux_mpris_media", return_value=True):
                run_ydo.reset_mock()
                y_backend.press_keys(["media_play_pause"])
                run_ydo.assert_not_called()

        with patch("phone_slider.backends.linux_xdotool.run_input_command") as run_xdo:
            x_backend = XdotoolBackend()
            x_backend._xdotool_bin = "/usr/bin/xdotool"
            x_backend.type_text("hello")
            self.assertEqual(
                run_xdo.call_args.args[0],
                ["/usr/bin/xdotool", "type", "--clearmodifiers", "--delay", "0", "--file", "-"],
            )
            self.assertEqual(run_xdo.call_args.kwargs["input_text"], "hello")

        with patch("phone_slider.backends.linux_wtype.run_input_command") as run_wtype:
            w_backend = WtypeBackend()
            w_backend._wtype_bin = "/usr/bin/wtype"
            w_backend.type_text("привіт")
            self.assertEqual(run_wtype.call_args.args[0], ["/usr/bin/wtype", "-"])
            self.assertEqual(run_wtype.call_args.kwargs["input_text"], "привіт")

        with patch("phone_slider.backends.macos.run_input_command") as run_mac:
            m_backend = MacOSBackend(cg=object(), check_accessibility=False)
            m_backend.type_text("hello")
            self.assertEqual(run_mac.call_args.args[0][0], "osascript")
            self.assertEqual(run_mac.call_args.args[0][-1], "hello")

    def test_try_linux_clipboard_type_and_non_ascii_fallbacks(self) -> None:
        pasted: list[tuple[str, ...]] = []
        runs: list[tuple[list[str], bytes | None]] = []

        def fake_run(
            cmd: list[str], *, input: bytes | None = None, **_kwargs: object
        ) -> subprocess.CompletedProcess[bytes]:
            runs.append((cmd, input))
            return subprocess.CompletedProcess(cmd, 0)

        with patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-1"}, clear=False):
            ok = try_linux_clipboard_type(
                "Привіт 🌍",
                lambda keys: pasted.append(tuple(keys)),
                paste_keys=("ctrl", "shift", "v"),
                which=lambda n: "/usr/bin/wl-copy" if n == "wl-copy" else None,
                run=fake_run,
                sleep=lambda _s: None,
            )
        self.assertTrue(ok)
        self.assertEqual(runs[-1], (["/usr/bin/wl-copy"], "Привіт 🌍".encode()))
        self.assertEqual(pasted[-1], ("ctrl", "shift", "v"))

        # Without wtype, YdotoolBackend falls back to clipboard helper and respects terminal focus.
        y_backend = YdotoolBackend(auto_start_daemon=False)
        y_backend.set_terminal_focused(True)
        with (
            patch("phone_slider.backends.linux_ydotool.shutil.which", return_value=None),
            patch(
                "phone_slider.backends.linux_ydotool.try_linux_clipboard_type", return_value=True
            ) as clip_mock,
        ):
            y_backend.type_text("Привіт")
            self.assertEqual(clip_mock.call_args.kwargs["paste_keys"], ("ctrl", "shift", "v"))

        # Explicit error when neither wtype nor clipboard tool is installed.
        with (
            patch("phone_slider.backends.linux_ydotool.shutil.which", return_value=None),
            patch("phone_slider.backends.linux_ydotool.try_linux_clipboard_type", return_value=False),
            self.assertRaises(BackendError),
        ):
            y_backend.type_text("Привіт")

    def test_uinput_mouse_fast_path_and_macos_unicode_cgevent(self) -> None:
        written: list[bytes] = []

        class _FakeUInput(_UInputMouse):
            def __init__(self) -> None:
                super().__init__(fd=99)

            def _emit(self, events: list[tuple[int, int, int]]) -> None:
                buf = bytearray()
                for t, c, v in (*events, (0, 0, 0)):
                    buf.extend(
                        t.to_bytes(2, "little")
                        + c.to_bytes(2, "little")
                        + v.to_bytes(4, "little", signed=True)
                    )
                written.append(bytes(buf))

            def close(self) -> None:
                self._fd = None

        y_backend = YdotoolBackend(auto_start_daemon=False)
        y_backend._uinput_probed = True
        y_backend._uinput_mouse = _FakeUInput()
        with patch("phone_slider.backends.linux_ydotool.run_input_command") as run_ydo:
            y_backend.move_mouse(12, -5)
            y_backend.click_mouse("left")
            y_backend.scroll_mouse(2)
            run_ydo.assert_not_called()
        self.assertEqual(len(written), 4)  # 1 move + 2 click (down/up) + 1 scroll

        class _FakeUnicodeCG:
            def __init__(self) -> None:
                self.unicode_chunks: list[list[int]] = []
                self.posted = 0
                self.released = 0

            def CGEventCreateKeyboardEvent(self, _src: object, _kc: int, is_down: bool) -> int:
                return 10 if is_down else 11

            def CGEventKeyboardSetUnicodeString(self, _ev: int, count: int, buf: object) -> None:
                self.unicode_chunks.append([buf[i] for i in range(count)])  # type: ignore[index]

            def CGEventPost(self, _tap: int, _ev: int) -> None:
                self.posted += 1

            def CFRelease(self, _ev: int) -> None:
                self.released += 1

        cg = _FakeUnicodeCG()
        mac = MacOSBackend(cg=cg, check_accessibility=False)
        mac.type_text("Привіт")
        self.assertEqual(cg.posted, 2)  # down + up
        self.assertEqual(cg.released, 2)
        self.assertEqual(len(cg.unicode_chunks[0]), len("Привіт"))

    def test_backend_factory_macos_mouse_and_xdotool_paths(self) -> None:
        mock = create_backend("mock")
        self.assertEqual(mock.name, "mock")
        with self.assertRaises(BackendError):
            create_backend("nonexistent")

        # MacOSBackend mouse move/click/scroll dispatch with mocked CG
        class _FakeMouseCG:
            def __init__(self) -> None:
                self.mouse_events: list[int] = []
                self.scroll_events: list[int] = []

            def CGEventCreate(self, _src: object) -> int:
                return 1

            def CGEventGetLocation(self, _ev: int) -> tuple[float, float]:
                class _Pt:
                    x = 100.0
                    y = 200.0

                return _Pt()  # type: ignore[return-value]

            def CGEventCreateMouseEvent(self, _src: object, ev_type: int, _pt: object, _btn: int) -> int:
                self.mouse_events.append(ev_type)
                return ev_type + 10

            def CGEventCreateScrollWheelEvent(self, _src: object, _unit: int, _cnt: int, dy: int) -> int:
                self.scroll_events.append(dy)
                return 99

            def CGEventPost(self, _tap: int, _ev: int) -> None:
                pass

            def CFRelease(self, _ev: int) -> None:
                pass

        m_cg = _FakeMouseCG()
        mac = MacOSBackend(cg=m_cg, check_accessibility=False)
        mac.move_mouse(5, -3)
        mac.click_mouse("right")
        mac.scroll_mouse(2)
        self.assertEqual(len(m_cg.mouse_events), 3)  # move + right_down + right_up
        self.assertEqual(m_cg.scroll_events, [2])
        with self.assertRaises(BackendError):
            mac.click_mouse("extra")

        # XdotoolBackend mouse move/click/scroll dispatch
        with patch("phone_slider.backends.linux_xdotool.run_input_command") as run_xdo:
            x_backend = XdotoolBackend()
            x_backend._xdotool_bin = "/usr/bin/xdotool"
            x_backend.move_mouse(4, 6)
            x_backend.click_mouse("middle")
            x_backend.scroll_mouse(-2)
            self.assertEqual(run_xdo.call_count, 3)

        # YdotoolBackend fallback when uinput emits OSError
        y_backend = YdotoolBackend(auto_start_daemon=False)
        y_backend._ydotool_bin = "/usr/bin/ydotool"

        class _BrokenUInput(_UInputMouse):
            def __init__(self) -> None:
                super().__init__(fd=1)

            def move(self, _dx: int, _dy: int) -> None:
                raise OSError("broken pipe")

            def close(self) -> None:
                self._fd = None

        y_backend._uinput_probed = True
        y_backend._uinput_mouse = _BrokenUInput()
        with patch("phone_slider.backends.linux_ydotool.run_input_command") as run_ydo:
            y_backend.move_mouse(3, 4)
            run_ydo.assert_called_once()
        self.assertIsNone(y_backend._uinput_mouse)

    def test_backend_error_edges_and_extended_coverage(self) -> None:
        with self.assertRaises(BackendError):
            normalize_combo([])
        with self.assertRaises(BackendError):
            normalize_combo(["   "])
        with self.assertRaises(BackendError):
            detect_backend_name(platform="plan9")

        class _MinimalBackend(InputBackend):
            name = "minimal"

            def press_keys(self, keys: object) -> None:
                return None

        minimal = _MinimalBackend()
        with minimal as ctx:
            self.assertIs(ctx, minimal)
        with self.assertRaises(BackendError):
            minimal.move_mouse(1, 1)
        with self.assertRaises(BackendError):
            minimal.click_mouse("left")
        with self.assertRaises(BackendError):
            minimal.scroll_mouse(1)
        with self.assertRaises(BackendError):
            minimal.type_text("a")

        # Factory and platform/display-server fallbacks
        self.assertEqual(
            detect_backend_name(platform="linux", wayland_display="wl-0", which=lambda _n: None),
            "ydotool",
        )
        self.assertEqual(
            detect_backend_name(
                platform="linux",
                session_type="",
                wayland_display="",
                x11_display="",
                which=lambda _n: None,
            ),
            "ydotool",
        )
        for bname in ("windows", "macos", "ydotool", "xdotool", "wtype"):
            self.assertEqual(create_backend(bname, auto_ydotoold=False).name, bname)

        # Wtype & Xdotool validation/dispatch edge cases
        with self.assertRaises(BackendError):
            build_wtype_args(["ctrl"])
        with self.assertRaises(BackendError):
            build_wtype_args(["nonexistent_key"])
        w = WtypeBackend()
        w._wtype_bin = "/usr/bin/wtype"
        w.type_text("")  # no-op
        with (
            patch("phone_slider.backends.linux_wtype.try_linux_mpris_media", return_value=False),
            patch("phone_slider.backends.linux_wtype.run_input_command") as run_w,
        ):
            w.press_keys(["right"])
            run_w.assert_called_once()

        with self.assertRaises(BackendError):
            format_xdotool_combo(["bad_key"])
        x = XdotoolBackend()
        x.set_terminal_focused(True)
        self.assertEqual(x._paste_keys, ("ctrl", "shift", "v"))
        x._xdotool_bin = "/usr/bin/xdotool"
        with patch("phone_slider.backends.linux_xdotool.run_input_command") as run_x:
            x.move_mouse(0, 0)
            x.scroll_mouse(0)
            x.type_text("")
            run_x.assert_not_called()
        with self.assertRaises(BackendError):
            x.click_mouse("thumb")

        # macOS >20 UTF-16 code units chunking and invalid keys
        with self.assertRaises(BackendError):
            resolve_macos_events(["ctrl"])
        with self.assertRaises(BackendError):
            resolve_macos_events(["bad_mac_key"])

        class _ChunkCG:
            def __init__(self) -> None:
                self.chunks: list[int] = []

            def CGEventCreateKeyboardEvent(self, _src: object, _kc: int, is_down: bool) -> int:
                return 1 if is_down else 2

            def CGEventKeyboardSetUnicodeString(self, _ev: int, count: int, _buf: object) -> None:
                self.chunks.append(count)

            def CGEventPost(self, _tap: int, _ev: int) -> None:
                pass

            def CFRelease(self, _ev: int) -> None:
                pass

        chunk_cg = _ChunkCG()
        mac_chunk = MacOSBackend(cg=chunk_cg, check_accessibility=False)
        mac_chunk.type_text("A" * 25)
        # Each chunk emits down+up => 20,20 for first 20 chars and 5,5 for remainder.
        self.assertEqual(chunk_cg.chunks, [20, 20, 5, 5])

        # Ydotool socket candidates, unsupported keys, and daemon stop cleanup
        with patch.dict(
            "os.environ", {"YDOTOOL_SOCKET": "/tmp/custom.sock", "XDG_RUNTIME_DIR": "/run/user/1000"}
        ):
            cands = candidate_ydotool_sockets()
            self.assertEqual(cands[0], Path("/tmp/custom.sock"))
        with self.assertRaises(BackendError):
            resolve_ydotool_keycodes(["unsupported_key"])

        y_stop = YdotoolBackend(auto_start_daemon=False)
        tmp_dir = tempfile.TemporaryDirectory()
        y_stop._temp_dir = tmp_dir
        y_stop.stop()
        self.assertIsNone(y_stop._temp_dir)

        # Windows unsupported key & button
        win_b = WindowsSendInputBackend(user32=_FakeUser32())
        win_b.move_mouse(0, 0)
        win_b.scroll_mouse(0)
        win_b.type_text("")
        with self.assertRaises(BackendError):
            win_b.press_keys(["unsupported_win_key"])
        with self.assertRaises(BackendError):
            win_b.click_mouse("extra")


if __name__ == "__main__":
    unittest.main()
