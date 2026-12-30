"""Cross-platform live active-window slide preview capture with short TTL cache."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import contextlib
import ctypes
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


PREVIEW_TIERS: dict[str, dict[str, int | float]] = {
    "low": {
        "max_width": 720,
        "quality": 70,
        "motion_quality": 58,
        "congested_quality": 48,
        "scale": 0.55,
    },
    "med": {
        "max_width": 1280,
        "quality": 80,
        "motion_quality": 68,
        "congested_quality": 54,
        "scale": 0.72,
    },
    "high": {
        "max_width": 1920,
        "quality": 88,
        "motion_quality": 76,
        "congested_quality": 60,
        "scale": 1.0,
    },
}


def normalize_preview_tier(tier: str | None) -> str:
    """Normalize a client preview tier name to ``low``, ``med``, or ``high``."""
    raw = (tier or "").strip().lower()
    if raw in PREVIEW_TIERS:
        return raw
    return "med"


def classify_preview_tier(
    *,
    width: float | int = 0,
    height: float | int = 0,
    dpr: float = 1.0,
    zoom: float = 1.0,
) -> str:
    """Map client viewport CSS size, DPR, and live zoom factor into a quantized preview tier."""
    try:
        clamped_dpr = max(1.0, min(2.0, float(dpr or 1.0)))
        clamped_zoom = max(1.0, min(5.0, float(zoom or 1.0)))
        w = max(0.0, float(width or 0.0))
        h = max(0.0, float(height or 0.0))
    except (TypeError, ValueError):
        return "med"
    if not (
        math.isfinite(clamped_dpr)
        and math.isfinite(clamped_zoom)
        and math.isfinite(w)
        and math.isfinite(h)
    ):
        return "med"
    # Zooming in during Slide Paint or Remote Inspect always promotes to crisp high resolution.
    if clamped_zoom > 1.35:
        return "high"
    longest = max(w, h)
    if longest <= 0.0:
        return "med"
    eff_px = longest * clamped_dpr * clamped_zoom
    if eff_px <= 760.0:
        return "low"
    if eff_px <= 1360.0:
        return "med"
    return "high"


def resize_rgb_for_max_width(rgb_img: Any, max_width: int, *, fast_resize: bool = False) -> Any:
    """Downscale an RGB Pillow image to at most *max_width* without ever upscaling."""
    pil_image = _load_pil_image()
    if pil_image is None or rgb_img is None:
        return rgb_img
    w, h = rgb_img.size
    if w <= 0 or h <= 0 or max_width <= 0 or w <= max_width:
        return rgb_img
    tw = max(320, int(max_width))
    th = max(180, round(h * tw / w))
    resampling = getattr(pil_image, "Resampling", pil_image)
    resample = resampling.NEAREST if fast_resize else resampling.BILINEAR
    return rgb_img.resize((tw, th), resample)


def transcode_preview_variant(
    data: bytes,
    content_type: str,
    *,
    max_width: int,
    quality: int,
) -> tuple[bytes, str]:
    """Derive a quantized JPEG variant from *data* using Pillow when installed."""
    if not data:
        return data, content_type
    pil_image = _load_pil_image()
    if pil_image is None:
        return data, content_type
    try:
        with pil_image.open(io.BytesIO(data)) as opened:
            rgb = opened.convert("RGB")
            w, _h = rgb.size
            q = max(38, min(95, int(quality)))
            if w <= max_width and content_type == "image/jpeg" and q >= 85:
                return data, content_type
            resized = resize_rgb_for_max_width(rgb, max_width, fast_resize=False)
            buf = io.BytesIO()
            try:
                resized.save(buf, format="JPEG", quality=q, subsampling="4:2:0", optimize=False)
            except TypeError:
                resized.save(buf, format="JPEG", quality=q)
            out = buf.getvalue()
            if out:
                return out, "image/jpeg"
    except Exception:
        pass
    return data, content_type


@dataclass(frozen=True, slots=True)
class PreviewFrame:
    """Captured preview image bytes, MIME content type, and cache version."""

    data: bytes
    content_type: str
    captured_at: float
    version: int = 1
    rgb_image: Any = None
    tier: str = ""

    @property
    def etag(self) -> str:
        if self.tier:
            return f'"{self.version}-{self.tier}"'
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
    fitted_full: tuple[float, ...] | None = None
    fitted_center: tuple[float, ...] | None = None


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

    for name, argtypes, restype in (
        ("GetSystemMetrics", (ctypes.c_int,), ctypes.c_int),
        ("GetCursorPos", (ctypes.c_void_p,), wintypes.BOOL),
        ("MonitorFromRect", (ctypes.c_void_p, wintypes.DWORD), ctypes.c_void_p),
        ("MonitorFromWindow", (wintypes.HWND, wintypes.DWORD), ctypes.c_void_p),
        ("GetMonitorInfoW", (ctypes.c_void_p, ctypes.c_void_p), wintypes.BOOL),
        ("GetCursorInfo", (ctypes.c_void_p,), wintypes.BOOL),
        ("GetIconInfo", (ctypes.c_void_p, ctypes.c_void_p), wintypes.BOOL),
        (
            "DrawIconEx",
            (
                wintypes.HDC,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.UINT,
                ctypes.c_void_p,
                wintypes.UINT,
            ),
            wintypes.BOOL,
        ),
    ):
        fn = getattr(user32, name, None)
        if fn is not None:
            fn.argtypes = argtypes
            fn.restype = restype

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


class _WinPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class _WinRect(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_int32),
        ("top", ctypes.c_int32),
        ("right", ctypes.c_int32),
        ("bottom", ctypes.c_int32),
    ]


class _WinMonitorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("rcMonitor", _WinRect),
        ("rcWork", _WinRect),
        ("dwFlags", ctypes.c_uint32),
    ]


class _WinCursorInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
        ("hCursor", ctypes.c_void_p),
        ("ptScreenPos", _WinPoint),
    ]


class _WinIconInfo(ctypes.Structure):
    _fields_ = [
        ("fIcon", ctypes.c_int32),
        ("xHotspot", ctypes.c_uint32),
        ("yHotspot", ctypes.c_uint32),
        ("hbmMask", ctypes.c_void_p),
        ("hbmColor", ctypes.c_void_p),
    ]


class _WinBitmapInfoHeader(ctypes.Structure):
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


def _enumerate_win32_monitors(user32: Any) -> list[tuple[str, str, tuple[int, int, int, int], bool]]:
    """Return ``[(id, label, (left, top, w, h), is_primary), ...]`` via Win32 EnumDisplayMonitors."""
    if not (hasattr(user32, "EnumDisplayMonitors") and hasattr(user32, "GetMonitorInfoW")):
        return []
    winfunctype = getattr(ctypes, "WINFUNCTYPE", None)
    if winfunctype is None:
        return []
    monitors: list[tuple[str, str, tuple[int, int, int, int], bool]] = []
    cb_type = winfunctype(
        ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_WinRect), ctypes.c_ssize_t
    )
    with contextlib.suppress(AttributeError, TypeError):
        user32.GetMonitorInfoW.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
        user32.GetMonitorInfoW.restype = ctypes.c_int
        user32.EnumDisplayMonitors.argtypes = (
            ctypes.c_void_p,
            ctypes.c_void_p,
            cb_type,
            ctypes.c_ssize_t,
        )
        user32.EnumDisplayMonitors.restype = ctypes.c_int

    def _cb(hmon: Any, _hdc: Any, _lprect: Any, _lparam: Any) -> int:
        mi = _WinMonitorInfo(cbSize=ctypes.sizeof(_WinMonitorInfo))
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            left = int(mi.rcMonitor.left)
            top = int(mi.rcMonitor.top)
            w = int(mi.rcMonitor.right - mi.rcMonitor.left)
            h = int(mi.rcMonitor.bottom - mi.rcMonitor.top)
            if w > 10 and h > 10:
                idx = len(monitors) + 1
                is_primary = bool(mi.dwFlags & 0x00000001)
                mon_id = "primary" if is_primary else f"monitor:{idx}"
                suffix = " [Primary]" if is_primary else ""
                monitors.append(
                    (mon_id, f"Display {idx} ({w}x{h}){suffix}", (left, top, w, h), is_primary)
                )
        return 1

    try:
        user32.EnumDisplayMonitors(None, None, cb_type(_cb), 0)
    except Exception:
        return []
    return monitors


def _bind_win32_monitor_apis(user32: Any) -> None:
    """Bind 64-bit-safe argtypes/restype on Win32 monitor query APIs."""
    with contextlib.suppress(AttributeError, TypeError):
        if hasattr(user32, "MonitorFromRect"):
            user32.MonitorFromRect.argtypes = (ctypes.POINTER(_WinRect), ctypes.c_uint32)
            user32.MonitorFromRect.restype = ctypes.c_void_p
        if hasattr(user32, "MonitorFromWindow"):
            user32.MonitorFromWindow.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
            user32.MonitorFromWindow.restype = ctypes.c_void_p
        if hasattr(user32, "GetMonitorInfoW"):
            user32.GetMonitorInfoW.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
            user32.GetMonitorInfoW.restype = ctypes.c_int


def _resolve_win32_capture_rect(
    user32: Any,
    window: WindowInfo,
    *,
    full_screen: bool,
    target_monitor: str = "auto",
) -> tuple[int, int, int, int] | None:
    """Resolve ``(left, top, width, height)`` for either the full active/selected monitor or window."""
    _bind_win32_monitor_apis(user32)

    if full_screen:
        clean_mon = (target_monitor or "auto").strip().lower()
        if clean_mon not in ("", "auto"):
            for mon_id, _lbl, rect, is_primary in _enumerate_win32_monitors(user32):
                if clean_mon == mon_id.lower() or (clean_mon == "primary" and is_primary):
                    return rect
        hmon = None
        if hasattr(user32, "GetCursorPos") and hasattr(user32, "MonitorFromRect"):
            pt = _WinPoint()
            if user32.GetCursorPos(ctypes.byref(pt)):
                probe = _WinRect(pt.x, pt.y, pt.x + 1, pt.y + 1)
                hmon = user32.MonitorFromRect(ctypes.byref(probe), 2)  # MONITOR_DEFAULTTONEAREST
        if not hmon and hasattr(user32, "MonitorFromWindow"):
            hwnd = window.wid or user32.GetForegroundWindow()
            hmon = user32.MonitorFromWindow(hwnd, 2 if hwnd else 1)
        if hmon and hasattr(user32, "GetMonitorInfoW"):
            mi = _WinMonitorInfo(cbSize=ctypes.sizeof(_WinMonitorInfo))
            if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                w = int(mi.rcMonitor.right - mi.rcMonitor.left)
                h = int(mi.rcMonitor.bottom - mi.rcMonitor.top)
                if w > 10 and h > 10:
                    return int(mi.rcMonitor.left), int(mi.rcMonitor.top), w, h
        if hasattr(user32, "GetSystemMetrics"):
            sw = int(user32.GetSystemMetrics(0))
            sh = int(user32.GetSystemMetrics(1))
            if sw > 10 and sh > 10:
                return 0, 0, sw, sh
        return None

    from ctypes import wintypes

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
    return int(wrect.left), int(wrect.top), src_w, src_h


def _draw_win32_cursor(
    user32: Any,
    gdi32: Any,
    mem_dc: Any,
    src_left: int,
    src_top: int,
    scale: float,
) -> None:
    """Composite the live Windows system cursor onto *mem_dc* when visible."""
    if not (hasattr(user32, "GetCursorInfo") and hasattr(user32, "DrawIconEx")):
        return

    ci = _WinCursorInfo(cbSize=ctypes.sizeof(_WinCursorInfo))
    if not user32.GetCursorInfo(ctypes.byref(ci)):
        return
    if not (ci.flags & 0x00000001) or not ci.hCursor:  # CURSOR_SHOWING
        return
    hot_x = 0
    hot_y = 0
    if hasattr(user32, "GetIconInfo"):
        ii = _WinIconInfo()
        if user32.GetIconInfo(ci.hCursor, ctypes.byref(ii)):
            try:
                hot_x = int(ii.xHotspot)
                hot_y = int(ii.yHotspot)
            finally:
                if ii.hbmMask:
                    gdi32.DeleteObject(ii.hbmMask)
                if ii.hbmColor:
                    gdi32.DeleteObject(ii.hbmColor)
    draw_x = int((int(ci.ptScreenPos.x) - src_left - hot_x) * scale)
    draw_y = int((int(ci.ptScreenPos.y) - src_top - hot_y) * scale)
    icon_sz = max(16, int(32 * scale))
    user32.DrawIconEx(mem_dc, draw_x, draw_y, ci.hCursor, icon_sz, icon_sz, 0, None, 0x0003)


def _capture_windows_foreground_raw(
    window: WindowInfo,
    *,
    max_width: int = 960,
    full_screen: bool = False,
    include_cursor: bool = False,
    target_monitor: str = "auto",
    platform: str | None = None,
    user32: Any | None = None,
    gdi32: Any | None = None,
) -> tuple[int, int, bytes] | None:
    plat = platform if platform is not None else sys.platform
    if plat != "win32":
        return None
    try:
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

        rect = _resolve_win32_capture_rect(
            user32, window, full_screen=full_screen, target_monitor=target_monitor
        )
        if rect is None:
            return None
        src_left, src_top, src_w, src_h = rect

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

        bmi = _WinBitmapInfoHeader(
            biSize=ctypes.sizeof(_WinBitmapInfoHeader),
            biWidth=dst_w,
            biHeight=dst_h,
            biPlanes=1,
            biBitCount=24,
            biCompression=0,
        )
        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            if hbmp:
                gdi32.DeleteObject(hbmp)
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
                src_left,
                src_top,
                src_w,
                src_h,
                0x00CC0020,  # SRCCOPY
            )
            if not ok:
                return None
            if include_cursor:
                _draw_win32_cursor(user32, gdi32, mem_dc, src_left, src_top, scale)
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


def _encode_windows_dib_preview(
    width: int, height: int, bottom_up_bgr: bytes, *, quality: int = 80
) -> tuple[bytes, str]:
    """Encode bottom-up 24-bit BGR DIB pixels as compact JPEG (via Pillow) or BMP."""
    pil_image = _load_pil_image()
    if pil_image is not None:
        try:
            row_stride = (width * 3 + 3) & ~3
            img = pil_image.frombytes(
                "RGB", (width, height), bottom_up_bgr, "raw", "BGR", row_stride, -1
            )
            buf = io.BytesIO()
            q = max(35, min(95, int(quality)))
            try:
                img.save(buf, format="JPEG", quality=q, subsampling="4:2:0", optimize=False)
            except TypeError:
                img.save(buf, format="JPEG", quality=q)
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


def _query_x11_normalized_cursor() -> tuple[float, float] | None:
    """Return normalized ``(nx, ny)`` pointer coordinates on X11 via libX11, or ``None``."""
    try:
        import ctypes

        x11 = ctypes.CDLL("libX11.so.6")
        x11.XOpenDisplay.argtypes = (ctypes.c_char_p,)
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XCloseDisplay.argtypes = (ctypes.c_void_p,)
        x11.XCloseDisplay.restype = ctypes.c_int
        x11.XDefaultScreen.argtypes = (ctypes.c_void_p,)
        x11.XDefaultScreen.restype = ctypes.c_int
        x11.XDefaultRootWindow.argtypes = (ctypes.c_void_p,)
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XDisplayWidth.argtypes = (ctypes.c_void_p, ctypes.c_int)
        x11.XDisplayWidth.restype = ctypes.c_int
        x11.XDisplayHeight.argtypes = (ctypes.c_void_p, ctypes.c_int)
        x11.XDisplayHeight.restype = ctypes.c_int
        x11.XQueryPointer.argtypes = (
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
        )
        x11.XQueryPointer.restype = ctypes.c_int

        dpy = x11.XOpenDisplay(None)
        if not dpy:
            return None
        try:
            screen = x11.XDefaultScreen(dpy)
            sw = int(x11.XDisplayWidth(dpy, screen))
            sh = int(x11.XDisplayHeight(dpy, screen))
            if sw <= 0 or sh <= 0:
                return None
            root = x11.XDefaultRootWindow(dpy)
            root_ret = ctypes.c_ulong()
            child_ret = ctypes.c_ulong()
            rx = ctypes.c_int()
            ry = ctypes.c_int()
            wx = ctypes.c_int()
            wy = ctypes.c_int()
            mask = ctypes.c_uint()
            if not x11.XQueryPointer(
                dpy,
                root,
                ctypes.byref(root_ret),
                ctypes.byref(child_ret),
                ctypes.byref(rx),
                ctypes.byref(ry),
                ctypes.byref(wx),
                ctypes.byref(wy),
                ctypes.byref(mask),
            ):
                return None
            return max(0.0, min(1.0, rx.value / sw)), max(0.0, min(1.0, ry.value / sh))
        finally:
            x11.XCloseDisplay(dpy)
    except Exception:
        return None


def _overlay_cursor_on_jpeg(jpeg_bytes: bytes, norm_x: float, norm_y: float) -> bytes:
    """Composite a crisp pointer arrow onto *jpeg_bytes* when Pillow is installed."""
    pil_image = _load_pil_image()
    if pil_image is None:
        return jpeg_bytes
    try:
        from PIL import ImageDraw

        with pil_image.open(io.BytesIO(jpeg_bytes)) as img:
            rgb = img.convert("RGB")
            px = int(norm_x * rgb.width)
            py = int(norm_y * rgb.height)
            sz = max(14, int(min(rgb.width, rgb.height) * 0.032))
            poly = [
                (px, py),
                (px, py + sz),
                (px + int(sz * 0.28), py + int(sz * 0.72)),
                (px + int(sz * 0.48), py + int(sz * 1.04)),
                (px + int(sz * 0.62), py + int(sz * 0.96)),
                (px + int(sz * 0.42), py + int(sz * 0.66)),
                (px + int(sz * 0.74), py + int(sz * 0.64)),
            ]
            draw = ImageDraw.Draw(rgb)
            draw.polygon(poly, fill=(15, 17, 21), outline=(255, 255, 255))
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=80)
            out = buf.getvalue()
            return out or jpeg_bytes
    except Exception:
        return jpeg_bytes


def _query_sway_monitors(
    which: Callable[[str], str | None],
    run: Callable[..., subprocess.CompletedProcess[str]],
) -> list[tuple[str, str, tuple[int, int, int, int] | None, bool]]:
    swaymsg = which("swaymsg")
    if not swaymsg or not os.environ.get("SWAYSOCK"):
        return []
    import json as _json

    try:
        res = run(
            [swaymsg, "-t", "get_outputs"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if res.returncode != 0 or not res.stdout:
            return []
        found: list[tuple[str, str, tuple[int, int, int, int] | None, bool]] = []
        for idx, out in enumerate(_json.loads(res.stdout)):
            if isinstance(out, dict) and out.get("active"):
                name = str(out.get("name") or "")
                make = str(out.get("make") or "").strip()
                rect = out.get("rect") or {}
                w = int(rect.get("width") or 0)
                h = int(rect.get("height") or 0)
                x = int(rect.get("x") or 0)
                y = int(rect.get("y") or 0)
                dim = f"{w}x{h}" if (w > 0 and h > 0) else "?x?"
                bounds = (x, y, w, h) if (w > 0 and h > 0) else None
                is_pri = bool(out.get("primary") or idx == 0)
                found.append((name, f"{name} ({dim}{', ' + make if make else ''})", bounds, is_pri))
        return found
    except Exception:
        return []


def _query_hyprland_monitors(
    which: Callable[[str], str | None],
    run: Callable[..., subprocess.CompletedProcess[str]],
) -> list[tuple[str, str, tuple[int, int, int, int] | None, bool]]:
    hyprctl = which("hyprctl")
    if not hyprctl or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return []
    import json as _json

    try:
        res = run(
            [hyprctl, "monitors", "-j"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if res.returncode != 0 or not res.stdout:
            return []
        found: list[tuple[str, str, tuple[int, int, int, int] | None, bool]] = []
        for idx, out in enumerate(_json.loads(res.stdout)):
            if isinstance(out, dict) and out.get("name"):
                name = str(out["name"])
                w = int(out.get("width") or 0)
                h = int(out.get("height") or 0)
                x = int(out.get("x") or 0)
                y = int(out.get("y") or 0)
                dim = f"{w}x{h}" if (w > 0 and h > 0) else "?x?"
                bounds = (x, y, w, h) if (w > 0 and h > 0) else None
                is_pri = bool(out.get("focused") or idx == 0)
                found.append((name, f"{name} ({dim})", bounds, is_pri))
        return found
    except Exception:
        return []


def parse_xrandr_monitor_geometries(output: str) -> dict[str, tuple[int, int, int, int]]:
    """Parse ``xrandr --listactivemonitors`` into ``{name: (x, y, width, height)}``."""
    import re

    geoms: dict[str, tuple[int, int, int, int]] = {}
    geo_re = re.compile(r"^(\d+)(?:/\d+)?x(\d+)(?:/\d+)?\+(\d+)\+(\d+)$")
    for line in output.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 4:
            continue
        m = geo_re.match(parts[2])
        if m:
            geoms[parts[-1]] = (int(m.group(3)), int(m.group(4)), int(m.group(1)), int(m.group(2)))
    return geoms


def _query_xrandr_monitors(
    which: Callable[[str], str | None],
    run: Callable[..., subprocess.CompletedProcess[str]],
) -> list[tuple[str, str, tuple[int, int, int, int] | None, bool]]:
    xrandr = which("xrandr")
    if not xrandr or not os.environ.get("DISPLAY"):
        return []
    try:
        res = run(
            [xrandr, "--listactivemonitors"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if res.returncode != 0:
            return []
        geoms = parse_xrandr_monitor_geometries(res.stdout)
        out: list[tuple[str, str, tuple[int, int, int, int] | None, bool]] = []
        for idx, line in enumerate(res.stdout.splitlines()[1:]):
            parts = line.split()
            if len(parts) >= 4:
                name = parts[-1]
                is_pri = "*" in parts[1] or idx == 0
                out.append((name, f"{name} ({parts[2]})", geoms.get(name), is_pri))
        return out
    except Exception:
        return []


def list_available_monitors(
    *,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[dict[str, Any]]:
    """Enumerate active display monitors (with geometry bounds) for preview/overlay targeting."""
    plat = platform if platform is not None else sys.platform
    monitors: list[dict[str, Any]] = [{"id": "auto", "label": "Auto (Active / Primary)"}]
    seen: set[str] = {"auto"}

    def _add(
        mon_id: str,
        label: str,
        bounds: tuple[int, int, int, int] | None = None,
        is_primary: bool = False,
    ) -> None:
        clean_id = mon_id.strip()
        if clean_id and clean_id not in seen:
            seen.add(clean_id)
            item: dict[str, Any] = {
                "id": clean_id,
                "label": label.strip() or clean_id,
                "primary": bool(is_primary),
            }
            if bounds is not None:
                item["x"], item["y"], item["width"], item["height"] = bounds
            monitors.append(item)

    if plat.startswith("linux"):
        for query_fn in (_query_sway_monitors, _query_hyprland_monitors, _query_xrandr_monitors):
            entries = query_fn(which, run)
            if entries:
                for mon_id, label, bounds, is_pri in entries:
                    _add(mon_id, label, bounds, is_pri)
                break
    elif plat == "win32":
        added_win = False
        if sys.platform == "win32":
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=False)
                _enable_windows_dpi_awareness(user32)
                for mon_id, label, rect, is_pri in _enumerate_win32_monitors(user32):
                    _add(mon_id, label, rect, is_pri)
                    added_win = True
            except Exception:
                pass
        if not added_win:
            _add("primary", "Primary Monitor", None, True)
    elif plat == "darwin":
        _add("1", "Display 1 (Primary)", None, True)
        _add("2", "Display 2", None, False)
    return monitors


def _capture_wayland_raw_rgb(
    grim: str,
    window: WindowInfo,
    *,
    include_cursor: bool,
    target_monitor: str = "auto",
    scale: float = 0.60,
    max_width: int | None = None,
    fast_resize: bool = True,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> Any | None:
    """Fast Wayland capture via ``grim -t ppm -`` (skipping grim's slow ``-s`` Pixman scaler)."""
    pil_image = _load_pil_image()
    if pil_image is None:
        return None
    chosen_output = (
        target_monitor
        if (target_monitor and target_monitor not in ("auto", "primary"))
        else window.output_name
    )

    def _cmd(*, with_output: bool) -> list[str]:
        cmd = [grim, "-t", "ppm"]
        if include_cursor:
            cmd.append("-c")
        if with_output and chosen_output:
            cmd.extend(["-o", chosen_output])
        cmd.append("-")
        return cmd

    try:
        res = run(
            _cmd(with_output=True),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=2.5,
            check=False,
        )
        if (res.returncode != 0 or not res.stdout.startswith(b"P6")) and chosen_output:
            res = run(
                _cmd(with_output=False),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=2.5,
                check=False,
            )
        if res.returncode != 0 or not res.stdout.startswith(b"P6"):
            return None
        with pil_image.open(io.BytesIO(res.stdout)) as opened:
            w, h = opened.size
            if w <= 0 or h <= 0:
                return None
            if max_width is not None and max_width > 0:
                tw = max(320, min(w, int(max_width)))
            else:
                clamped_s = max(0.35, min(1.0, float(scale)))
                tw = max(320, min(w, int(w * clamped_s)))
            th = max(180, int(h * tw / w))
            if tw >= w and th >= h:
                return opened.convert("RGB")
            resampling = getattr(pil_image, "Resampling", pil_image)
            resample = resampling.NEAREST if fast_resize else resampling.BOX
            return opened.resize((tw, th), resample).convert("RGB")
    except Exception:
        return None


def _capture_wayland_preview(
    grim: str,
    window: WindowInfo,
    *,
    full_screen: bool,
    include_cursor: bool,
    target_monitor: str = "auto",
    quality: int = 80,
    scale: float = 0.65,
    max_width: int | None = None,
    run: Callable[..., subprocess.CompletedProcess[bytes]],
) -> tuple[bytes, str] | None:
    chosen_output = (
        target_monitor
        if (target_monitor and target_monitor not in ("auto", "primary"))
        else window.output_name
    )
    clamped_q = str(max(35, min(95, int(quality))))
    eff_scale = float(scale)
    if max_width is not None and max_width > 0:
        if window.rect is not None and window.rect[2] > 20:
            eff_scale = min(1.0, max(0.35, float(max_width) / float(window.rect[2])))
        elif max_width >= 1600:
            eff_scale = 1.0
        elif max_width >= 1200:
            eff_scale = max(eff_scale, 0.78)
    clamped_s = f"{max(0.35, min(1.0, eff_scale)):.2f}"

    def _build_cmd(*, with_output: bool) -> list[str]:
        cmd = [grim, "-s", clamped_s, "-t", "jpeg", "-q", clamped_q]
        if include_cursor:
            cmd.append("-c")
        if full_screen:
            if with_output and chosen_output:
                cmd.extend(["-o", chosen_output])
        elif window.rect is not None:
            x, y, w, h = window.rect
            if w > 20 and h > 20:
                cmd.extend(["-g", f"{x},{y} {w}x{h}"])
        cmd.append("-")
        return cmd

    try:
        res = run(
            _build_cmd(with_output=True),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=2.5,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            return res.stdout, "image/jpeg"
        if full_screen and chosen_output:
            fallback = run(
                _build_cmd(with_output=False),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=2.5,
                check=False,
            )
            if fallback.returncode == 0 and fallback.stdout:
                return fallback.stdout, "image/jpeg"
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _capture_x11_preview(
    im_import: str,
    window: WindowInfo,
    *,
    full_screen: bool,
    include_cursor: bool,
    target_monitor: str,
    quality: int,
    max_width: int = 1280,
    which: Callable[[str], str | None],
    run: Callable[..., subprocess.CompletedProcess[bytes]],
) -> tuple[bytes, str] | None:
    target = "root" if (full_screen or not window.wid) else str(window.wid)
    q_str = str(max(35, min(95, int(quality))))
    clamped_w = max(320, min(1920, int(max_width)))
    cmd = [im_import, "-window", target]
    if full_screen and target_monitor and target_monitor not in ("auto", "primary"):
        xrandr_bin = which("xrandr")
        if xrandr_bin:
            try:
                xr = subprocess.run(
                    [xrandr_bin, "--listactivemonitors"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=1.0,
                    check=False,
                )
                if xr.returncode == 0:
                    geo = parse_xrandr_monitor_geometries(xr.stdout).get(target_monitor)
                    if geo is not None:
                        gx, gy, gw, gh = geo
                        cmd.extend(["-crop", f"{gw}x{gh}+{gx}+{gy}"])
            except Exception:
                pass
    cmd.extend(["-resize", f"{clamped_w}x>", "-quality", q_str, "jpg:-"])
    try:
        res = run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=2.5, check=False)
        if res.returncode == 0 and res.stdout:
            data = res.stdout
            if include_cursor and full_screen and run is subprocess.run:
                pos = _query_x11_normalized_cursor()
                if pos is not None:
                    data = _overlay_cursor_on_jpeg(data, pos[0], pos[1])
            return data, "image/jpeg"
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def capture_window_preview(
    window: WindowInfo,
    *,
    full_screen: bool = False,
    include_cursor: bool = False,
    target_monitor: str = "auto",
    quality: int = 80,
    scale: float = 0.65,
    max_width: int | None = None,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> tuple[bytes, str] | None:
    """Capture a scaled screenshot of the active presentation window or full remote display."""
    plat = platform if platform is not None else sys.platform
    resolved_max_w = (
        max(320, min(1920, int(max_width)))
        if (max_width is not None and max_width > 0)
        else max(640, min(1920, int(1280 * max(0.5, min(1.5, scale / 0.72)))))
    )

    if plat == "win32":
        target_w = resolved_max_w if _load_pil_image() is not None else min(resolved_max_w, 960)
        raw_win = _capture_windows_foreground_raw(
            window,
            max_width=target_w,
            full_screen=full_screen,
            include_cursor=include_cursor,
            target_monitor=target_monitor,
            platform=plat,
        )
        return _encode_windows_dib_preview(*raw_win, quality=quality) if raw_win is not None else None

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
            cmd = [screencap, "-x"]
            if include_cursor:
                cmd.append("-C")
            if full_screen and target_monitor and target_monitor not in ("auto", "primary"):
                mon_idx = target_monitor.removeprefix("monitor:")
                if mon_idx.isdigit():
                    cmd.extend(["-D", mon_idx])
            cmd.extend(["-t", "jpg", str(tmp_path)])
            res = run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=2.5, check=False)
            if res.returncode == 0 and tmp_path.is_file():
                data = tmp_path.read_bytes()
                if data:
                    return transcode_preview_variant(
                        data, "image/jpeg", max_width=resolved_max_w, quality=quality
                    )
        except (OSError, subprocess.SubprocessError):
            return None
        finally:
            tmp_path.unlink(missing_ok=True)
        return None

    if plat.startswith("linux"):
        if grim and os.environ.get("WAYLAND_DISPLAY"):
            return _capture_wayland_preview(
                grim,
                window,
                full_screen=full_screen,
                include_cursor=include_cursor,
                target_monitor=target_monitor,
                quality=quality,
                scale=scale,
                max_width=resolved_max_w,
                run=run,
            )

        if im_import and os.environ.get("DISPLAY"):
            return _capture_x11_preview(
                im_import,
                window,
                full_screen=full_screen,
                include_cursor=include_cursor,
                target_monitor=target_monitor,
                quality=quality,
                max_width=resolved_max_w,
                which=which,
                run=run,
            )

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


def _detect_letterbox_crop(
    gray: bytes,
    width: int,
    height: int,
    *,
    content_aspect: float | None = None,
) -> tuple[float, float, float, float] | None:
    """Detect dark letterbox/pillarbox bars on a fullscreen slideshow capture."""
    if width < 16 or height < 16 or len(gray) < width * height:
        return None
    cap_aspect = float(width) / float(height)
    if (
        content_aspect is not None
        and 0.3 <= content_aspect <= 4.0
        and abs(cap_aspect - content_aspect) / max(cap_aspect, content_aspect) >= 0.03
    ):
        if cap_aspect < content_aspect:
            ch = float(width) / float(content_aspect)
            margin = max(0.0, (float(height) - ch) / (2.0 * float(height)))
            bar_rows = max(1, int(margin * height))
            top_mean = sum(gray[: bar_rows * width]) / float(bar_rows * width)
            bot_mean = sum(gray[(height - bar_rows) * width : height * width]) / float(bar_rows * width)
            if top_mean < 32.0 and bot_mean < 32.0 and margin < 0.38:
                return (0.0, margin, 1.0, 1.0 - margin)
        else:
            cw = float(height) * float(content_aspect)
            margin = max(0.0, (float(width) - cw) / (2.0 * float(width)))
            bar_cols = max(1, int(margin * width))
            left_sum = 0
            right_sum = 0
            for row in range(height):
                base = row * width
                left_sum += sum(gray[base : base + bar_cols])
                right_sum += sum(gray[base + width - bar_cols : base + width])
            denom = float(bar_cols * height)
            if (left_sum / denom) < 32.0 and (right_sum / denom) < 32.0 and margin < 0.38:
                return (margin, 0.0, 1.0 - margin, 1.0)
    # Fallback: trim uniform near-black top/bottom or left/right bars automatically.
    max_y_trim = int(height * 0.35)
    top_trim = 0
    while top_trim < max_y_trim:
        row_base = top_trim * width
        if (sum(gray[row_base : row_base + width]) / float(width)) < 14.0:
            top_trim += 1
        else:
            break
    bot_trim = 0
    while bot_trim < max_y_trim:
        row_base = (height - 1 - bot_trim) * width
        if (sum(gray[row_base : row_base + width]) / float(width)) < 14.0:
            bot_trim += 1
        else:
            break
    if top_trim >= 2 and bot_trim >= 2 and abs(top_trim - bot_trim) <= max(3, int(height * 0.05)):
        y0 = top_trim / float(height)
        y1 = 1.0 - (bot_trim / float(height))
        if (y1 - y0) >= 0.45:
            return (0.0, y0, 1.0, y1)
    return None


def compute_capture_signatures(
    data: bytes, content_type: str = "", *, content_aspect: float | None = None
) -> CaptureSignatures | None:
    """Decode capture once and extract aligned slide signatures plus a raw change-detection grid."""
    decoded = decode_grayscale_grid(data, content_type)
    if decoded is None:
        return None
    w, h, gray = decoded
    raw_grid = _compute_cell_means(gray, w, h)
    fitted_full: tuple[float, ...] | None = None
    fitted_center: tuple[float, ...] | None = None
    box = _detect_letterbox_crop(gray, w, h, content_aspect=content_aspect)
    if box is not None:
        x0, y0, x1, y1 = box
        bw = x1 - x0
        bh = y1 - y0
        fitted_full = compute_image_signature(gray, w, h, crop=box)
        fitted_center = compute_image_signature(
            gray,
            w,
            h,
            crop=(x0 + 0.15 * bw, y0 + 0.12 * bh, x0 + 0.85 * bw, y0 + 0.88 * bh),
        )
    return CaptureSignatures(
        full=_normalize_cells(raw_grid),
        center=compute_image_signature(gray, w, h, crop=(0.15, 0.12, 0.85, 0.88)),
        edit_wide=compute_image_signature(gray, w, h, crop=(0.13, 0.15, 0.97, 0.94)),
        edit_sidebar=compute_image_signature(gray, w, h, crop=(0.13, 0.15, 0.80, 0.94)),
        presenter_left=compute_image_signature(gray, w, h, crop=(0.03, 0.11, 0.52, 0.72)),
        raw_grid=raw_grid,
        fitted_full=fitted_full,
        fitted_center=fitted_center,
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
        force_cooldown_seconds: float = 0.25,
        capturer: Callable[[WindowInfo], tuple[bytes, str] | None] | None = None,
    ) -> None:
        self._min_interval = min_interval_seconds
        self._force_cooldown = max(0.0, force_cooldown_seconds)
        self.enabled = enabled
        self._custom_capturer = capturer
        self._lock = threading.Lock()
        self._capture_lock = threading.Lock()
        self._version = 1
        self._dirty = True
        self._urgent_dirty = False
        self._latest: PreviewFrame | None = None
        self._latest_max_width: int = 0
        self._variants: dict[tuple[int, str, int], PreviewFrame] = {}
        self._last_forced_at = 0.0
        self.target_monitor: str = "auto"

    def set_target_monitor(self, monitor_id: str) -> str:
        clean = (monitor_id or "auto").strip()[:64] or "auto"
        with self._lock:
            self.target_monitor = clean
            self._version += 1
            self._dirty = True
            self._urgent_dirty = True
            self._variants.clear()
            return self.target_monitor

    def _capture(
        self,
        window: WindowInfo,
        *,
        full_screen: bool = False,
        include_cursor: bool = False,
        quality: int = 80,
        scale: float = 0.65,
        max_width: int | None = None,
    ) -> tuple[bytes, str] | None:
        if self._custom_capturer is not None:
            return self._custom_capturer(window)
        with self._lock:
            mon = self.target_monitor
        return capture_window_preview(
            window,
            full_screen=full_screen,
            include_cursor=include_cursor,
            target_monitor=mon,
            quality=quality,
            scale=scale,
            max_width=max_width,
        )

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def invalidate(self, *, urgent: bool = False) -> int:
        """Mark the cached frame dirty and bump the preview version."""
        with self._lock:
            self._version += 1
            self._dirty = True
            if urgent:
                self._urgent_dirty = True
            self._variants.clear()
            return self._version

    def clear(self) -> None:
        """Release cached frame bytes from memory."""
        with self._lock:
            self._latest = None
            self._latest_max_width = 0
            self._variants.clear()
            self._dirty = True
            self._urgent_dirty = False

    def _build_tier_variant(
        self,
        base: PreviewFrame,
        *,
        tier: str,
        quality_override: int | None = None,
    ) -> PreviewFrame:
        spec = PREVIEW_TIERS[tier]
        max_w = int(spec["max_width"])
        target_q = (
            max(40, min(95, int(quality_override)))
            if quality_override is not None
            else int(spec["quality"])
        )
        key = (base.version, tier, target_q)
        with self._lock:
            hit = self._variants.get(key)
            if hit is not None:
                return hit
        if self._custom_capturer is not None and _load_pil_image() is None:
            out_data, out_ctype = base.data, base.content_type
        else:
            out_data, out_ctype = transcode_preview_variant(
                base.data, base.content_type, max_width=max_w, quality=target_q
            )
        variant = PreviewFrame(
            data=out_data,
            content_type=out_ctype,
            captured_at=base.captured_at,
            version=base.version,
            tier=tier,
        )
        with self._lock:
            if len(self._variants) >= 12:
                self._variants.clear()
            self._variants[key] = variant
        return variant

    def get_preview_with_etag(
        self,
        window: WindowInfo,
        *,
        force: bool = False,
        if_none_match: str | None = None,
        full_screen: bool = False,
        include_cursor: bool = False,
        tier: str | None = None,
        quality_override: int | None = None,
    ) -> tuple[PreviewFrame | None, bool, str]:
        """Return ``(frame, not_modified, etag)`` coalescing concurrent captures and tier variants."""
        if not self.enabled:
            return None, False, ""

        norm_tier = normalize_preview_tier(tier) if tier is not None else None
        req_max_w = int(PREVIEW_TIERS[norm_tier]["max_width"]) if norm_tier is not None else 1280
        req_quality = (
            max(40, min(95, int(quality_override)))
            if quality_override is not None
            else (int(PREVIEW_TIERS[norm_tier]["quality"]) if norm_tier is not None else 80)
        )

        def _maybe_serve_cached(
            cached_frame: PreviewFrame,
        ) -> tuple[PreviewFrame | None, bool, str]:
            if norm_tier is None:
                if if_none_match and cached_frame.etag in if_none_match:
                    return None, True, cached_frame.etag
                return cached_frame, False, cached_frame.etag
            variant = self._build_tier_variant(
                cached_frame, tier=norm_tier, quality_override=quality_override
            )
            if if_none_match and variant.etag in if_none_match:
                return None, True, variant.etag
            return variant, False, variant.etag

        serve_cached: PreviewFrame | None = None
        now = time.monotonic()
        with self._lock:
            cached = self._latest
            dirty = self._dirty
            urgent_dirty = self._urgent_dirty
            needs_higher_res = (
                self._custom_capturer is None
                and cached is not None
                and norm_tier is not None
                and self._latest_max_width > 0
                and req_max_w > self._latest_max_width
            )
            force_throttled = (
                force
                and self._force_cooldown > 0.0
                and self._last_forced_at > 0.0
                and (now - self._last_forced_at) < self._force_cooldown
            )
            effective_force = force and not force_throttled
            recently_captured = (
                cached is not None
                and not urgent_dirty
                and (now - cached.captured_at) < self._min_interval
            )
            if (
                not effective_force
                and not needs_higher_res
                and cached is not None
                and (not dirty or recently_captured)
            ):
                serve_cached = cached
        if serve_cached is not None:
            return _maybe_serve_cached(serve_cached)

        with self._capture_lock:
            now = time.monotonic()
            serve_cached = None
            with self._lock:
                cached = self._latest
                dirty = self._dirty
                urgent_dirty = self._urgent_dirty
                target_version = self._version
                needs_higher_res = (
                    self._custom_capturer is None
                    and cached is not None
                    and norm_tier is not None
                    and self._latest_max_width > 0
                    and req_max_w > self._latest_max_width
                )
                force_throttled = (
                    force
                    and self._force_cooldown > 0.0
                    and self._last_forced_at > 0.0
                    and (now - self._last_forced_at) < self._force_cooldown
                )
                effective_force = force and not force_throttled
                recently_captured = (
                    cached is not None
                    and not urgent_dirty
                    and (now - cached.captured_at) < self._min_interval
                )
                if (
                    not effective_force
                    and not needs_higher_res
                    and cached is not None
                    and (not dirty or recently_captured)
                ):
                    serve_cached = cached
            if serve_cached is not None:
                return _maybe_serve_cached(serve_cached)

            capture_max_w = max(req_max_w, 1280) if norm_tier is not None else 1280
            captured = self._capture(
                window,
                full_screen=full_screen,
                include_cursor=include_cursor,
                quality=max(req_quality, 86) if norm_tier is not None else req_quality,
                max_width=capture_max_w,
            )
            if captured is None:
                return None, False, ""

            captured_at = time.monotonic()
            with self._lock:
                if effective_force:
                    self._last_forced_at = captured_at
                    if self._latest is not None and captured[0] != self._latest.data:
                        self._version += 1
                        target_version = self._version
                frame = PreviewFrame(
                    data=captured[0],
                    content_type=captured[1],
                    captured_at=captured_at,
                    version=target_version,
                )
                if self._version == target_version:
                    self._dirty = False
                    self._urgent_dirty = False
                if self._latest is None or frame.version >= self._latest.version:
                    self._latest = frame
                    self._latest_max_width = capture_max_w
                    self._variants.clear()
                else:
                    frame = self._latest
            if norm_tier is not None:
                variant = self._build_tier_variant(
                    frame, tier=norm_tier, quality_override=quality_override
                )
                return variant, False, variant.etag
            return frame, False, frame.etag

    def get_preview(
        self,
        window: WindowInfo,
        *,
        force: bool = False,
        if_none_match: str | None = None,
        full_screen: bool = False,
        include_cursor: bool = False,
        tier: str | None = None,
        quality_override: int | None = None,
    ) -> tuple[PreviewFrame | None, bool]:
        """Return ``(frame, not_modified)`` without re-capturing when state is unchanged."""
        frame, not_modified, _etag = self.get_preview_with_etag(
            window,
            force=force,
            if_none_match=if_none_match,
            full_screen=full_screen,
            include_cursor=include_cursor,
            tier=tier,
            quality_override=quality_override,
        )
        return frame, not_modified

    def store_if_changed_with_sigs(
        self,
        window: WindowInfo,
        *,
        prev_grid: Sequence[float] | None = None,
        full_screen: bool = False,
        include_cursor: bool = False,
        skip_visual_dedup: bool = False,
        compute_sigs: bool = False,
        content_aspect: float | None = None,
        blocking: bool = True,
        quality: int = 80,
        scale: float = 0.65,
    ) -> tuple[PreviewFrame | None, bool, tuple[float, ...] | None, CaptureSignatures | None]:
        """Capture one frame serialized under ``_capture_lock`` and optionally return signatures."""
        fallback_grid = tuple(prev_grid) if prev_grid is not None else None
        if not self.enabled:
            return None, False, fallback_grid, None

        if not self._capture_lock.acquire(blocking=blocking):
            return None, False, fallback_grid, None
        try:
            captured = self._capture(
                window,
                full_screen=full_screen,
                include_cursor=include_cursor,
                quality=quality,
                scale=scale,
            )
            if captured is None:
                return None, False, fallback_grid, None
            raw_bytes, ctype = captured

            with self._lock:
                latest = self._latest
            if (
                latest is not None
                and raw_bytes == latest.data
                and (skip_visual_dedup or prev_grid is not None)
                and not compute_sigs
            ):
                return latest, False, fallback_grid, None

            new_grid: tuple[float, ...] | None = None
            cap_sigs: CaptureSignatures | None = None
            if compute_sigs:
                cap_sigs = compute_capture_signatures(raw_bytes, ctype, content_aspect=content_aspect)
                new_grid = cap_sigs.raw_grid if cap_sigs is not None else None
            elif not skip_visual_dedup:
                decoded = decode_grayscale_grid(raw_bytes, ctype)
                new_grid = (
                    _compute_cell_means(decoded[2], decoded[0], decoded[1])
                    if decoded is not None
                    else None
                )

            if not skip_visual_dedup:
                if latest is not None and raw_bytes == latest.data:
                    return latest, False, new_grid, cap_sigs
                if (
                    latest is not None
                    and prev_grid is not None
                    and new_grid is not None
                    and frames_visually_similar(prev_grid, new_grid)
                ):
                    return latest, False, new_grid, cap_sigs

            with self._lock:
                self._version += 1
                frame = PreviewFrame(
                    data=raw_bytes,
                    content_type=ctype,
                    captured_at=time.monotonic(),
                    version=self._version,
                )
                self._latest = frame
                self._variants.clear()
                self._dirty = False
                self._urgent_dirty = False
            return frame, True, new_grid, cap_sigs
        finally:
            self._capture_lock.release()

    def capture_remote_rgb_frame(
        self,
        window: WindowInfo,
        *,
        quality: int = 64,
        scale: float = 0.60,
        max_width: int | None = None,
        fast_resize: bool = True,
        encode_jpeg_data: bool = True,
        blocking: bool = False,
    ) -> PreviewFrame | None:
        """Fast-path remote capture avoiding double JPEG encode/decode when possible."""
        if not self.enabled or not self._capture_lock.acquire(blocking=blocking):
            return None
        try:
            with self._lock:
                mon = self.target_monitor
            rgb_img: Any = None
            raw_bytes: bytes = b""
            ctype = "image/jpeg"

            if (
                self._custom_capturer is None
                and sys.platform.startswith("linux")
                and os.environ.get("WAYLAND_DISPLAY")
            ):
                grim, _im, _sc = _resolve_default_capture_bins()
                if grim:
                    rgb_img = _capture_wayland_raw_rgb(
                        grim,
                        window,
                        include_cursor=True,
                        target_monitor=mon,
                        scale=scale,
                        max_width=max_width,
                        fast_resize=fast_resize,
                    )
            if rgb_img is not None:
                if encode_jpeg_data:
                    buf = io.BytesIO()
                    rgb_img.save(
                        buf,
                        format="JPEG",
                        quality=max(38, min(90, int(quality))),
                        subsampling="4:2:0",
                        optimize=False,
                    )
                    raw_bytes = buf.getvalue()
                with self._lock:
                    self._version += 1
                    frame = PreviewFrame(
                        data=raw_bytes,
                        content_type=ctype,
                        captured_at=time.monotonic(),
                        version=self._version,
                        rgb_image=rgb_img,
                    )
                    if raw_bytes:
                        self._latest = frame
                        self._latest_max_width = max_width or rgb_img.width
                        self._variants.clear()
                        self._dirty = False
                        self._urgent_dirty = False
                return frame

            captured = self._capture(
                window,
                full_screen=True,
                include_cursor=True,
                quality=quality,
                scale=scale,
                max_width=max_width,
            )
            if captured is None:
                return None
            pil_image = _load_pil_image()
            decoded_rgb: Any = None
            if pil_image is not None and captured[0]:
                with contextlib.suppress(Exception), pil_image.open(io.BytesIO(captured[0])) as op:
                    decoded_rgb = op.convert("RGB")
            with self._lock:
                self._version += 1
                frame = PreviewFrame(
                    data=captured[0],
                    content_type=captured[1],
                    captured_at=time.monotonic(),
                    version=self._version,
                    rgb_image=decoded_rgb,
                )
                self._latest = frame
                self._latest_max_width = max_width or (decoded_rgb.width if decoded_rgb else 0)
                self._variants.clear()
                self._dirty = False
                self._urgent_dirty = False
            return frame
        finally:
            self._capture_lock.release()

    def store_if_changed(
        self,
        window: WindowInfo,
        *,
        prev_grid: Sequence[float] | None = None,
        full_screen: bool = False,
        include_cursor: bool = False,
        skip_visual_dedup: bool = False,
        blocking: bool = True,
        quality: int = 80,
        scale: float = 0.65,
    ) -> tuple[PreviewFrame | None, bool, tuple[float, ...] | None]:
        """Capture one frame and update the cached version only if screen pixels changed."""
        frame, changed, new_grid, _sigs = self.store_if_changed_with_sigs(
            window,
            prev_grid=prev_grid,
            full_screen=full_screen,
            include_cursor=include_cursor,
            skip_visual_dedup=skip_visual_dedup,
            compute_sigs=False,
            blocking=blocking,
            quality=quality,
            scale=scale,
        )
        return frame, changed, new_grid


PSF2_MAGIC = b"PSF2"
PSF2_FLAG_KEYFRAME = 0x01
PSF2_FLAG_JPEG = 0x02
_PSF2_HEADER_STRUCT = struct.Struct("!4sBIHHB")
_PSF2_RECT_STRUCT = struct.Struct("!HHHHI")


def encode_psf2_packet(
    version: int,
    width: int,
    height: int,
    rects: Sequence[tuple[int, int, int, int, bytes]],
    *,
    keyframe: bool,
) -> bytes:
    """Pack dirty-tile or keyframe JPEG rectangles into a compact ``PSF2`` binary WS packet."""
    flags = PSF2_FLAG_JPEG | (PSF2_FLAG_KEYFRAME if keyframe else 0)
    capped = rects[:255]
    parts = [
        _PSF2_HEADER_STRUCT.pack(
            PSF2_MAGIC,
            flags,
            int(version) & 0xFFFFFFFF,
            int(width) & 0xFFFF,
            int(height) & 0xFFFF,
            len(capped),
        )
    ]
    for x, y, w, h, payload in capped:
        parts.append(
            _PSF2_RECT_STRUCT.pack(
                int(x) & 0xFFFF,
                int(y) & 0xFFFF,
                int(w) & 0xFFFF,
                int(h) & 0xFFFF,
                len(payload),
            )
        )
        parts.append(payload)
    return b"".join(parts)


def decode_psf2_packet(
    packet: bytes,
) -> tuple[int, int, int, bool, list[tuple[int, int, int, int, bytes]]] | None:
    """Decode a ``PSF2`` binary packet into ``(version, width, height, keyframe, rects)``."""
    if len(packet) < _PSF2_HEADER_STRUCT.size:
        return None
    magic, flags, version, width, height, count = _PSF2_HEADER_STRUCT.unpack_from(packet, 0)
    if magic != PSF2_MAGIC or width <= 0 or height <= 0:
        return None
    offset = _PSF2_HEADER_STRUCT.size
    rects: list[tuple[int, int, int, int, bytes]] = []
    for _ in range(count):
        if offset + _PSF2_RECT_STRUCT.size > len(packet):
            return None
        x, y, w, h, plen = _PSF2_RECT_STRUCT.unpack_from(packet, offset)
        offset += _PSF2_RECT_STRUCT.size
        if offset + plen > len(packet):
            return None
        rects.append((x, y, w, h, packet[offset : offset + plen]))
        offset += plen
    return version, width, height, bool(flags & PSF2_FLAG_KEYFRAME), rects


def _merge_dirty_tile_grid(
    dirty: list[list[bool]],
    cols: int,
    rows: int,
    width: int,
    height: int,
) -> list[tuple[int, int, int, int]]:
    """Coalesce adjacent dirty grid cells into minimal pixel bounding rectangles."""
    visited = [[False] * cols for _ in range(rows)]
    rects: list[tuple[int, int, int, int]] = []
    for r in range(rows):
        for c in range(cols):
            if not dirty[r][c] or visited[r][c]:
                continue
            c_end = c + 1
            while c_end < cols and dirty[r][c_end] and not visited[r][c_end]:
                c_end += 1
            r_end = r + 1
            while r_end < rows and all(
                dirty[r_end][cc] and not visited[r_end][cc] for cc in range(c, c_end)
            ):
                r_end += 1
            for rr in range(r, r_end):
                for cc in range(c, c_end):
                    visited[rr][cc] = True
            x0 = (c * width) // cols
            y0 = (r * height) // rows
            x1 = (c_end * width) // cols
            y1 = (r_end * height) // rows
            if x1 > x0 and y1 > y0:
                rects.append((x0, y0, x1 - x0, y1 - y0))
    return rects


class RemoteTileStreamEncoder:
    """CRD-inspired dirty-tile delta encoder producing compact ``PSF2`` WebSocket packets."""

    def __init__(
        self,
        *,
        cols: int = 8,
        rows: int = 6,
        pixel_threshold: int = 4,
        keyframe_ratio: float = 0.58,
    ) -> None:
        self._cols = max(2, cols)
        self._rows = max(2, rows)
        self._pixel_threshold = max(1, pixel_threshold)
        self._keyframe_ratio = keyframe_ratio
        self._lock = threading.Lock()
        self._prev_rgb: Any = None
        self._prev_size: tuple[int, int] = (0, 0)

    def reset(self) -> None:
        with self._lock:
            self._prev_rgb = None
            self._prev_size = (0, 0)

    def _find_dirty_grid(
        self, prev_rgb: Any, cur_rgb: Any, width: int, height: int
    ) -> tuple[list[list[bool]], int]:
        from PIL import ImageChops

        diff_gray = ImageChops.difference(prev_rgb, cur_rgb).convert("L")
        bbox = diff_gray.getbbox()
        if bbox is None:
            return [], 0
        bx0, by0, bx1, by1 = bbox
        cols, rows = self._cols, self._rows
        r_start = max(0, (by0 * rows) // height)
        r_end = min(rows, ((by1 * rows) + height - 1) // height)
        c_start = max(0, (bx0 * cols) // width)
        c_end = min(cols, ((bx1 * cols) + width - 1) // width)
        dirty = [[False] * cols for _ in range(rows)]
        dirty_count = 0
        thresh = self._pixel_threshold
        for r in range(r_start, r_end):
            y0 = (r * height) // rows
            y1 = ((r + 1) * height) // rows
            for c in range(c_start, c_end):
                x0 = (c * width) // cols
                x1 = ((c + 1) * width) // cols
                extrema: Any = diff_gray.crop((x0, y0, x1, y1)).getextrema()
                max_diff = int(extrema[1]) if isinstance(extrema, tuple) else int(extrema)
                if max_diff >= thresh:
                    dirty[r][c] = True
                    dirty_count += 1
        return dirty, dirty_count

    def encode_frame(
        self,
        frame: PreviewFrame,
        *,
        tile_quality: int = 64,
        force_keyframe: bool = False,
        include_keyframe: bool = True,
    ) -> tuple[bytes | None, bytes] | None:
        """Return ``(delta_or_none, keyframe_packet)`` or ``None`` when Pillow is unavailable."""
        pil_image = _load_pil_image()
        if pil_image is None:
            return None
        if frame.rgb_image is not None:
            cur_rgb = frame.rgb_image
        else:
            try:
                with pil_image.open(io.BytesIO(frame.data)) as opened:
                    cur_rgb = opened.convert("RGB")
            except Exception:
                return None

        width, height = cur_rgb.size
        if width <= 0 or height <= 0:
            return None

        q = max(40, min(90, int(tile_quality)))

        def _make_keyframe() -> bytes:
            if frame.content_type == "image/jpeg" and frame.data:
                full_jpeg = frame.data
            else:
                buf = io.BytesIO()
                cur_rgb.save(buf, format="JPEG", quality=q, subsampling="4:2:0", optimize=False)
                full_jpeg = buf.getvalue()
            return encode_psf2_packet(
                frame.version,
                width,
                height,
                [(0, 0, width, height, full_jpeg)],
                keyframe=True,
            )

        with self._lock:
            prev_rgb = self._prev_rgb
            prev_size = self._prev_size
            self._prev_rgb = cur_rgb
            self._prev_size = (width, height)

        if force_keyframe or prev_rgb is None or prev_size != (width, height):
            kf_pkt = _make_keyframe()
            return kf_pkt, kf_pkt

        dirty, dirty_count = self._find_dirty_grid(prev_rgb, cur_rgb, width, height)
        if dirty_count == 0:
            return None, b""
        if (dirty_count / (self._cols * self._rows)) >= self._keyframe_ratio:
            kf_pkt = _make_keyframe()
            return kf_pkt, kf_pkt

        merged = _merge_dirty_tile_grid(dirty, self._cols, self._rows, width, height)
        rect_payloads: list[tuple[int, int, int, int, bytes]] = []
        for rx, ry, rw, rh in merged:
            rbuf = io.BytesIO()
            cur_rgb.crop((rx, ry, rx + rw, ry + rh)).save(
                rbuf, format="JPEG", quality=q, subsampling="4:2:0", optimize=False
            )
            rect_payloads.append((rx, ry, rw, rh, rbuf.getvalue()))

        delta_pkt = encode_psf2_packet(frame.version, width, height, rect_payloads, keyframe=False)
        if not include_keyframe:
            return delta_pkt, b""
        kf_pkt = _make_keyframe()
        if len(delta_pkt) >= int(len(kf_pkt) * 0.92):
            return kf_pkt, kf_pkt
        return delta_pkt, kf_pkt
