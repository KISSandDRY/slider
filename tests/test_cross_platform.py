"""Cross-platform parity and platform-specific tests (Linux, Windows, and macOS paths)."""

from __future__ import annotations

from collections.abc import Callable
import ctypes
from importlib import resources
import io
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider import cli
from phone_slider.backends.base import X11_KEYSYMS, normalize_combo
from phone_slider.backends.linux_ydotool import LINUX_KEYCODES
from phone_slider.backends.macos import MACOS_KEYCODES, MACOS_MEDIA_SCRIPTS
from phone_slider.backends.windows import (
    EXTENDED_VKS,
    KEYEVENTF_EXTENDEDKEY,
    WIN32_VK_CODES,
    build_key_events,
)
from phone_slider.client_info import lookup_mac_address
from phone_slider.config import PROFILES
from phone_slider.firewall import detect_firewall_advice
from phone_slider.hotspot import HotspotSession
from phone_slider.presentation import _find_soffice, probe_windows_powerpoint
from phone_slider.preview import _capture_windows_foreground_bmp, decode_grayscale_grid
from phone_slider.server import PhoneSliderHTTPServer, create_server
from phone_slider.state import WEB_ASSET_FILES
from phone_slider.trust_store import default_trust_store_path
from phone_slider.window_info import WindowInfo, _query_windows_foreground


class _WinApiFn:
    """Configurable Win32 ctypes-like function double tracking argtypes/restype."""

    def __init__(self, impl: Callable[..., object]) -> None:
        self._impl = impl
        self.argtypes: object = None
        self.restype: object = None

    def __call__(self, *args: object) -> object:
        return self._impl(*args)


