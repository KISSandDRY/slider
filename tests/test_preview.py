"""Tests for live active-window preview capture and TTL caching."""

from __future__ import annotations

from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider import preview as preview_mod
from phone_slider.preview import (
    PreviewCache,
    capture_window_preview,
    compute_signatures_from_image,
    decode_grayscale_grid,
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

    def test_store_if_changed_suppresses_static_and_detects_real_pixel_delta(self) -> None:
        def make_bmp(val: int, *, strip_bottom: bool = False) -> bytes:
            w, h = 32, 18
            buf = bytearray(w * h * 3)
            for y in range(h):
                for x in range(w):
                    px = val if (not strip_bottom or y >= h - 6) else 25
                    idx = (y * w + x) * 3
                    buf[idx] = buf[idx + 1] = buf[idx + 2] = px
            return encode_rgb24_bmp(w, h, bytes(buf))

        current = [make_bmp(210)]

        def fake_cap(_win: WindowInfo) -> tuple[bytes, str]:
            return (current[0], "image/bmp")

        cache = PreviewCache(enabled=True, min_interval_seconds=0.0, capturer=fake_cap)
        win = WindowInfo(title="Deck — LibreOffice Impress", icon_key="impress")

        f1, ch1, g1 = cache.store_if_changed(win, prev_grid=None)
        self.assertTrue(ch1)
        assert f1 is not None and g1 is not None
        self.assertEqual(f1.version, 2)

        # Identical capture must not bump version or emit change
        f2, ch2, g2 = cache.store_if_changed(win, prev_grid=g1)
        self.assertFalse(ch2)
        self.assertEqual(cache.version, 2)
        assert f2 is not None
        self.assertIs(f2, f1)

        # Tiny noise within threshold is ignored; real visual delta bumps version
        current[0] = make_bmp(211)
        _f3, ch3, g3 = cache.store_if_changed(win, prev_grid=g2)
        self.assertFalse(ch3)
        self.assertEqual(cache.version, 2)

        current[0] = make_bmp(210, strip_bottom=True)
        f4, ch4, _g4 = cache.store_if_changed(win, prev_grid=g3)
        self.assertTrue(ch4)
        assert f4 is not None
        self.assertEqual(f4.version, 3)

    def test_bmp_pnm_validation_and_external_decoder_fallbacks(self) -> None:
        # Reject compressed or corrupted-offset BMP headers safely.
        bad_bmp = bytearray(encode_rgb24_bmp(2, 2, b"\x10\x20\x30" * 6))
        struct.pack_into("<I", bad_bmp, 30, 1)  # BI_RLE8
        self.assertIsNone(decode_grayscale_grid(bytes(bad_bmp), "image/bmp"))

        bad_off = bytearray(encode_rgb24_bmp(2, 2, b"\x10\x20\x30" * 6))
        struct.pack_into("<I", bad_off, 10, 12)  # bfOffBits < 54
        self.assertIsNone(decode_grayscale_grid(bytes(bad_off), "image/bmp"))

        # Top-down 32-bit BGRA BMP (negative height) decodes cleanly.
        top_down = bytearray(54 + 2 * 1 * 4)
        top_down[0:2] = b"BM"
        struct.pack_into("<I", top_down, 10, 54)
        struct.pack_into("<IiiHHII", top_down, 14, 40, 2, -1, 1, 32, 0, 8)
        top_down[54:62] = b"\x00\xff\x00\xff\xff\x00\x00\xff"
        decoded_32 = decode_grayscale_grid(bytes(top_down), "image/bmp")
        self.assertIsNotNone(decoded_32)
        assert decoded_32 is not None
        self.assertEqual(decoded_32[:2], (2, 1))

        # PNM comments + invalid maxval + external djpeg fallback.
        pnm_comment = b"P5\n# header comment\n2 1\n255\n\x40\x80"
        self.assertEqual(decode_grayscale_grid(pnm_comment), (2, 1, b"\x40\x80"))
        self.assertIsNone(decode_grayscale_grid(b"P5\n2 2\n999\n\x00\x00\x00\x00"))

        decoded_ext = decode_grayscale_grid(
            b"\xff\xd8\xffJPEG",
            "image/jpeg",
            which=lambda n: f"/usr/bin/{n}" if n == "djpeg" else None,
            run=lambda cmd, **_kw: SimpleNamespace(
                returncode=0, stdout=b"P5\n1 1\n255\n\x7f", stderr=b""
            ),
        )
        self.assertEqual(decoded_ext, (1, 1, b"\x7f"))

    def test_preview_cache_throttling_and_force_refresh(self) -> None:
        calls = 0

        def fake_cap(_win: WindowInfo) -> tuple[bytes, str]:
            nonlocal calls
            calls += 1
            return f"f-{calls}".encode(), "image/jpeg"

        cache = PreviewCache(enabled=True, min_interval_seconds=60.0, capturer=fake_cap)
        win = WindowInfo(title="Slides")
        f1, _ = cache.get_preview(win)
        assert f1 is not None
        cache.invalidate()
        # Within min_interval_seconds -> returns stale cached frame without re-capturing.
        f2, _ = cache.get_preview(win, force=False)
        self.assertIs(f2, f1)
        self.assertEqual(calls, 1)
        # force=True bypasses rate limit.
        f3, _ = cache.get_preview(win, force=True)
        assert f3 is not None
        self.assertEqual(f3.data, b"f-2")
        self.assertEqual(calls, 2)

    def test_pillow_fast_path_decodes_jpeg_and_encodes_dib_with_bmp_fallback(self) -> None:
        class _FakeImg:
            def __enter__(self) -> _FakeImg:
                return self

            def __exit__(self, *_args: object) -> bool:
                return False

            def convert(self, mode: str) -> _FakeImg:
                assert mode == "L"
                return self

            def resize(self, size: tuple[int, int], _resample: object) -> _FakeImg:
                assert size == (48, 36)
                return self

            def tobytes(self) -> bytes:
                return b"\x55" * (48 * 36)

            def save(self, buf: object, format: str = "JPEG", quality: int = 68) -> None:
                assert format == "JPEG"
                assert quality > 0
                buf.write(b"\xff\xd8\xffFAKEJPG")  # type: ignore[attr-defined]

        fake_pil = SimpleNamespace(
            Resampling=SimpleNamespace(BILINEAR=2),
            open=lambda _bio: _FakeImg(),
            frombytes=lambda *_args: _FakeImg(),
        )
        with patch.object(preview_mod, "_load_pil_image", return_value=fake_pil):
            decoded = decode_grayscale_grid(b"\xff\xd8\xffJPEG", "image/jpeg")
            self.assertEqual(decoded, (48, 36, b"\x55" * (48 * 36)))

            raw_bgr = b"\x10\x20\x30\x10\x20\x30\x00\x00" * 2
            encoded, mime = preview_mod._encode_windows_dib_preview(2, 2, raw_bgr)
            self.assertEqual(mime, "image/jpeg")
            self.assertTrue(encoded.startswith(b"\xff\xd8\xff"))

        with patch.object(preview_mod, "_load_pil_image", return_value=None):
            raw_bgr = b"\x10\x20\x30\x10\x20\x30\x00\x00" * 2
            bmp_bytes, bmp_mime = preview_mod._encode_windows_dib_preview(2, 2, raw_bgr)
            self.assertEqual(bmp_mime, "image/bmp")
            self.assertTrue(bmp_bytes.startswith(b"BM"))


if __name__ == "__main__":
    unittest.main()
