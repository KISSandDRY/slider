"""Tests for live active-window preview capture and TTL caching."""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.preview import (
    PreviewCache,
    capture_window_preview,
    compute_signatures_from_image,
    encode_rgb24_bmp,
    ncc_similarity,
)
from phone_slider.window_info import WindowInfo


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

    def test_preview_cache_captures_only_when_dirty_or_forced(self) -> None:
        count = 0

        def fake_cap(_win: WindowInfo) -> tuple[bytes, str]:
            nonlocal count
            count += 1
            return (f"frame-{count}".encode(), "image/jpeg")

        cache = PreviewCache(enabled=True, min_interval_seconds=0.0, capturer=fake_cap)
        win = WindowInfo(title="Deck")

        # Initial capture (dirty=True)
        f1, not_mod1 = cache.get_preview(win)
        self.assertFalse(not_mod1)
        assert f1 is not None
        self.assertEqual(f1.data, b"frame-1")
        self.assertEqual(count, 1)

        # Second request without invalidation returns cached frame (0 new captures)
        f2, not_mod2 = cache.get_preview(win)
        self.assertFalse(not_mod2)
        self.assertIs(f1, f2)
        self.assertEqual(count, 1)

        # Matching ETag returns 304 Not Modified sentinel
        f3, not_mod3 = cache.get_preview(win, if_none_match=f1.etag)
        self.assertIsNone(f3)
        self.assertTrue(not_mod3)
        self.assertEqual(count, 1)

        # After invalidate(), next request captures once
        new_ver = cache.invalidate()
        self.assertEqual(new_ver, 2)
        f4, not_mod4 = cache.get_preview(win, if_none_match=f1.etag)
        self.assertFalse(not_mod4)
        assert f4 is not None
        self.assertEqual(f4.data, b"frame-2")
        self.assertEqual(count, 2)

        cache.clear()
        disabled = PreviewCache(enabled=False, capturer=fake_cap)
        self.assertEqual(disabled.get_preview(win), (None, False))

    def test_bmp_visual_signature_and_ncc_match(self) -> None:
        def make_pattern_bmp(kind: str) -> bytes:
            w, h = 32, 18
            buf = bytearray(w * h * 3)
            for y in range(h):
                for x in range(w):
                    is_bar = (
                        (kind == "top" and y < 5)
                        or (kind == "bottom" and y >= h - 5)
                        or (kind == "right" and x >= w - 8)
                    )
                    val = 230 if is_bar else 20
                    idx = (y * w + x) * 3
                    buf[idx] = buf[idx + 1] = buf[idx + 2] = val
            return encode_rgb24_bmp(w, h, bytes(buf))

        top_sig = compute_signatures_from_image(make_pattern_bmp("top"), "image/bmp")
        bot_sig = compute_signatures_from_image(make_pattern_bmp("bottom"), "image/bmp")
        right_sig = compute_signatures_from_image(make_pattern_bmp("right"), "image/bmp")
        assert top_sig is not None and bot_sig is not None and right_sig is not None
        self.assertGreater(ncc_similarity(top_sig[0], top_sig[0]), 0.99)
        self.assertLess(ncc_similarity(top_sig[0], bot_sig[0]), 0.3)
        self.assertLess(ncc_similarity(top_sig[0], right_sig[0]), 0.3)

    def test_capture_x11_macos_and_pnm_decoder(self) -> None:
        from phone_slider.preview import decode_grayscale_grid

        with patch.dict("os.environ", {"DISPLAY": ":0", "WAYLAND_DISPLAY": ""}, clear=False):
            res = capture_window_preview(
                WindowInfo(title="Talk", wid=12345),
                platform="linux",
                which=lambda n: "/usr/bin/import" if n == "import" else None,
                run=lambda cmd, **_kw: SimpleNamespace(returncode=0, stdout=b"JPEGX", stderr=b""),
            )
        self.assertEqual(res, (b"JPEGX", "image/jpeg"))

        def fake_mac(cmd: list[str], **_kw: object) -> SimpleNamespace:
            Path(cmd[-1]).write_bytes(b"MJPG")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        res_mac = capture_window_preview(
            WindowInfo(title="Keynote"),
            platform="darwin",
            which=lambda n: "/usr/sbin/screencapture" if n == "screencapture" else None,
            run=fake_mac,
        )
        self.assertEqual(res_mac, (b"MJPG", "image/jpeg"))

        # Decode P5 PGM and P6 PPM grayscale cleanly
        pgm = b"P5\n2 2\n255\n\x10\x20\x30\x40"
        self.assertEqual(decode_grayscale_grid(pgm), (2, 2, b"\x10\x20\x30\x40"))
        ppm = b"P6\n1 1\n255\n\xff\x00\x00"
        decoded_ppm = decode_grayscale_grid(ppm)
        self.assertIsNotNone(decoded_ppm)
        assert decoded_ppm is not None
        self.assertEqual(decoded_ppm[:2], (1, 1))


if __name__ == "__main__":
    unittest.main()
