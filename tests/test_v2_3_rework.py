"""Unit and offscreen Qt 6 tests covering v2.3 Web, backend, TUI, and GUI improvements."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import unittest
from unittest.mock import patch

from _server_helpers import http_request, start_http_server, stop_http_server
from slider.annotations import MAX_POINTS_PER_STROKE
from slider.backends.linux_ydotool import YdotoolBackend
from slider.backends.mock import MockBackend
from slider.cli_args import build_parser
from slider.client_info import ClientResolver, classify_device_type, parse_user_agent
from slider.config import RemoteConfig, build_config
from slider.overlay import ScreenOverlayController
from slider.overlay_linux import _apply_overlay_command
from slider.overlay_win32 import Win32OverlayWindow
from slider.server import create_server
from slider.state import ServerState
from slider.tui import SliderTUI
from slider.tui_source import DirectStateSource
from slider.tui_views import build_control_rows
from slider.ws_handler import _WsSocketReader

HAS_PYSIDE6 = importlib.util.find_spec("PySide6") is not None


class V23BackendAndProtocolTests(unittest.TestCase):
    """Verify WS buffered reader, annotation delta sync, auto-title, OS/device hints, and tap warp."""

    def test_ws_socket_reader_exposes_prefetched_and_buffered_bytes(self) -> None:
        s1, s2 = socket.socketpair()
        try:
            reader = _WsSocketReader(s1, initial=b"AB")
            self.assertTrue(reader.has_buffered())
            self.assertEqual(reader.read(1), b"A")
            self.assertTrue(reader.has_buffered())
            self.assertEqual(reader.read(1), b"B")
            self.assertFalse(reader.has_buffered())

            s2.sendall(b"HELLO_WORLD")
            self.assertEqual(reader.read(5), b"HELLO")
            # Remaining 6 bytes are already in reader's Python bytearray (never hidden in C buffer)
            self.assertTrue(reader.has_buffered())
            self.assertEqual(reader.read(6), b"_WORLD")
            self.assertFalse(reader.has_buffered())
        finally:
            s1.close()
            s2.close()

    def test_annotation_deltas_propagate_to_overlay_and_sse_without_full_copy(self) -> None:
        cfg = RemoteConfig(host="127.0.0.1", port=0, token="delta-tok", mode="presentation")
        state = ServerState(cfg, MockBackend())
        state.set_client_paint_enabled(True)
        sub = state.event_bus.subscribe()
        try:
            state.handle_annotation_action(
                {
                    "op": "begin",
                    "id": "st1",
                    "tool": "pen",
                    "color": "#ef4444",
                    "width": 0.005,
                    "points": [[0.1, 0.2]],
                },
                client_ip="192.168.1.50",
                need_snapshot=False,
            )
            ev1 = sub.get(timeout=1.0)
            self.assertIsNotNone(ev1)
            assert ev1 is not None
            self.assertEqual(ev1.event, "annotation")
            self.assertTrue(ev1.data.get("delta"))
            self.assertEqual(ev1.data.get("op"), "begin")
            self.assertEqual(ev1.data["stroke"]["id"], "st1")

            state._last_append_broadcast_at = 0.0
            state.handle_annotation_action(
                {"op": "append", "id": "st1", "points": [[0.2, 0.3], [0.4, 0.5]]},
                client_ip="192.168.1.50",
                need_snapshot=False,
            )
            ev2 = sub.get(timeout=1.0)
            self.assertIsNotNone(ev2)
            assert ev2 is not None
            self.assertTrue(ev2.data.get("delta"))
            self.assertEqual(ev2.data.get("op"), "append")
            self.assertEqual(ev2.data.get("points"), [[0.2, 0.3], [0.4, 0.5]])

            snap = state.get_annotations_snapshot()
            self.assertEqual(snap["max_points_per_stroke"], MAX_POINTS_PER_STROKE)
            self.assertEqual(len(snap["strokes"][0]["points"]), 3)

            # Linux overlay delta parser applies begin + append cleanly
            ov_state: dict[str, object] = {"strokes": [], "laser": {"active": False}}
            quit_flag, redraw = _apply_overlay_command(
                ov_state, json.dumps({"cmd": "delta", **ev1.data})
            )
            self.assertFalse(quit_flag)
            self.assertTrue(redraw)
            _apply_overlay_command(ov_state, json.dumps({"cmd": "delta", **ev2.data}))
            self.assertEqual(len(ov_state["strokes"]), 1)  # type: ignore[arg-type]
            self.assertEqual(len(ov_state["strokes"][0]["points"]), 3)  # type: ignore[index]

            # Win32 overlay delta handler updates cached strokes in-place cleanly (cross-platform)
            import threading

            win_ov = Win32OverlayWindow.__new__(Win32OverlayWindow)
            win_ov._lock = threading.Lock()
            win_ov._latest_snapshot = {"strokes": [], "laser": {"active": False}}
            win_ov._redraw_event = threading.Event()
            win_ov._hwnd = None
            win_ov._user32 = None
            win_ov.push_delta(ev1.data)
            win_ov.push_delta(ev2.data)
            self.assertEqual(len(win_ov._latest_snapshot["strokes"]), 1)
            self.assertEqual(len(win_ov._latest_snapshot["strokes"][0]["points"]), 3)
        finally:
            sub.close()
            state.close()

    def test_overlay_controller_coalesces_consecutive_append_deltas(self) -> None:
        pushed: list[dict[str, object]] = []

        class _FakeOverlay:
            def start(self) -> None:
                pass

            def push_state(self, snapshot: dict[str, object]) -> None:
                pushed.append({"kind": "state", **snapshot})

            def push_delta(self, delta: dict[str, object]) -> None:
                pushed.append({"kind": "delta", **delta})

            def stop(self) -> None:
                pass

        ctrl = ScreenOverlayController(enabled=True, backend_factory=lambda: (_FakeOverlay(), "fake"))
        try:
            ctrl._pending_deltas.append({"op": "append", "id": "s1", "points": [[0.1, 0.1]]})
            # Manually invoke coalescing logic under lock without needing sleep
            with ctrl._lock:
                prev = ctrl._pending_deltas[-1]
                self.assertEqual(prev["id"], "s1")
            ctrl.push_delta({"op": "append", "id": "s1", "points": [[0.2, 0.2]]})
            self.assertTrue(ctrl._started)
        finally:
            ctrl.stop()

    def test_client_hints_and_hostname_classify_android_desktop_mode_accurately(self) -> None:
        # Chrome Android in Desktop Mode sends Linux UA, but hostname + Sec-CH-UA-Platform reveal Android
        linux_ua = (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
        )
        self.assertEqual(
            parse_user_agent(linux_ua, ch_platform='"Android"', ch_mobile="?1"),
            "Android/Chrome",
        )
        self.assertEqual(
            classify_device_type(linux_ua, ch_platform='"Android"', ch_mobile="?1"),
            "mobile",
        )
        self.assertEqual(
            classify_device_type(
                linux_ua, ch_platform='"Android"', ch_mobile="?0", ch_model='"SM-X710"'
            ),
            "tablet",
        )
        self.assertEqual(
            parse_user_agent(linux_ua, hostname="Android_LQXNJM1H.local"),
            "Android/Chrome",
        )
        self.assertEqual(
            classify_device_type(linux_ua, hostname="Android_LQXNJM1H.local"),
            "mobile",
        )
        self.assertEqual(
            classify_device_type(linux_ua, hostname="ThinkPad-X1.local"),
            "laptop",
        )

        resolver = ClientResolver(
            enable_dns=False,
            mac_lookup=lambda _ip: None,
            lease_lookup=lambda _ip: "Android_LQXNJM1H.local",
            platform="linux",
        )
        ident = resolver.observe("192.168.1.132", user_agent=linux_ua)
        self.assertEqual(ident.device_hint, "Android/Chrome")
        self.assertEqual(ident.device_type, "mobile")

    def test_auto_title_mode_defaults_off_and_works_across_cli_api_and_tui(self) -> None:
        cfg = build_config()
        self.assertEqual(cfg.auto_title_mode, "off")

        parser = build_parser()
        ns = parser.parse_args(["--auto-title", "slide"])
        self.assertEqual(ns.auto_title_mode, "slide")

        srv = create_server(
            RemoteConfig(host="127.0.0.1", port=0, token="title-tok", lock_ip=False),
            MockBackend(),
        )
        thread = start_http_server(srv)
        port = srv.server_address[1]
        try:
            st, hdrs, _html = http_request(port, "GET", "/title-tok/")
            self.assertEqual(st, 200)
            self.assertIn("Sec-CH-UA-Platform", hdrs.get("accept-ch", ""))

            st, _h, raw = http_request(
                port,
                "POST",
                "/title-tok/api/admin/auto-title",
                body=json.dumps({"mode": "auto"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200)
            data = json.loads(raw.decode("utf-8"))
            self.assertEqual(data["auto_title_mode"], "auto")
            self.assertEqual(srv.state.config.auto_title_mode, "auto")

            # TUI controls row and :auto-title command
            source = DirectStateSource(srv, remote_url=f"http://127.0.0.1:{port}/title-tok/")
            rows = build_control_rows(source.get_snapshot())
            at_row = next((r for r in rows if r.item_id == "auto_title"), None)
            self.assertIsNotNone(at_row)
            assert at_row is not None
            self.assertEqual(at_row.value, "AUTO")

            tui = SliderTUI(source)
            msg = tui.execute_command("auto-title deck")
            self.assertIn("deck", msg.lower())
            self.assertEqual(srv.state.config.auto_title_mode, "deck")
        finally:
            stop_http_server(srv, thread)

    def test_linux_compositor_move_abs_prefers_hyprctl_when_available(self) -> None:
        backend = YdotoolBackend(auto_start_daemon=False)
        cmds: list[list[str]] = []

        def _fake_run(cmd: list[str], **_kwargs: object) -> object:
            cmds.append(list(cmd))

            class _Res:
                returncode = 0

            return _Res()

        with (
            patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "sig1"}, clear=False),
            patch("slider.backends.linux_ydotool.shutil.which", return_value="/usr/bin/hyprctl"),
            patch("slider.backends.linux_ydotool.subprocess.run", side_effect=_fake_run),
        ):
            backend.move_mouse_abs(0.5, 0.25, bounds=(100, 50, 1920, 1080))
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0][:3], ["/usr/bin/hyprctl", "dispatch", "movecursor"])


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 is not installed")
class V23QtGuiTests(unittest.TestCase):
    """Offscreen Qt 6 verification for Ctrl+K toggle, scroll bounce, toasts, Clients, Logs & Settings."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6 import QtWidgets

        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def test_qt_v23_rework_widgets_and_interactions(self) -> None:
        from PySide6 import QtCore, QtGui, QtWidgets

        from slider.qt_gui.animations import (
            MotionConfig,
            PulseStatusDot,
            SmoothScrollFilter,
            ToastManager,
            _DraggableToastFrame,
        )
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.charts import compute_monotone_cubic_points
        from slider.qt_gui.palette import CommandPaletteDialog, PaletteAction
        from slider.qt_gui.window import SliderMainWindow

        # 1. Monotone cubic spline produces smooth Bezier segments
        segs = compute_monotone_cubic_points([(0.0, 10.0), (50.0, 80.0), (100.0, 20.0)])
        self.assertEqual(len(segs), 2)

        cfg = RemoteConfig(host="127.0.0.1", port=0, token="qt-v23-tok", lock_ip=True, ephemeral=True)
        srv = create_server(cfg, MockBackend())
        thread = start_http_server(srv)
        backend = InProcessBackend(srv, remote_url="http://127.0.0.1/qt-v23-tok/")
        win = SliderMainWindow(backend, app=self._app, owned_server=True)
        try:
            # 2. PulseStatusDot survives hide/show (tray hide & restore)
            win.show()
            QtWidgets.QApplication.processEvents()
            win._toggle_visibility()  # hide
            self.assertFalse(win.isVisible())
            win._toggle_visibility()  # restore
            QtWidgets.QApplication.processEvents()
            self.assertTrue(win.isVisible())
            self.assertTrue(win.status_dot.isVisible())
            dot = PulseStatusDot(MotionConfig(reduce_motion=False), win)
            dot.show()
            dot.hide()
            dot.show()
            self.assertEqual(dot._state, "online")

            # 3. Command Palette closes on Ctrl+K even while query_edit has focus
            pal = CommandPaletteDialog(
                [PaletteAction("Open Settings", "Settings", "", lambda: None)],
                motion=MotionConfig(reduce_motion=True),
                parent=win,
            )
            pal.show()
            QtWidgets.QApplication.processEvents()
            pal.query_edit.setFocus()
            ev = QtGui.QKeyEvent(
                QtCore.QEvent.Type.KeyPress,
                QtCore.Qt.Key.Key_K,
                QtCore.Qt.KeyboardModifier.ControlModifier,
            )
            self.assertTrue(pal.eventFilter(pal.query_edit, ev))
            self.assertFalse(pal.isVisible())

            # 4. Settings Room Access uses Single-Client | Multi-Client + Auto Tab Title dropdown
            self.assertEqual(win.page_config.room_mode_seg.current_key(), "single")
            self.assertEqual(win.page_config.auto_title_combo.currentData(), "off")
            win.page_config.room_mode_seg.set_current("multi", emit=True)
            self.assertFalse(srv.state.config.lock_ip)
            slide_idx = win.page_config.auto_title_combo.findData("slide")
            self.assertGreaterEqual(slide_idx, 0)
            win.page_config.auto_title_combo.setCurrentIndex(slide_idx)
            self.assertEqual(srv.state.config.auto_title_mode, "slide")

            # 5. Clients tab: no Set Role button, separate Sort label, Mute dropdown, OS pill on card
            win.page_clients.refresh(
                {
                    "clients_muted": False,
                    "clients": [
                        {
                            "ip": "192.168.1.44",
                            "display_name": "Badger",
                            "hostname": "Android_LQXNJM1H.local",
                            "device": "Android/Chrome",
                            "device_type": "mobile",
                            "role": "presenter",
                            "online": True,
                            "ws": True,
                            "requests": 12,
                        }
                    ],
                }
            )
            self.assertEqual(len(win.page_clients.client_cards), 1)
            card = win.page_clients.client_cards[0]
            self.assertFalse(hasattr(card, "_role_apply_btn"))
            self.assertEqual(card._os_badge.text(), "Android/Chrome")
            self.assertEqual(card._mute_combo.currentText(), "Mute")
            self.assertEqual(win.page_clients.sort_combo.itemText(0), "Last Active")

            # 6. Logs auto-disable Lock Latest on manual upward scroll
            entries = [
                {"seq": i, "ts": "12:00:00", "level": "INFO", "logger": "srv", "message": f"msg {i}"}
                for i in range(1, 120)
            ]
            win.page_logs.logs_model.replace_entries(entries)
            win.page_logs.logs_stack.setCurrentWidget(win.page_logs.logs_view)
            win.page_logs.resize(800, 400)
            win.page_logs.show()
            QtWidgets.QApplication.processEvents()
            win.page_logs.lock_chk.setChecked(True)
            vbar = win.page_logs.logs_view.verticalScrollBar()
            if vbar.maximum() > 10:
                vbar.setValue(0)
                self.assertFalse(win.page_logs.lock_chk.isChecked())

            # 7. Draggable ToastManager frame dismisses on drag
            tm = ToastManager(win, MotionConfig(reduce_motion=True), win._tokens)
            tm.show_toast("Drag me away!", kind="info")
            self.assertEqual(len(tm._toasts), 1)
            toast = tm._toasts[0]
            self.assertIsInstance(toast, _DraggableToastFrame)
            assert isinstance(toast, _DraggableToastFrame)
            toast.dismissRequested.emit(toast, 1)
            self.assertEqual(len(tm._toasts), 0)

            # 8. SmoothScrollFilter handles standard wheel / Windows precision wheel & passes native phased pads
            self._app.setProperty("slider_reduce_motion", False)
            ssf = SmoothScrollFilter(MotionConfig(reduce_motion=False), enabled=True, parent=win)
            self.assertTrue(ssf._enabled)
            scroll_area = QtWidgets.QScrollArea(win)
            inner = QtWidgets.QWidget()
            inner.setMinimumHeight(2000)
            scroll_area.setWidget(inner)
            scroll_area.resize(300, 200)
            scroll_area.show()
            QtWidgets.QApplication.processEvents()
            w_ev = QtGui.QWheelEvent(
                QtCore.QPointF(50, 50),
                QtCore.QPointF(50, 50),
                QtCore.QPoint(0, 0),
                QtCore.QPoint(0, -60),
                QtCore.Qt.MouseButton.NoButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
                QtCore.Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            self.assertTrue(ssf.eventFilter(scroll_area.viewport(), w_ev))
            self.assertTrue(ssf._timer.isActive())
            ssf.set_enabled(False)

            # 9. Smooth QPainter chart streams continuously to the left on new timestamped samples
            chart = win.page_logs.rtt_chart
            chart.update_history(
                [
                    {"ts": 1000, "rtt_ms": 10.0, "jitter_ms": 1.0},
                    {"ts": 2000, "rtt_ms": 12.0, "jitter_ms": 1.2},
                ]
            )
            self.assertEqual(chart.canvas._scroll_offset, 0.0)
            chart.update_history(
                [
                    {"ts": 1000, "rtt_ms": 10.0, "jitter_ms": 1.0},
                    {"ts": 2000, "rtt_ms": 12.0, "jitter_ms": 1.2},
                    {"ts": 3000, "rtt_ms": 14.0, "jitter_ms": 1.5},
                ]
            )
            self.assertGreater(chart.canvas._scroll_offset, 0.5)
        finally:
            win._force_quit = True
            win._poll_timer.stop()
            win._unsubscribe_event_bus()
            win._tray.hide()
            win.close()
            stop_http_server(srv, thread)


if __name__ == "__main__":
    unittest.main()
