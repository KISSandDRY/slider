"""Tests for optional desktop system-tray icon, Tkinter QR window, and TTY commands."""

from __future__ import annotations

import io
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.backends.mock import MockBackend
from phone_slider.config import RemoteConfig
from phone_slider.server import create_server
from phone_slider.tray import (
    TrayCapability,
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
            patch("phone_slider.tray.sys.platform", "linux"),
            patch.dict("os.environ", {}, clear=True),
        ):
            cap = detect_tray_capability()
            self.assertFalse(cap.has_display)
            self.assertFalse(cap.tray_ready)
        with patch("phone_slider.tray.sys.platform", "win32"):
            cap_win = detect_tray_capability()
            self.assertTrue(cap_win.has_display)

    def test_tty_command_dispatch(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="tray-tok", profile="presentation")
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
                self.state = SimpleNamespace(
                    config=SimpleNamespace(profile="presentation", lock_ip=True)
                )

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
        self.assertIn("phone-slider[tray]", out2.getvalue())

    def test_run_server_with_mocked_pystray_and_tkinter_lifecycle(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="tray-tok", profile="presentation")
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


if __name__ == "__main__":
    unittest.main()
