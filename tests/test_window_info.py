"""Tests for cross-platform active window inspection and slide-title parsing."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.window_info import (
    WindowInspector,
    infer_icon_key,
    parse_hyprctl_activewindow,
    parse_slide_numbers_from_title,
    parse_sway_tree_focused,
    parse_xprop_wm_class,
)


class WindowInfoTests(unittest.TestCase):
    def test_parse_slide_numbers_from_title(self) -> None:
        self.assertEqual(parse_slide_numbers_from_title("Talk.pdf (4 / 24)"), (4, 24))
        self.assertEqual(parse_slide_numbers_from_title("Slides - Slide 7 of 15"), (7, 15))
        self.assertEqual(parse_slide_numbers_from_title("Page 2 of 10 - Okular"), (2, 10))
        self.assertEqual(parse_slide_numbers_from_title("14:49 Notes 2026-12-15"), (None, None))

    def test_infer_icon_key(self) -> None:
        self.assertEqual(infer_icon_key("libreoffice-impress", "Demo.odp"), "impress")
        self.assertEqual(infer_icon_key("POWERPNT.EXE", "Q4 Deck"), "powerpoint")
        self.assertEqual(infer_icon_key("org.pwmt.zathura", "slides.pdf"), "pdf")
        self.assertEqual(infer_icon_key("chromium", "Project Presentation - Google Slides"), "slides")
        self.assertEqual(infer_icon_key("footclient", "foot"), "terminal")

    def test_parse_sway_hyprland_and_xprop(self) -> None:
        tree = json.dumps(
            {
                "nodes": [
                    {
                        "name": "root",
                        "focused": False,
                        "nodes": [
                            {
                                "name": "Architecture.pdf (3 / 12)",
                                "app_id": "org.kde.okular",
                                "focused": True,
                            }
                        ],
                    }
                ]
            }
        )
        sway_win = parse_sway_tree_focused(tree)
        self.assertIsNotNone(sway_win)
        assert sway_win is not None
        self.assertEqual(sway_win.app_id, "org.kde.okular")
        self.assertEqual(sway_win.icon_key, "pdf")
        self.assertEqual((sway_win.parsed_slide, sway_win.parsed_total), (3, 12))

        hypr_win = parse_hyprctl_activewindow('{"title": "Keynote Deck", "class": "Keynote"}')
        self.assertIsNotNone(hypr_win)
        assert hypr_win is not None
        self.assertEqual(hypr_win.icon_key, "keynote")

        self.assertEqual(
            parse_xprop_wm_class('WM_CLASS(STRING) = "soffice", "libreoffice-impress"'),
            "libreoffice-impress",
        )

    def test_macos_inspector_parses_osascript_output(self) -> None:
        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(returncode=0, stdout="Keynote\nQuarterly Review (5/18)\n", stderr="")

        inspector = WindowInspector(
            platform="darwin",
            which=lambda name: "/usr/bin/osascript" if name == "osascript" else None,
            run=fake_run,
        )
        win = inspector.get_active_window()
        self.assertEqual(win.source, "macos")
        self.assertEqual(win.app_id, "Keynote")
        self.assertEqual(win.icon_key, "keynote")
        self.assertEqual((win.parsed_slide, win.parsed_total), (5, 18))

    def test_linux_inspector_sway_hypr_x11_and_kde_sources(self) -> None:
        from unittest.mock import patch

        with patch.dict("os.environ", {"SWAYSOCK": "/tmp/sway.sock"}, clear=False):
            insp = WindowInspector(
                cache_ttl=0.0,
                platform="linux",
                which=lambda n: f"/usr/bin/{n}" if n == "swaymsg" else None,
                run=lambda cmd, **_kw: SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps(
                        {"focused": True, "name": "Deck (2/8)", "app_id": "libreoffice-impress"}
                    ),
                    stderr="",
                ),
            )
            self.assertEqual(insp.detect_source_name(), "sway (swaymsg)")
            win = insp.get_active_window()
            self.assertEqual(win.icon_key, "impress")
            self.assertEqual((win.parsed_slide, win.parsed_total), (2, 8))

        with patch.dict(
            "os.environ",
            {"DISPLAY": ":0", "SWAYSOCK": "", "HYPRLAND_INSTANCE_SIGNATURE": ""},
            clear=False,
        ):

            def fake_x11(cmd: list[str], **_kw: object) -> SimpleNamespace:
                if "getactivewindow" in cmd:
                    return SimpleNamespace(returncode=0, stdout="12345\n", stderr="")
                if "getwindowname" in cmd:
                    return SimpleNamespace(returncode=0, stdout="Talk.pdf (1/5)\n", stderr="")
                if "getwindowpid" in cmd:
                    return SimpleNamespace(returncode=0, stdout="999\n", stderr="")
                return SimpleNamespace(
                    returncode=0, stdout='WM_CLASS(STRING) = "okular", "okular"', stderr=""
                )

            insp_x = WindowInspector(
                cache_ttl=0.0,
                platform="linux",
                which=lambda n: f"/usr/bin/{n}" if n in ("xdotool", "xprop") else None,
                run=fake_x11,
            )
            self.assertEqual(insp_x.detect_source_name(), "x11 (xdotool)")
            win_x = insp_x.get_active_window()
            self.assertEqual(win_x.icon_key, "pdf")
            self.assertEqual((win_x.parsed_slide, win_x.parsed_total), (1, 5))
            self.assertEqual((win_x.wid, win_x.pid), (12345, 999))

    def test_x11_and_kde_reject_malformed_or_flag_window_ids(self) -> None:
        from unittest.mock import patch

        called: list[list[str]] = []

        def bad_x11(cmd: list[str], **_kw: object) -> SimpleNamespace:
            called.append(cmd)
            if "getactivewindow" in cmd:
                return SimpleNamespace(returncode=0, stdout="--help\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="should-not-run", stderr="")

        with patch.dict(
            "os.environ",
            {"DISPLAY": ":0", "SWAYSOCK": "", "HYPRLAND_INSTANCE_SIGNATURE": ""},
            clear=False,
        ):
            insp = WindowInspector(
                cache_ttl=0.0,
                platform="linux",
                which=lambda n: f"/usr/bin/{n}" if n in ("xdotool", "xprop") else None,
                run=bad_x11,
            )
            win = insp.get_active_window()
        self.assertEqual(win.source, "unavailable")
        self.assertEqual(len(called), 1)

        def fake_kde(cmd: list[str], **_kw: object) -> SimpleNamespace:
            if "getactivewindow" in cmd:
                return SimpleNamespace(returncode=0, stdout="{abc-123}\n", stderr="")
            if "getwindowname" in cmd:
                return SimpleNamespace(returncode=0, stdout="Deck.odp - Slide 4 of 10\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="libreoffice-impress\n", stderr="")

        with patch.dict(
            "os.environ",
            {"DISPLAY": "", "SWAYSOCK": "", "HYPRLAND_INSTANCE_SIGNATURE": ""},
            clear=False,
        ):
            insp_kde = WindowInspector(
                cache_ttl=0.0,
                platform="linux",
                which=lambda n: f"/usr/bin/{n}" if n == "kdotool" else None,
                run=fake_kde,
            )
            self.assertEqual(insp_kde.detect_source_name(), "kde (kdotool)")
            win_kde = insp_kde.get_active_window()
        self.assertEqual((win_kde.source, win_kde.icon_key), ("kde", "impress"))
        self.assertEqual((win_kde.parsed_slide, win_kde.parsed_total), (4, 10))

    def test_parsers_and_detect_source_edge_cases(self) -> None:
        self.assertIsNone(parse_sway_tree_focused("not-json"))
        self.assertIsNone(parse_hyprctl_activewindow("not-json"))
        self.assertIsNone(parse_hyprctl_activewindow("{}"))
        hypr = parse_hyprctl_activewindow(
            json.dumps(
                {
                    "title": "Deck.pptx",
                    "class": "libreoffice-impress",
                    "pid": 42,
                    "at": [10, 20],
                    "size": [1280, 720],
                }
            )
        )
        assert hypr is not None
        self.assertEqual((hypr.pid, hypr.rect), (42, (10, 20, 1280, 720)))

        self.assertEqual(
            WindowInspector(platform="win32").detect_source_name(),
            "win32 (GetForegroundWindow)",
        )
        self.assertEqual(
            WindowInspector(platform="darwin", which=lambda _n: None).detect_source_name(),
            "unavailable",
        )
        self.assertEqual(
            WindowInspector(platform="freebsd", which=lambda _n: None).detect_source_name(),
            "unavailable",
        )


if __name__ == "__main__":
    unittest.main()
