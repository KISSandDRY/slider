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


if __name__ == "__main__":
    unittest.main()
