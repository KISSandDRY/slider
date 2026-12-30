"""Consolidated Qt 6 GUI tests for dialogs, models, Command Palette, QPainter charts, and fast scrolling."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _qt_test_helpers import close_qt_window, stub_fast_window_inspector

try:
    from PySide6 import QtCore, QtGui, QtWidgets

    _HAS_PYSIDE6 = True
except ImportError:  # pragma: no cover
    _HAS_PYSIDE6 = False


@unittest.skipUnless(_HAS_PYSIDE6, "PySide6 is required for Qt GUI rendering tests")
class QtGuiWidgetsChartsAndScrollTests(unittest.TestCase):
    """Exercise QPainter charts, dialogs, models, Command Palette, widgets, and fast SmoothScrollFilter."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def _pump(self, cycles: int = 3) -> None:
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

        dialogs = [
            TlsCertDialog(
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
            ),
            ConfirmDialog(
                None,
                "Stop Server?",
                "Active clients will be disconnected.",
                confirm_label="Stop",
                cancel_label="Cancel",
                danger=True,
                tokens=tokens,
                motion=motion,
            ),
            AboutDialog(tokens, motion, on_check_updates=lambda: None),
            HelpDialog(
                tokens, motion, on_open_github_docs=lambda: None, on_open_local_docs=lambda: None
            ),
            JoinPinDialog(tokens, motion, enabled=True, current_pin="4829"),
            SettingsDialog(
                GuiPreferences(theme="dark", ui_font_size=15),
                is_ephemeral=True,
                on_apply=lambda _p: None,
            ),
        ]
        for dlg in dialogs:
            dlg.show()
            self._pump(2)
            self.assertFalse(dlg.grab().isNull())
            dlg.close()

    def test_models_command_palette_and_toasts(self) -> None:
        from slider.qt_gui.animations import MotionConfig, ToastManager, _DraggableToastFrame
        from slider.qt_gui.models import ClientsFilterProxyModel, ClientsTableModel, LogsListModel
        from slider.qt_gui.palette import CommandPaletteDialog, PaletteAction
        from slider.qt_gui.theme import get_theme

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
        for tag in ("muted", "admin", "trusted"):
            proxy.set_status_filter(tag)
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
        for row in range(3):
            idx = l_model.index(row, 0)
            _ = l_model.data(idx, QtCore.Qt.ItemDataRole.DisplayRole)
            _ = l_model.data(idx, QtCore.Qt.ItemDataRole.ForegroundRole)
            _ = l_model.data(idx, QtCore.Qt.ItemDataRole.UserRole)
        l_model.append_entries([{"seq": 4, "level": "DEBUG", "logger": "slider.state", "text": "Tick"}])
        self.assertEqual(l_model.rowCount(), 4)
        l_model.clear()
        self.assertEqual(l_model.rowCount(), 0)

        # Command Palette fuzzy filter, Ctrl+K close, and execution
        triggered: list[str] = []
        actions = [
            PaletteAction(
                "Switch to Remote Mode", "Session", "Ctrl+R", lambda: triggered.append("remote")
            ),
            PaletteAction("Rotate Session Token", "Security", "", lambda: triggered.append("rotate")),
        ]
        pal = CommandPaletteDialog(actions, motion=MotionConfig(reduce_motion=True))
        pal.show()
        self._pump(2)
        pal.query_edit.setText("rem")
        self._pump(2)
        self.assertFalse(pal.grab().isNull())
        pal._execute_current()
        self.assertEqual(triggered, ["remote"])
        pal.show()
        pal.query_edit.setFocus()
        ev_k = QtGui.QKeyEvent(
            QtCore.QEvent.Type.KeyPress, QtCore.Qt.Key.Key_K, QtCore.Qt.KeyboardModifier.ControlModifier
        )
        self.assertTrue(pal.eventFilter(pal.query_edit, ev_k))
        self.assertFalse(pal.isVisible())
        pal.close()

        # Draggable ToastManager
        host = QtWidgets.QWidget()
        tm = ToastManager(host, MotionConfig(reduce_motion=True), get_theme("dark"))
        tm.show_toast("Drag me away!", kind="info")
        self.assertEqual(len(tm._toasts), 1)
        self.assertIsInstance(tm._toasts[0], _DraggableToastFrame)
        tm._toasts[0].dismissRequested.emit(tm._toasts[0], 1)
        self.assertEqual(len(tm._toasts), 0)
        host.close()

    def test_qpainter_charts_smooth_scrolling_and_theme(self) -> None:
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.charts import (
            EncodeHistogramChart,
            FpsBandwidthChart,
            RehearsalPacingChart,
            RttJitterChart,
            compute_monotone_cubic_points,
        )
        from slider.qt_gui.theme import get_theme

        self.assertEqual(
            len(compute_monotone_cubic_points([(0.0, 10.0), (50.0, 80.0), (100.0, 20.0)])), 2
        )

        tokens = get_theme("dark")
        light_tokens = get_theme("light")
        motion = MotionConfig(reduce_motion=False)

        rtt_chart = RttJitterChart(tokens, motion=motion)
        fps_chart = FpsBandwidthChart(tokens, motion=motion)
        hist_chart = EncodeHistogramChart(tokens, motion=motion)
        reh_chart = RehearsalPacingChart(tokens, motion=motion)
        for chart in (rtt_chart, fps_chart, hist_chart, reh_chart):
            chart.resize(420, 220)
            chart.show()
        self._pump(2)

        # Prefix cushion + continuous left shift on new timestamped samples (no end teleport)
        base_hist = [
            {
                "ts": 1000 + i * 1000,
                "rtt_ms": 10.0 + (i % 5),
                "jitter_ms": 1.0,
                "fps": 22.0,
                "kbps": 160.0,
            }
            for i in range(36)
        ]
        rtt_chart.update_history(base_hist)
        fps_chart.update_history(base_hist)
        self.assertGreater(len(rtt_chart.canvas._render_data[0]), rtt_chart.canvas._VISIBLE_SLOTS)
        base_hist.append({"ts": 37_000, "rtt_ms": 18.0, "jitter_ms": 2.0, "fps": 24.0, "kbps": 175.0})
        rtt_chart.update_history(base_hist)
        base_hist.append({"ts": 38_000, "rtt_ms": 22.0, "jitter_ms": 2.5, "fps": 25.0, "kbps": 185.0})
        rtt_chart.update_history(base_hist)
        self.assertGreater(rtt_chart.canvas._scroll_offset, 1.5)
        offset_before = rtt_chart.canvas._scroll_offset
        base_hist[-1]["rtt_ms"] = 22.1
        rtt_chart.update_history(base_hist)
        self.assertAlmostEqual(rtt_chart.canvas._scroll_offset, offset_before, places=2)

        hist_chart.update_buckets({"<5ms": 42, "5-15ms": 18, "15-30ms": 5, "30-60ms": 2, ">60ms": 0})
        reh_chart.update_slides(
            [
                {"slide": 1, "seconds": 45.0, "title": "Intro"},
                {"slide": 2, "seconds": 95.0, "title": "Architecture"},
            ]
        )
        self._pump(2)
        for chart in (rtt_chart, fps_chart, hist_chart, reh_chart):
            self.assertFalse(chart.grab().isNull())
            chart.set_theme(light_tokens)
            self._pump(1)
            self.assertFalse(chart.grab().isNull())
            chart.close()

    def test_fast_inertial_mouse_and_wayland_touchpad_scrolling(self) -> None:
        from slider.qt_gui.animations import MotionConfig, SmoothScrollFilter

        motion = MotionConfig(reduce_motion=False)
        filt = SmoothScrollFilter(motion, enabled=True)

        area = QtWidgets.QScrollArea()
        area.resize(300, 200)
        inner = QtWidgets.QWidget()
        inner.setFixedSize(280, 3200)
        area.setWidget(inner)
        area.show()
        self._pump(2)

        vbar = area.verticalScrollBar()
        self.assertGreater(vbar.maximum(), 1000)

        def _send_wheel(
            phase: QtCore.Qt.ScrollPhase, px_y: int, ang_y: int, *, delay_s: float = 0.0
        ) -> bool:
            if delay_s > 0:
                time.sleep(delay_s)
            ev = QtGui.QWheelEvent(
                QtCore.QPointF(50, 50),
                QtCore.QPointF(50, 50),
                QtCore.QPoint(0, px_y),
                QtCore.QPoint(0, ang_y),
                QtCore.Qt.MouseButton.NoButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
                phase,
                False,
            )
            return filt.eventFilter(inner, ev)

        # 1. Mouse wheel notch launches brisk velocity (>= 1500 px/s) and settles swiftly
        vbar.setValue(0)
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.NoScrollPhase, 0, -120))
        st_mouse = filt._states.get(id(vbar))
        self.assertIsNotNone(st_mouse)
        assert st_mouse is not None
        self.assertGreaterEqual(st_mouse.vel_px_s, 1500.0)
        for _ in range(15):
            time.sleep(0.012)
            filt._tick()
        self.assertGreater(vbar.value(), 140)

        # 2. Wayland/Sway phased touchpad sequence + duplicate ScrollEnd resilience
        vbar.setValue(0)
        filt._clear_all()
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollBegin, -18, -144))
        self.assertGreater(vbar.value(), 0)
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollUpdate, -26, -208, delay_s=0.014))
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollUpdate, -28, -224, delay_s=0.014))
        before_end = vbar.value()
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollEnd, 0, 0, delay_s=0.010))
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollEnd, 0, 0, delay_s=0.001))
        st_tp = filt._states.get(id(vbar))
        self.assertIsNotNone(st_tp)
        assert st_tp is not None
        self.assertGreater(st_tp.vel_px_s, 500.0)
        for _ in range(15):
            time.sleep(0.012)
            filt._tick()
        self.assertGreater(vbar.value(), before_end + 100)

        # 3. Single-frame brisk flick & Reduce Motion bypass
        vbar.setValue(0)
        filt._clear_all()
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollBegin, -24, -192))
        self.assertTrue(_send_wheel(QtCore.Qt.ScrollPhase.ScrollEnd, 0, 0, delay_s=0.012))
        st_flick = filt._states.get(id(vbar))
        self.assertIsNotNone(st_flick)
        assert st_flick is not None
        self.assertGreater(st_flick.vel_px_s, 250.0)

        motion.reduce_motion = True
        filt.refresh_motion()
        self.assertEqual(len(filt._states), 0)
        self.assertFalse(_send_wheel(QtCore.Qt.ScrollPhase.ScrollUpdate, -12, -96))
        area.close()

    def test_custom_widgets_and_full_cockpit_render_pass(self) -> None:
        from slider.backends.mock import MockBackend
        from slider.config import build_config
        from slider.qt_gui.animations import MotionConfig, PulseStatusDot
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.theme import get_theme
        from slider.qt_gui.widgets import (
            AnimatedCheckBox,
            AnimatedCollapsibleSection,
            AnimatedHintPopup,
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
        hint = HelpHintButton("Helpful explanation.")
        drawer = AnimatedCollapsibleSection("Session Actions", motion, tokens, hint_text="Drawer help")
        drawer.panel_layout.addWidget(QtWidgets.QLabel("Inner action"))
        seg = SegmentedControl([("a", "Alpha"), ("b", "Beta"), ("c", "Gamma")], motion, tokens)
        seg.set_current("b")
        flow = FlowContainer()
        for idx in range(3):
            flow.add_widget(QtWidgets.QPushButton(f"Tag {idx}"))
        mbar = AnimatedMenuBar()
        menu = AnimatedMenu("Session")
        menu.addAction("Start")
        mbar.addMenu(menu)
        for w in (mbar, sw, cb, combo, hint, drawer, seg, flow):
            lay.addWidget(w)

        host_w.resize(520, 460)
        host_w.show()
        self._pump(2)
        self.assertFalse(host_w.grab().isNull())

        # HelpHintButton keeps strictly square 24x24 geometry & shows animated popup
        self.assertEqual(hint.sizeHint(), QtCore.QSize(24, 24))
        self.assertEqual(hint.minimumSizeHint(), QtCore.QSize(24, 24))
        self.assertEqual(hint.width(), hint.height())
        self.app.setProperty("slider_reduce_motion", True)
        hint._show_hint_popover()
        self._pump(2)
        self.assertIsInstance(hint._popup, AnimatedHintPopup)
        assert hint._popup is not None
        self.assertTrue(hint._popup.isVisible())
        AnimatedHintPopup.dismiss_for_window(host_w, animate=False)

        # AnimatedCollapsibleSection expands/collapses cleanly with rotated chevron angle
        self.assertFalse(drawer.is_expanded())
        drawer.set_expanded(True, animate=False)
        self.assertTrue(drawer.is_expanded())
        self.assertAlmostEqual(drawer.toggle_btn.arrowAngle, 180.0, delta=0.5)
        drawer.set_expanded(False, animate=False)
        self.assertFalse(drawer.is_expanded())
        self.assertAlmostEqual(drawer.toggle_btn.arrowAngle, 0.0, delta=0.5)

        # StyledComboBox ignores wheel events (no accidental change)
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
        self.assertFalse(wheel_ev.isAccepted())
        self.assertEqual(combo.currentIndex(), 1)
        combo.showPopup()
        self._pump(1)
        combo.hidePopup()
        host_w.close()

        # Render full cockpit pages + PulseStatusDot visibility survival across tray hide/show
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
        stub_fast_window_inspector(server.state)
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
            self._pump(3)

            win._toggle_visibility()
            self.assertFalse(win.isVisible())
            win._toggle_visibility()
            self.assertTrue(win.isVisible())
            self.assertTrue(win.status_dot.isVisible())
            dot = PulseStatusDot(MotionConfig(reduce_motion=False), win)
            dot.show()
            dot.hide()
            dot.show()
            self.assertEqual(dot._state, "online")

            for page_key in ("home", "room", "clients", "config", "dev"):
                win.navigate_to(page_key)
                self._pump(2)
                self.assertFalse(win.grab().isNull())

            win.navigate_to("room")
            for idx in range(win.page_reports.tabs.count()):
                win.page_reports.tabs.setCurrentIndex(idx)
                self._pump(1)
                self.assertFalse(win.grab().isNull())

            win.navigate_to("dev")
            for idx in range(win.page_dev.tabs.count()):
                win.page_dev.tabs.setCurrentIndex(idx)
                self._pump(1)
                self.assertFalse(win.grab().isNull())

            for theme_name in ("light", "high_contrast", "dark"):
                win._set_theme_direct(theme_name)
                self._pump(1)

            # HelpHintButton opts out of rectangular SmoothHoverFilter & paints circular hover
            from slider.qt_gui.widgets import HelpHintButton

            hints = win.page_home.findChildren(HelpHintButton)
            self.assertTrue(hints)
            self.assertTrue(all(bool(h.property("noHoverAnim")) for h in hints))

            # Expanding Session Actions uses strictly-clipped snapshot reveal (no QGraphicsOpacityEffect),
            # never overshoots height on click #1, and keeps sibling PRESENTATION TOOLS & drawer Y locked
            win.navigate_to("home")
            self._pump(2)
            sib = win.page_home._live_features_wrap
            drawer = win.page_home.session_actions_drawer
            h_before, y_before, drawer_y0 = sib.height(), sib.y(), drawer.y()
            win._motion.reduce_motion = False
            drawer.set_expanded(True, animate=True)
            self._pump(1)
            self.assertIsNone(drawer.panel.graphicsEffect())
            self.assertTrue(drawer._drawer_wrap._animating)
            click1_hs: list[int] = []
            if drawer._anim_group is not None:
                drawer._anim_group.pause()
                for ms in (40, 95, 160, 220):
                    drawer._anim_group.setCurrentTime(ms)
                    self._pump(1)
                    self.assertEqual(sib.height(), h_before)
                    self.assertEqual(drawer.y(), drawer_y0)
                    click1_hs.append(drawer._drawer_wrap.height())
                self.assertEqual(click1_hs, sorted(click1_hs))
            win._motion.reduce_motion = True
            drawer.set_expanded(True, animate=False)
            self._pump(2)
            self.assertEqual(sib.height(), h_before)
            self.assertEqual(sib.y(), y_before)
            drawer.set_expanded(False, animate=False)

            # QR subtitle below QR code stays removed/hidden & Single/Multi-Client uses smooth reveal
            self.assertFalse(win.page_home.qr_role_hint.isVisible())
            win._motion.reduce_motion = False
            cur_room = win.page_home.room_mode_seg.current_key()
            toggled_room = "single" if cur_room == "multi" else "multi"
            win.page_home.room_mode_seg.set_current(toggled_room, emit=True)
            self._pump(1)
            self.assertIsNotNone(win.page_home._policy_reveal._anim_group)
            self.assertIsNotNone(win.page_home._role_reveal._anim_group)
            win._motion.reduce_motion = True
            win.page_home.room_mode_seg.set_current(cur_room, emit=True)
            self._pump(1)

            # HelpHintButton clicked (pinned) schedules auto-hide when cursor leaves
            first_hint = hints[0]
            first_hint.click()
            self._pump(1)
            self.assertIsNotNone(first_hint._popup)
            first_hint.leaveEvent(QtCore.QEvent(QtCore.QEvent.Type.Leave))
            self.assertTrue(first_hint._popup._auto_hide_timer.isActive())
            first_hint._popup.close_animated(animate=False)

            # Sidebar NavItemBtn clears hover overlay cleanly when clicked & left (no leftover gray box)
            win._motion.reduce_motion = True
            for nav_k in ("room", "clients", "home"):
                nb = win.nav_rail._buttons[nav_k]
                win._hover_filter.eventFilter(nb, QtCore.QEvent(QtCore.QEvent.Type.Enter))
                win.navigate_to(nav_k)
                self._pump(1)
                win._hover_filter.eventFilter(nb, QtCore.QEvent(QtCore.QEvent.Type.Leave))
                self._pump(1)
                self.assertNotIn(id(nb), win._hover_filter._overlays)

            # AutoHideScrollBarFilter attaches to scrollbars and keeps them hidden when idle
            self.assertIsNotNone(win._scrollbar_filter)
            home_scroll = win.page_home.findChild(QtWidgets.QScrollArea)
            self.assertIsNotNone(home_scroll)
            vbar = home_scroll.verticalScrollBar()
            sb_ov = win._scrollbar_filter._ensure(vbar)
            self.assertLessEqual(sb_ov._alpha, 0.01)

            # ConfirmDialog buttons receive center-squeeze push animation from app-wide SmoothHoverFilter
            from slider.qt_gui.dialogs import ConfirmDialog

            win._motion.reduce_motion = False
            cdlg = ConfirmDialog(
                win,
                "Test Modal",
                "Confirm body",
                confirm_label="Confirm",
                tokens=win._tokens,
                motion=win._motion,
            )
            cdlg.show()
            self._pump(2)
            dlg_btn = cdlg.findChildren(QtWidgets.QPushButton)[-1]
            dlg_g0 = QtCore.QRect(dlg_btn.geometry())
            dlg_c = QtCore.QPointF(dlg_btn.width() / 2.0, dlg_btn.height() / 2.0)
            win._hover_filter.eventFilter(
                dlg_btn,
                QtGui.QMouseEvent(
                    QtCore.QEvent.Type.MouseButtonPress,
                    dlg_c,
                    dlg_c,
                    QtCore.Qt.MouseButton.LeftButton,
                    QtCore.Qt.MouseButton.LeftButton,
                    QtCore.Qt.KeyboardModifier.NoModifier,
                ),
            )
            from slider.qt_gui.animations import _PressScaleEffect

            p_anim = win._hover_filter._press_anims.get(id(dlg_btn))
            self.assertIsNotNone(p_anim)
            p_anim.setCurrentTime(p_anim.duration())
            self._pump(1)
            eff = dlg_btn.graphicsEffect()
            self.assertIsInstance(eff, _PressScaleEffect)
            assert isinstance(eff, _PressScaleEffect)
            self.assertLess(eff.scale_factor(), 0.99)
            self.assertEqual(QtCore.QRect(dlg_btn.geometry()), dlg_g0)
            cdlg.close()
            win._motion.reduce_motion = True

            # Stylized rounded clear button replaces native Fusion clear button on search inputs
            win.navigate_to("config")
            self._pump(2)
            s_edit = win.page_config.settings_search_edit
            self.assertFalse(s_edit.isClearButtonEnabled())
            clear_act = getattr(s_edit, "_slider_clear_action", None)
            self.assertIsNotNone(clear_act)
            self.assertFalse(clear_act.isVisible())
            s_edit.setText("audio")
            self._pump(1)
            self.assertTrue(clear_act.isVisible())
            clear_act.trigger()
            self._pump(1)
            self.assertEqual(s_edit.text(), "")
            self.assertFalse(clear_act.isVisible())

            # Host Audio Stream toggle in Settings reveals dynamically in media/remote modes
            win.page_config.mode_seg.set_current("media", emit=True)
            self._pump(2)
            self.assertTrue(win.page_config._audio_stream_row.isVisible())
            win.page_config.mode_seg.set_current("navigation", emit=True)
            self._pump(2)
            self.assertFalse(win.page_config._audio_stream_row.isVisible())
            win.page_config.mode_seg.set_current("presentation", emit=True)
            self._pump(1)

            # SmoothHoverFilter: click-outside blurs focused input, button release keeps hover alive,
            # and reduce_motion cleanly disables button press push animation
            hover_filter = win._hover_filter
            win._motion.reduce_motion = False
            s_edit.setFocus()
            self._pump(1)
            hover_filter.eventFilter(s_edit, QtCore.QEvent(QtCore.QEvent.Type.FocusIn))
            self.assertIn(id(s_edit), hover_filter._overlays)
            outside_lbl = win.page_home.setup_title_lbl
            press_out = QtGui.QMouseEvent(
                QtCore.QEvent.Type.MouseButtonPress,
                QtCore.QPointF(4.0, 4.0),
                QtCore.Qt.MouseButton.LeftButton,
                QtCore.Qt.MouseButton.LeftButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
            )
            hover_filter.eventFilter(outside_lbl, press_out)
            self._pump(1)
            self.assertFalse(s_edit.hasFocus())

            win.navigate_to("home")
            self._pump(1)
            btn = win.page_home.full_settings_btn
            center = QtCore.QPointF(btn.width() / 2.0, btn.height() / 2.0)
            hover_filter.eventFilter(btn, QtCore.QEvent(QtCore.QEvent.Type.Enter))
            btn_press = QtGui.QMouseEvent(
                QtCore.QEvent.Type.MouseButtonPress,
                center,
                QtCore.Qt.MouseButton.LeftButton,
                QtCore.Qt.MouseButton.LeftButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
            )
            btn_rel = QtGui.QMouseEvent(
                QtCore.QEvent.Type.MouseButtonRelease,
                center,
                QtCore.Qt.MouseButton.LeftButton,
                QtCore.Qt.MouseButton.NoButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
            )
            hover_filter.eventFilter(btn, btn_press)
            self.assertIn(id(btn), hover_filter._press_anims)
            hover_filter.eventFilter(btn, btn_rel)
            # Hover overlay remains active while pointer stays inside button
            self.assertIn(id(btn), hover_filter._overlays)
            hover_filter.eventFilter(btn, QtCore.QEvent(QtCore.QEvent.Type.Leave))

            # Under reduced motion, press animation is disabled cleanly
            win._motion.reduce_motion = True
            hover_filter.cancel_all()
            hover_filter.eventFilter(btn, btn_press)
            self.assertNotIn(id(btn), hover_filter._press_anims)
            self.assertEqual(hover_filter._press_progress.get(id(btn), 0.0), 0.0)

            # ToastManager smoothly animates lower toasts upward when a top toast is dismissed
            for existing in list(win._toast._toasts):
                win._toast._dismiss(existing)
            self._pump(1)
            win._motion.reduce_motion = False
            win._toast.show_toast("First notification", kind="info")
            win._toast.show_toast("Second notification", kind="ok")
            self._pump(2)
            self.assertEqual(len(win._toast._toasts), 2)
            first_t, second_t = win._toast._toasts[0], win._toast._toasts[1]
            win._toast._dismiss(first_t)
            self._pump(1)
            self.assertIsNotNone(getattr(second_t, "_slider_toast_reflow", None))
            win._motion.reduce_motion = True

            close_qt_window(win, self.app)
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main()
