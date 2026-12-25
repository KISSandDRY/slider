"""Phase 5 & Phase 6 tests: scoped reports (MD/JSON/CSV), Qt GUI redesign & helpers, TUI report export, and vector media icons."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _server_helpers import start_http_server, stop_http_server
from slider.backends.mock import MockBackend
from slider.client_info import ClientResolver
from slider.config import MODES, RemoteConfig
from slider.gui_qt import (
    build_config_from_gui_options,
    build_gui_health_badges,
    build_sanitized_debug_summary,
    run_server_with_qt_gui,
)
from slider.preview import PreviewCache
from slider.reports import (
    build_session_report,
    export_report_csv,
    export_report_json,
    export_report_markdown,
)
from slider.server import create_server
from slider.tui import SliderTUI
from slider.tui_source import DirectStateSource
from slider.tui_views import build_session_info_lines


class Phase5ReportsAndIconsTests(unittest.TestCase):
    def _sample_report(self, *, redact_pii: bool = True) -> dict[str, object]:
        return build_session_report(
            qa_snapshot={
                "enabled": True,
                "open_count": 1,
                "pending_count": 0,
                "starred_count": 1,
                "items": [
                    {
                        "id": "q1",
                        "status": "approved",
                        "starred": True,
                        "answered": False,
                        "upvotes": 5,
                        "author": "Alice",
                        "text": "How fast is PSF2 from 192.168.1.44?",
                        "tags": ["perf"],
                        "slide_num": 3,
                        "client_id": "192.168.1.44",
                    }
                ],
            },
            rehearsal_snapshot={
                "enabled": True,
                "elapsed_s": 95.0,
                "target_minutes": 10.0,
                "overtime_s": 0.0,
                "pace_status": "on_track",
                "visited_slides": 2,
                "avg_seconds_per_slide": 47.5,
                "slides": [
                    {"slide": 1, "title": "Intro", "seconds": 35.0, "visits": 1, "share_pct": 36.8},
                    {"slide": 2, "title": "Benchmarks", "seconds": 60.0, "visits": 1, "share_pct": 63.2},
                ],
            },
            clients=[
                {
                    "display_name": "Swift-Fox",
                    "role": "presenter",
                    "device": "Android",
                    "ip": "192.168.1.44",
                    "mac": "3c:22:fb:01:02:03",
                    "vendor": "Apple",
                    "requests": 12,
                    "paint_strokes": 1,
                }
            ],
            moderation_events=[
                {
                    "ts": "2026-12-25T10:00:00+00:00",
                    "action": "muted",
                    "actor_ip": "192.168.1.2",
                    "target_ip": "192.168.1.44",
                    "target_name": "Swift-Fox",
                    "detail": "2m cooldown",
                }
            ],
            redact_pii=redact_pii,
            session_meta={"title": "Keynote", "mode": "presentation", "deck": "talk.pptx"},
        )

    def test_scoped_reports_preserve_contents_across_md_json_and_csv(self) -> None:
        report = self._sample_report(redact_pii=True)

        # Q&A scope across MD, JSON, CSV
        qa_md = export_report_markdown(report, scope="qa")
        self.assertIn("## Live Audience Q&A", qa_md)
        self.assertNotIn("## Rehearsal Pacing Summary", qa_md)
        self.assertNotIn("## Moderation Log", qa_md)
        self.assertIn("[redacted-ip]", qa_md)
        self.assertNotIn("192.168.1.44", qa_md)

        qa_json = json.loads(export_report_json(report, scope="qa"))
        self.assertEqual(qa_json["scope"], "qa")
        self.assertIn("qa", qa_json)
        self.assertNotIn("rehearsal", qa_json)
        self.assertNotIn("moderation", qa_json)

        qa_csv = export_report_csv(report, scope="qa")
        self.assertIn("Alice", qa_csv)
        self.assertNotIn("192.168.1.44", qa_csv)

        # Rehearsal scope across MD, JSON, CSV
        reh_md = export_report_markdown(report, scope="rehearsal")
        self.assertIn("## Rehearsal Pacing Summary", reh_md)
        self.assertIn("Benchmarks", reh_md)
        self.assertNotIn("## Live Audience Q&A", reh_md)

        reh_json = json.loads(export_report_json(report, scope="rehearsal"))
        self.assertEqual(reh_json["scope"], "rehearsal")
        self.assertIn("rehearsal", reh_json)
        self.assertNotIn("qa", reh_json)

        reh_csv = export_report_csv(report, scope="rehearsal")
        self.assertIn("Benchmarks", reh_csv)

        # Moderation scope across MD, JSON, CSV
        mod_md = export_report_markdown(report, scope="moderation")
        self.assertIn("## Moderation Log", mod_md)
        self.assertIn("2m cooldown", mod_md)
        self.assertNotIn("## Rehearsal Pacing Summary", mod_md)

        mod_json = json.loads(export_report_json(report, scope="moderation"))
        self.assertEqual(mod_json["scope"], "moderation")
        self.assertIn("moderation", mod_json)
        self.assertEqual(mod_json["moderation"]["total"], 1)

        mod_csv = export_report_csv(report, scope="moderation")
        self.assertIn("muted", mod_csv)
        self.assertIn("2m cooldown", mod_csv)

        # Invalid scope rejected cleanly
        with self.assertRaises(ValueError):
            export_report_markdown(report, scope="invalid_scope")

    def test_config_media_actions_use_vector_icon_keys_not_os_emojis(self) -> None:
        forbidden = {"🔉", "🔇", "🔊"}
        for mode_name in ("media", "remote"):
            actions = {a.id: a for a in MODES[mode_name].actions}
            self.assertEqual(actions["vol_down"].icon, "vol_down")
            self.assertEqual(actions["vol_up"].icon, "vol_up")
            if "mute" in actions:
                self.assertEqual(actions["mute"].icon, "mute")
            for act in actions.values():
                self.assertNotIn(act.icon, forbidden)


class Phase5QtGuiAndTuiTests(unittest.TestCase):
    def _make_server(self, *, join_pin: str | None = "4321") -> tuple[object, object]:
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="secret-tok-phase5",
            mode="presentation",
            lock_ip=True,
            admin_mode="password",
            admin_password="super-secret-password",
            join_pin=join_pin,
            enable_overlay=False,
        )
        srv = create_server(
            cfg,
            MockBackend(),
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=False),
        )
        thread = start_http_server(srv)
        return srv, thread

    def test_gui_health_badges_and_sanitized_debug_summary_redact_secrets(self) -> None:
        srv, thread = self._make_server(join_pin="7890")
        try:
            badges = build_gui_health_badges(srv)  # type: ignore[arg-type]
            ids = {b["id"] for b in badges}
            self.assertEqual(ids, {"backend", "tls", "access"})
            for b in badges:
                self.assertTrue(b["label"])
                self.assertTrue(b["tooltip"])

            summary_raw = build_sanitized_debug_summary(srv)  # type: ignore[arg-type]
            parsed = json.loads(summary_raw)
            self.assertEqual(parsed["mode"], "presentation")
            self.assertEqual(parsed["backend"], "mock")
            self.assertIn("protocol_version", parsed)
            self.assertIn("health_badges", parsed)
            # Zero secret leakage (token, admin password, PIN must NEVER appear)
            self.assertNotIn("secret-tok-phase5", summary_raw)
            self.assertNotIn("super-secret-password", summary_raw)
            self.assertNotIn("7890", summary_raw)
        finally:
            stop_http_server(srv, thread)  # type: ignore[arg-type]

    def test_build_config_from_gui_options_defaults_and_plain_english_validation(self) -> None:
        cfg = build_config_from_gui_options(
            mode="remote",
            port=42000,
            lock_ip=False,
            join_policy="viewer",
            join_pin="123456",
            admin_mode="password",
            admin_password="my-pass",
            ephemeral=True,
            retention_minutes=15.0,
        )
        self.assertEqual(cfg.mode, "remote")
        self.assertEqual(cfg.port, 42000)
        self.assertFalse(cfg.lock_ip)
        self.assertEqual(cfg.join_policy, "viewer")
        self.assertEqual(cfg.join_pin, "123456")
        self.assertEqual(cfg.admin_mode, "password")
        self.assertTrue(cfg.ephemeral)

        with self.assertRaisesRegex(ValueError, "Unknown mode"):
            build_config_from_gui_options(mode="bogus")
        with self.assertRaisesRegex(ValueError, "1024 and 65535"):
            build_config_from_gui_options(port=80)
        with self.assertRaisesRegex(ValueError, "4 to 8 digits"):
            build_config_from_gui_options(join_pin="abc")
        with self.assertRaisesRegex(ValueError, "at least 4 characters"):
            build_config_from_gui_options(admin_mode="password", admin_password="12")
        with self.assertRaisesRegex(ValueError, "negative"):
            build_config_from_gui_options(retention_minutes=-5.0)

    def test_mocked_qt_gui_mounts_all_six_tabs_and_runs_cleanly(self) -> None:
        srv, thread = self._make_server(join_pin=None)
        try:
            fake_core = MagicMock()
            fake_gui = MagicMock()
            fake_widgets = MagicMock()

            class _FakeMainWindow:
                def __init__(self) -> None:
                    self._visible = True

                def setWindowTitle(self, _t: str) -> None:
                    pass

                def resize(self, _w: int, _h: int) -> None:
                    pass

                def setCentralWidget(self, _w: object) -> None:
                    pass

                def show(self) -> None:
                    self._visible = True

                def hide(self) -> None:
                    self._visible = False

                def isVisible(self) -> bool:
                    return self._visible

            added_tabs: list[str] = []

            class _FakeTabWidget:
                def setDocumentMode(self, _v: bool) -> None:
                    pass

                def addTab(self, _widget: object, label: str) -> None:
                    added_tabs.append(label)

            fake_widgets.QMainWindow = _FakeMainWindow
            fake_widgets.QTabWidget.return_value = _FakeTabWidget()
            fake_widgets.QApplication.instance.return_value = MagicMock()
            fake_widgets.QSystemTrayIcon.isSystemTrayAvailable.return_value = True

            with patch("slider.gui_qt._load_pyside6", return_value=(fake_core, fake_gui, fake_widgets)):
                ok = run_server_with_qt_gui(
                    srv,  # type: ignore[arg-type]
                    remote_url=f"http://127.0.0.1:{srv.server_address[1]}/secret-tok-phase5/",  # type: ignore[attr-defined]
                )
            self.assertTrue(ok)
            self.assertEqual(
                added_tabs,
                ["Session & QR", "Room & Tools", "Clients", "Q&A & Reports", "Logs", "Dev Mode"],
            )
        finally:
            stop_http_server(srv, thread)  # type: ignore[arg-type]

    def test_tui_export_command_and_dynamic_reports_summary_line(self) -> None:
        srv, thread = self._make_server(join_pin=None)
        try:
            port = srv.server_address[1]  # type: ignore[attr-defined]
            url = f"http://127.0.0.1:{port}/secret-tok-phase5/"
            src = DirectStateSource(srv, remote_url=url)  # type: ignore[arg-type]
            tui = SliderTUI(src)

            # Initially empty -> no Reports line shown in Info view
            empty_lines = build_session_info_lines(src, src.get_snapshot(), unicode_box=True)
            self.assertFalse(any("Reports:" in line for line in empty_lines))

            # Add Q&A question + moderation event -> Reports summary appears
            srv.state.set_qa_enabled(True)  # type: ignore[attr-defined]
            srv.state.submit_qa_question("Will slides be shared?", client_id="192.168.1.9", author="Bob")  # type: ignore[attr-defined]
            srv.state.set_client_muted("192.168.1.9", True)  # type: ignore[attr-defined]

            populated_lines = build_session_info_lines(src, src.get_snapshot(), unicode_box=True)
            self.assertTrue(
                any("Reports:" in line and "1 Q&A" in line and "mod" in line for line in populated_lines)
            )

            # :export writes valid scoped reports to disk
            with tempfile.TemporaryDirectory() as tmp:
                out_md = Path(tmp) / "qa-report.md"
                msg_md = tui.execute_command(f"export md qa {out_md}")
                self.assertIn("Exported qa report (md)", msg_md)
                md_text = out_md.read_text(encoding="utf-8")
                self.assertIn("Will slides be shared?", md_text)
                self.assertNotIn("192.168.1.9", md_text)

                out_json = Path(tmp) / "mod-report.json"
                msg_json = tui.execute_command(f"report json moderation {out_json} --no-redact")
                self.assertIn("Exported moderation report (json)", msg_json)
                parsed = json.loads(out_json.read_text(encoding="utf-8"))
                self.assertEqual(parsed["scope"], "moderation")
                self.assertGreaterEqual(parsed["moderation"]["total"], 1)
        finally:
            stop_http_server(srv, thread)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