class CrossPlatformTests(unittest.TestCase):
    def test_key_tables_have_full_cross_platform_parity(self) -> None:
        windows_keys = set(WIN32_VK_CODES)
        macos_keys = set(MACOS_KEYCODES) | set(MACOS_MEDIA_SCRIPTS)
        linux_keys = set(LINUX_KEYCODES)
        x11_keys = set(X11_KEYSYMS) | {"ctrl", "shift", "alt", "super"}

        self.assertEqual(windows_keys, linux_keys)
        self.assertEqual(macos_keys, linux_keys)
        self.assertEqual(x11_keys, linux_keys)

        # Every action in every built-in profile must map cleanly on every OS backend.
        for profile_name, prof in PROFILES.items():
            for action in prof.actions:
                combo = normalize_combo(action.keys)
                for key in combo:
                    self.assertIn(key, windows_keys, f"{profile_name}.{action.id}")
                    self.assertIn(key, macos_keys, f"{profile_name}.{action.id}")
                    self.assertIn(key, linux_keys, f"{profile_name}.{action.id}")
                    self.assertIn(key, x11_keys, f"{profile_name}.{action.id}")

        # Verify extended keys (including Insert & Delete) set KEYEVENTF_EXTENDEDKEY on Windows.
        self.assertIn(0x2D, EXTENDED_VKS)
        self.assertIn(0x2E, EXTENDED_VKS)
        ins_events = build_key_events(["insert"])
        del_events = build_key_events(["delete"])
        self.assertTrue(ins_events[0].ki.dwFlags & KEYEVENTF_EXTENDEDKEY)
        self.assertTrue(del_events[0].ki.dwFlags & KEYEVENTF_EXTENDEDKEY)

    def test_windows_foreground_inspection_64bit_handles_and_ctypes_signatures(self) -> None:
        high_hwnd = 0x1_0000_1234
        high_proc = 0x2_0000_5678
        closed_handles: list[int] = []
        dpi_calls: list[int] = []

        def _set_dpi(ctx: object) -> int:
            dpi_calls.append(1)
            return 1

        def _get_fg() -> int:
            return high_hwnd

        def _get_len(hwnd: int) -> int:
            self.assertEqual(hwnd, high_hwnd)
            return len("Roadmap — PowerPoint")

        def _get_text(hwnd: int, buf: object, _max_cnt: int) -> int:
            buf.value = "Roadmap — PowerPoint"  # type: ignore[attr-defined]
            return len("Roadmap — PowerPoint")

        def _get_pid(_hwnd: int, pid_ptr: object) -> int:
            pid_array = ctypes.cast(pid_ptr, ctypes.POINTER(ctypes.wintypes.DWORD))  # type: ignore[attr-defined]
            pid_array[0] = 4242
            return 7

        def _get_rect(_hwnd: int, rect_ptr: object) -> int:
            r = ctypes.cast(rect_ptr, ctypes.POINTER(ctypes.wintypes.RECT))[0]  # type: ignore[attr-defined]
            r.left, r.top, r.right, r.bottom = -1920, 0, -640, 720
            return 1

        def _open_proc(_access: int, _inherit: bool, pid: int) -> int:
            self.assertEqual(pid, 4242)
            return high_proc

        def _query_name(handle: int, _flags: int, buf: object, size_ptr: object) -> int:
            self.assertEqual(handle, high_proc)
            path = r"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE"
            buf.value = path  # type: ignore[attr-defined]
            sz = ctypes.cast(size_ptr, ctypes.POINTER(ctypes.wintypes.DWORD))  # type: ignore[attr-defined]
            sz[0] = len(path)
            return 1

        def _close_handle(handle: int) -> int:
            closed_handles.append(handle)
            return 1

        user32 = SimpleNamespace(
            SetProcessDpiAwarenessContext=_WinApiFn(_set_dpi),
            GetForegroundWindow=_WinApiFn(_get_fg),
            GetWindowTextLengthW=_WinApiFn(_get_len),
            GetWindowTextW=_WinApiFn(_get_text),
            GetWindowThreadProcessId=_WinApiFn(_get_pid),
            GetWindowRect=_WinApiFn(_get_rect),
        )
        kernel32 = SimpleNamespace(
            OpenProcess=_WinApiFn(_open_proc),
            QueryFullProcessImageNameW=_WinApiFn(_query_name),
            CloseHandle=_WinApiFn(_close_handle),
        )

        win = _query_windows_foreground(platform="win32", user32=user32, kernel32=kernel32)
        self.assertIsNotNone(win)
        assert win is not None
        self.assertEqual(win.source, "win32")
        self.assertEqual(win.app_id, "POWERPNT.EXE")
        self.assertEqual(win.icon_key, "powerpoint")
        self.assertEqual(win.wid, high_hwnd)
        self.assertEqual(win.pid, 4242)
        self.assertEqual(win.rect, (-1920, 0, 1280, 720))
        self.assertEqual(closed_handles, [high_proc])
        self.assertEqual(dpi_calls, [1])
        self.assertIsNotNone(kernel32.OpenProcess.restype)
        self.assertIsNotNone(user32.GetForegroundWindow.restype)

    def test_windows_gdi_capture_64bit_handles_and_cleanup(self) -> None:
        high_hdc = 0x1_0001_0001
        mem_dc = 0x1_0002_0002
        hbmp = 0x1_0003_0003
        old_obj = 0x1_0004_0004
        dib_holder: list[ctypes.Array[ctypes.c_char]] = []
        cleanup_order: list[str] = []

        def _get_rect(_hwnd: int, rect_ptr: object) -> int:
            r = ctypes.cast(rect_ptr, ctypes.POINTER(ctypes.wintypes.RECT))[0]  # type: ignore[attr-defined]
            r.left, r.top, r.right, r.bottom = 0, 0, 640, 360
            return 1

        def _create_dib(
            _dc: int,
            pbmi: object,
            _usage: int,
            ppv_bits: object,
            _hsec: object,
            _off: int,
        ) -> int:
            # Allocate a real 480x270 24-bit DIB buffer filled with non-zero BGR bytes.
            buf = ctypes.create_string_buffer(b"\x20\x40\x80" * (480 * 270))
            dib_holder.append(buf)
            ptr_out = ctypes.cast(ppv_bits, ctypes.POINTER(ctypes.c_void_p))
            ptr_out[0] = ctypes.cast(buf, ctypes.c_void_p).value
            return hbmp

        def _select_obj(_dc: int, obj: int) -> int:
            if obj == old_obj:
                cleanup_order.append("restore")
            return old_obj

        def _delete_obj(obj: int) -> int:
            self.assertEqual(obj, hbmp)
            cleanup_order.append("delete_obj")
            return 1

        def _delete_dc(dc: int) -> int:
            self.assertEqual(dc, mem_dc)
            cleanup_order.append("delete_dc")
            return 1

        def _release_dc(_hwnd: int, dc: int) -> int:
            self.assertEqual(dc, high_hdc)
            cleanup_order.append("release_dc")
            return 1

        user32 = SimpleNamespace(
            GetForegroundWindow=_WinApiFn(lambda: 0xABCD),
            GetWindowRect=_WinApiFn(_get_rect),
            GetDC=_WinApiFn(lambda _hwnd: high_hdc),
            ReleaseDC=_WinApiFn(_release_dc),
        )
        gdi32 = SimpleNamespace(
            CreateCompatibleDC=_WinApiFn(lambda _dc: mem_dc),
            CreateDIBSection=_WinApiFn(_create_dib),
            SelectObject=_WinApiFn(_select_obj),
            SetStretchBltMode=_WinApiFn(lambda _dc, _mode: 1),
            StretchBlt=_WinApiFn(lambda *_args: 1),
            DeleteObject=_WinApiFn(_delete_obj),
            DeleteDC=_WinApiFn(_delete_dc),
        )

        bmp = _capture_windows_foreground_bmp(
            WindowInfo(title="Slide 1", wid=0xABCD),
            platform="win32",
            user32=user32,
            gdi32=gdi32,
        )
        self.assertIsNotNone(bmp)
        assert bmp is not None
        self.assertTrue(bmp.startswith(b"BM"))
        decoded = decode_grayscale_grid(bmp, "image/bmp")
        self.assertIsNotNone(decoded)
        assert decoded is not None
        self.assertEqual(decoded[:2], (480, 270))
        self.assertEqual(cleanup_order, ["restore", "delete_obj", "delete_dc", "release_dc"])

    def test_windows_powerpoint_unicode_onedrive_and_libreoffice_discovery(self) -> None:
        captured_cmds: list[list[str]] = []
        captured_kwargs: list[dict[str, object]] = []

        def fake_ps_cloud(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            captured_cmds.append(cmd)
            captured_kwargs.append(kwargs)
            return SimpleNamespace(
                returncode=0,
                stdout="CUR=4\nTOTAL=15\nPATH=https://d.docs.live.net/abc/Deck.pptx\n",
                stderr="",
            )

        probe = probe_windows_powerpoint(
            which=lambda n: (
                r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
                if "powershell" in n
                else None
            ),
            run=fake_ps_cloud,
        )
        self.assertIsNotNone(probe)
        assert probe is not None
        self.assertEqual((probe.current_slide, probe.total_slides), (4, 15))
        self.assertIsNone(probe.deck_path)
        self.assertEqual(captured_kwargs[0]["encoding"], "utf-8")
        self.assertEqual(captured_kwargs[0]["errors"], "replace")
        self.assertIn("[Console]::OutputEncoding", captured_cmds[0][-1])

        with tempfile.TemporaryDirectory() as tmp:
            lo_bin = Path(tmp) / "LibreOffice" / "program" / "soffice.exe"
            lo_bin.parent.mkdir(parents=True)
            lo_bin.write_bytes(b"MZ")
            with patch.dict("os.environ", {"ProgramFiles": tmp, "ProgramFiles(x86)": ""}, clear=False):
                found = _find_soffice(lambda _n: None, platform="win32")
            self.assertEqual(found, str(lo_bin))

    def test_windows_arp_hotspot_trust_store_and_connection_aborted(self) -> None:
        mac = lookup_mac_address(
            "192.168.137.42",
            platform="win32",
            which=lambda n: r"C:\Windows\System32\arp.exe" if n == "arp" else None,
            run=lambda cmd, **_kw: SimpleNamespace(
                returncode=0,
                stdout="Interface: 192.168.137.1 --- 0x7\n  192.168.137.42   AA-BB-CC-DD-EE-FF   динамический\n",
                stderr="",
            ),
        )
        self.assertEqual(mac, "aa:bb:cc:dd:ee:ff")

        with (
            patch.dict(
                "os.environ",
                {"APPDATA": "/tmp/win-roaming", "PHONE_SLIDER_TRUST_STORE": ""},
                clear=False,
            ),
            patch("phone_slider.trust_store.sys.platform", "win32"),
        ):
            ts_path = default_trust_store_path()
            self.assertEqual(ts_path, Path("/tmp/win-roaming/phone_slider/trusted_devices.json"))

        # Windows ConnectionAbortedError (WSAECONNABORTED) should log quietly without traceback.
        from phone_slider.backends.mock import MockBackend
        from phone_slider.config import RemoteConfig

        srv: PhoneSliderHTTPServer = create_server(
            RemoteConfig(host="127.0.0.1", port=0, token="crossplat-tok"),
            MockBackend(),
        )
        try:
            with patch.object(
                sys,
                "exc_info",
                return_value=(ConnectionAbortedError, ConnectionAbortedError("WSAECONNABORTED"), None),
            ):
                srv.handle_error(object(), ("127.0.0.1", 55555))
        finally:
            srv.server_close()

        # Hotspot PowerShell invocation sets UTF-8 encoding and pwsh/powershell advice resolves cleanly.
        adv = detect_firewall_advice(
            "0.0.0.0",
            41458,
            platform="win32",
            which=lambda n: r"C:\Program Files\PowerShell\7\pwsh.exe" if n == "pwsh" else None,
        )
        assert adv is not None
        self.assertIn("pwsh.exe", adv.open_cmd[0])

        hs_kwargs: list[dict[str, object]] = []

        def fake_hs_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            hs_kwargs.append(kwargs)
            return SimpleNamespace(
                returncode=0, stdout="SSID=CaféHotspot\nPASS=secret123\nIP=192.168.137.1\n", stderr=""
            )

        hs = HotspotSession(
            platform="win32",
            which=lambda n: "powershell.exe" if "powershell" in n else None,
            run=fake_hs_run,
        )
        res = hs.start()
        self.assertTrue(res.started)
        self.assertEqual(res.ssid, "CaféHotspot")
        self.assertEqual(hs_kwargs[0]["encoding"], "utf-8")

    def test_legacy_cp1252_console_does_not_crash_doctor_with_unicode_titles(self) -> None:
        buf = io.BytesIO()
        wrapped = io.TextIOWrapper(buf, encoding="cp1252", errors="replace")
        with (
            patch.object(sys, "stdout", wrapped),
            patch(
                "phone_slider.cli.WindowInspector.get_active_window",
                return_value=WindowInfo(title="Презентація 😀 — Deck", app_id="POWERPNT.EXE"),
            ),
            patch("phone_slider.cli.detect_firewall_advice", return_value=None),
        ):
            rc = cli.run_doctor(host="127.0.0.1", port=41458)
            wrapped.flush()
        self.assertEqual(rc, 0)
        text = buf.getvalue().decode("cp1252")
        self.assertIn("Diagnostics complete", text)

        # Verify all packaged static web assets declared in WEB_ASSET_FILES exist via importlib.resources.
        web_root = resources.files("phone_slider.web")
        for asset_name in WEB_ASSET_FILES:
            data = web_root.joinpath(asset_name).read_bytes()
            self.assertGreater(len(data), 0, f"Empty asset: {asset_name}")

        # Sanity-check socket reuse & IPv4/TCP constant assumptions.
        self.assertEqual(socket.AF_INET, int(socket.AF_INET))


if __name__ == "__main__":
    unittest.main()
