"""Tests for optional desktop system-tray icon, Tkinter QR window, and TTY commands."""

from __future__ import annotations

import importlib
import io
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider import tray as tray_mod
from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.server import create_server
from slider.tray import (
    TrayCapability,
    _has_x11_systray,
    build_tray_icon_image,
    compute_qr_canvas_layout,
    detect_tray_capability,
    handle_tty_command,
    run_server_with_tray,
)


class _FakeDraw:
    def __init__(self, img: dict[str, object]) -> None:
        self.img = img
        self.rects: list[object] = []
        self.polygons: list[object] = []

    def rounded_rectangle(self, xy: object, radius: int = 0, fill: object = None) -> None:
        self.rects.append((xy, radius, fill))

    def polygon(self, xy: object, fill: object = None) -> None:
        self.polygons.append((xy, fill))


def _make_fake_pil() -> tuple[SimpleNamespace, SimpleNamespace, list[_FakeDraw]]:
    draws: list[_FakeDraw] = []

    def _new(mode: str, size: tuple[int, int], color: object) -> dict[str, object]:
        return {"mode": mode, "size": size, "color": color}

    def _draw(img: dict[str, object]) -> _FakeDraw:
        d = _FakeDraw(img)
        draws.append(d)
        return d

    return SimpleNamespace(new=_new), SimpleNamespace(Draw=_draw), draws


def _make_fake_tk() -> tuple[SimpleNamespace, list[SimpleNamespace]]:
    created_roots: list[SimpleNamespace] = []

    class _FakeVar:
        def __init__(self, value: str = "") -> None:
            self.value = value

        def set(self, v: str) -> None:
            self.value = v

        def get(self) -> str:
            return self.value

    class _FakeWidget:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.args = args
            self.kwargs = kwargs
            self.rects: list[tuple[int, int, int, int]] = []

        def pack(self, **_kw: object) -> None:
            pass

        def create_rectangle(self, x0: int, y0: int, x1: int, y1: int, **_kw: object) -> None:
            self.rects.append((x0, y0, x1, y1))

    class _FakeRoot:
        def __init__(self) -> None:
            self.protocols: dict[str, object] = {}
            self.withdrawn = False
            self.deiconified = False
            self.destroyed = False
            self.updates = 0
            created_roots.append(self)

        def title(self, _t: str) -> None:
            pass

        def configure(self, **_kw: object) -> None:
            pass

        def resizable(self, _w: bool, _h: bool) -> None:
            pass

        def protocol(self, name: str, cb: object) -> None:
            self.protocols[name] = cb

        def update(self) -> None:
            self.updates += 1

        def update_idletasks(self) -> None:
            pass

        def withdraw(self) -> None:
            self.withdrawn = True

        def deiconify(self) -> None:
            self.deiconified = True
            self.withdrawn = False

        def lift(self) -> None:
            pass

        def focus_force(self) -> None:
            pass

        def clipboard_clear(self) -> None:
            pass

        def clipboard_append(self, _t: str) -> None:
            pass

        def destroy(self) -> None:
            self.destroyed = True

    tk_mod = SimpleNamespace(
        Tk=_FakeRoot,
        Frame=_FakeWidget,
        Label=_FakeWidget,
        Canvas=_FakeWidget,
        Button=_FakeWidget,
        StringVar=lambda value="": _FakeVar(value),
    )
    return tk_mod, created_roots


