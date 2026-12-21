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

from slider.backends.base import (
    BackendError,
    InputBackend,
    normalize_combo,
    run_input_command,
    try_linux_clipboard_type,
    try_linux_mpris_media,
)
from slider.backends.factory import create_backend, detect_backend_name
from slider.backends.linux_wtype import WtypeBackend, build_wtype_args
from slider.backends.linux_xdotool import XdotoolBackend, format_xdotool_combo
from slider.backends.linux_ydotool import (
    YdotoolBackend,
    _UInputMouse,
    candidate_ydotool_sockets,
    is_unix_socket_alive,
    resolve_ydotool_keycodes,
)
from slider.backends.macos import MacOSBackend, resolve_macos_events
from slider.backends.mock import MockBackend
from slider.backends.windows import (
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
            "slider.backends.base.subprocess.run",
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

        with patch.dict("slider.backends.base._MPRIS_STATE", {"last_player": None}):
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

        with patch.dict("slider.backends.base._MPRIS_STATE", {"last_player": None}):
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
        with patch.dict("slider.backends.base._MPRIS_STATE", {"last_player": None}):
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

        with patch("slider.backends.linux_ydotool.run_input_command") as run_ydo:
            y_backend = YdotoolBackend(auto_start_daemon=False)
            y_backend._ensure_ready = lambda: "/usr/bin/ydotool"  # type: ignore[method-assign]
            y_backend.type_text("hello")
            run_ydo.assert_called_once()
            self.assertEqual(
                run_ydo.call_args.args[0], ["/usr/bin/ydotool", "type", "-d", "4", "-f", "-"]
            )
            self.assertEqual(run_ydo.call_args.kwargs["input_text"], "hello")

            with patch("slider.backends.linux_ydotool.try_linux_mpris_media", return_value=True):
                run_ydo.reset_mock()
                y_backend.press_keys(["media_play_pause"])
                run_ydo.assert_not_called()

        with patch("slider.backends.linux_xdotool.run_input_command") as run_xdo:
            x_backend = XdotoolBackend()
            x_backend._xdotool_bin = "/usr/bin/xdotool"
            x_backend.type_text("hello")
            self.assertEqual(
                run_xdo.call_args.args[0],
                ["/usr/bin/xdotool", "type", "--clearmodifiers", "--delay", "0", "--file", "-"],
            )
            self.assertEqual(run_xdo.call_args.kwargs["input_text"], "hello")

        with patch("slider.backends.linux_wtype.run_input_command") as run_wtype:
            w_backend = WtypeBackend()
            w_backend._wtype_bin = "/usr/bin/wtype"
            w_backend.type_text("привіт")
            self.assertEqual(run_wtype.call_args.args[0], ["/usr/bin/wtype", "-"])
            self.assertEqual(run_wtype.call_args.kwargs["input_text"], "привіт")

        with patch("slider.backends.macos.run_input_command") as run_mac:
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
            patch("slider.backends.linux_ydotool.shutil.which", return_value=None),
            patch(
                "slider.backends.linux_ydotool.try_linux_clipboard_type", return_value=True
            ) as clip_mock,
        ):
            y_backend.type_text("Привіт")
            self.assertEqual(clip_mock.call_args.kwargs["paste_keys"], ("ctrl", "shift", "v"))

        # Explicit error when neither wtype nor clipboard tool is installed.
        with (
            patch("slider.backends.linux_ydotool.shutil.which", return_value=None),
            patch("slider.backends.linux_ydotool.try_linux_clipboard_type", return_value=False),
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
        with patch("slider.backends.linux_ydotool.run_input_command") as run_ydo:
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
        with patch("slider.backends.linux_xdotool.run_input_command") as run_xdo:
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
        with patch("slider.backends.linux_ydotool.run_input_command") as run_ydo:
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
            patch("slider.backends.linux_wtype.try_linux_mpris_media", return_value=False),
            patch("slider.backends.linux_wtype.run_input_command") as run_w,
        ):
            w.press_keys(["right"])
            run_w.assert_called_once()

        with self.assertRaises(BackendError):
            format_xdotool_combo(["bad_key"])
        x = XdotoolBackend()
        x.set_terminal_focused(True)
        self.assertEqual(x._paste_keys, ("ctrl", "shift", "v"))
        x._xdotool_bin = "/usr/bin/xdotool"
        with patch("slider.backends.linux_xdotool.run_input_command") as run_x:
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

    def test_ydotool_daemon_lifecycle_uinput_and_text_paths(self) -> None:
        import errno as _errno
        import io as _io
        import subprocess as _sp
        from types import SimpleNamespace

        from slider.backends.linux_ydotool import is_unix_socket_alive

        # is_unix_socket_alive: missing path, EPROTOTYPE fallback to SOCK_STREAM, and OSError failure
        self.assertFalse(is_unix_socket_alive(Path("/nonexistent/ydotool.sock")))
        with tempfile.TemporaryDirectory() as tmp:
            fake_sock_path = Path(tmp) / "ydotool.sock"
            fake_sock_path.write_text("", encoding="utf-8")

            attempts: list[int] = []

            class _FakeUnixSock:
                def __init__(self, _family: int, sock_type: int) -> None:
                    self._type = sock_type

                def __enter__(self) -> _FakeUnixSock:
                    return self

                def __exit__(self, *_a: object) -> None:
                    return None

                def connect(self, _addr: str) -> None:
                    attempts.append(self._type)
                    if len(attempts) == 1:
                        raise OSError(_errno.EPROTOTYPE, "wrong protocol type")

            with (
                patch("slider.backends.linux_ydotool.socket.socket", _FakeUnixSock),
                patch.object(socket, "AF_UNIX", 1, create=True),
            ):
                self.assertTrue(is_unix_socket_alive(fake_sock_path))
            self.assertEqual(len(attempts), 2)

            class _RefusedSock(_FakeUnixSock):
                def connect(self, _addr: str) -> None:
                    raise OSError(_errno.ECONNREFUSED, "refused")

            with patch("slider.backends.linux_ydotool.socket.socket", _RefusedSock):
                self.assertFalse(is_unix_socket_alive(fake_sock_path))

        # _UInputMouse.try_open success & failure cleanup, plus _emit BlockingIOError retry & short write
        fake_fcntl = SimpleNamespace(ioctl=lambda *_a: 0)
        with (
            patch("slider.backends.linux_ydotool.sys.platform", "linux"),
            patch.dict(sys.modules, {"fcntl": fake_fcntl}),
            patch("slider.backends.linux_ydotool.os.open", return_value=42),
            patch("slider.backends.linux_ydotool.os.write", side_effect=lambda _fd, data: len(data)),
            patch("slider.backends.linux_ydotool.os.close") as close_mock,
            patch("slider.backends.linux_ydotool.time.sleep"),
        ):
            uinput = _UInputMouse.try_open()
            self.assertIsNotNone(uinput)
            assert uinput is not None
            uinput.move(4, -2)
            uinput.click("right")
            uinput.scroll(1)
            uinput.close()
            close_mock.assert_called_once_with(42)

        # _emit retry on BlockingIOError and error on short write / closed fd
        writes = [0]

        def _flaky_write(_fd: int, buf: memoryview) -> int:
            writes[0] += 1
            if writes[0] == 1:
                raise BlockingIOError()
            return len(buf)

        ui_retry = _UInputMouse(fd=99)
        with (
            patch("slider.backends.linux_ydotool.os.write", side_effect=_flaky_write),
            patch("slider.backends.linux_ydotool.time.sleep"),
        ):
            ui_retry.move(1, 0)
        self.assertEqual(writes[0], 2)

        with (
            patch("slider.backends.linux_ydotool.os.write", return_value=0),
            self.assertRaises(OSError),
        ):
            ui_retry.scroll(1)
        ui_retry._fd = None
        with self.assertRaises(OSError):
            ui_retry.move(1, 0)

        # try_open cleans up fd on ioctl OSError
        bad_fcntl = SimpleNamespace(ioctl=lambda *_a: (_ for _ in ()).throw(OSError("denied")))
        with (
            patch("slider.backends.linux_ydotool.sys.platform", "linux"),
            patch.dict(sys.modules, {"fcntl": bad_fcntl}),
            patch("slider.backends.linux_ydotool.os.open", return_value=77),
            patch("slider.backends.linux_ydotool.os.close") as err_close,
        ):
            self.assertIsNone(_UInputMouse.try_open())
            err_close.assert_called_once_with(77)

        # YdotoolBackend.start() missing binary, existing socket, disabled auto-start, missing ydotoold
        y_missing = YdotoolBackend()
        with (
            patch("slider.backends.linux_ydotool.shutil.which", return_value=None),
            self.assertRaises(BackendError),
        ):
            y_missing.start()

        y_existing = YdotoolBackend(auto_start_daemon=False)
        with (
            patch("slider.backends.linux_ydotool.shutil.which", return_value="/usr/bin/ydotool"),
            patch("slider.backends.linux_ydotool.is_unix_socket_alive", return_value=True),
        ):
            y_existing.start()
            self.assertIsNotNone(y_existing._socket_path)

        y_no_daemon = YdotoolBackend(auto_start_daemon=False)
        with (
            patch("slider.backends.linux_ydotool.shutil.which", return_value="/usr/bin/ydotool"),
            patch("slider.backends.linux_ydotool.is_unix_socket_alive", return_value=False),
            self.assertRaises(BackendError),
        ):
            y_no_daemon.start()

        y_no_ydotoold = YdotoolBackend(auto_start_daemon=True)
        with (
            patch(
                "slider.backends.linux_ydotool.shutil.which",
                side_effect=lambda name: "/usr/bin/ydotool" if name == "ydotool" else None,
            ),
            patch("slider.backends.linux_ydotool.is_unix_socket_alive", return_value=False),
            self.assertRaises(BackendError),
        ):
            y_no_ydotoold.start()

        # Managed daemon startup success + stop() timeout -> kill path
        class _FakeDaemonProc:
            def __init__(self, *, exit_code: int | None = None, stderr_bytes: bytes = b"") -> None:
                self.pid = 4242
                self._exit = exit_code
                self.stderr = _io.BytesIO(stderr_bytes)
                self.terminated = False
                self.killed = False
                self._waits = 0

            def poll(self) -> int | None:
                return self._exit

            def terminate(self) -> None:
                self.terminated = True

            def kill(self) -> None:
                self.killed = True
                self._exit = -9

            def wait(self, timeout: float | None = None) -> int:
                self._waits += 1
                if self._waits == 1:
                    raise _sp.TimeoutExpired("ydotoold", timeout or 2.0)
                return -9

        good_proc = _FakeDaemonProc()
        socket_checks = [0]

        def _alive_on_second(path: Path) -> bool:
            if path.name == "ydotool.sock":
                socket_checks[0] += 1
                return socket_checks[0] >= 2
            return False

        y_managed = YdotoolBackend(auto_start_daemon=True, startup_timeout=1.0)
        with (
            patch(
                "slider.backends.linux_ydotool.shutil.which",
                side_effect=lambda name: f"/usr/bin/{name}",
            ),
            patch("slider.backends.linux_ydotool.is_unix_socket_alive", side_effect=_alive_on_second),
            patch("slider.backends.linux_ydotool.subprocess.Popen", return_value=good_proc),
            patch("slider.backends.linux_ydotool.atexit.register"),
        ):
            y_managed.start()
            self.assertIs(y_managed._daemon_proc, good_proc)
            # Exiting daemon causes _ensure_ready to raise BackendError
            good_proc._exit = 1
            with self.assertRaises(BackendError):
                y_managed._ensure_ready()
            good_proc._exit = None
            y_managed.stop()
        self.assertTrue(good_proc.terminated)
        self.assertTrue(good_proc.killed)

        # Managed daemon immediate crash reports stderr details
        dead_proc = _FakeDaemonProc(exit_code=1, stderr_bytes=b"permission denied /dev/uinput")
        y_fail = YdotoolBackend(auto_start_daemon=True, startup_timeout=0.2)
        with (
            patch(
                "slider.backends.linux_ydotool.shutil.which",
                side_effect=lambda name: f"/usr/bin/{name}",
            ),
            patch("slider.backends.linux_ydotool.is_unix_socket_alive", return_value=False),
            patch("slider.backends.linux_ydotool.subprocess.Popen", return_value=dead_proc),
            self.assertRaises(BackendError) as ctx_err,
        ):
            y_fail.start()
        self.assertIn("/dev/uinput", str(ctx_err.exception))

        # press_keys, type_text (ASCII, wtype Unicode, clipboard fallback, missing error), mouse CLI fallbacks
        y_ops = YdotoolBackend(auto_start_daemon=False)
        y_ops._ydotool_bin = "/usr/bin/ydotool"
        y_ops._uinput_probed = True
        y_ops._uinput_mouse = None
        y_ops.set_terminal_focused(True)
        self.assertEqual(y_ops._paste_keys, ("ctrl", "shift", "v"))

        with (
            patch("slider.backends.linux_ydotool.try_linux_mpris_media", return_value=True),
            patch("slider.backends.linux_ydotool.run_input_command") as run_mpris,
        ):
            y_ops.press_keys(["media_play_pause"])
            run_mpris.assert_not_called()

        with (
            patch("slider.backends.linux_ydotool.try_linux_mpris_media", return_value=False),
            patch("slider.backends.linux_ydotool.run_input_command") as run_cmd,
        ):
            y_ops.press_keys(["right"])
            y_ops.type_text("")
            y_ops.type_text("hello")
            y_ops.move_mouse(0, 0)
            y_ops.move_mouse(5, -3)
            y_ops.click_mouse("middle")
            y_ops.scroll_mouse(0)
            y_ops.scroll_mouse(-2)
            self.assertEqual(run_cmd.call_count, 5)

        with self.assertRaises(BackendError):
            y_ops.click_mouse("extra")

        # Non-ASCII via Wayland wtype, then wtype failure -> clipboard fallback, then failure error
        with (
            patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-1"}),
            patch("slider.backends.linux_ydotool.shutil.which", return_value="/usr/bin/wtype"),
            patch("slider.backends.linux_ydotool.run_input_command") as run_wtype,
        ):
            y_ops.type_text("Привіт")
            run_wtype.assert_called_once()

        with (
            patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-1"}),
            patch("slider.backends.linux_ydotool.shutil.which", return_value="/usr/bin/wtype"),
            patch(
                "slider.backends.linux_ydotool.run_input_command",
                side_effect=BackendError("wtype unavailable"),
            ),
            patch(
                "slider.backends.linux_ydotool.try_linux_clipboard_type", return_value=True
            ) as clip_fn,
        ):
            y_ops.type_text("Привіт")
            clip_fn.assert_called_once()

        with (
            patch.dict("os.environ", {}, clear=False),
            patch("slider.backends.linux_ydotool.shutil.which", return_value=None),
            patch("slider.backends.linux_ydotool.try_linux_clipboard_type", return_value=False),
            self.assertRaises(BackendError),
        ):
            y_ops.type_text("Привіт")

    def test_cross_platform_drag_2d_scroll_and_zoom(self) -> None:
        from slider.backends.windows import (
            MOUSEEVENTF_HWHEEL,
            MOUSEEVENTF_LEFTUP,
            build_mouse_button_event,
            build_mouse_scroll_events,
            build_zoom_events,
        )

        # Windows: button hold/release, 2D wheel, and atomic Ctrl+Wheel zoom
        down_ev = build_mouse_button_event("left", is_down=True)
        up_ev = build_mouse_button_event("left", is_down=False)
        self.assertEqual(down_ev.mi.dwFlags, MOUSEEVENTF_LEFTDOWN)
        self.assertEqual(up_ev.mi.dwFlags, MOUSEEVENTF_LEFTUP)

        scroll_evs = build_mouse_scroll_events(2, -3)
        self.assertEqual(len(scroll_evs), 2)
        self.assertEqual(scroll_evs[0].mi.dwFlags, MOUSEEVENTF_WHEEL)
        self.assertEqual(scroll_evs[1].mi.dwFlags, MOUSEEVENTF_HWHEEL)

        zoom_evs = build_zoom_events(1)
        self.assertEqual(len(zoom_evs), 3)
        self.assertEqual(zoom_evs[0].type, INPUT_KEYBOARD)
        self.assertEqual(zoom_evs[1].mi.dwFlags, MOUSEEVENTF_WHEEL)
        self.assertEqual(zoom_evs[2].ki.dwFlags, KEYEVENTF_KEYUP)

        fake_win = _FakeUser32()
        win_backend = WindowsSendInputBackend(user32=fake_win)
        win_backend.mouse_down("left")
        win_backend.mouse_up("left")
        win_backend.scroll_mouse(1, 2)
        win_backend.zoom(2)
        self.assertEqual(len(fake_win.calls), 4)

        # Linux xdotool: mousedown/mouseup, vertical+horizontal wheel, Ctrl+wheel zoom
        x_backend = XdotoolBackend()
        with (
            patch.object(x_backend, "_ensure_ready", return_value="/usr/bin/xdotool"),
            patch("slider.backends.linux_xdotool.run_input_command") as x_run,
        ):
            x_backend.mouse_down("left")
            x_backend.mouse_up("left")
            x_backend.scroll_mouse(1, -2)
            x_backend.zoom(1)
            cmds = [c.args[0] for c in x_run.call_args_list]
            self.assertIn(["/usr/bin/xdotool", "mousedown", "1"], cmds)
            self.assertIn(["/usr/bin/xdotool", "mouseup", "1"], cmds)
            self.assertIn(["/usr/bin/xdotool", "click", "--repeat", "2", "6"], cmds)
            self.assertIn(["/usr/bin/xdotool", "keydown", "ctrl"], cmds)
            self.assertIn(["/usr/bin/xdotool", "keyup", "ctrl"], cmds)

        # Linux ydotool CLI fallback: down/up masks, 2D mousemove -w, zoom
        y_backend = YdotoolBackend()
        with (
            patch.object(y_backend, "_ensure_ready", return_value="/usr/bin/ydotool"),
            patch.object(y_backend, "_get_uinput_mouse", return_value=None),
            patch("slider.backends.linux_ydotool.run_input_command") as y_run,
        ):
            y_backend.mouse_down("left")
            y_backend.mouse_up("left")
            y_backend.scroll_mouse(2, -1)
            y_backend.zoom(-1)
            y_cmds = [c.args[0] for c in y_run.call_args_list]
            self.assertIn(["/usr/bin/ydotool", "click", "0x40"], y_cmds)
            self.assertIn(["/usr/bin/ydotool", "click", "0x80"], y_cmds)
            self.assertIn(["/usr/bin/ydotool", "mousemove", "-w", "-x", "-1", "-y", "2"], y_cmds)
            self.assertIn(["/usr/bin/ydotool", "key", "29:1"], y_cmds)
            self.assertIn(["/usr/bin/ydotool", "key", "29:0"], y_cmds)

        # macOS: dragged move when button held, 2-axis scroll (negated dx), Cmd+=/- zoom
        class _FakeMacCG:
            def __init__(self) -> None:
                self.mouse_events: list[int] = []
                self.scroll_calls: list[tuple[int, ...]] = []
                self.key_calls: list[tuple[int, bool]] = []

            def CGEventCreate(self, _src: object) -> int:
                return 1

            def CGEventGetLocation(self, _ev: int) -> object:
                from slider.backends.macos import _CGPoint

                return _CGPoint(100.0, 200.0)

            def CGEventCreateMouseEvent(self, _src: object, ev_type: int, _pt: object, _btn: int) -> int:
                self.mouse_events.append(ev_type)
                return 2

            def CGEventCreateScrollWheelEvent(self, _src: object, *args: int) -> int:
                self.scroll_calls.append(args)
                return 3

            def CGEventCreateKeyboardEvent(self, _src: object, keycode: int, is_down: bool) -> int:
                self.key_calls.append((keycode, is_down))
                return 4

            def CGEventSetFlags(self, _ev: int, _flags: int) -> None:
                pass

            def CGEventPost(self, _tap: int, _ev: int) -> None:
                pass

            def CFRelease(self, _ev: int) -> None:
                pass

        mac_cg = _FakeMacCG()
        mac_backend = MacOSBackend(cg=mac_cg, check_accessibility=False)
        mac_backend.mouse_down("left")
        mac_backend.move_mouse(10, 5)
        mac_backend.mouse_up("left")
        mac_backend.scroll_mouse(2, 3)
        mac_backend.zoom(1)
        self.assertIn(6, mac_cg.mouse_events)  # kCGEventLeftMouseDragged
        self.assertIn((1, 2, 2, -3), mac_cg.scroll_calls)  # wheel2 negated so +dx scrolls right
        self.assertIn((0x18, True), mac_cg.key_calls)  # Cmd + '='

        # MockBackend records all new primitives
        mock = MockBackend()
        mock.mouse_down("left")
        mock.mouse_up("left")
        mock.scroll_mouse(2, -1)
        mock.zoom(3)
        mock.pinch_zoom("begin", 1.0)
        mock.pinch_zoom("update", 1.5)
        mock.pinch_zoom("end", 1.5)
        self.assertEqual(mock.mouse_downs, ["left"])
        self.assertEqual(mock.mouse_ups, ["left"])
        self.assertEqual(mock.mouse_scrolls_2d, [(-1, 2)])
        self.assertEqual(mock.zoom_deltas, [3])
        self.assertEqual(mock.pinch_events, [("begin", 1.0), ("update", 1.5), ("end", 1.5)])

    def test_native_optical_pinch_windows_touch_injection_and_linux_uinput(self) -> None:
        from slider.backends.linux_ydotool import _UInputTouchpad
        from slider.backends.windows import POINTER_INFO, POINTER_TOUCH_INFO

        # Verify 64-bit / 32-bit Win32 POINTER_INFO & POINTER_TOUCH_INFO struct sizes match Windows SDK
        expected_info = 96 if ctypes.sizeof(ctypes.c_void_p) == 8 else 88
        expected_touch = 144 if ctypes.sizeof(ctypes.c_void_p) == 8 else 136
        self.assertEqual(ctypes.sizeof(POINTER_INFO), expected_info)
        self.assertEqual(ctypes.sizeof(POINTER_TOUCH_INFO), expected_touch)

        class _FakeTouchUser32(_FakeUser32):
            def __init__(self) -> None:
                super().__init__()
                self.touch_inits: list[tuple[int, int]] = []
                self.injected_frames: list[tuple[int, list[tuple[int, int, int]]]] = []

            def GetCursorPos(self, pt_ptr: object) -> int:
                pt_ptr._obj.x = 640  # type: ignore[attr-defined]
                pt_ptr._obj.y = 360  # type: ignore[attr-defined]
                return 1

            def InitializeTouchInjection(self, max_count: int, mode: int) -> int:
                self.touch_inits.append((max_count, mode))
                return 1

            def InjectTouchInput(self, count: int, contacts_ptr: object) -> int:
                frame = [
                    (
                        contacts_ptr[i].pointerInfo.pointerId,  # type: ignore[index]
                        contacts_ptr[i].pointerInfo.ptPixelLocation.x,  # type: ignore[index]
                        contacts_ptr[i].pointerInfo.pointerFlags,  # type: ignore[index]
                    )
                    for i in range(count)
                ]
                self.injected_frames.append((count, frame))
                return 1

        fake_u32 = _FakeTouchUser32()
        win_backend = WindowsSendInputBackend(user32=fake_u32)
        win_backend.pinch_zoom("begin", 1.0)
        win_backend.pinch_zoom("update", 2.0)
        win_backend.pinch_zoom("end", 2.0)
        self.assertEqual(fake_u32.touch_inits, [(2, 3)])
        self.assertEqual(len(fake_u32.injected_frames), 3)
        # Span widened symmetrically around cursor x=640 (70 -> 140)
        self.assertEqual(fake_u32.injected_frames[0][1][0][1], 570)
        self.assertEqual(fake_u32.injected_frames[0][1][1][1], 710)
        self.assertEqual(fake_u32.injected_frames[1][1][0][1], 500)
        self.assertEqual(fake_u32.injected_frames[1][1][1][1], 780)
        # Zero SendInput Ctrl+Wheel fallback calls when native touch injection works
        self.assertEqual(fake_u32.calls, [])

        # Linux _UInputTouchpad emits multi-touch slot events cleanly
        written: list[bytes] = []

        def fake_write(_fd: int, data: memoryview) -> int:
            written.append(bytes(data))
            return len(data)

        pad = _UInputTouchpad(99)
        with patch("slider.backends.linux_ydotool.os.write", side_effect=fake_write):
            pad.pinch("begin", 1.0)
            pad.pinch("update", 1.8)
            pad.pinch("end", 1.8)
        self.assertEqual(len(written), 3)
        self.assertFalse(pad._pinch_active)
        pad._fd = None  # prevent real close on fake fd 99


if __name__ == "__main__":
    unittest.main()
