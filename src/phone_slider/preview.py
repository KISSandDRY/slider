"""Cross-platform live active-window slide preview capture with short TTL cache."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time

from .window_info import WindowInfo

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


def _capture_windows_foreground_bmp(window: WindowInfo, *, max_width: int = 480) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=False)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=False)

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
            gdi32.StretchBlt(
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
            row_stride = (dst_w * 3 + 3) & ~3
            raw = ctypes.string_at(bits_ptr, row_stride * dst_h)
            return encode_rgb24_bmp(dst_w, dst_h, raw)
        finally:
            gdi32.SelectObject(mem_dc, old_obj)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(0, screen_dc)
    except Exception:
        return None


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
        bmp = _capture_windows_foreground_bmp(window)
        return (bmp, "image/bmp") if bmp else None

    if plat == "darwin":
        screencap = which("screencapture")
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
        grim = which("grim")
        if grim and os.environ.get("WAYLAND_DISPLAY"):
            cmd = [grim, "-s", "0.35", "-t", "jpeg", "-q", "65"]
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

        im_import = which("import")
        if im_import and os.environ.get("DISPLAY"):
            target = str(window.wid) if window.wid else "root"
            cmd = [im_import, "-window", target, "-resize", "520x", "-quality", "65", "jpg:-"]
            try:
                res = run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=2.5, check=False)
                if res.returncode == 0 and res.stdout:
                    return res.stdout, "image/jpeg"
            except (OSError, subprocess.SubprocessError):
                return None

    return None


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

    def get_preview(
        self,
        window: WindowInfo,
        *,
        force: bool = False,
        if_none_match: str | None = None,
    ) -> tuple[PreviewFrame | None, bool]:
        """Return ``(frame, not_modified)`` without re-capturing when state is unchanged."""
        if not self.enabled:
            return None, False

        now = time.monotonic()
        with self._lock:
            cached = self._latest
            dirty = self._dirty
            target_version = self._version
            recently_captured = cached is not None and (now - cached.captured_at) < self._min_interval

            if not force and cached is not None and (not dirty or recently_captured):
                if if_none_match and cached.etag in if_none_match:
                    return None, True
                return cached, False

        captured = self._capturer(window)
        if captured is None:
            return None, False

        frame = PreviewFrame(
            data=captured[0],
            content_type=captured[1],
            captured_at=time.monotonic(),
            version=target_version,
        )
        with self._lock:
            # Only clear dirty if no newer invalidation happened mid-capture.
            if self._version == target_version:
                self._dirty = False
            self._latest = frame
        return frame, False