class TrayTests(unittest.TestCase):
    def test_qr_canvas_layout_math_and_validation(self) -> None:
        cell, canvas, border = compute_qr_canvas_layout(25, target_px=240, border_modules=2)
        self.assertGreaterEqual(cell, 2)
        self.assertEqual(border, cell * 2)
        self.assertEqual(canvas, (25 + 4) * cell)
        with self.assertRaises(ValueError):
            compute_qr_canvas_layout(0)

    def test_build_tray_icon_image_draws_split_badge_and_chevrons(self) -> None:
        img_mod, draw_mod, draws = _make_fake_pil()
        img = build_tray_icon_image(64, image_mod=img_mod, draw_mod=draw_mod)
        self.assertEqual(img["size"], (64, 64))
        self.assertEqual(len(draws), 1)
        self.assertEqual(len(draws[0].rects), 3)  # outer bg + blue pane + green pane
        self.assertEqual(len(draws[0].polygons), 2)  # < and >

    def test_detect_tray_capability_headless_vs_windows(self) -> None:
        with (
            patch("slider.tray.sys.platform", "linux"),
            patch.dict("os.environ", {}, clear=True),
        ):
            cap = detect_tray_capability()
            self.assertFalse(cap.has_display)
            self.assertFalse(cap.tray_ready)
        with patch("slider.tray.sys.platform", "win32"):
            cap_win = detect_tray_capability()
            self.assertTrue(cap_win.has_display)

    def test_tty_command_dispatch(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="tray-tok", mode="presentation")
        srv = create_server(cfg, MockBackend())
        try:
            events: list[str] = []
            buf = io.StringIO()
            url = "http://192.168.0.10:41458/tok/"
            admin_url = f"{url}admin"
            common = dict(
                server=srv,
                remote_url=url,
                admin_url=admin_url,
                on_show_qr=lambda: events.append("qr"),
                on_open_url=lambda u: events.append(f"open:{u}"),
                on_quit=lambda: events.append("quit"),
                out=buf,
            )
            self.assertTrue(handle_tty_command("   ", **common))
            self.assertTrue(handle_tty_command("qr", **common))
            self.assertTrue(handle_tty_command("admin", **common))
            self.assertTrue(handle_tty_command("open", **common))
            self.assertTrue(handle_tty_command("status", **common))
            self.assertTrue(handle_tty_command("help", **common))
            self.assertTrue(handle_tty_command("bogus", **common))
            self.assertFalse(handle_tty_command("quit", **common))
            self.assertEqual(events, ["qr", f"open:{admin_url}", f"open:{url}", "quit"])
            self.assertIn("[STATUS]", buf.getvalue())
            self.assertIn("Unknown command", buf.getvalue())
        finally:
            srv.server_close()

    def test_run_server_with_tray_fallbacks_when_headless_or_missing_packages(self) -> None:
        served = 0

        class _FakeSrv:
            def __init__(self) -> None:
                self.state = SimpleNamespace(config=SimpleNamespace(mode="presentation", lock_ip=True))

            def serve_forever(self) -> None:
                nonlocal served
                served += 1

        out1 = io.StringIO()
        run_server_with_tray(
            _FakeSrv(),  # type: ignore[arg-type]
            remote_url="http://127.0.0.1:41458/tok/",
            capability=TrayCapability(False, True, True, True),
            out=out1,
        )
        self.assertEqual(served, 1)
        self.assertIn("headless terminal mode", out1.getvalue())

        out2 = io.StringIO()
        run_server_with_tray(
            _FakeSrv(),  # type: ignore[arg-type]
            remote_url="http://127.0.0.1:41458/tok/",
            capability=TrayCapability(True, False, False, False),
            out=out2,
        )
        self.assertEqual(served, 2)
        self.assertIn("slider[tray]", out2.getvalue())

    def test_run_server_with_mocked_pystray_and_tkinter_lifecycle(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="tray-tok", mode="presentation")
        srv = create_server(cfg, MockBackend())
        port = srv.server_address[1]
        img_mod, draw_mod, _ = _make_fake_pil()
        tk_mod, roots = _make_fake_tk()

        created_icons: list[object] = []

        class _FakeMenuItem:
            def __init__(self, text: object, action: object, **kwargs: object) -> None:
                self.text = text
                self.action = action
                self.kwargs = kwargs

        class _FakeMenu:
            SEPARATOR = "---"

            def __init__(self, *items: object) -> None:
                self.items = items

        class _FakeIcon:
            def __init__(self, name: str, icon: object, title: str, menu: object = None) -> None:
                self.name = name
                self.icon = icon
                self.title = title
                self.menu = menu
                self.started = False
                self.stopped = False
                created_icons.append(self)

            def run_detached(self) -> None:
                self.started = True

                # Trigger Show QR then Quit via the menu callbacks from another thread
                def _trigger() -> None:
                    for item in self.menu.items:
                        if getattr(item, "text", None) in ("Show QR Code", "Quit Server"):
                            item.action(self, item)

                threading.Thread(target=_trigger, daemon=True).start()

            def stop(self) -> None:
                self.stopped = True

        fake_pystray = SimpleNamespace(Icon=_FakeIcon, Menu=_FakeMenu, MenuItem=_FakeMenuItem)
        out = io.StringIO()
        try:
            run_server_with_tray(
                srv,
                remote_url=f"http://127.0.0.1:{port}/{srv.state.config.token}/",
                capability=TrayCapability(True, True, True, True),
                pystray_mod=fake_pystray,
                pil_modules=(img_mod, draw_mod),
                tk_mod=tk_mod,
                browser_opener=lambda _u: True,
                stdin=io.StringIO(""),
                out=out,
            )
            self.assertEqual(len(created_icons), 1)
            icon = created_icons[0]
            self.assertTrue(icon.started)  # type: ignore[attr-defined]
            self.assertTrue(icon.stopped)  # type: ignore[attr-defined]
            self.assertEqual(len(roots), 1)
            self.assertTrue(roots[0].destroyed)
            self.assertIn("System tray icon active", out.getvalue())
        finally:
            srv.server_close()

    def test_has_x11_systray_and_daemon_run_fallback_paths(self) -> None:
        # 1) Missing Xlib -> False without crashing
        with patch(
            "slider.tray_appindicator.importlib.import_module", side_effect=ImportError("no Xlib")
        ):
            self.assertFalse(_has_x11_systray())

        # 2) Mocked Xlib selection owner -> True when != NONE, False when == NONE
        fake_disp_ok = SimpleNamespace(
            get_default_screen=lambda: 0,
            intern_atom=lambda _name: 42,
            get_selection_owner=lambda _atom: 1234,
            close=lambda: None,
        )
        fake_disp_none = SimpleNamespace(
            get_default_screen=lambda: 0,
            intern_atom=lambda _name: 42,
            get_selection_owner=lambda _atom: 0,
            close=lambda: None,
        )
        fake_x = SimpleNamespace(NONE=0)
        with patch(
            "slider.tray_appindicator.importlib.import_module",
            side_effect=lambda name: (
                fake_x if name == "Xlib.X" else SimpleNamespace(Display=lambda: fake_disp_ok)
            ),
        ):
            self.assertTrue(_has_x11_systray())
        with patch(
            "slider.tray_appindicator.importlib.import_module",
            side_effect=lambda name: (
                fake_x if name == "Xlib.X" else SimpleNamespace(Display=lambda: fake_disp_none)
            ),
        ):
            self.assertFalse(_has_x11_systray())

        # 3) Real icon with .run() executes on a daemon thread and cleans up cleanly
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="daemon-tok", mode="presentation")
        srv = create_server(cfg, MockBackend())
        port = srv.server_address[1]
        img_mod, draw_mod, _ = _make_fake_pil()
        tk_mod, roots = _make_fake_tk()
        run_info: dict[str, object] = {}

        class _DaemonRunIcon:
            def __init__(self, name: str, icon: object, title: str, menu: object = None) -> None:
                self.menu = menu
                self.stop_evt = threading.Event()

            def run(self) -> None:
                run_info["is_daemon"] = threading.current_thread().daemon
                for item in self.menu.items:
                    if getattr(item, "text", None) == "Quit Server":
                        item.action(self, item)
                self.stop_evt.wait(timeout=2.0)

            def stop(self) -> None:
                self.stop_evt.set()

            def update_menu(self) -> None:
                pass

        fake_pystray = SimpleNamespace(
            Icon=_DaemonRunIcon,
            Menu=SimpleNamespace(SEPARATOR="---"),
            MenuItem=lambda text, action, **_kw: SimpleNamespace(text=text, action=action),
        )
        # Menu must still be callable/iterable:
        fake_pystray.Menu = type(
            "_M",
            (),
            {
                "SEPARATOR": "---",
                "__init__": lambda self, *items: setattr(self, "items", items),
            },
        )
        out = io.StringIO()
        try:
            with patch("slider.tray.sys.platform", "linux"):
                run_server_with_tray(
                    srv,
                    remote_url=f"http://127.0.0.1:{port}/{cfg.token}/",
                    capability=TrayCapability(True, True, True, True),
                    pystray_mod=fake_pystray,
                    pil_modules=(img_mod, draw_mod),
                    tk_mod=tk_mod,
                    stdin=io.StringIO(""),
                    out=out,
                )
            self.assertTrue(run_info.get("is_daemon"))
            self.assertEqual(len(roots), 1)
            self.assertTrue(roots[0].destroyed)
        finally:
            srv.server_close()

    def test_xorg_without_x11_systray_bridges_to_appindicator_or_falls_back_cleanly(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="wl-tok", mode="presentation")
        srv = create_server(cfg, MockBackend())
        port = srv.server_address[1]
        img_mod, draw_mod, _ = _make_fake_pil()
        tk_mod, roots = _make_fake_tk()

        class _XorgIcon:
            __module__ = "pystray._xorg"

            def __init__(self, *_a: object, **_kw: object) -> None:
                raise AssertionError("pystray._xorg must not launch without X11 systray")

        fake_pystray = SimpleNamespace(
            Icon=_XorgIcon,
            Menu=lambda *items: items,
            MenuItem=lambda text, action, **_kw: SimpleNamespace(text=text, action=action),
        )
        fake_pystray.Menu = type("_M", (), {"SEPARATOR": "---", "__init__": lambda self, *items: None})

        # Case A: No X11 systray and no system AppIndicator -> clean fallback to QR window + quit via WM_DELETE_WINDOW
        roots.clear()
        out_fallback = io.StringIO()
        real_import = importlib.import_module
        closed_by_protocol = threading.Event()
        try:
            with (
                patch("slider.tray._has_x11_systray", return_value=False),
                patch("slider.tray._find_system_gi_python", return_value=None),
                patch.object(
                    tray_mod.importlib,
                    "import_module",
                    side_effect=lambda name: fake_pystray if name == "pystray" else real_import(name),
                ),
            ):

                def _close_win_soon() -> None:
                    deadline = time.monotonic() + 10.0
                    while time.monotonic() < deadline:
                        if roots and roots[0].updates > 0 and "WM_DELETE_WINDOW" in roots[0].protocols:
                            roots[0].protocols["WM_DELETE_WINDOW"]()
                            closed_by_protocol.set()
                            return
                        threading.Event().wait(0.01)
                    srv.shutdown()

                threading.Thread(target=_close_win_soon, daemon=True).start()
                run_server_with_tray(
                    srv,
                    remote_url=f"http://127.0.0.1:{port}/{cfg.token}/",
                    capability=TrayCapability(True, True, True, True),
                    pil_modules=(img_mod, draw_mod),
                    tk_mod=tk_mod,
                    stdin=io.StringIO(""),
                    out=out_fallback,
                )
            self.assertTrue(closed_by_protocol.is_set())
            self.assertIn("showing QR window only", out_fallback.getvalue())
            self.assertFalse(roots[0].withdrawn)
            self.assertTrue(roots[0].destroyed)
        finally:
            srv.server_close()

        # Case B: No X11 systray, but system AppIndicator bridge succeeds
        cfg2 = RemoteConfig(host="127.0.0.1", port=0, token="wl-tok2", mode="presentation")
        srv2 = create_server(cfg2, MockBackend())
        port2 = srv2.server_address[1]
        roots.clear()
        bridge_stopped = threading.Event()

        class _FakeBridge:
            def __init__(self, *, on_action: object, **_kw: object) -> None:
                threading.Timer(0.05, lambda: on_action("quit")).start()  # type: ignore[operator]

            def set_status(self, _text: str) -> None:
                pass

            def stop(self) -> None:
                bridge_stopped.set()

        out_bridge = io.StringIO()
        try:
            with (
                patch("slider.tray._has_x11_systray", return_value=False),
                patch("slider.tray._find_system_gi_python", return_value="/usr/bin/python3"),
                patch("slider.tray._SystemAppIndicatorTray", _FakeBridge),
                patch.object(
                    tray_mod.importlib,
                    "import_module",
                    side_effect=lambda name: fake_pystray if name == "pystray" else real_import(name),
                ),
            ):
                run_server_with_tray(
                    srv2,
                    remote_url=f"http://127.0.0.1:{port2}/{cfg2.token}/",
                    capability=TrayCapability(True, True, True, True),
                    pil_modules=(img_mod, draw_mod),
                    tk_mod=tk_mod,
                    stdin=io.StringIO(""),
                    out=out_bridge,
                )
            self.assertIn("System tray icon active (AppIndicator)", out_bridge.getvalue())
            self.assertTrue(bridge_stopped.is_set())
        finally:
            srv2.server_close()

    def test_tk_qr_window_and_appindicator_bridge_lifecycle(self) -> None:
        from _server_helpers import wait_until
        from slider.tray_appindicator import (
            _find_system_gi_python,
            _resolve_bridge_script_path,
            _SystemAppIndicatorTray,
        )
        from slider.tray_qr import TkQrWindow

        # TkQrWindow hide/show/copy/refresh/pump/close/destroy paths
        tk_mod, roots = _make_fake_tk()
        opened: list[str] = []
        quit_called = [0]
        win = TkQrWindow(
            remote_url="http://10.0.0.5:41458/tok/",
            admin_url="http://10.0.0.5:41458/tok/admin",
            mode="presentation",
            lock_ip=False,
            get_status_text=lambda: "1 online",
            on_open_url=opened.append,
            on_quit=lambda: quit_called.__setitem__(0, quit_called[0] + 1),
            hide_on_close=True,
            tk_mod=tk_mod,
        )
        root = roots[0]
        root.clipboard_clear = lambda: None
        root.clipboard_append = lambda _t: None
        root.focus_force = lambda: None

        win.copy_url()
        self.assertIn("Copied", win._feedback_var.get())
        win.hide()
        self.assertTrue(root.withdrawn)
        win.show()
        self.assertTrue(root.deiconified)
        win.refresh_status()
        win.pump_once()
        self.assertEqual(root.updates, 1)

        # Hide on close when enabled, quit when disabled
        win._handle_window_close()
        self.assertTrue(root.withdrawn)
        win.set_hide_on_close(False)
        win._handle_window_close()
        self.assertEqual(quit_called[0], 1)

        # Error in pump_once marks window closed cleanly
        root.update = lambda: (_ for _ in ()).throw(RuntimeError("tk closed"))
        win.pump_once()
        self.assertTrue(win._closed)
        win.show()  # no-op once closed
        win.hide()
        win.refresh_status()
        win.destroy()

        # _has_x11_systray positive path with mocked Xlib
        class _FakeDisp:
            def get_default_screen(self) -> int:
                return 0

            def intern_atom(self, _name: str) -> int:
                return 10

            def get_selection_owner(self, _atom: int) -> int:
                return 99

            def close(self) -> None:
                pass

        fake_xlib_x = SimpleNamespace(NONE=0)
        fake_xlib_disp = SimpleNamespace(Display=_FakeDisp)
        with patch.dict(sys.modules, {"Xlib.X": fake_xlib_x, "Xlib.display": fake_xlib_disp}):
            self.assertTrue(_has_x11_systray())

        # _find_system_gi_python probe paths
        self.assertIsNotNone(_resolve_bridge_script_path())
        with (
            patch("slider.tray_appindicator.sys.platform", "linux"),
            patch("slider.tray_appindicator.sys.prefix", "/tmp/venv"),
            patch("slider.tray_appindicator.sys.base_prefix", "/usr"),
            patch("slider.tray_appindicator.sys.executable", "/tmp/venv/bin/python"),
            patch("slider.tray_appindicator.shutil.which", return_value="/usr/bin/python3"),
            patch("slider.tray_appindicator.Path.is_file", return_value=True),
            patch(
                "slider.tray_appindicator.subprocess.run",
                return_value=SimpleNamespace(returncode=0),
            ) as probe_run,
        ):
            found = _find_system_gi_python()
        self.assertEqual(found, "/usr/bin/python3")
        self.assertIn("-I", probe_run.call_args.args[0])
        self.assertIn("--probe", probe_run.call_args.args[0])

        # _SystemAppIndicatorTray happy path: ready, actions, set_status, stop
        actions_seen: list[str] = []

        class _FakeImg:
            def save(self, path: Path, _fmt: str) -> None:
                Path(path).write_bytes(b"PNG")

        class _FakeBridgeProc:
            def __init__(self, stdout_text: str, stderr_text: str = "") -> None:
                self.stdin = io.StringIO()
                self.stdout = io.StringIO(stdout_text)
                self.stderr = io.StringIO(stderr_text)
                self._rc: int | None = None
                self.terminated = False

            def poll(self) -> int | None:
                return self._rc

            def wait(self, timeout: float | None = None) -> int:
                self._rc = 0
                return 0

            def terminate(self) -> None:
                self.terminated = True

            def kill(self) -> None:
                self._rc = -9

        proc_ok = _FakeBridgeProc("ready\nshow\nignored\ncopy\n")
        with (
            patch("slider.tray_appindicator.subprocess.Popen", return_value=proc_ok) as popen_mock,
            patch("slider.tray_appindicator.select.select", side_effect=OSError("not real fd")),
        ):
            bridge = _SystemAppIndicatorTray(
                python_bin="/usr/bin/python3",
                icon_img=_FakeImg(),
                title="Slider",
                has_qr=True,
                init_status="0 online",
                on_action=actions_seen.append,
            )
            self.assertIn("-I", popen_mock.call_args.args[0])
            self.assertTrue(wait_until(lambda: actions_seen == ["show", "copy"]))
            bridge.set_status("1 online\nignored newline")
            stdin_written = proc_ok.stdin.getvalue()
            self.assertIn("status:1 online ignored newline\n", stdin_written)
            bridge.stop()
            bridge.stop()  # idempotent

        # _SystemAppIndicatorTray startup failure raises RuntimeError & cleans up temp dir
        proc_fail = _FakeBridgeProc("", "GTK display missing")
        with (
            patch("slider.tray_appindicator.subprocess.Popen", return_value=proc_fail),
            patch("slider.tray_appindicator.select.select", side_effect=OSError("not real fd")),
            self.assertRaises(RuntimeError) as err_ctx,
        ):
            _SystemAppIndicatorTray(
                python_bin="/usr/bin/python3",
                icon_img=_FakeImg(),
                title="Slider",
                has_qr=False,
                init_status="0 online",
                on_action=lambda _c: None,
            )
        self.assertIn("GTK display missing", str(err_ctx.exception))


if __name__ == "__main__":
    unittest.main()
