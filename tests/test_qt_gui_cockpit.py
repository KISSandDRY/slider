"""Offscreen PySide6 (Qt 6) cockpit, pyqtgraph telemetry, models, animations & updater tests."""

from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from slider.backends.mock import MockBackend
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.gui_qt import (
    build_qt_tray_icon,
    detect_qt_capability,
    render_qr_matrix_to_pixmap,
)
from slider.preview import PreviewCache
from slider.qt_gui.bridge import InProcessBackend
from slider.qt_gui.theme import (
    VALID_THEMES,
    GuiPreferences,
    build_stylesheet,
    get_theme,
    load_gui_preferences,
    save_gui_preferences,
)
from slider.server import create_server
from slider.updates import (
    ReleaseAsset,
    check_github_releases,
    download_and_verify_asset,
    is_newer_version,
    parse_sha256_manifest,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _qt_test_helpers import close_qt_window, stub_fast_window_inspector
from _server_helpers import start_http_server, stop_http_server

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

_HAS_PYSIDE6 = importlib.util.find_spec("PySide6") is not None


def _ensure_qapp() -> object:
    from PySide6 import QtWidgets

    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication(["slider-test"])
    return app


class QtGuiUnitAndUpdaterTests(unittest.TestCase):
    def test_theme_tokens_and_ephemeral_preferences_persistence(self) -> None:
        for name in VALID_THEMES:
            tokens = get_theme(name)
            qss = build_stylesheet(tokens)
            self.assertIn("QFrame#Card", qss)
            self.assertIn(tokens.bg, qss)

        with tempfile.TemporaryDirectory() as tmp:
            pref_path = Path(tmp) / "gui_prefs.json"
            prefs = GuiPreferences(
                theme="light",
                reduce_motion=True,
                dev_mode=True,
                close_to_tray=False,
                check_updates_opt_in=True,
                include_prerelease=True,
                telemetry_interval_ms=1000,
            )
            # Ephemeral mode must NEVER write to disk
            self.assertFalse(save_gui_preferences(prefs, ephemeral=True, path=pref_path))
            self.assertFalse(pref_path.exists())

            # Normal mode persists and reloads cleanly
            self.assertTrue(save_gui_preferences(prefs, ephemeral=False, path=pref_path))
            loaded = load_gui_preferences(ephemeral=False, path=pref_path)
            self.assertEqual(loaded.theme, "light")
            self.assertTrue(loaded.reduce_motion)
            self.assertTrue(loaded.dev_mode)
            self.assertEqual(loaded.telemetry_interval_ms, 1000)

    def test_updates_manifest_semver_and_verified_download(self) -> None:
        self.assertTrue(is_newer_version("1.4.0", "1.3.1"))
        self.assertFalse(is_newer_version("1.3.1", "1.3.1"))
        self.assertTrue(is_newer_version("1.4.0", "1.4.0rc1"))

        manifest_text = (
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  slider-linux.bin\n"
            "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb *dir/slider-win.exe\n"
        )
        parsed = parse_sha256_manifest(manifest_text)
        self.assertEqual(parsed["slider-linux.bin"], "a" * 64)
        self.assertEqual(parsed["slider-win.exe"], "b" * 64)

        fake_payload = {
            "tag_name": "v2.0.0",
            "html_url": "https://github.com/KISSandDRY/slider/releases/tag/v2.0.0",
            "body": "## Highlights\n- New Qt 6 Cockpit",
            "published_at": "2026-12-25T00:00:00Z",
            "prerelease": False,
            "assets": [
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": "https://github.com/KISSandDRY/slider/releases/download/v2.0.0/SHA256SUMS.txt",
                    "size": 128,
                },
                {
                    "name": "slider-linux.bin",
                    "browser_download_url": "https://github.com/KISSandDRY/slider/releases/download/v2.0.0/slider-linux.bin",
                    "size": 4096,
                    "digest": "sha256:" + ("c" * 64),
                },
            ],
        }
        res = check_github_releases(
            current_version="1.3.1",
            fetch_json=lambda _u, _t: fake_payload,
        )
        self.assertTrue(res.update_available)
        self.assertEqual(res.latest_version, "2.0.0")
        self.assertIn("New Qt 6 Cockpit", res.release_notes)
        self.assertEqual(len(res.assets), 2)
        self.assertTrue(res.sha256_manifest_url.endswith("SHA256SUMS.txt"))

        # Reject untrusted download host
        with tempfile.TemporaryDirectory() as tmp:
            bad_asset = ReleaseAsset(name="evil.bin", download_url="https://evil.example/a.bin")
            dl_bad = download_and_verify_asset(bad_asset, Path(tmp))
            self.assertFalse(dl_bad.ok)
            self.assertIn("untrusted", dl_bad.error.lower())


