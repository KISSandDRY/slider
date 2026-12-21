"""Cross-platform live active-window slide preview capture with short TTL cache."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import functools
import io
import logging
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from .window_info import WindowInfo, _enable_windows_dpi_awareness

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PreviewFrame:
    """Captured preview image bytes, MIME content type, and cache version."""

    data: bytes
    content_type: str
    captured_at: float
    version: int = 1

    @property
    def etag(self) -> str:
        return f'"{self.version}"'


@dataclass(frozen=True, slots=True)
class CaptureSignatures:
    """Normalized visual signatures across full, letterbox-center, editor, and presenter views."""

    full: tuple[float, ...]
    center: tuple[float, ...]
    edit_wide: tuple[float, ...]
    edit_sidebar: tuple[float, ...]
    presenter_left: tuple[float, ...]
    raw_grid: tuple[float, ...]


def encode_rgb24_bmp(width: int, height: int, bottom_up_bgr: bytes) -> bytes:
    """Wrap raw 24-bit bottom-up BGR pixel data into an uncompressed BMP image."""
    row_stride = (width * 3 + 3) & ~3
    pixel_size = row_stride * height
    file_size = 54 + pixel_size
    file_header = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, 54)
    info_header = struct.pack(
        "<IiiHHIIiiII",
        40,
        width,
        height,
        1,
        24,
        0,
        pixel_size,
        0,
        0,
        0,
        0,
    )
    return file_header + info_header + bottom_up_bgr


def _configure_win32_gdi_apis(user32: Any, gdi32: Any) -> None:
    """Bind explicit Win32 ctypes argtypes/restype to prevent 64-bit HDC/HBITMAP truncation."""
    import ctypes
    from ctypes import wintypes

    user32.GetForegroundWindow.argtypes = ()
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetDC.argtypes = (wintypes.HWND,)
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
    user32.ReleaseDC.restype = ctypes.c_int

    gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateDIBSection.argtypes = (
        wintypes.HDC,
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    )
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SetStretchBltMode.argtypes = (wintypes.HDC, ctypes.c_int)
    gdi32.SetStretchBltMode.restype = ctypes.c_int
    gdi32.StretchBlt.argtypes = (
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    )
    gdi32.StretchBlt.restype = wintypes.BOOL
    gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = (wintypes.HDC,)
    gdi32.DeleteDC.restype = wintypes.BOOL


def _capture_windows_foreground_raw(
    window: WindowInfo,
    *,
    max_width: int = 960,
    platform: str | None = None,
    user32: Any | None = None,
    gdi32: Any | None = None,
) -> tuple[int, int, bytes] | None:
    plat = platform if platform is not None else sys.platform
    if plat != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        if user32 is None:
            if sys.platform != "win32":
                return None
            user32 = ctypes.WinDLL("user32", use_last_error=False)
        if gdi32 is None:
            if sys.platform != "win32":
                return None
            gdi32 = ctypes.WinDLL("gdi32", use_last_error=False)
        _enable_windows_dpi_awareness(user32)
        _configure_win32_gdi_apis(user32, gdi32)

        hwnd = window.wid or user32.GetForegroundWindow()
        if not hwnd:
            return None
        wrect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
            return None

        src_w = int(wrect.right - wrect.left)
        src_h = int(wrect.bottom - wrect.top)
        if src_w <= 10 or src_h <= 10:
            return None

        scale = min(1.0, max_width / float(src_w))
        dst_w = max(1, int(src_w * scale))
        dst_h = max(1, int(src_h * scale))

        screen_dc = user32.GetDC(0)
        if not screen_dc:
            return None
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            user32.ReleaseDC(0, screen_dc)
            return None

        class _BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.c_uint32),
                ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32),
                ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16),
                ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32),
            ]

        bmi = _BITMAPINFOHEADER(
            biSize=ctypes.sizeof(_BITMAPINFOHEADER),
            biWidth=dst_w,
            biHeight=dst_h,
            biPlanes=1,
            biBitCount=24,
            biCompression=0,
        )
        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if not hbmp:
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(0, screen_dc)
            return None

        old_obj = gdi32.SelectObject(mem_dc, hbmp)
        try:
            gdi32.SetStretchBltMode(mem_dc, 4)  # HALFTONE
            ok = gdi32.StretchBlt(
                mem_dc,
                0,
                0,
                dst_w,
                dst_h,
                screen_dc,
                int(wrect.left),
                int(wrect.top),
                src_w,
                src_h,
                0x00CC0020,  # SRCCOPY
            )
            if not ok:
                return None
            row_stride = (dst_w * 3 + 3) & ~3
            raw = ctypes.string_at(bits_ptr, row_stride * dst_h)
            return dst_w, dst_h, raw
        finally:
            gdi32.SelectObject(mem_dc, old_obj)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(0, screen_dc)
    except Exception:
        return None


@functools.lru_cache(maxsize=1)
def _load_pil_image() -> Any | None:
    """Return ``PIL.Image`` module when optional Pillow is installed, else ``None``."""
    try:
        from PIL import Image
    except ImportError:
        return None
    return Image


@functools.lru_cache(maxsize=1)
def _resolve_default_capture_bins() -> tuple[str | None, str | None, str | None]:
    """Cache desktop screenshot CLI paths once to avoid per-frame PATH scans."""
    return (shutil.which("grim"), shutil.which("import"), shutil.which("screencapture"))


def _encode_windows_dib_preview(width: int, height: int, bottom_up_bgr: bytes) -> tuple[bytes, str]:
    """Encode bottom-up 24-bit BGR DIB pixels as compact JPEG (via Pillow) or BMP."""
    pil_image = _load_pil_image()
    if pil_image is not None:
        try:
            row_stride = (width * 3 + 3) & ~3
            img = pil_image.frombytes(
                "RGB", (width, height), bottom_up_bgr, "raw", "BGR", row_stride, -1
            )
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
            jpg = buf.getvalue()
            if jpg:
                return jpg, "image/jpeg"
        except Exception:
            pass
    return encode_rgb24_bmp(width, height, bottom_up_bgr), "image/bmp"


def _capture_windows_foreground_bmp(
    window: WindowInfo,
    *,
    max_width: int = 480,
    platform: str | None = None,
    user32: Any | None = None,
    gdi32: Any | None = None,
) -> bytes | None:
    raw = _capture_windows_foreground_raw(
        window, max_width=max_width, platform=platform, user32=user32, gdi32=gdi32
    )
    if raw is None:
        return None
    return encode_rgb24_bmp(*raw)


def capture_window_preview(
    window: WindowInfo,
    *,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> tuple[bytes, str] | None:
    """Capture a scaled screenshot of the active presentation window in memory."""
    plat = platform if platform is not None else sys.platform

    if plat == "win32":
        target_w = 960 if _load_pil_image() is not None else 640
        raw_win = _capture_windows_foreground_raw(window, max_width=target_w, platform=plat)
        return _encode_windows_dib_preview(*raw_win) if raw_win is not None else None

    if which is shutil.which:
        grim, im_import, screencap = _resolve_default_capture_bins()
    else:
        grim = which("grim")
        im_import = which("import")
        screencap = which("screencapture")

    if plat == "darwin":
        if not screencap:
            return None
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
            tmp_path = Path(tmp.name)
        try:
            cmd = [screencap, "-x", "-t", "jpg", str(tmp_path)]
            res = run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=2.5, check=False)
            if res.returncode == 0 and tmp_path.is_file():
                data = tmp_path.read_bytes()
                if data:
                    return data, "image/jpeg"
        except (OSError, subprocess.SubprocessError):
            return None
        finally:
            tmp_path.unlink(missing_ok=True)
        return None

    if plat.startswith("linux"):
        if grim and os.environ.get("WAYLAND_DISPLAY"):
            cmd = [grim, "-s", "0.65", "-t", "jpeg", "-q", "80"]
            if window.rect is not None:
                x, y, w, h = window.rect
                if w > 20 and h > 20:
                    cmd.extend(["-g", f"{x},{y} {w}x{h}"])
            cmd.append("-")
            try:
                res = run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=2.5, check=False)
                if res.returncode == 0 and res.stdout:
                    return res.stdout, "image/jpeg"
            except (OSError, subprocess.SubprocessError):
                return None

        if im_import and os.environ.get("DISPLAY"):
            target = str(window.wid) if window.wid else "root"
            cmd = [im_import, "-window", target, "-resize", "960x", "-quality", "80", "jpg:-"]
            try:
                res = run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=2.5, check=False)
                if res.returncode == 0 and res.stdout:
                    return res.stdout, "image/jpeg"
            except (OSError, subprocess.SubprocessError):
                return None

    return None


def _parse_pnm_gray(raw: bytes) -> tuple[int, int, bytes] | None:
    """Parse binary PGM (P5) or PPM (P6) bytes into top-down grayscale ``(w, h, pixels)``."""
    if not raw.startswith((b"P5", b"P6")):
        return None
    magic = raw[:2]
    idx = 2
    tokens: list[bytes] = []
    n = len(raw)
    while len(tokens) < 3 and idx < n:
        ch = raw[idx : idx + 1]
        if ch in b" \t\r\n":
            idx += 1
        elif ch == b"#":
            nl = raw.find(b"\n", idx)
            if nl == -1:
                return None
            idx = nl + 1
        else:
            start = idx
            while idx < n and raw[idx : idx + 1] not in b" \t\r\n#":
                idx += 1
            tokens.append(raw[start:idx])
    if len(tokens) < 3 or idx >= n:
        return None
    # Consume exactly one whitespace separator after maxval before pixel raster.
    if raw[idx : idx + 1] in b" \t\r\n":
        idx += 1
    try:
        w, h, maxval = int(tokens[0]), int(tokens[1]), int(tokens[2])
    except ValueError:
        return None
    if w <= 0 or h <= 0 or maxval <= 0 or maxval > 255:
        return None
    pixel_count = w * h
    if magic == b"P5":
        if len(raw) - idx < pixel_count:
            return None
        return w, h, raw[idx : idx + pixel_count]
    if len(raw) - idx < pixel_count * 3:
        return None
    rgb = raw[idx : idx + pixel_count * 3]
    gray = bytes(
        (r * 77 + g * 150 + b * 29) >> 8
        for r, g, b in zip(rgb[0::3], rgb[1::3], rgb[2::3], strict=False)
    )
    return w, h, gray


def _parse_bmp_gray(raw: bytes) -> tuple[int, int, bytes] | None:
    """Parse uncompressed 24/32-bit BMP into top-down grayscale ``(w, h, pixels)``."""
    if len(raw) < 54 or not raw.startswith(b"BM"):
        return None
    data_offset = struct.unpack_from("<I", raw, 10)[0]
    header_size = struct.unpack_from("<I", raw, 14)[0]
    width, raw_height, _planes, bpp, compression = struct.unpack_from("<iiHHI", raw, 18)
    if (
        data_offset < 54
        or header_size < 40
        or compression not in (0, 3)
        or width <= 0
        or raw_height == 0
        or bpp not in (24, 32)
    ):
        return None
    height = abs(raw_height)
    bottom_up = raw_height > 0
    bytes_per_px = bpp // 8
    row_stride = ((width * bytes_per_px + 3) // 4) * 4
    if len(raw) < data_offset + row_stride * height:
        return None
    row_bytes = width * bytes_per_px
    gray = bytearray()
    for row_idx in range(height):
        src_row = (height - 1 - row_idx) if bottom_up else row_idx
        row_start = data_offset + src_row * row_stride
        row = raw[row_start : row_start + row_bytes]
        gray.extend(
            (r * 77 + g * 150 + b * 29) >> 8
            for b, g, r in zip(
                row[0::bytes_per_px], row[1::bytes_per_px], row[2::bytes_per_px], strict=False
            )
        )
    return width, height, bytes(gray)


@functools.lru_cache(maxsize=1)
def _resolve_default_gray_decoders() -> tuple[str | None, str | None, str | None]:
    """Cache external image decoder paths once to avoid per-frame PATH scans."""
    djpeg = shutil.which("djpeg")
    im_tool = shutil.which("magick") or shutil.which("convert")
    ffmpeg = shutil.which("ffmpeg")
    return djpeg, im_tool, ffmpeg


def decode_grayscale_grid(
    data: bytes,
    content_type: str = "",
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> tuple[int, int, bytes] | None:
    """Decode BMP/PNM/JPEG/PNG bytes into top-down ``(width, height, gray_bytes)``."""
    if not data:
        return None
    if content_type == "image/bmp" or data.startswith(b"BM"):
        return _parse_bmp_gray(data)
    if data.startswith((b"P5", b"P6")):
        return _parse_pnm_gray(data)

    if which is shutil.which and run is subprocess.run:
        pil_image = _load_pil_image()
        if pil_image is not None:
            try:
                with pil_image.open(io.BytesIO(data)) as img:
                    resample = getattr(pil_image, "Resampling", pil_image).BILINEAR
                    gray_img = img.convert("L").resize((48, 36), resample)
                    return 48, 36, gray_img.tobytes()
            except Exception:
                pass

    if which is shutil.which:
        djpeg, im_tool, ffmpeg = _resolve_default_gray_decoders()
    else:
        djpeg = which("djpeg") if data.startswith(b"\xff\xd8") else None
        im_tool = which("magick") or which("convert")
        ffmpeg = which("ffmpeg")

    candidates: list[list[str]] = []
    if data.startswith(b"\xff\xd8") and djpeg:
        candidates.append([djpeg, "-grayscale", "-scale", "1/4"])
    if im_tool:
        candidates.append([im_tool, "-", "-colorspace", "Gray", "-resize", "48x36!", "pgm:-"])
    if ffmpeg:
        candidates.append(
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                "pipe:0",
                "-vf",
                "scale=48:36,format=gray",
                "-f",
                "image2pipe",
                "-vcodec",
                "pgm",
                "pipe:1",
            ]
        )

    for cmd in candidates:
        try:
            res = run(cmd, input=data, capture_output=True, timeout=2.0, check=False)
            if res.stdout.startswith((b"P5", b"P6")):
                parsed = _parse_pnm_gray(res.stdout)
                if parsed is not None:
                    return parsed
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _compute_cell_means(
    gray: bytes,
    width: int,
    height: int,
    *,
    crop: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
    cols: int = 16,
    rows: int = 9,
) -> tuple[float, ...]:
    """Compute a ``cols x rows`` grid of raw mean grayscale values in ``[0, 255]``."""
    x0 = max(0, min(width - 1, int(width * crop[0])))
    y0 = max(0, min(height - 1, int(height * crop[1])))
    x1 = max(x0 + 1, min(width, int(width * crop[2])))
    y1 = max(y0 + 1, min(height, int(height * crop[3])))
    cw = x1 - x0
    ch = y1 - y0

    cells: list[float] = []
    for r in range(rows):
        sy0 = y0 + (r * ch) // rows
        sy1 = max(sy0 + 1, y0 + ((r + 1) * ch) // rows)
        row_span = sy1 - sy0
        for c in range(cols):
            sx0 = x0 + (c * cw) // cols
            sx1 = max(sx0 + 1, x0 + ((c + 1) * cw) // cols)
            count = row_span * (sx1 - sx0)
            total = 0
            for base in range(sy0 * width, sy1 * width, width):
                total += sum(gray[base + sx0 : base + sx1])
            cells.append(total / max(1, count))
    return tuple(cells)


def _normalize_cells(cells: Sequence[float]) -> tuple[float, ...]:
    mean = sum(cells) / len(cells)
    centered = [v - mean for v in cells]
    norm = math.sqrt(sum(v * v for v in centered))
    if norm < 1e-6:
        # Preserve flat-color luminance level cleanly if image has near-zero contrast.
        lvl = (mean / 255.0) - 0.5
        return (lvl,) * len(centered)
    return tuple(v / norm for v in centered)


def compute_image_signature(
    gray: bytes,
    width: int,
    height: int,
    *,
    crop: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
    cols: int = 16,
    rows: int = 9,
) -> tuple[float, ...]:
    """Compute a normalized zero-mean unit L2 grayscale vector for visual matching."""
    return _normalize_cells(_compute_cell_means(gray, width, height, crop=crop, cols=cols, rows=rows))


def compute_signatures_from_image(
    data: bytes, content_type: str = ""
) -> tuple[tuple[float, ...], tuple[float, ...]] | None:
    """Return ``(full_frame_sig, center_canvas_sig)`` for slide visual identification."""
    decoded = decode_grayscale_grid(data, content_type)
    if decoded is None:
        return None
    w, h, gray = decoded
    full_sig = compute_image_signature(gray, w, h)
    center_sig = compute_image_signature(gray, w, h, crop=(0.15, 0.12, 0.85, 0.88))
    return full_sig, center_sig


def compute_capture_signatures(data: bytes, content_type: str = "") -> CaptureSignatures | None:
    """Decode capture once and extract aligned slide signatures plus a raw change-detection grid."""
    decoded = decode_grayscale_grid(data, content_type)
    if decoded is None:
        return None
    w, h, gray = decoded
    raw_grid = _compute_cell_means(gray, w, h)
    return CaptureSignatures(
        full=_normalize_cells(raw_grid),
        center=compute_image_signature(gray, w, h, crop=(0.15, 0.12, 0.85, 0.88)),
        edit_wide=compute_image_signature(gray, w, h, crop=(0.13, 0.15, 0.97, 0.94)),
        edit_sidebar=compute_image_signature(gray, w, h, crop=(0.13, 0.15, 0.80, 0.94)),
        presenter_left=compute_image_signature(gray, w, h, crop=(0.03, 0.11, 0.52, 0.72)),
        raw_grid=raw_grid,
    )


def frames_visually_similar(grid_a: Sequence[float] | None, grid_b: Sequence[float] | None) -> bool:
    """Return True when two coarse grayscale grids match within JPEG compression/cursor noise."""
    if grid_a is None or grid_b is None or len(grid_a) != len(grid_b) or not grid_a:
        return False
    diffs = [abs(a - b) for a, b in zip(grid_a, grid_b, strict=False)]
    return max(diffs) <= 6.0 and (sum(diffs) / len(diffs)) <= 2.0


def ncc_similarity(sig_a: Sequence[float], sig_b: Sequence[float]) -> float:
    """Return cosine/NCC similarity in ``[-1.0, 1.0]`` between equal-length signatures."""
    if len(sig_a) != len(sig_b) or not sig_a:
        return -1.0
    norm_a = math.sqrt(sum(x * x for x in sig_a))
    norm_b = math.sqrt(sum(x * x for x in sig_b))
    if norm_a < 1e-6 or norm_b < 1e-6:
        return -1.0
    return sum(a * b for a, b in zip(sig_a, sig_b, strict=False)) / (norm_a * norm_b)


class PreviewCache:
    """Event-driven preview cache that only captures when invalidated (dirty) or forced."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        min_interval_seconds: float = 0.25,
        capturer: Callable[[WindowInfo], tuple[bytes, str] | None] | None = None,
    ) -> None:
        self._min_interval = min_interval_seconds
        self.enabled = enabled
        self._capturer = capturer or capture_window_preview
        self._lock = threading.Lock()
        self._capture_lock = threading.Lock()
        self._version = 1
        self._dirty = True
        self._latest: PreviewFrame | None = None

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def invalidate(self) -> int:
        """Mark the cached frame dirty and bump the preview version."""
        with self._lock:
            self._version += 1
            self._dirty = True
            return self._version

    def clear(self) -> None:
        """Release cached frame bytes from memory."""
        with self._lock:
            self._latest = None
            self._dirty = True

    def get_preview_with_etag(
        self,
        window: WindowInfo,
        *,
        force: bool = False,
        if_none_match: str | None = None,
    ) -> tuple[PreviewFrame | None, bool, str]:
        """Return ``(frame, not_modified, etag)`` coalescing concurrent captures."""
        if not self.enabled:
            return None, False, ""

        now = time.monotonic()
        with self._lock:
            cached = self._latest
            dirty = self._dirty
            recently_captured = cached is not None and (now - cached.captured_at) < self._min_interval
            if not force and cached is not None and (not dirty or recently_captured):
                if if_none_match and cached.etag in if_none_match:
                    return None, True, cached.etag
                return cached, False, cached.etag

        with self._capture_lock:
            now = time.monotonic()
            with self._lock:
                cached = self._latest
                dirty = self._dirty
                target_version = self._version
                recently_captured = (
                    cached is not None and (now - cached.captured_at) < self._min_interval
                )
                if not force and cached is not None and (not dirty or recently_captured):
                    if if_none_match and cached.etag in if_none_match:
                        return None, True, cached.etag
                    return cached, False, cached.etag

            captured = self._capturer(window)
            if captured is None:
                return None, False, ""

            frame = PreviewFrame(
                data=captured[0],
                content_type=captured[1],
                captured_at=time.monotonic(),
                version=target_version,
            )
            with self._lock:
                if self._version == target_version:
                    self._dirty = False
                if self._latest is None or frame.version >= self._latest.version:
                    self._latest = frame
                else:
                    frame = self._latest
            return frame, False, frame.etag

    def get_preview(
        self,
        window: WindowInfo,
        *,
        force: bool = False,
        if_none_match: str | None = None,
    ) -> tuple[PreviewFrame | None, bool]:
        """Return ``(frame, not_modified)`` without re-capturing when state is unchanged."""
        frame, not_modified, _etag = self.get_preview_with_etag(
            window, force=force, if_none_match=if_none_match
        )
        return frame, not_modified

    def store_if_changed(
        self,
        window: WindowInfo,
        *,
        prev_grid: Sequence[float] | None = None,
    ) -> tuple[PreviewFrame | None, bool, tuple[float, ...] | None]:
        """Capture one frame and update the cached version only if screen pixels changed."""
        if not self.enabled:
            return None, False, tuple(prev_grid) if prev_grid is not None else None

        captured = self._capturer(window)
        if captured is None:
            return None, False, tuple(prev_grid) if prev_grid is not None else None
        raw_bytes, ctype = captured

        with self._lock:
            latest = self._latest
        if latest is not None and raw_bytes == latest.data and prev_grid is not None:
            return latest, False, tuple(prev_grid)

        decoded = decode_grayscale_grid(raw_bytes, ctype)
        new_grid = (
            _compute_cell_means(decoded[2], decoded[0], decoded[1]) if decoded is not None else None
        )

        if latest is not None and raw_bytes == latest.data:
            return latest, False, new_grid
        if (
            latest is not None
            and prev_grid is not None
            and new_grid is not None
            and frames_visually_similar(prev_grid, new_grid)
        ):
            return latest, False, new_grid

        with self._lock:
            self._version += 1
            frame = PreviewFrame(
                data=raw_bytes,
                content_type=ctype,
                captured_at=time.monotonic(),
                version=self._version,
            )
            self._latest = frame
            self._dirty = False
        return frame, True, new_grid
