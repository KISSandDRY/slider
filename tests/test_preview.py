"""Tests for live active-window preview capture and TTL caching."""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.preview import PreviewCache, capture_window_preview, encode_rgb24_bmp  # noqa: E402
from phone_slider.window_info import WindowInfo  # noqa: E402


class PreviewTests(unittest.TestCase):
    def test_encode_rgb24_bmp_header_and_size(self) -> None:
        raw = b"\x00\x00\xff" * 4  # 2x2 pixels, row stride = 6 -> padded to 8 bytes -> 16 bytes
        raw_padded = (b"\x00\x00\xff\x00\x00\xff\x00\x00") * 2
        bmp = encode_rgb24_bmp(2, 2, raw_padded)
        self.assertTrue(bmp.startswith(b"BM"))
        self.assertEqual(len(bmp), 54 + len(raw_padded))
        self.assertEqual(len(raw), 12)

    def test_capture_wayland_grim_uses_window_rect(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
            calls.append(cmd)
            return SimpleNamespace(returncode=0, stdout=b"\xff\xd8\xffJPEG", stderr=b"")

        win = WindowInfo(title="Slides", rect=(10, 20, 1280, 720))
        with patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-1"}, clear=False):
            res = capture_window_preview(
                win,
                platform="linux",
                which=lambda name: "/usr/bin/grim" if name == "grim" else None,
                run=fake_run,
            )
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res[1], "image/jpeg")
        self.assertIn("-g", calls[0])
        self.assertIn("10,20 1280x720", calls[0])

    def test_preview_cache_honors_ttl_and_disabled(self) -> None:
        count = 0

        def fake_cap(_win: WindowInfo) -> tuple[bytes, str]:
            nonlocal count
            count += 1
            return (b"frame", "image/jpeg")

        cache = PreviewCache(ttl_seconds=5.0, enabled=True, capturer=fake_cap)
        win = WindowInfo(title="Deck")
        f1 = cache.get_preview(win)
        f2 = cache.get_preview(win)
        self.assertIsNotNone(f1)
        self.assertIs(f1, f2)
        self.assertEqual(count, 1)

        disabled = PreviewCache(enabled=False, capturer=fake_cap)
        self.assertIsNone(disabled.get_preview(win))


if __name__ == "__main__":
    unittest.main()