@unittest.skipUnless(detect_qt_capability().can_launch, "PySide6 offscreen display unavailable")
@unittest.skipUnless(_HAS_PYSIDE6, "PySide6 not installed")
class QtGuiOffscreenCockpitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._app = _ensure_qapp()
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="offscreen-secret-tok-999",
            mode="presentation",
            lock_ip=True,
            admin_mode="password",
            admin_password="secret-admin-pass",
            join_pin="5678",
            enable_overlay=False,
            ephemeral=True,
        )
        self.srv = create_server(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        stub_fast_window_inspector(self.srv.state)
        self.thread = start_http_server(self.srv)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/offscreen-secret-tok-999/"
        self.srv.state.invite_url = self.url

    def tearDown(self) -> None:
        stop_http_server(self.srv, self.thread)

    def test_cockpit_window_navigation_themes_charts_models_and_redaction(self) -> None:
        from PySide6 import QtWidgets

        from slider.qt_gui.icons import get_icon
        from slider.qt_gui.palette import CommandPaletteDialog, PaletteAction
        from slider.qt_gui.window import SliderMainWindow

        # Record sample telemetry + QA + client data so charts & models have live rows
        self.srv.state.telemetry.record_rtt(14.5, transport="ws", client_ip="192.168.1.42")
        self.srv.state.telemetry.record_encode(8.2, is_keyframe=True, packet_bytes=12_000)
        self.srv.state.set_qa_enabled(True)
        self.srv.state.submit_qa_question(
            "Does pyqtgraph work?", client_id="192.168.1.42", author="Alice"
        )

        backend = InProcessBackend(self.srv, remote_url=self.url)
        win = SliderMainWindow(backend, app=self._app)  # type: ignore[arg-type]
        try:
            # Default landing page is Home & QR (no pre-flight modal!)
            self.assertEqual(win.stack.currentIndex(), win._page_indices["home"])
            self.assertFalse(render_qr_matrix_to_pixmap(self.url, size_px=160).isNull())
            self.assertFalse(build_qt_tray_icon(64, client_count=2).isNull())
            self.assertFalse(get_icon("home").isNull())

            # Enable Dev Mode and navigate through every single cockpit page
            win._prefs.dev_mode = True
            win.nav_rail.set_item_visible("dev", True)
            for page_key in ("home", "room", "clients", "config", "dev"):
                win.navigate_to(page_key)
                self.assertEqual(win.stack.currentIndex(), win._page_indices[page_key])
            # Legacy routes ('reports' -> 'room', 'logs' -> 'dev') route cleanly
            win.navigate_to("reports")
            self.assertEqual(win.stack.currentIndex(), win._page_indices["room"])
            win.navigate_to("logs")
            self.assertEqual(win.stack.currentIndex(), win._page_indices["dev"])

            # Verify native QPainter smooth telemetry charts refresh cleanly
            snap = backend.snapshot()
            win.page_logs.refresh_telemetry(snap)
            win.page_logs.reload_logs(full=True)
            win.page_logs._on_wrap_toggled(True)
            win.page_logs._on_wrap_toggled(False)

            # Verify Dev state JSON redacts secret token and PIN
            win.page_dev.refresh_state_json()
            state_txt = win.page_dev.state_out.toPlainText()
            self.assertNotIn("offscreen-secret-tok-999", state_txt)
            self.assertNotIn("5678", state_txt)
            self.assertNotIn("secret-admin-pass", state_txt)

            # Verify Dev Mode omits removed CLI Command Runner & Shell Completions tabs
            dev_tab_names = [win.page_dev.tabs.tabText(i) for i in range(win.page_dev.tabs.count())]
            self.assertNotIn("CLI Command Runner", dev_tab_names)
            self.assertNotIn("Shell Completions", dev_tab_names)

            # Verify Settings single-page outline navigation & no CLI preview widget
            self.assertFalse(hasattr(win.page_config, "cli_preview"))
            win.page_config.scroll_to_section("diagnostics")
            self.assertTrue(bool(win.page_config._outline_btns["diagnostics"].property("active")))

            # Verify theme cycling across Dark -> Light -> High Contrast -> Dark + Reduce Motion
            win._prefs.reduce_motion = True
            win._motion.reduce_motion = True
            for _ in range(3):
                win._cycle_theme()

            # Verify Command Palette fuzzy search & execution
            called: list[str] = []
            pal = CommandPaletteDialog(
                [
                    PaletteAction("Switch mode to remote", "Mode", "", lambda: called.append("remote")),
                    PaletteAction("Open Settings", "Settings", "", lambda: called.append("settings")),
                ],
                parent=win,
            )
            pal._apply_filter("remote")
            self.assertEqual(pal.list_widget.count(), 1)
            pal._execute_current()
            self.assertEqual(called, ["remote"])

            # Verify PyInstaller args include qtawesome & slider.qt_gui (without removed pyqtgraph/numpy)
            scripts_dir = str(Path(__file__).resolve().parents[1] / "scripts")
            if scripts_dir not in sys.path:
                sys.path.insert(0, scripts_dir)
            import build_exe

            pyi_args = build_exe.build_pyinstaller_args(
                stem="slider-test",
                include_optional=True,
                has_dist_metadata=False,
            )
            joined = " ".join(pyi_args)
            self.assertNotIn("pyqtgraph", joined)
            self.assertIn("qtawesome", joined)
            self.assertIn("slider.qt_gui.window", joined)
            QtWidgets.QApplication.processEvents()
        finally:
            win._force_quit = True
            win._poll_timer.stop()
            win._unsubscribe_event_bus()
            win._tray.hide()
            win.close()

    def test_download_and_verify_asset_checksum_match_and_mismatch(self) -> None:
        payload = b"slider-release-binary-payload"
        good_sha = hashlib.sha256(payload).hexdigest()

        class _FakeResp:
            def __init__(self) -> None:
                self.url = "https://github.com/KISSandDRY/slider/releases/download/v2.0.0/slider.bin"
                self.headers = {"content-length": str(len(payload))}

            def raise_for_status(self) -> None:
                pass

            def iter_bytes(self, _chunk: int) -> list[bytes]:
                return [payload]

            def __enter__(self) -> _FakeResp:
                return self

            def __exit__(self, *_a: object) -> None:
                pass

        class _FakeClient:
            def __init__(self, **_kw: object) -> None:
                pass

            def stream(self, _m: str, _u: str, **_kw: object) -> _FakeResp:
                return _FakeResp()

            def __enter__(self) -> _FakeClient:
                return self

            def __exit__(self, *_a: object) -> None:
                pass

        asset = ReleaseAsset(
            name="slider.bin",
            download_url="https://github.com/KISSandDRY/slider/releases/download/v2.0.0/slider.bin",
            size=len(payload),
        )
        with tempfile.TemporaryDirectory() as tmp, patch("httpx.Client", _FakeClient):
            ok_res = download_and_verify_asset(asset, Path(tmp), expected_sha256=good_sha)
            self.assertTrue(ok_res.ok)
            self.assertTrue(ok_res.verified)
            self.assertIsNotNone(ok_res.path)
            assert ok_res.path is not None
            self.assertEqual(ok_res.path.read_bytes(), payload)

            bad_res = download_and_verify_asset(asset, Path(tmp), expected_sha256="0" * 64)
            self.assertFalse(bad_res.ok)
            self.assertIn("SHA-256 mismatch", bad_res.error)

    def test_inprocess_and_daemon_backends_full_operations(self) -> None:
        from unittest.mock import MagicMock

        from slider.qt_gui.bridge import DaemonBackend
        from slider.session_file import LocalSessionInfo

        backend = InProcessBackend(self.srv, remote_url=self.url)
        self.assertEqual(backend.set_mode("remote"), "remote")
        self.assertEqual(backend.set_mode("presentation"), "presentation")
        self.assertEqual(backend.set_join_policy("viewer"), "viewer")
        self.assertEqual(backend.set_join_policy("allow"), "allow")
        self.assertEqual(backend.set_monitor("primary"), "primary")
        self.assertIsInstance(backend.list_monitors(), list)
        self.assertTrue(backend.toggle_join_pin(enable=True, pin="4321")["enabled"])
        self.assertFalse(backend.toggle_join_pin(enable=False)["enabled"])
        inv = backend.mint_one_use_invite(role="viewer")
        self.assertIn("/invite/", inv["url"])
        rot = backend.rotate_token(kick_existing=False)
        self.assertTrue(rot.get("token"))
        backend.release_ip_lock()
        self.assertGreaterEqual(backend.panic_clear_overlay(), 0)
        self.srv.state.authorize(self.srv.state.config.token, "198.51.100.77")
        backend.mute_client("198.51.100.77", True)
        backend.mute_all(False)
        backend.ban_client("198.51.100.77", True)
        backend.ban_client("198.51.100.77", False)
        backend.set_client_role("198.51.100.77", "moderator")
        self.assertEqual(backend.clear_client_paints("198.51.100.77"), 0)
        with self.assertRaises(ValueError):
            backend.trust_mac("aa:bb:cc:dd:ee:ff", label="StagePad")
        self.assertIsInstance(backend.list_trusted_macs(), list)
        with self.assertRaises(ValueError):
            backend.untrust_mac("aa:bb:cc:dd:ee:ff")
        backend.set_black_screen(False)
        self.assertGreaterEqual(backend.jump_to_slide(1), 1)
        backend.control_rehearsal("start", target_minutes=10.0, has_target=True)
        backend.control_rehearsal("pause")
        backend.set_qa_enabled(True)
        q = self.srv.state.submit_qa_question("Backend test Q?", client_id="198.51.100.77", author="Bob")
        backend.moderate_qa(str(q["id"]), "star")
        for flag in (
            "client_paint",
            "clipboard",
            "mdns",
            "mod_can_mute",
            "qa_moderation",
            "handoff",
            "reactions",
        ):
            backend.set_feature_flag(flag, True)
            backend.set_feature_flag(flag, False)
        backend.update_retention(purge_on_exit=True)
        backend.set_lock_ip(False)
        with tempfile.TemporaryDirectory() as tmp:
            out_md = Path(tmp) / "rep.md"
            text, written = backend.export_report(scope="combined", fmt="md", redact=True, dest=out_md)
            self.assertIn("Backend test Q?", text)
            self.assertEqual(written, out_md)
        backend.purge_session()
        backend.clear_logs()

        # Exercise DaemonBackend against a mocked LoopbackControlClient
        sess = LocalSessionInfo(
            pid=os.getpid(),
            host="127.0.0.1",
            port=41458,
            connect_host="127.0.0.1",
            is_tls=False,
            tls_sha256="",
            token="tok",
            ctl_secret="sec",
            invite_url="http://127.0.0.1:41458/tok/",
            mode="presentation",
            admin_mode="first",
            started_at=1.0,
        )
        d = DaemonBackend(sess)
        d.client = MagicMock()
        d.client.get_state.return_value = {"mode": "presentation", "monitors": [], "trusted_macs": []}
        d.client.get_invite.return_value = {"url": "http://127.0.0.1:41458/tok/", "role_urls": {}}
        d.client.get_logs_page.return_value = {"entries": [], "latest_seq": 0}
        d.client.clear_logs.return_value = 0
        d.client.set_mode.return_value = "remote"
        d.client.set_join_policy.return_value = "viewer"
        d.client.create_one_use_invite.return_value = "http://127.0.0.1:41458/i/abc"
        d.client.release_ip_lock.return_value = None
        d.client.toggle_join_pin.return_value = {"pin_enabled": True}
        d.client._request_json.return_value = {"ok": True, "cleared": 0, "slide": 2, "trusted": True}
        d.client._request_bytes.return_value = b"# Report"
        self.assertTrue(d.is_daemon)
        self.assertFalse(d.is_ephemeral)
        self.assertIn("remote", d.invite_urls())
        self.assertEqual(d.set_mode("remote"), "remote")
        self.assertEqual(d.set_join_policy("viewer"), "viewer")
        d.set_monitor("auto")
        d.list_monitors()
        d.toggle_join_pin()
        d.toggle_join_pin(enable=True, pin="1234")
        d.rotate_token(kick_existing=True)
        d.mint_one_use_invite(role="moderator")
        d.release_ip_lock()
        d.panic_clear_overlay()
        d.purge_session()
        d.mute_client("10.0.0.2", True, duration_s=60.0)
        d.mute_all(False)
        d.ban_client("10.0.0.2", True, duration_s=60.0)
        d.set_client_role("10.0.0.2", "viewer")
        d.clear_client_paints("10.0.0.2")
        d.transfer_admin("10.0.0.2", password="pw")
        d.trust_mac("aa:bb:cc:dd:ee:01", label="Pad")
        d.untrust_mac("aa:bb:cc:dd:ee:01")
        d.list_trusted_macs()
        d.set_black_screen(True)
        d.jump_to_slide(2)
        d.control_rehearsal("start", target_minutes=5.0, has_target=True)
        d.set_qa_enabled(True)
        d.moderate_qa("q1", "approve")
        d.set_feature_flag("clipboard", True)
        d.update_retention(purge_on_exit=True)
        d.set_lock_ip(True)
        rep_txt, _ = d.export_report(scope="combined", fmt="md", redact=True)
        self.assertEqual(rep_txt, "# Report")
        d.stop_server()

    def test_models_animations_settings_and_updater_dialogs(self) -> None:
        from PySide6 import QtCore, QtWidgets

        from slider.qt_gui.animations import (
            AnimatedProgressBar,
            CollapsibleDrawer,
            MotionConfig,
            PulseStatusDot,
            ToastManager,
            animate_qr_reveal,
            fade_in_staggered,
            pulse_card_feedback,
        )
        from slider.qt_gui.bridge import create_task_runner
        from slider.qt_gui.charts import (
            EncodeHistogramChart,
            FpsBandwidthChart,
            RehearsalPacingChart,
            RttJitterChart,
        )
        from slider.qt_gui.models import ClientsFilterProxyModel, ClientsTableModel, LogsListModel
        from slider.qt_gui.settings_dialog import SettingsDialog
        from slider.qt_gui.updater_dialog import UpdaterDialog
        from slider.updates import UpdateCheckResult

        # Virtualized clients model & filter proxy
        model = ClientsTableModel()
        model.set_clients(
            [
                {
                    "ip": "192.168.1.10",
                    "display_name": "StagePhone",
                    "hostname": "iphone.lan",
                    "role": "admin",
                    "online": True,
                    "is_admin": True,
                    "mac": "00:11:22:33:44:55",
                    "mac_vendor": "Apple",
                    "mac_randomized": False,
                    "trusted": True,
                    "requests_per_min": 12,
                    "stroke_count": 3,
                    "last_action": "next",
                },
                {
                    "ip": "192.168.1.20",
                    "display_name": "GuestTab",
                    "role": "viewer",
                    "online": False,
                    "muted": True,
                    "banned": False,
                    "mac": "aa:bb:cc:dd:ee:ff",
                    "mac_randomized": True,
                },
                {
                    "ip": "192.168.1.30",
                    "display_name": "BadActor",
                    "role": "presenter",
                    "online": False,
                    "banned": True,
                },
            ]
        )
        self.assertEqual(model.rowCount(), 3)
        self.assertEqual(model.columnCount(), 8)
        for col in range(8):
            self.assertIsNotNone(model.headerData(col, QtCore.Qt.Orientation.Horizontal))
            for row in range(3):
                idx = model.index(row, col)
                self.assertIsNotNone(model.data(idx, int(QtCore.Qt.ItemDataRole.DisplayRole)))
                model.data(idx, int(QtCore.Qt.ItemDataRole.ForegroundRole))
                model.data(idx, int(QtCore.Qt.ItemDataRole.UserRole))

        proxy = ClientsFilterProxyModel()
        proxy.setSourceModel(model)
        for flt, expected in (
            ("all", 3),
            ("online", 1),
            ("muted", 1),
            ("banned", 1),
            ("trusted", 1),
            ("admin", 1),
            ("viewer", 1),
        ):
            proxy.set_status_filter(flt)
            self.assertEqual(proxy.rowCount(), expected)
        proxy.set_status_filter("all")
        proxy.set_search("Apple")
        self.assertEqual(proxy.rowCount(), 1)

        # Logs model
        logs = LogsListModel(max_entries=3)
        logs.replace_entries([{"time": "10:00:00", "level": "INFO", "logger": "srv", "message": "boot"}])
        logs.append_entries(
            [
                {"time": "10:00:01", "level": "WARNING", "logger": "srv", "message": "warn"},
                {"time": "10:00:02", "level": "ERROR", "logger": "srv", "message": "err"},
                {"time": "10:00:03", "level": "DEBUG", "logger": "srv", "message": "dbg"},
            ]
        )
        self.assertEqual(logs.rowCount(), 3)
        for r in range(3):
            idx = logs.index(r, 0)
            self.assertTrue(logs.data(idx, int(QtCore.Qt.ItemDataRole.DisplayRole)))
            logs.data(idx, int(QtCore.Qt.ItemDataRole.ForegroundRole))
        logs.clear()
        self.assertEqual(logs.rowCount(), 0)

        # Animations, ToastManager, Drawer, Sparkline fallback, Settings & Updater Dialogs
        tokens = get_theme("dark")
        motion = MotionConfig(reduce_motion=False)
        host = QtWidgets.QWidget()
        host.resize(800, 600)
        dot = PulseStatusDot(motion, host)
        dot.set_state("connecting")
        dot.set_state("degraded")
        dot.set_state("offline")
        bar = AnimatedProgressBar(motion, host)
        bar.setValueAnimated(75)
        drawer = CollapsibleDrawer(motion, parent=host)
        drawer.set_open(True)
        drawer.set_open(False)
        tm = ToastManager(host, motion, tokens)
        tm.show_toast("Saved!", kind="ok")
        tm.on_host_resized()
        animate_qr_reveal(bar, motion)
        pulse_card_feedback(bar, motion)
        fade_in_staggered([bar, dot], motion)
        rtt_c = RttJitterChart(tokens, host, motion=motion)
        rtt_c.update_history([{"rtt_ms": 8.0, "jitter_ms": 1.2}, {"rtt_ms": 12.0, "jitter_ms": 1.5}])
        rtt_c.canvas.repaint()
        fps_c = FpsBandwidthChart(tokens, host, motion=motion)
        fps_c.update_history([{"fps": 20.0, "kbps": 150.0}, {"fps": 24.0, "kbps": 180.0}])
        fps_c.canvas.repaint()
        enc_c = EncodeHistogramChart(tokens, host, motion=motion)
        enc_c.update_buckets({"lt_5ms": 5, "5_15ms": 3, "gt_60ms": 1})
        enc_c.canvas.repaint()
        reh_c = RehearsalPacingChart(tokens, host, motion=motion)
        reh_c.update_slides([{"slide": 1, "seconds": 12.0}, {"slide": 2, "seconds": 25.0}])
        reh_c.canvas.repaint()

        saved_prefs: list[GuiPreferences] = []
        sdlg = SettingsDialog(
            GuiPreferences(theme="dark"),
            is_ephemeral=True,
            on_apply=saved_prefs.append,
            parent=host,
        )
        sdlg._save()
        self.assertEqual(len(saved_prefs), 1)

        udlg = UpdaterDialog(motion, create_task_runner(), parent=host)
        udlg._render_result(
            UpdateCheckResult(
                current_version="1.3.1",
                latest_version="1.5.0",
                update_available=True,
                release_url="https://github.com/KISSandDRY/slider/releases/tag/v1.5.0",
                release_notes="### What's New\n- Fast charts",
                assets=(
                    ReleaseAsset(
                        name="slider-linux.bin",
                        download_url="https://github.com/KISSandDRY/slider/releases/download/v1.5.0/slider-linux.bin",
                        size=2_500_000,
                        sha256="a" * 64,
                    ),
                ),
            )
        )
        self.assertEqual(udlg.assets_table.rowCount(), 1)
        udlg._on_progress(50, 100)
        udlg._on_close()
        QtWidgets.QApplication.processEvents()

    def test_interactive_pages_config_clients_reports_dev_and_session(self) -> None:
        from PySide6 import QtWidgets

        from slider.qt_gui.window import SliderMainWindow

        self.srv.state.authorize(self.srv.state.config.token, "198.51.100.88")
        self.srv.state.set_qa_enabled(True)
        self.srv.state.submit_qa_question("Interactive Q?", client_id="198.51.100.88", author="Dan")
        backend = InProcessBackend(self.srv, remote_url=self.url)
        win = SliderMainWindow(backend, app=self._app)  # type: ignore[arg-type]
        try:
            # SessionHomePage QR role switching & URL copy
            for role in ("admin", "co_presenter", "moderator", "viewer", "remote"):
                win.page_home._on_role_selected(role)
            win.page_home._copy_active_url()
            win.page_home._copy_debug()

            # ClientsTrustPage refresh + inspector
            snap = backend.snapshot()
            win.page_clients.refresh(snap)
            if snap.get("clients"):
                win.page_clients._populate_inspector(snap["clients"][0])

            # ReportsQaPage refresh + preview
            win.page_reports.refresh(snap)
            win.page_reports._preview_report()

            # ConfigStudioPage live apply and Save/Load config with automatic validation
            win.page_config.load_from_backend()
            win.page_config._apply_live()
            with tempfile.TemporaryDirectory() as tmp:
                toml_path = Path(tmp) / "slider.toml"
                toml_path.write_text('schema_version = 2\nmode = "presentation"\n', encoding="utf-8")
                win.page_config._config_file_picker.set_path(str(toml_path), emit=False)
                win.page_config._auto_lint_loaded_config(toml_path)
                self.assertEqual(win.page_config.config_file_edit.text(), str(toml_path))
                self.assertTrue(win.page_config.config_banner.isHidden())

                bad_toml = Path(tmp) / "bad.toml"
                bad_toml.write_text("schema_version = 999\nport = -1\n", encoding="utf-8")
                win.page_config._auto_lint_loaded_config(bad_toml)
                self.assertFalse(win.page_config.config_banner.isHidden())

            # Verify Clients multi-tag filtering + fuzzy search mode
            win.page_clients.model.set_clients(
                [
                    {
                        "ip": "198.51.100.10",
                        "display_name": "Swift-Fox",
                        "role": "presenter",
                        "online": True,
                        "muted": False,
                    },
                    {
                        "ip": "198.51.100.20",
                        "display_name": "Calm-Owl",
                        "role": "viewer",
                        "online": False,
                        "muted": True,
                    },
                ]
            )
            win.page_clients.toggle_filter_tag("online")
            self.assertEqual(win.page_clients.proxy.rowCount(), 1)
            win.page_clients.toggle_filter_tag("offline")
            self.assertEqual(win.page_clients.proxy.rowCount(), 1)
            win.page_clients.toggle_filter_tag("all")
            self.assertEqual(win.page_clients.proxy.rowCount(), 2)
            win.page_clients.search_edit.setText("swfx")
            self.assertEqual(win.page_clients.proxy.rowCount(), 0)
            win.page_clients.search_mode_seg.set_current("fuzzy", emit=True)
            self.assertEqual(win.page_clients.proxy.rowCount(), 1)

            # Verify JoinPinDialog random/enable/disable flow
            from slider.qt_gui.dialogs import JoinPinDialog

            pdlg = JoinPinDialog(win._tokens, win._motion, enabled=True, current_pin="1234", parent=win)
            pdlg._generate_random()
            self.assertEqual(len(pdlg.pin_edit.text()), 6)
            pdlg._on_enable()
            self.assertEqual(pdlg.result_action, "enable")
            self.assertEqual(len(pdlg.result_pin), 6)
            pdlg._on_disable()
            self.assertEqual(pdlg.result_action, "disable")
            pdlg.close()
            QtWidgets.QApplication.processEvents()
        finally:
            win._force_quit = True
            win._poll_timer.stop()
            win._unsubscribe_event_bus()
            win._tray.hide()
            win.close()

    def test_polish_mnemonics_rgba_light_theme_breakpoints_dialogs_and_dev_diagnostics(self) -> None:
        import re

        from PySide6 import QtGui, QtWidgets

        from slider.qt_gui.dialogs import AboutDialog, ConfirmDialog, HelpDialog
        from slider.qt_gui.icons import qt_text
        from slider.qt_gui.theme import parse_qcolor
        from slider.qt_gui.window import SliderMainWindow

        # 1. parse_qcolor parses CSS rgba() cleanly (fixes Light Theme black nav pill!)
        light_tokens = get_theme("light")
        pill_col = parse_qcolor(light_tokens.nav_pill, QtGui)
        self.assertTrue(pill_col.isValid())
        self.assertEqual((pill_col.red(), pill_col.green(), pill_col.blue()), (29, 78, 216))
        self.assertGreater(pill_col.alpha(), 0)
        self.assertEqual(qt_text("Home & QR"), "Home && QR")
        self.assertEqual(qt_text("Home && QR"), "Home && QR")

        backend = InProcessBackend(self.srv, remote_url=self.url)
        win = SliderMainWindow(backend, app=self._app)  # type: ignore[arg-type]
        try:
            # 2. Zero unintended single-& mnemonics & clean single-word nav labels
            single_amp = re.compile(r"(?<!&)&(?!&)")
            self.assertEqual(
                [win.nav_rail._labels[k] for k in ("home", "room", "clients", "config", "dev")],
                ["Setup", "Stage", "Clients", "Settings", "Dev"],
            )
            for btn in win.nav_rail._buttons.values():
                self.assertIsNone(single_amp.search(btn.text()), f"Unescaped & in nav: {btn.text()!r}")
            for tab_w in (
                win.page_reports.tabs,
                win.page_logs.tabs,
                win.page_dev.tabs,
            ):
                for i in range(tab_w.count()):
                    lbl = tab_w.tabText(i)
                    self.assertIsNone(single_amp.search(lbl), f"Unescaped & in tab: {lbl!r}")
            for chk in win.findChildren(QtWidgets.QCheckBox):
                self.assertIsNone(
                    single_amp.search(chk.text()), f"Unescaped & in checkbox: {chk.text()!r}"
                )
            for act in win.menuBar().actions():
                self.assertIsNone(single_amp.search(act.text()), f"Unescaped & in menu: {act.text()!r}")

            # 3. Responsive breakpoints for Tiling WMs (900px Sway half-tile = compact) & desktop resizes
            win._apply_responsive_layout(900)
            self.assertEqual(win._layout_mode, "compact")
            self.assertTrue(win.nav_rail.is_collapsed)
            self.assertEqual(win.page_home._qr_px, 224)
            win._apply_responsive_layout(1080)
            self.assertEqual(win._layout_mode, "tiled")
            self.assertFalse(win.nav_rail.is_collapsed)
            self.assertEqual(win.page_home._qr_px, 252)
            win._apply_responsive_layout(1360)
            self.assertEqual(win._layout_mode, "wide")
            self.assertEqual(win.page_home._qr_px, 296)
            self.assertFalse(win.hdr_status.isVisible())  # No redundant Online pill
            self.assertIn("Up ", win.sb_uptime.text())
            self.assertIn("Input:", win.sb_backend.text())
            # TLS info row & Open/Monitor/PIN/mDNS removed from Home; icon-only lock sits on TopBar
            self.assertFalse(hasattr(win.page_home, "tls_badge"))
            self.assertFalse(hasattr(win.page_home, "enable_tls_btn"))
            self.assertFalse(hasattr(win.page_home, "open_url_btn"))
            self.assertFalse(hasattr(win.page_home, "monitor_combo"))
            self.assertFalse(hasattr(win.page_home, "pin_btn"))
            self.assertFalse(hasattr(win.page_home, "quick_mdns_chk"))
            self.assertFalse(hasattr(win.page_home, "tile_latency"))
            self.assertFalse(hasattr(win.page_home, "tile_audience"))
            self.assertEqual(win.tls_lock_btn.text(), "")
            self.assertTrue(win.page_home._mdns_row_widget.isHidden())
            self.assertTrue(win.page_reports.stage_seg._fit_content)
            self.assertTrue(win.page_dev.dev_seg._fit_content)
            win.toggle_sidebar()
            self.assertTrue(win.nav_rail.is_collapsed)
            win.toggle_sidebar()
            self.assertFalse(win.nav_rail.is_collapsed)

            # 3b. SmoothHoverFilter paints hover overlay cleanly (zero QSS thrashing) and clears on theme change
            win._hover_filter._start_hover(win.stop_btn, entering=True)
            self.assertIn(id(win.stop_btn), win._hover_filter._overlays)
            self.assertEqual(win.stop_btn.styleSheet(), "")
            win._hover_filter.set_theme(win._tokens)
            self.assertNotIn(id(win.stop_btn), win._hover_filter._overlays)

            # 3c. Help menu opens GitHub Docs or Local HTML Docs cleanly
            opened_urls: list[str] = []
            with patch(
                "slider.qt_gui.window.webbrowser.open", side_effect=lambda u: opened_urls.append(u)
            ):
                win.open_github_docs()
                win.open_local_docs()
            self.assertTrue(any("github.com/KISSandDRY/slider" in u for u in opened_urls))

            # 4. Integrated Settings auto-applies theme & default search mode without save buttons!
            win.open_settings()
            self.assertEqual(win.stack.currentIndex(), win._page_indices["config"])
            win.page_config.theme_seg.set_current("light", emit=True)
            self.assertEqual(win._tokens.name, "light")
            self.assertFalse(hasattr(win, "hdr_ver"))
            self.assertIn(light_tokens.muted, win.hdr_mode.styleSheet())
            win.page_config.search_mode_seg.set_current("fuzzy", emit=True)
            self.assertEqual(win._prefs.default_search_mode, "fuzzy")
            self.assertEqual(win.page_clients.search_mode_seg.current_key(), "fuzzy")
            self.assertEqual(win.page_logs.log_search_mode_seg.current_key(), "fuzzy")

            # 5. Native QPainter smooth telemetry charts refresh and support latency probe
            win.navigate_to("logs")
            self.assertIsNotNone(win.page_logs.rtt_chart.canvas)
            win.page_logs._run_latency_probe()

            # 6. Upgraded Dev Mode Diagnostics cards + state filter + trace tail
            win.navigate_to("dev")
            win.page_dev._populate_doctor_cards(
                {
                    "python": "3.14.0",
                    "os": "Linux",
                    "lan_ip": "192.168.1.10",
                    "auto_backend": "ydotool",
                    "mdns": {"hostname": "slider.local"},
                    "window_tracker": {"available": True, "source": "sway"},
                    "preview": {"backend": "grim"},
                    "firewall": {"tool": "firewalld", "status": "active"},
                    "tls": {"openssl": "/usr/bin/openssl", "cryptography": True},
                    "overlay": {"available": True, "backend": "gtk3"},
                }
            )
            self.assertEqual(win.page_dev._diag_badges["network"].text(), "LAN Ready")
            # Raw JSON drawer is hidden by default; parsed tree filters cleanly
            self.assertTrue(win.page_dev.raw_json_out.isHidden())
            win.page_dev.state_filter.setText("telemetry")
            self.assertEqual(win.page_dev.state_tree.topLevelItemCount(), 1)
            self.assertIn("Telemetry", win.page_dev.state_tree.topLevelItem(0).text(0))
            win.page_dev.raw_json_toggle.setChecked(True)
            self.assertFalse(win.page_dev.raw_json_out.isHidden())
            self.assertIn("telemetry", win.page_dev.raw_json_out.toPlainText())
            win.page_dev.refresh_trace_tail()

            # 7. Polished custom dialogs construct & clean up cleanly
            cdlg = ConfirmDialog(
                win, "Test Confirm?", "Proceed safely?", tokens=win._tokens, motion=win._motion
            )
            adlg = AboutDialog(win._tokens, win._motion, parent=win)
            self.assertFalse(adlg.icon_lbl.pixmap().isNull())
            self.assertEqual(adlg.icon_lbl.pixmap().width(), 48)
            hdlg = HelpDialog(win._tokens, win._motion, parent=win)
            cdlg.close()
            adlg.close()
            hdlg.close()
            QtWidgets.QApplication.processEvents()
        finally:
            close_qt_window(win, self._app)

    def test_ui_layout_profiles_single_client_qr_and_session_actions_drawer(self) -> None:
        from PySide6 import QtWidgets

        from slider.qt_gui.window import SliderMainWindow

        backend = InProcessBackend(self.srv, remote_url=self.url)
        win = SliderMainWindow(backend, app=self._app)  # type: ignore[arg-type]
        try:
            win.show()
            QtWidgets.QApplication.processEvents()

            # 1. Default profile is Simple: HTTPS/TLS hidden, Session Actions visible (core only), friendly Quick Setup title
            self.assertEqual(win._prefs.ui_profile, "simple")
            self.assertEqual(win.page_home.ui_profile, "simple")
            self.assertTrue(win.page_home._security_features_card.isHidden())
            self.assertFalse(win.page_home.session_actions_drawer.isHidden())
            self.assertTrue(win.page_home._adv_actions_box.isHidden())
            self.assertEqual(win.page_home.setup_title_lbl.text(), "Quick Setup")
            self.assertFalse(hasattr(win, "hdr_ver"))

            # 1b. Dynamic Live Features adapt cleanly across modes
            self.assertFalse(win.page_home._pres_features_w.isHidden())
            self.assertTrue(win.page_home._remote_features_w.isHidden())
            self.srv.state.set_mode("remote")
            win.refresh_now()
            QtWidgets.QApplication.processEvents()
            self.assertTrue(win.page_home._pres_features_w.isHidden())
            self.assertFalse(win.page_home._remote_features_w.isHidden())
            self.srv.state.set_mode("media")
            win.refresh_now()
            QtWidgets.QApplication.processEvents()
            self.assertFalse(win.page_home._media_features_w.isHidden())
            self.srv.state.set_mode("simple")
            win.refresh_now()
            QtWidgets.QApplication.processEvents()
            self.assertFalse(win.page_home._minimal_features_w.isHidden())
            self.srv.state.set_mode("presentation")
            win.refresh_now()
            QtWidgets.QApplication.processEvents()

            # 1c. Mode hover previews render cleanly for all 5 modes
            for mode_key in ("presentation", "remote", "media", "navigation", "simple"):
                btn = win.page_home.mode_seg._buttons[mode_key]
                self.assertFalse(btn.icon().isNull())
                win.page_home._on_mode_segment_hovered(mode_key, btn.geometry())
                win.page_home._show_pending_mode_preview()
                QtWidgets.QApplication.processEvents()
                self.assertIsNotNone(win.page_home._mode_preview_popup)
            win.page_home._on_mode_segment_hover_left()

            # 2. Single-Client mode hides the multi-role QR dropdown and resets active role to 'remote'
            self.assertTrue(win.page_home._lock_ip_active)
            self.assertTrue(win.page_home._role_row_widget.isHidden())
            self.assertEqual(win.page_home.active_qr_role(), "remote")

            # 3. Switching to Multi-Client reveals compact Role QR dropdown & New Joiners Policy
            self.srv.state.set_lock_ip(False)
            win.refresh_now()
            QtWidgets.QApplication.processEvents()
            self.assertTrue(win.page_home._role_reveal.is_revealed())
            self.assertTrue(win.page_home._policy_reveal.is_revealed())
            self.assertFalse(win.page_home._role_reveal.isHidden())
            self.assertFalse(win.page_home._policy_reveal.isHidden())
            win.page_home.select_qr_role("moderator")
            self.assertEqual(win.page_home.active_qr_role(), "moderator")

            # Switching back to Single-Client hides role dropdown and resets active role to 'remote'
            self.srv.state.set_lock_ip(True)
            win.refresh_now()
            QtWidgets.QApplication.processEvents()
            self.assertFalse(win.page_home._role_reveal.is_revealed())
            self.assertFalse(win.page_home._policy_reveal.is_revealed())
            self.assertEqual(win.page_home.active_qr_role(), "remote")

            # 4. Switching to Advanced profile reveals Security (HTTPS/TLS) + expanded Session Actions organizer tools
            win._set_ui_profile_direct("advanced")
            QtWidgets.QApplication.processEvents()
            self.assertEqual(win.page_home.ui_profile, "advanced")
            self.assertFalse(win.page_home._security_features_card.isHidden())
            self.assertFalse(win.page_home.session_actions_drawer.is_expanded())
            win.page_home.session_actions_drawer.set_expanded(True, animate=False)
            QtWidgets.QApplication.processEvents()
            self.assertTrue(win.page_home.session_actions_drawer.is_expanded())
            self.assertFalse(win.page_home._adv_actions_box.isHidden())
            self.assertIn("clients", win.page_home.kick_chk.text().lower())

            # Switching back to Simple hides Security & Advanced Organizer controls while keeping Session Actions
            win.page_config.ui_profile_seg.set_current("simple", emit=True)
            QtWidgets.QApplication.processEvents()
            self.assertEqual(win._prefs.ui_profile, "simple")
            self.assertTrue(win.page_home._security_features_card.isHidden())
            self.assertTrue(win.page_home._adv_actions_box.isHidden())
            self.assertFalse(win.page_home.session_actions_drawer.isHidden())

            # 5. All GUI search inputs carry a leading search icon & Dev Logs support text selection
            for search_edit in (
                win.page_config.settings_search_edit,
                win.page_clients.search_edit,
                win.page_reports.qa_search_edit,
                win.page_reports.mod_search_edit,
                win.page_logs.log_search,
                win.page_dev.state_filter,
            ):
                self.assertIsNotNone(getattr(search_edit, "_slider_search_action", None))
            self.assertIsInstance(win.page_logs.logs_view, QtWidgets.QPlainTextEdit)
            self.assertTrue(win.page_logs.logs_view.isReadOnly())

            # 6. Settings -> Security Join PIN Random & Disable buttons work cleanly
            win.page_config._generate_random_pin()
            self.assertGreaterEqual(len(win.page_config.join_pin_edit.text()), 4)
            win.page_config._clear_join_pin()
            self.assertEqual(win.page_config.join_pin_edit.text(), "")
            # Debug bundle .zip export removed from Settings & Home
            self.assertFalse(hasattr(win.page_config, "export_bundle_btn"))
            self.assertFalse(hasattr(win.page_home, "_export_debug_bundle"))
        finally:
            close_qt_window(win, self._app)

    def test_refinements_wayland_opacity_attach_font_size_commits_and_controls(self) -> None:
        # 1. Zero setWindowOpacity calls anywhere under src/slider/qt_gui (fixes Wayland spam)
        import ast
        from unittest.mock import MagicMock

        from PySide6 import QtWidgets

        from slider import cli
        from slider.cli_args import build_parser
        from slider.qt_gui.animations import MotionConfig
        from slider.qt_gui.bridge import DaemonBackend, create_task_runner
        from slider.qt_gui.palette import CommandPaletteDialog, PaletteAction
        from slider.qt_gui.updater_dialog import UpdaterDialog
        from slider.qt_gui.widgets import AnimatedCheckBox, SegmentedControl, StyledComboBox
        from slider.qt_gui.window import SliderMainWindow
        from slider.session_file import LocalSessionInfo
        from slider.updates import CommitSummary, UpdateCheckResult, check_github_commits_ahead

        qt_dir = Path(__file__).resolve().parents[1] / "src" / "slider" / "qt_gui"
        for py_file in qt_dir.glob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr == "setWindowOpacity":
                    self.fail(f"Found .setWindowOpacity attribute access in {py_file.name}")
                if isinstance(node, ast.Constant) and node.value == b"windowOpacity":
                    self.fail(f"Found windowOpacity animation in {py_file.name}")

        # 2. DaemonBackend.try_detect ignores own PID (fixes false self-attach)
        own_sess = LocalSessionInfo(
            pid=os.getpid(),
            host="127.0.0.1",
            port=41458,
            connect_host="127.0.0.1",
            is_tls=False,
            tls_sha256="",
            token="tok",
            ctl_secret="sec",
            invite_url="http://127.0.0.1:41458/tok/",
            mode="presentation",
            admin_mode="first",
            started_at=1.0,
        )
        with patch("slider.qt_gui.bridge.read_active_session", return_value=own_sess):
            self.assertIsNone(DaemonBackend.try_detect())

        other_sess = LocalSessionInfo(
            pid=os.getpid() + 99999,
            host="127.0.0.1",
            port=41458,
            connect_host="127.0.0.1",
            is_tls=False,
            tls_sha256="",
            token="tok",
            ctl_secret="sec",
            invite_url="http://127.0.0.1:41458/tok/",
            mode="presentation",
            admin_mode="first",
            started_at=1.0,
        )
        with patch("slider.qt_gui.bridge.read_active_session", return_value=other_sess):
            detected = DaemonBackend.try_detect()
            self.assertIsNotNone(detected)
            assert detected is not None
            self.assertEqual(detected.session.pid, other_sess.pid)

        # 3. cli auto-attach avoids launching duplicate backend/ydotoold when server already runs
        parser = build_parser()
        args_gui = parser.parse_args(["--gui"])
        self.assertFalse(cli._requests_isolated_server_instance(args_gui))
        args_port = parser.parse_args(["--gui", "--port", "49999"])
        self.assertTrue(cli._requests_isolated_server_instance(args_port))

        with (
            patch("slider.cli._detect_external_running_session", return_value=other_sess),
            patch("slider.cli.create_backend") as mock_backend,
            patch("slider.cli.run_attached_qt_gui", return_value=True) as mock_attach,
        ):
            rc = cli.main(["--gui"])
            self.assertEqual(rc, 0)
            mock_attach.assert_called_once_with(other_sess)
            mock_backend.assert_not_called()

        # 4. Attached window (owned_server=False) does NOT stop the external CLI server on close
        d_backend = DaemonBackend(other_sess)
        d_backend.client = MagicMock()
        d_backend.client.get_state.return_value = {"mode": "presentation", "clients": []}
        d_backend.client.get_invite.return_value = {"url": other_sess.invite_url, "role_urls": {}}
        win_att = SliderMainWindow(d_backend, app=self._app, owned_server=False)  # type: ignore[arg-type]
        self.assertFalse(win_att.detach_btn.isHidden())
        self.assertIn("Detach", win_att.detach_btn.text())
        self.assertIn("Stop", win_att.stop_btn.text())
        win_att.close()
        d_backend.client.stop_server.assert_not_called()

        # 5. GitHub commits-ahead check + UpdaterDialog strictly gates downloads on new Releases
        def _fake_compare(_url: str, _timeout: float) -> dict[str, object]:
            return {
                "ahead_by": 2,
                "html_url": "https://github.com/KISSandDRY/slider/compare/v1.3.1...main",
                "commits": [
                    {
                        "sha": "abc123456789",
                        "commit": {
                            "message": "feat: polish Qt GUI\n\nbody",
                            "author": {"name": "dev", "date": "2026-12-25T10:00:00Z"},
                        },
                    },
                    {
                        "sha": "def789012345",
                        "commit": {
                            "message": "fix: Wayland opacity",
                            "author": {"name": "dev", "date": "2026-12-25T11:00:00Z"},
                        },
                    },
                ],
            }

        ahead, commits, cmp_url = check_github_commits_ahead(base_ref="v1.3.1", fetch_json=_fake_compare)
        self.assertEqual(ahead, 2)
        self.assertEqual(len(commits), 2)
        self.assertEqual(commits[0].sha, "def7890")
        self.assertEqual(commits[1].sha, "abc1234")
        self.assertIn("compare", cmp_url)

        udlg = UpdaterDialog(MotionConfig(reduce_motion=True), create_task_runner())
        udlg._render_result(
            UpdateCheckResult(
                current_version="1.3.1",
                latest_version="1.3.1",
                update_available=False,
                release_url="https://github.com/KISSandDRY/slider/releases/tag/v1.3.1",
                assets=(
                    ReleaseAsset(
                        name="slider-linux.bin",
                        download_url="https://github.com/KISSandDRY/slider/releases/download/v1.3.1/slider-linux.bin",
                        size=1024,
                    ),
                ),
                commits_ahead=2,
                dev_commits=(
                    CommitSummary(sha="abc1234", message="feat: polish Qt GUI", date="2026-12-25"),
                ),
                compare_url="https://github.com/KISSandDRY/slider/compare/v1.3.1...main",
            )
        )
        self.assertFalse(udlg.dl_btn.isEnabled())
        self.assertFalse(udlg.dev_commits_box.isHidden())
        udlg.dev_commits_toggle.setChecked(True)
        self.assertFalse(udlg.dev_commits_view.isHidden())
        self.assertIn("abc1234", udlg.dev_commits_view.toPlainText())

        # Local version ahead of GitHub Releases skips /compare and shows a clean status message
        called_urls: list[str] = []

        def _fake_local_ahead(url: str, _timeout: float) -> dict[str, object]:
            called_urls.append(url)
            if "/compare/" in url:
                raise TimeoutError("should not compare when local version is ahead")
            return {
                "tag_name": "v2.0.1",
                "html_url": "https://github.com/KISSandDRY/slider/releases/tag/v2.0.1",
                "body": "Published release",
                "assets": [],
            }

        res_ahead = check_github_releases(
            current_version="2.6.0",
            installed_commit="8d37f7f",
            fetch_json=_fake_local_ahead,
        )
        self.assertEqual(res_ahead.error, "")
        self.assertFalse(res_ahead.update_available)
        self.assertTrue(res_ahead.local_ahead)
        self.assertFalse(any("/compare/" in u for u in called_urls))
        udlg._render_result(res_ahead)
        self.assertIn("ahead", udlg.status_lbl.text().lower())
        udlg.close()

        # 6. Font size scaling, StyledComboBox, AnimatedCheckBox, SegmentedControl wrap & adaptive Palette
        qss_16 = build_stylesheet(get_theme("dark"), font_size=16)
        self.assertIn("font-size: 16px;", qss_16)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "prefs.json"
            save_gui_preferences(GuiPreferences(ui_font_size=16), ephemeral=False, path=p)
            self.assertEqual(load_gui_preferences(ephemeral=False, path=p).ui_font_size, 16)

        combo = StyledComboBox()
        combo.addItems(["auto", "primary"])
        combo.repaint()
        chk = AnimatedCheckBox("Animated test", motion=MotionConfig(reduce_motion=False))
        chk.setChecked(True)
        chk.repaint()

        seg = SegmentedControl(
            [
                ("a", "Remote"),
                ("b", "Admin"),
                ("c", "Co-Pres"),
                ("d", "Mod"),
                ("e", "Viewer"),
                ("f", "1-Use"),
            ],
            MotionConfig(reduce_motion=True),
            get_theme("dark"),
        )
        seg.resize(340, 80)
        seg._apply_grid_layout(two_row=True)
        self.assertTrue(seg._two_row)
        self.assertEqual(seg.height(), 79)
        seg.resize(520, 44)
        seg._apply_grid_layout(two_row=False)
        self.assertFalse(seg._two_row)
        self.assertEqual(seg.height(), 42)
        seg.set_orientation("vertical")
        self.assertEqual(seg._orientation, "vertical")
        self.assertGreater(seg.height(), 180)

        backend = InProcessBackend(self.srv, remote_url=self.url)
        win = SliderMainWindow(backend, app=self._app)  # type: ignore[arg-type]
        try:
            win.resize(1280, 800)
            self.assertEqual(win._prefs.ui_font_size, 15)
            win._adjust_font_size(2)
            self.assertEqual(win._prefs.ui_font_size, 17)
            win._reset_font_size()
            self.assertEqual(win._prefs.ui_font_size, 15)
            pal = CommandPaletteDialog(
                [PaletteAction("Test", "Mode", "Ctrl+1", lambda: None)],
                parent=win,
            )
            self.assertGreaterEqual(pal.width(), 540)
            self.assertGreaterEqual(pal.height(), 440)
            pal.close()
            QtWidgets.QApplication.processEvents()
        finally:
            win._force_quit = True
            win._poll_timer.stop()
            win._unsubscribe_event_bus()
            win._tray.hide()
            win.close()

    def test_v8_mdns_default_dropdown_cards_stage_review_dev_logs_and_menus(self) -> None:
        """Verify mDNS default off, animated dropdown, Clients cards, Stage ink review, Dev Logs & Menus."""
        from PySide6 import QtWidgets

        from slider.cli_args import build_parser
        from slider.config import RemoteConfig, build_config
        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.page_clients import ClientCardWidget
        from slider.qt_gui.page_room import SlideInkPreviewCanvas
        from slider.qt_gui.widgets import StyledComboBox
        from slider.qt_gui.window import SliderMainWindow

        # 1. mDNS is off by default; --mdns opts in cleanly
        self.assertFalse(RemoteConfig().enable_mdns)
        self.assertFalse(build_config().enable_mdns)
        parser = build_parser()
        self.assertTrue(parser.parse_args(["--mdns"]).mdns)
        self.assertTrue(parser.parse_args(["--no-mdns"]).no_mdns)

        # 2. Animated floating StyledComboBox popup opens, selects, and closes cleanly
        combo = StyledComboBox()
        combo.addItems(["auto", "primary", "HDMI-A-1"])
        combo.show()
        combo.showPopup()
        self._app.processEvents()  # type: ignore[attr-defined]
        self.assertTrue(combo.isPopupVisible())
        assert combo._popup is not None
        combo._popup._select_and_close(2)
        self._app.processEvents()  # type: ignore[attr-defined]
        self.assertEqual(combo.currentIndex(), 2)
        self.assertEqual(combo.currentText(), "HDMI-A-1")
        combo.close()

        # 3. Seed clients & ink strokes for Clients cards + Stage review verification
        self.srv.state.set_lock_ip(False)
        self.srv.state.set_join_policy("allow")
        self.srv.state.verify_join_pin("198.51.100.42", "5678")
        self.assertTrue(self.srv.state.authorize(self.srv.state.config.token, "198.51.100.42"))
        self.srv.state.annotations.begin_stroke(
            slide_key="0:1",
            tool="pen",
            color="#ef4444",
            width=0.006,
            points=[[0.1, 0.2], [0.5, 0.6]],
            client_id="198.51.100.42",
            client_name="Swift-Fox",
        )
        self.srv.state.presentation.update_bounds(total_slides=4)
        self.srv.state.presentation.current_slide = 1

        backend = InProcessBackend(self.srv, remote_url=self.url)
        win = SliderMainWindow(backend, app=self._app)  # type: ignore[arg-type]
        try:
            win.resize(1320, 820)
            snap = backend.snapshot()
            win.page_clients.refresh(snap)
            win.page_room.refresh(snap)
            QtWidgets.QApplication.processEvents()

            # Menu bar: Diagnostics & View->Dev hidden when Dev Mode is off, Update menu gone,
            # Check for Updates moved to About, Keyboard Shortcuts removed from Help
            menu_titles = [a.text().replace("&&", "&") for a in win.menuBar().actions()]
            self.assertNotIn("Update", menu_titles)
            self.assertNotIn("Help", menu_titles)
            self.assertFalse(win._diag_menu.menuAction().isVisible())
            assert win._view_dev_action is not None
            self.assertFalse(win._view_dev_action.isVisible())

            about_menu = next(
                a.menu() for a in win.menuBar().actions() if a.text().replace("&&", "&") == "About"
            )
            assert about_menu is not None
            about_items = [a.text() for a in about_menu.actions() if not a.isSeparator()]
            self.assertIn("Local HTML Docs", about_items)
            self.assertIn("GitHub Documentation", about_items)
            self.assertIn("Check for Updates", about_items)

            # Toggling Dev Mode reveals Diagnostics menu and View->Dev dynamically
            win._prefs.dev_mode = True
            win._apply_preferences(win._prefs)
            self.assertTrue(win._diag_menu.menuAction().isVisible())
            self.assertTrue(win._view_dev_action.isVisible())

            # Dev Workbench: 4 unified tabs (Logs merges Spooled Logs + Event Trace),
            # trace_chk in Logs toolbar, Host Diagnostics parses python/os dicts without raw dict repr,
            # and has no Refresh Diagnostics / Export Debug Bundle buttons
            self.assertEqual(
                win.page_dev._tab_labels,
                ["Live Telemetry", "Logs", "Moderation Log", "Host Diagnostics", "Live Session State"],
            )
            self.assertIs(win.page_dev.trace_chk, win.page_logs.trace_chk)
            win.page_dev._populate_doctor_cards(
                {
                    "python": {"version": "3.14.2", "executable": "/usr/bin/python"},
                    "os": {"system": "Linux", "release": "6.12.0", "platform": "linux"},
                    "lan_ip": "192.168.1.50",
                    "auto_backend": "ydotool",
                    "mdns": {"default_hostname": "slider.local"},
                    "window_tracker": {"source": "sway", "app_id": "libreoffice"},
                    "preview": {"grim": True, "import": False},
                    "firewall": {"manager": "ufw", "state": "active"},
                    "tls": {"openssl": "/usr/bin/openssl", "cryptography": True},
                    "overlay": {"backend": "linux_wayland", "ready": True, "detail": "GTK3 ready"},
                }
            )
            runtime_txt = win.page_dev._diag_details["runtime"].text()
            self.assertNotIn("{'version'", runtime_txt)
            self.assertIn("Linux 6.12.0", runtime_txt)
            dev_btns = [b.text() for b in win.page_dev.findChildren(QtWidgets.QPushButton)]
            self.assertNotIn("Refresh Diagnostics", dev_btns)
            self.assertNotIn("Export Debug Bundle .zip", dev_btns)

            # Clients view uses modern ClientCardWidget cards with rounded FilterChip CSS
            self.assertGreaterEqual(len(win.page_clients.client_cards), 1)
            self.assertIsInstance(win.page_clients.client_cards[0], ClientCardWidget)
            self.assertFalse(hasattr(win.page_clients, "table"))
            qss = build_stylesheet(get_theme("dark"), font_size=15)
            self.assertIn("QPushButton#FilterChip", qss)
            self.assertIn("border-radius: 10px;", qss)
            self.assertIn("QHeaderView::section:first", qss)

            # Stage view: no Black Screen / Panic Clear Overlay; has SlideInkPreviewCanvas & read-only scrubber
            self.assertFalse(hasattr(win.page_room, "black_btn"))
            self.assertFalse(hasattr(win.page_room, "panic_btn"))
            self.assertIsInstance(win.page_room.preview_canvas, SlideInkPreviewCanvas)
            self.assertEqual(len(win.page_room.preview_canvas._strokes), 1)
            keys_before = len(self.srv.state.backend.history)  # type: ignore[attr-defined]
            win.page_room.next_review_btn.click()
            self.assertEqual(win.page_room._review_slide, 2)
            self.assertFalse(win.page_room._follow_live)
            self.assertEqual(len(self.srv.state.backend.history), keys_before)  # type: ignore[attr-defined]
            win.page_room.follow_live_btn.setChecked(True)
            self.assertEqual(win.page_room._review_slide, 1)
        finally:
            win._force_quit = True
            win._poll_timer.stop()
            win._unsubscribe_event_bus()
            win._tray.hide()
            win.close()

    def test_qt_gui_motion_inline_clients_tls_dialog_i18n_and_disconnect_recovery(self) -> None:
        from unittest.mock import MagicMock

        from PySide6 import QtCore, QtWidgets

        from slider.qt_gui.dialogs import TlsCertDialog
        from slider.qt_gui.i18n import VALID_LANGUAGES, is_rtl_language, tr
        from slider.qt_gui.window import SliderMainWindow

        # 1. All 7 locales exist & Arabic/Hebrew flip RTL cleanly
        self.assertEqual(len(VALID_LANGUAGES), 7)
        self.assertTrue(is_rtl_language("ar"))
        self.assertTrue(is_rtl_language("he"))
        self.assertFalse(is_rtl_language("en"))
        self.assertNotEqual(tr("nav_home", lang="uk"), tr("nav_home", lang="en"))

        backend = InProcessBackend(self.srv, remote_url=self.url)
        win = SliderMainWindow(backend, app=self._app)  # type: ignore[arg-type]
        try:
            # 2. No "Cockpit" in window title, no "Toggle Reduce Motion" in View menu, Tools->Settings renamed
            self.assertNotIn("Cockpit", win.windowTitle())
            view_menu = next(a.menu() for a in win.menuBar().actions() if a.text() == "View")
            assert view_menu is not None
            view_items = [a.text() for a in view_menu.actions() if not a.isSeparator()]
            self.assertNotIn("Toggle Reduce Motion", view_items)
            tools_menu = next(a.menu() for a in win.menuBar().actions() if a.text() == "Tools")
            assert tools_menu is not None
            tools_items = [a.text() for a in tools_menu.actions() if not a.isSeparator()]
            self.assertIn("Settings", tools_items)
            self.assertNotIn("Settings && Preferences", tools_items)

            # 3. Clients cards update IN-PLACE by IP (same widget instance preserved across polls!)
            snap_1 = {
                "clients": [
                    {
                        "ip": "10.0.0.50",
                        "display_name": "Otter",
                        "role": "admin",
                        "online": True,
                        "ws": True,
                        "vendor": "Apple",
                        "mac": "aa:bb:cc:dd:ee:01",
                        "action_rate": 6,
                        "requests": 14,
                        "paint_strokes": 2,
                        "last_seen_ago_s": 5,
                    }
                ]
            }
            win.page_clients.refresh(snap_1)
            self.assertEqual(len(win.page_clients.client_cards), 1)
            card_1 = win.page_clients.client_cards[0]
            card_1.set_expanded(True, emit=True)
            self.assertTrue(card_1.is_expanded)

            snap_2 = {
                "clients": [
                    {
                        **snap_1["clients"][0],
                        "requests": 19,
                        "last_seen_ago_s": 120,
                    }
                ]
            }
            win.page_clients.refresh(snap_2)
            self.assertIs(win.page_clients.client_cards[0], card_1)
            self.assertTrue(card_1.is_expanded)
            self.assertIn("19 reqs", card_1._meta_lbl.text())
            self.assertIn("2m ago", card_1._meta_lbl.text())

            # 4. Live GUI i18n switch + RTL flip
            win._prefs.language = "ar"
            win._apply_preferences(win._prefs)
            self.assertEqual(win.layoutDirection(), QtCore.Qt.LayoutDirection.RightToLeft)
            win._prefs.language = "en"
            win._apply_preferences(win._prefs)
            self.assertEqual(win.layoutDirection(), QtCore.Qt.LayoutDirection.LeftToRight)

            # 5. TlsCertDialog builds cleanly with metadata + SHA-256
            dlg = TlsCertDialog(
                {
                    "subject": "CN=slider.local",
                    "issuer": "CN=Slider Local LAN CA",
                    "sans": ["IP:192.168.1.5", "DNS:slider.local"],
                    "key_algorithm": "RSA",
                    "key_size": 2048,
                    "not_before": "2026-01-01T00:00:00Z",
                    "not_after": "2027-01-01T00:00:00Z",
                    "sha256": "AA:BB:CC:DD",
                    "is_local_ca": True,
                },
                win._tokens,
                win._motion,
                ca_download_url="https://192.168.1.5:41458/tok/api/tls/ca.crt",
                parent=win,
            )
            dlg.close()

            # 6. Attached daemon disconnect emits ONLY ONE toast & pauses polling cleanly
            bad_backend = MagicMock()
            bad_backend.is_ephemeral = True
            bad_backend.is_daemon = True
            bad_backend.snapshot.side_effect = OSError("connection refused")
            win._backend = bad_backend
            win._owned_server = False
            with patch.object(win, "show_toast") as mock_toast:
                win.refresh_now()
                win.refresh_now()
                win.refresh_now()
            self.assertEqual(mock_toast.call_count, 1)
            self.assertTrue(win._backend_offline)
            self.assertFalse(win._poll_timer.isActive())
            QtWidgets.QApplication.processEvents()
        finally:
            win._force_quit = True
            win._poll_timer.stop()
            win._unsubscribe_event_bus()
            win._tray.hide()
            win.close()

    def test_animated_menu_bar_gap_hover_no_cropping_and_submenu(self) -> None:
        from PySide6 import QtWidgets

        from slider.qt_gui.bridge import InProcessBackend
        from slider.qt_gui.window import SliderMainWindow

        backend = InProcessBackend(self.srv, remote_url=self.url)
        win = SliderMainWindow(backend, app=self._app)  # type: ignore[arg-type]
        try:
            win._prefs.dev_mode = True
            win._sync_dev_mode_visibility(True)
            win.resize(980, 620)
            win.show()
            QtWidgets.QApplication.processEvents()

            mb = win._menu_bar
            diag_act = next(a for a in mb.actions() if a.text().replace("&&", "&") == "Diagnostics")
            mb._animate_hover_to(diag_act)
            self.assertIs(mb._hovered_action, diag_act)

            # Open Diagnostics menu: verify exact 6px gap below top menu bar & zero cropping
            mb.open_menu_for_action(diag_act, animate=False)
            QtWidgets.QApplication.processEvents()
            ov = mb._overlay
            self.assertIsNotNone(ov)
            assert ov is not None
            self.assertTrue(ov.isVisible())
            bar_bottom = mb.y() + mb.height()
            card_top = ov.y() + ov._card.y()
            self.assertEqual(card_top - bar_bottom, mb.MENU_GAP_PX)
            self.assertEqual(len(ov._list._rows), 2)
            self.assertGreaterEqual(ov._card.height(), ov._list.height())
            self.assertGreaterEqual(ov._card.width(), ov._list.content_width)

            # Hovering an item inside the menu updates hover highlight cleanly
            ov._list.set_hovered(1, animate=False, notify_submenu=False)
            self.assertEqual(ov._list._hovered_idx, 1)
            self.assertGreater(ov._list._hover_alpha, 0.9)

            # Switch to View menu, open Appearance Theme submenu, then rapidly switch to UI Font Size
            view_act = next(a for a in mb.actions() if a.text().replace("&&", "&") == "View")
            mb.open_menu_for_action(view_act, animate=False)
            QtWidgets.QApplication.processEvents()
            view_ov = mb._overlay
            assert view_ov is not None
            sub_indices = [i for i, (a, _, _) in enumerate(view_ov._list._rows) if a.menu() is not None]
            self.assertGreaterEqual(len(sub_indices), 2)
            view_ov._list.set_hovered(sub_indices[0], animate=False, notify_submenu=True)
            view_ov._apply_pending_submenu()
            QtWidgets.QApplication.processEvents()
            sub1 = view_ov._submenu_overlay
            self.assertIsNotNone(sub1)
            assert sub1 is not None
            self.assertTrue(sub1.isVisible())
            self.assertGreaterEqual(sub1._card.height(), sub1._list.height())

            # Rapid switch to second submenu (previously orphaned sub2 when sub1 finished closing!)
            view_ov._list.set_hovered(sub_indices[1], animate=False, notify_submenu=True)
            view_ov._apply_pending_submenu()
            QtWidgets.QApplication.processEvents()
            sub2 = view_ov._submenu_overlay
            self.assertIsNotNone(sub2)
            assert sub2 is not None
            self.assertTrue(sub2.isVisible())

            # Closing menu must close BOTH parent overlay AND every submenu cleanly
            mb.close_open_menu(animate=False)
            QtWidgets.QApplication.processEvents()
            self.assertIsNone(mb._overlay)
            self.assertIsNone(mb._open_action)
            self.assertFalse(sub1.isVisible())
            self.assertFalse(sub2.isVisible())

            # Dialogs must NEVER be left dimmed by a stuck QGraphicsOpacityEffect
            from slider.qt_gui.dialogs import AboutDialog, ConfirmDialog

            dlg = ConfirmDialog(win, "Stop?", "Body", tokens=win._tokens, motion=win._motion)
            dlg.show()
            QtWidgets.QApplication.processEvents()
            lay = dlg.layout()
            assert lay is not None and lay.count() == 1
            inner_w = lay.itemAt(0).widget()
            assert inner_w is not None
            self.assertIsNone(inner_w.graphicsEffect())
            dlg.close()

            about = AboutDialog(win._tokens, win._motion, parent=win)
            about.show()
            QtWidgets.QApplication.processEvents()
            alay = about.layout()
            assert alay is not None and alay.count() == 1
            ainner = alay.itemAt(0).widget()
            assert ainner is not None
            self.assertIsNone(ainner.graphicsEffect())
            about.close()

            # SpinBox internal QLineEdit must be excluded from SmoothHoverFilter
            from PySide6 import QtCore

            spin = win.page_config.port_spin
            inner_edit = spin.lineEdit()
            assert inner_edit is not None
            win._hover_filter.eventFilter(inner_edit, QtCore.QEvent(QtCore.QEvent.Type.Enter))
            self.assertNotIn(id(inner_edit), win._hover_filter._overlays)

            # 3 distinct theme icons & tooltips for Dark Slate, Light, High Contrast
            from slider.qt_gui.window import _theme_icon_and_tip

            self.assertEqual(_theme_icon_and_tip("dark")[0], "moon")
            self.assertEqual(_theme_icon_and_tip("light")[0], "sun")
            self.assertEqual(_theme_icon_and_tip("high_contrast")[0], "contrast")

            # Dynamic conditional Settings rows show/hide cleanly based on parent toggles
            win.navigate_to("config")
            QtWidgets.QApplication.processEvents()
            cfg_page = win.page_config
            cfg_page.rehearsal_chk.setChecked(False)
            cfg_page._sync_dynamic_rows(animate=False)
            self.assertTrue(cfg_page._target_min_row.isHidden())
            cfg_page.rehearsal_chk.setChecked(True)
            cfg_page._sync_dynamic_rows(animate=False)
            self.assertFalse(cfg_page._target_min_row.isHidden())

            cfg_page.admin_mode_seg.set_current("first", emit=False)
            cfg_page._sync_dynamic_rows(animate=False)
            self.assertTrue(cfg_page._admin_pass_row.isHidden())
            self.assertFalse(cfg_page._transfer_pass_row.isHidden())
            cfg_page.admin_mode_seg.set_current("password", emit=False)
            cfg_page._sync_dynamic_rows(animate=False)
            self.assertFalse(cfg_page._admin_pass_row.isHidden())
            self.assertTrue(cfg_page._transfer_pass_row.isHidden())

            cfg_page.enable_mdns_chk.setChecked(False)
            cfg_page._sync_dynamic_rows(animate=False)
            self.assertTrue(cfg_page._mdns_name_row.isHidden())
            cfg_page.enable_mdns_chk.setChecked(True)
            cfg_page._sync_dynamic_rows(animate=False)
            self.assertFalse(cfg_page._mdns_name_row.isHidden())

            # Timed mute countdown rendered on Qt ClientCardWidget
            win.page_clients.refresh(
                {
                    "clients": [
                        {
                            "ip": "192.168.1.99",
                            "display_name": "Otter",
                            "role": "presenter",
                            "online": True,
                            "muted": True,
                            "mute_remaining_s": 90,
                        }
                    ]
                }
            )
            self.assertEqual(len(win.page_clients.client_cards), 1)
            self.assertIn("1m 30s", win.page_clients.client_cards[0]._muted_badge.text())

            # Inertial SmoothScrollFilter walks ancestor chain from child widget to QScrollArea
            found_area = win._scroll_filter._find_scroll_area(cfg_page.title_edit)
            self.assertIs(found_area, cfg_page.scroll_area)

            # Verify ToggleSwitch replacement (AnimatedCheckBox kept intact in widgets.py)
            from slider.qt_gui.widgets import AnimatedCheckBox, ToggleSwitch

            self.assertIsInstance(cfg_page.auto_start_chk, ToggleSwitch)
            self.assertIsInstance(cfg_page.tls_chk, ToggleSwitch)
            self.assertIsInstance(win.page_home.kick_chk, ToggleSwitch)
            self.assertTrue(issubclass(AnimatedCheckBox, QtWidgets.QCheckBox))
            self.assertFalse(hasattr(cfg_page, "save_status_badge"))

            # Switching Admin Auth -> Password with empty password shows inline hint, not error toast
            prev_admin_pw = self.srv.state.config.admin_password
            self.srv.state.config.admin_password = None
            try:
                toasts_before = len(win._toast._toasts)
                cfg_page.admin_pass_edit.setText("")
                cfg_page.admin_mode_seg.set_current("first", emit=False)
                cfg_page.admin_mode_seg.set_current("password", emit=True)
                QtWidgets.QApplication.processEvents()
                self.assertEqual(len(win._toast._toasts), toasts_before)
                self.assertFalse(cfg_page._admin_pass_hint.isHidden())
            finally:
                self.srv.state.config.admin_password = prev_admin_pw

            # Titled ToastManager splits title + body cleanly
            win.show_toast("Validation Error: Password must be at least 4 characters.", kind="err")
            self.assertGreater(len(win._toast._toasts), 0)
            toast_frame = win._toast._toasts[-1]
            labels = [lbl.text() for lbl in toast_frame.findChildren(QtWidgets.QLabel)]
            self.assertIn("Validation Error", labels)
            self.assertIn("Password must be at least 4 characters.", labels)

            # Ctrl+K closes CommandPaletteDialog cleanly
            from PySide6 import QtGui

            from slider.qt_gui.palette import CommandPaletteDialog, PaletteAction

            pal_dlg = CommandPaletteDialog(
                [PaletteAction("Test", "General", "", lambda: None)],
                motion=win._motion,
                parent=win,
            )
            pal_dlg.show()
            QtWidgets.QApplication.processEvents()
            ev_ctrl_k = QtGui.QKeyEvent(
                QtCore.QEvent.Type.KeyPress,
                QtCore.Qt.Key.Key_K,
                QtCore.Qt.KeyboardModifier.ControlModifier,
            )
            pal_dlg.keyPressEvent(ev_ctrl_k)
            self.assertEqual(pal_dlg.result(), QtWidgets.QDialog.DialogCode.Rejected)

            # Unified SmoothScrollFilter handles Wayland pixelDelta mouse wheel & phased touchpad inertia
            vbar = cfg_page.scroll_area.verticalScrollBar()
            vbar.setRange(0, 1000)
            vbar.setValue(0)
            wheel_ev = QtGui.QWheelEvent(
                QtCore.QPointF(10.0, 10.0),
                QtCore.QPointF(10.0, 10.0),
                QtCore.QPoint(0, -40),  # Wayland populates pixelDelta even on mouse wheels
                QtCore.QPoint(0, -120),
                QtCore.Qt.MouseButton.NoButton,
                QtCore.Qt.KeyboardModifier.NoModifier,
                QtCore.Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            consumed = win._scroll_filter.eventFilter(cfg_page.title_edit, wheel_ev)
            self.assertTrue(consumed)
            win._scroll_filter._tick()
            self.assertGreater(vbar.value(), 0)

            # auto_start_server preference round-trip
            from slider.qt_gui.theme import GuiPreferences

            p_off = GuiPreferences(auto_start_server=False).normalized()
            self.assertFalse(p_off.auto_start_server)
            self.assertTrue(GuiPreferences().auto_start_server)
        finally:
            win._force_quit = True
            win._poll_timer.stop()
            win._unsubscribe_event_bus()
            win._tray.hide()
            win.close()


if __name__ == "__main__":
    unittest.main()
