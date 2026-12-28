"""Cross-platform Qt 6 GUI paint, chart, dialog, model, palette, and page coverage tests."""

from __future__ import annotations

import os
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6 import QtCore, QtGui, QtWidgets

    _HAS_PYSIDE6 = True
except ImportError:  # pragma: no cover
    _HAS_PYSIDE6 = False


@unittest.skipUnless(_HAS_PYSIDE6, "PySide6 is required for Qt GUI rendering tests")
class QtGuiRenderingAndWidgetsTests(unittest.TestCase):
    """Exercise real Qt 6 QPainter charts, dialogs, models, palette, widgets, and cockpit pages."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def _pump(self, cycles: int = 4) -> None:
        for _ in range(cycles):
            self.app.processEvents()

    def test_dialogs_render_and_interact(self) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.dialogs import (
            AboutDialog,
            ConfirmDialog,
            HelpDialog,
            JoinPinDialog,
            TlsCertDialog,
        )
        from slider.qt_gui.settings_dialog import SettingsDialog
        from slider.qt_gui.theme import GuiPreferences, get_theme

        tokens = get_theme("dark")
        motion = MotionConfig(reduce_motion=True)

        tls_dlg = TlsCertDialog(
            {
                "enabled": True,
                "mode": "local_ca",
                "fingerprint": "AA:BB:CC:DD:EE:FF",
                "cert_path": "/tmp/slider-cert.pem",
                "ca_path": "/tmp/slider-ca.pem",
                "ca_installed": False,
                "sans": ["192.168.1.42", "slider.local"],
            },
            tokens,
            motion,
            ca_download_url="https://192.168.1.42:41458/ca.crt",
        )
        tls_dlg.show()
        self._pump()
        self.assertFalse(tls_dlg.grab().isNull())
        tls_dlg.close()

        confirm_dlg = ConfirmDialog(
            None,
            "Stop Server?",
            "Active clients will be disconnected.",
            confirm_label="Stop",
            cancel_label="Cancel",
            danger=True,
            tokens=tokens,
            motion=motion,
        )
        confirm_dlg.show()
        self._pump()
        self.assertFalse(confirm_dlg.grab().isNull())
        confirm_dlg.reject()
        confirm_dlg.close()

        called: list[str] = []
        about_dlg = AboutDialog(
            tokens,
            motion,
            on_check_updates=lambda: called.append("updates"),
        )
        about_dlg.show()
        self._pump()
        self.assertFalse(about_dlg.grab().isNull())
        about_dlg.close()

        help_dlg = HelpDialog(
            tokens,
            motion,
            on_open_github_docs=lambda: called.append("gh"),
            on_open_local_docs=lambda: called.append("local"),
        )
        help_dlg.show()
        self._pump()
        self.assertFalse(help_dlg.grab().isNull())
        help_dlg.close()

        pin_dlg = JoinPinDialog(tokens, motion, enabled=True, current_pin="4829")
        pin_dlg.show()
        self._pump()
        self.assertFalse(pin_dlg.grab().isNull())
        pin_dlg.close()

        prefs = GuiPreferences(theme="dark", ui_font_size=15)
        applied: list[GuiPreferences] = []
        settings_dlg = SettingsDialog(
            prefs,
            is_ephemeral=True,
            on_apply=lambda p: applied.append(p),
        )
        settings_dlg.show()
        self._pump()
        self.assertFalse(settings_dlg.grab().isNull())
        settings_dlg.close()

    def test_models_and_command_palette(self) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.models import (
            ClientsFilterProxyModel,
            ClientsTableModel,
            LogsListModel,
        )
        from slider.qt_gui.palette import CommandPaletteDialog, PaletteAction

        c_model = ClientsTableModel()
        c_model.set_clients(
            [
                {
                    "ip": "192.168.1.51",
                    "name": "Fox",
                    "display_name": "Fox",
                    "role": "admin",
                    "is_admin": True,
                    "connected": True,
                    "muted": False,
                    "banned": False,
                    "trusted": True,
                    "transport": "ws",
                    "device": "iPhone",
                    "vendor": "Apple",
                    "mac": "AA:BB:CC:11:22:33",
                    "rtt_ms": 12.5,
                },
                {
                    "ip": "192.168.1.64",
                    "name": "Otter",
                    "display_name": "Otter",
                    "role": "viewer",
                    "is_admin": False,
                    "connected": False,
                    "muted": True,
                    "banned": False,
                    "trusted": False,
                    "transport": "sse",
                    "device": "Android",
                    "vendor": "Google",
                    "mac": "",
                    "rtt_ms": 24.0,
                },
            ]
        )
        self.assertEqual(c_model.rowCount(), 2)
        self.assertGreater(c_model.columnCount(), 0)
        for col in range(c_model.columnCount()):
            _ = c_model.headerData(col, QtCore.Qt.Orientation.Horizontal)
            _ = c_model.data(c_model.index(0, col), QtCore.Qt.ItemDataRole.DisplayRole)
            _ = c_model.data(c_model.index(0, col), QtCore.Qt.ItemDataRole.UserRole)

        proxy = ClientsFilterProxyModel()
        proxy.setSourceModel(c_model)
        proxy.set_search("fox")
        self.assertEqual(proxy.rowCount(), 1)
        proxy.set_fuzzy(True)
        proxy.set_search("fx")
        self.assertGreaterEqual(proxy.rowCount(), 1)
        proxy.set_search("")
        proxy.set_status_filter("muted")
        self.assertEqual(proxy.rowCount(), 1)
        proxy.set_status_filter("admin")
        self.assertEqual(proxy.rowCount(), 1)
        proxy.set_status_filter("trusted")
        self.assertEqual(proxy.rowCount(), 1)
        proxy.set_status_filter("all")
        self.assertEqual(proxy.rowCount(), 2)

        l_model = LogsListModel(max_entries=50)
        l_model.replace_entries(
            [
                {"seq": 1, "level": "INFO", "logger": "slider.cli", "text": "Server listening"},
                {"seq": 2, "level": "WARNING", "logger": "slider.ws", "text": "Reconnect hiccup"},
                {"seq": 3, "level": "ERROR", "logger": "slider.tls", "text": "Cert error"},
            ]
        )
        self.assertEqual(l_model.rowCount(), 3)
        for row in range(3):
            idx = l_model.index(row, 0)
            _ = l_model.data(idx, QtCore.Qt.ItemDataRole.DisplayRole)
            _ = l_model.data(idx, QtCore.Qt.ItemDataRole.ForegroundRole)
            _ = l_model.data(idx, QtCore.Qt.ItemDataRole.UserRole)
        l_model.append_entries([{"seq": 4, "level": "DEBUG", "logger": "slider.state", "text": "Tick"}])
        self.assertEqual(l_model.rowCount(), 4)
        l_model.clear()
        self.assertEqual(l_model.rowCount(), 0)

        triggered: list[str] = []
        actions = [
            PaletteAction(
                "Switch to Remote Mode", "Session", "Ctrl+R", lambda: triggered.append("remote")
            ),
            PaletteAction("Rotate Session Token", "Security", "", lambda: triggered.append("rotate")),
            PaletteAction("Open Stage Tab", "Navigation", "Ctrl+2", lambda: triggered.append("stage")),
        ]
        pal = CommandPaletteDialog(actions, motion=MotionConfig(reduce_motion=True))
        pal.show()
        self._pump()
        pal.query_edit.setText("rem")
        self._pump()
        self.assertFalse(pal.grab().isNull())
        pal._execute_current()
        self.assertEqual(triggered, ["remote"])
        pal.close()

    def test_qpainter_charts_paint_and_theme(self) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.charts import (
            EncodeHistogramChart,
            FpsBandwidthChart,
            RehearsalPacingChart,
            RttJitterChart,
        )
        from slider.qt_gui.theme import get_theme

        tokens = get_theme("dark")
        light_tokens = get_theme("light")
        motion = MotionConfig(reduce_motion=True)

        rtt_chart = RttJitterChart(tokens, motion=motion)
        fps_chart = FpsBandwidthChart(tokens, motion=motion)
        hist_chart = EncodeHistogramChart(tokens, motion=motion)
        reh_chart = RehearsalPacingChart(tokens, motion=motion)

        for chart in (rtt_chart, fps_chart, hist_chart, reh_chart):
            chart.resize(420, 220)
            chart.show()

        self._pump()
        for chart in (rtt_chart, fps_chart, hist_chart, reh_chart):
            self.assertFalse(chart.grab().isNull())

        now = time.time()
        history = [
            {
                "ts": now - (10 - i),
                "rtt_p50_ms": 10.0 + i * 0.6,
                "rtt_p95_ms": 16.0 + i * 0.9,
                "jitter_ms": 1.5 + (i % 3) * 0.5,
                "encode_p50_ms": 2.1 + i * 0.1,
                "fps": 18.0 + (i % 5),
                "avg_bytes": 12000 + i * 500,
                "kbps": 150.0 + i * 6.0,
            }
            for i in range(10)
        ]
        rtt_chart.update_history(history)
        fps_chart.update_history(history)
        hist_chart.update_buckets({"<5ms": 42, "5-15ms": 18, "15-30ms": 5, "30-60ms": 2, ">60ms": 0})
        reh_chart.update_slides(
            [
                {"slide": 1, "seconds": 45.0, "title": "Intro"},
                {"slide": 2, "seconds": 95.0, "title": "Architecture"},
                {"slide": 3, "seconds": 130.0, "title": "Demo"},
            ]
        )
        self._pump()
        for chart in (rtt_chart, fps_chart, hist_chart, reh_chart):
            self.assertFalse(chart.grab().isNull())
            chart.set_theme(light_tokens)
            self._pump()
            self.assertFalse(chart.grab().isNull())
            chart.close()

    def test_custom_widgets_and_cockpit_pages_paint(self) -> None:
        from slider.backends.mock import MockBackend
        from slider.config import build_config
        from slider.qt_gui.animations import MotionConfig, SmoothScrollFilter
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.theme import get_theme
        from slider.qt_gui.widgets import (
            AnimatedCheckBox,
            AnimatedMenu,
            AnimatedMenuBar,
            FlowContainer,
            HelpHintButton,
            SegmentedControl,
            StyledComboBox,
            ToggleSwitch,
        )
        from slider.qt_gui.window import SliderMainWindow
        from slider.server import create_server

        tokens = get_theme("dark")
        motion = MotionConfig(reduce_motion=True)

        host_w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(host_w)
        sw = ToggleSwitch("Enable Feature", motion=motion)
        sw.setChecked(True)
        cb = AnimatedCheckBox("Compact Mode", motion=motion)
        cb.setChecked(True)
        combo = StyledComboBox()
        combo.addItem("Auto", "auto")
        combo.addItem("Dark", "dark")
        combo.addItem("Light", "light")
        combo.setCurrentIndex(1)
        hint = HelpHintButton("Helpful explanation for this setting.")
        seg = SegmentedControl(
            [("a", "Alpha"), ("b", "Beta"), ("c", "Gamma")],
            motion,
            tokens,
        )
        seg.set_current("b")
        flow = FlowContainer()
        for idx in range(4):
            flow.add_widget(QtWidgets.QPushButton(f"Tag {idx}"))
        mbar = AnimatedMenuBar()
        menu = AnimatedMenu("Session")
        menu.addAction("Start")
        menu.addSeparator()
        menu.addAction("Stop")
        mbar.addMenu(menu)
        for w in (mbar, sw, cb, combo, hint, seg, flow):
            lay.addWidget(w)

        scroll = QtWidgets.QScrollArea()
        scroll.setWidget(host_w)
        scroll.setWidgetResizable(True)
        scroll.resize(520, 420)
        ssf = SmoothScrollFilter(motion)
        scroll.viewport().installEventFilter(ssf)
        scroll.show()
        self._pump()
        self.assertFalse(scroll.grab().isNull())

        wheel_ev = QtGui.QWheelEvent(
            QtCore.QPointF(10, 10),
            QtCore.QPointF(10, 10),
            QtCore.QPoint(0, 0),
            QtCore.QPoint(0, 120),
            QtCore.Qt.MouseButton.NoButton,
            QtCore.Qt.KeyboardModifier.NoModifier,
            QtCore.Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        combo.wheelEvent(wheel_ev)
        self.assertEqual(combo.currentIndex(), 1)
        combo.showPopup()
        self._pump()
        combo.hidePopup()
        ssf._tick()
        scroll.close()

        cfg = build_config(
            mode="presentation",
            host="127.0.0.1",
            port=0,
            backend="mock",
            lock_ip=False,
            admin_mode="first",
            qa_enabled=True,
            rehearsal_mode=True,
            target_minutes=10.0,
            tls=False,
            enable_mdns=False,
            ephemeral=True,
        )
        server = create_server(cfg, MockBackend())
        try:
            st = server.state
            st.authorize("198.51.100.11", "Mozilla/5.0 (iPhone)")
            st.authorize("198.51.100.22", "Mozilla/5.0 (Linux; Android 14)")
            st.set_client_role("198.51.100.22", "viewer")
            q = st.qa.submit("Test question?", client_id="c1", author="Fox")
            st.qa.moderate(q["id"], action="approve")
            st.rehearsal.start(target_minutes=10.0, current_slide=1, slide_title="Intro")
            st.rehearsal.on_slide_change(2, title="Details")

            backend = InProcessBackend(server, remote_url=f"http://127.0.0.1:41458/{cfg.token}/")
            win = SliderMainWindow(backend, app=self.app, owned_server=True)
            win._reduce_motion = True
            win.resize(1160, 760)
            win.show()
            self._pump(6)

            for page_key in ("home", "room", "clients", "config", "dev"):
                win.navigate_to(page_key)
                self._pump(6)
                self.assertFalse(win.grab().isNull())

            win.navigate_to("room")
            self._pump(4)
            room_tabs = getattr(win.page_room, "tabs", None) or getattr(win.page_reports, "tabs", None)
            if room_tabs is not None:
                for idx in range(room_tabs.count()):
                    room_tabs.setCurrentIndex(idx)
                    self._pump(4)
                    self.assertFalse(win.grab().isNull())

            win.navigate_to("dev")
            self._pump(4)
            for idx in range(win.page_dev.tabs.count()):
                win.page_dev.tabs.setCurrentIndex(idx)
                self._pump(4)
                self.assertFalse(win.grab().isNull())

            for theme_name in ("light", "high_contrast", "dark"):
                win._set_theme_direct(theme_name)
                self._pump(4)

            win.close()
            self._pump(4)
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main()
