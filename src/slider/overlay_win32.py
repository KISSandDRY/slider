"""Pure-ctypes Win32 click-through layered window + GDI+ visual laser & paint overlay.

Uses built-in Windows DLLs (``user32.dll``, ``gdi32.dll``, ``gdiplus.dll``, ``kernel32.dll``)
with explicit 64-bit ``ctypes`` handle signatures (``c_void_p``) so zero third-party packages
are required. The rendering helper and API binding helper are cross-platform testable on Linux.
"""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import ctypes
import logging
import sys
import threading
from typing import Any

logger = logging.getLogger(__name__)

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0
BI_RGB = 0

SM_CXSCREEN = 0
SM_CYSCREEN = 1

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_HOTKEY = 0x0312
WM_APP_RENDER = 0x8001
WM_APP_MONITOR = 0x8002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
VK_X = 0x58
PANIC_HOTKEY_ID = 0x534C  # 'SL' -> Ctrl+Shift+Alt+X global panic clear

SMOOTHING_MODE_ANTIALIAS = 4
LINE_CAP_ROUND = 2
LINE_JOIN_ROUND = 2


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_int32), ("cy", ctypes.c_int32)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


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


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", ctypes.c_uint32 * 3),
    ]


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", ctypes.c_uint32),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", ctypes.c_int),
        ("SuppressExternalCodecs", ctypes.c_int),
    ]


class _PointF(ctypes.Structure):
    _fields_ = [("x", ctypes.c_float), ("y", ctypes.c_float)]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint32),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint32),
        ("pt", _POINT),
    ]


def hex_to_argb(color: str, alpha_byte: int = 255) -> int:
    """Convert ``#rrggbb`` and alpha byte ``[0, 255]`` into a 32-bit GDI+ ARGB integer."""
    a = max(0, min(255, int(alpha_byte)))
    raw = color.strip().lstrip("#")
    if len(raw) != 6:
        return (a << 24) | 0xEF4444
    try:
        rgb = int(raw, 16)
    except ValueError:
        rgb = 0xEF4444
    return (a << 24) | (rgb & 0xFFFFFF)


def bind_win32_overlay_apis(
    user32: Any,
    gdi32: Any,
    gdiplus: Any,
    kernel32: Any,
) -> None:
    """Bind explicit 64-bit-safe ``argtypes``/``restype`` signatures on Win32 overlay DLLs."""
    kernel32.GetModuleHandleW.argtypes = (ctypes.c_wchar_p,)
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p

    user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetDC.argtypes = (ctypes.c_void_p,)
    user32.GetDC.restype = ctypes.c_void_p
    user32.ReleaseDC.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    user32.ReleaseDC.restype = ctypes.c_int
    user32.CreateWindowExW.argtypes = (
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )
    user32.CreateWindowExW.restype = ctypes.c_void_p
    user32.DestroyWindow.argtypes = (ctypes.c_void_p,)
    user32.DestroyWindow.restype = ctypes.c_int
    user32.PostMessageW.argtypes = (
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    )
    user32.PostMessageW.restype = ctypes.c_int
    user32.PostQuitMessage.argtypes = (ctypes.c_int,)
    user32.PostQuitMessage.restype = None
    user32.DefWindowProcW.argtypes = (
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    )
    user32.DefWindowProcW.restype = ctypes.c_ssize_t
    if hasattr(user32, "RegisterClassExW"):
        user32.RegisterClassExW.argtypes = (ctypes.c_void_p,)
        user32.RegisterClassExW.restype = ctypes.c_uint16
    if hasattr(user32, "UnregisterClassW"):
        user32.UnregisterClassW.argtypes = (ctypes.c_wchar_p, ctypes.c_void_p)
        user32.UnregisterClassW.restype = ctypes.c_int
    if hasattr(user32, "GetMessageW"):
        user32.GetMessageW.argtypes = (
            ctypes.POINTER(_MSG),
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
        )
        user32.GetMessageW.restype = ctypes.c_int
    if hasattr(user32, "TranslateMessage"):
        user32.TranslateMessage.argtypes = (ctypes.POINTER(_MSG),)
        user32.TranslateMessage.restype = ctypes.c_int
    if hasattr(user32, "DispatchMessageW"):
        user32.DispatchMessageW.argtypes = (ctypes.POINTER(_MSG),)
        user32.DispatchMessageW.restype = ctypes.c_ssize_t
    if hasattr(user32, "RegisterHotKey"):
        user32.RegisterHotKey.argtypes = (
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_uint32,
            ctypes.c_uint32,
        )
        user32.RegisterHotKey.restype = ctypes.c_int
    if hasattr(user32, "UnregisterHotKey"):
        user32.UnregisterHotKey.argtypes = (ctypes.c_void_p, ctypes.c_int)
        user32.UnregisterHotKey.restype = ctypes.c_int
    if hasattr(user32, "SetWindowPos"):
        user32.SetWindowPos.argtypes = (
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint32,
        )
        user32.SetWindowPos.restype = ctypes.c_int
    if hasattr(user32, "GetMonitorInfoW"):
        user32.GetMonitorInfoW.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
        user32.GetMonitorInfoW.restype = ctypes.c_int
    if hasattr(user32, "EnumDisplayMonitors"):
        user32.EnumDisplayMonitors.argtypes = (
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ssize_t,
        )
        user32.EnumDisplayMonitors.restype = ctypes.c_int
    user32.UpdateLayeredWindow.argtypes = (
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(_POINT),
        ctypes.POINTER(_SIZE),
        ctypes.c_void_p,
        ctypes.POINTER(_POINT),
        ctypes.c_uint32,
        ctypes.POINTER(_BLENDFUNCTION),
        ctypes.c_uint32,
    )
    user32.UpdateLayeredWindow.restype = ctypes.c_int

    gdi32.CreateCompatibleDC.argtypes = (ctypes.c_void_p,)
    gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
    gdi32.DeleteDC.argtypes = (ctypes.c_void_p,)
    gdi32.DeleteDC.restype = ctypes.c_int
    gdi32.CreateDIBSection.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(_BITMAPINFO),
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.c_uint32,
    )
    gdi32.CreateDIBSection.restype = ctypes.c_void_p
    gdi32.SelectObject.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    gdi32.SelectObject.restype = ctypes.c_void_p
    gdi32.DeleteObject.argtypes = (ctypes.c_void_p,)
    gdi32.DeleteObject.restype = ctypes.c_int

    gdiplus.GdiplusStartup.argtypes = (
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(_GdiplusStartupInput),
        ctypes.c_void_p,
    )
    gdiplus.GdiplusStartup.restype = ctypes.c_int
    gdiplus.GdiplusShutdown.argtypes = (ctypes.c_void_p,)
    gdiplus.GdiplusShutdown.restype = None
    gdiplus.GdipCreateFromHDC.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    gdiplus.GdipCreateFromHDC.restype = ctypes.c_int
    gdiplus.GdipDeleteGraphics.argtypes = (ctypes.c_void_p,)
    gdiplus.GdipDeleteGraphics.restype = ctypes.c_int
    gdiplus.GdipGraphicsClear.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    gdiplus.GdipGraphicsClear.restype = ctypes.c_int
    gdiplus.GdipSetSmoothingMode.argtypes = (ctypes.c_void_p, ctypes.c_int)
    gdiplus.GdipSetSmoothingMode.restype = ctypes.c_int
    gdiplus.GdipCreatePen1.argtypes = (
        ctypes.c_uint32,
        ctypes.c_float,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
    )
    gdiplus.GdipCreatePen1.restype = ctypes.c_int
    gdiplus.GdipSetPenStartCap.argtypes = (ctypes.c_void_p, ctypes.c_int)
    gdiplus.GdipSetPenStartCap.restype = ctypes.c_int
    gdiplus.GdipSetPenEndCap.argtypes = (ctypes.c_void_p, ctypes.c_int)
    gdiplus.GdipSetPenEndCap.restype = ctypes.c_int
    gdiplus.GdipSetPenLineJoin.argtypes = (ctypes.c_void_p, ctypes.c_int)
    gdiplus.GdipSetPenLineJoin.restype = ctypes.c_int
    gdiplus.GdipDrawLines.argtypes = (
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(_PointF),
        ctypes.c_int,
    )
    gdiplus.GdipDrawLines.restype = ctypes.c_int
    gdiplus.GdipDeletePen.argtypes = (ctypes.c_void_p,)
    gdiplus.GdipDeletePen.restype = ctypes.c_int
    gdiplus.GdipCreateSolidFill.argtypes = (ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p))
    gdiplus.GdipCreateSolidFill.restype = ctypes.c_int
    gdiplus.GdipFillEllipse.argtypes = (
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_float,
        ctypes.c_float,
        ctypes.c_float,
        ctypes.c_float,
    )
    gdiplus.GdipFillEllipse.restype = ctypes.c_int
    gdiplus.GdipDeleteBrush.argtypes = (ctypes.c_void_p,)
    gdiplus.GdipDeleteBrush.restype = ctypes.c_int


def _fit_content_rect(
    width: int, height: int, content_aspect: float | None
) -> tuple[float, float, int, int]:
    """Fit a slide with *content_aspect* inside *(width, height)* (letterbox/pillarbox)."""
    if content_aspect is None or content_aspect <= 0 or width <= 0 or height <= 0:
        return 0.0, 0.0, max(1, width), max(1, height)
    mon_ar = float(width) / float(height)
    if abs(mon_ar - content_aspect) < 0.015:
        return 0.0, 0.0, width, height
    if content_aspect > mon_ar:
        cw = width
        ch = max(1, round(width / content_aspect))
        return 0.0, (height - ch) * 0.5, cw, ch
    ch = height
    cw = max(1, round(height * content_aspect))
    return (width - cw) * 0.5, 0.0, cw, ch


def _draw_gdiplus_stroke(
    gdiplus: Any,
    graphics: Any,
    stroke: dict[str, Any],
    width: int,
    height: int,
    scale: float,
    ox: float = 0.0,
    oy: float = 0.0,
) -> None:
    pts = stroke.get("points") or []
    if not pts:
        return
    is_hl = stroke.get("tool") == "highlighter"
    argb = hex_to_argb(str(stroke.get("color", "#ef4444")), 92 if is_hl else 242)
    lw = max(2.0, float(stroke.get("width", 0.005)) * scale)

    if len(pts) == 1:
        p0 = float(pts[0][2]) if len(pts[0]) >= 3 else 1.0
        diam = max(2.0, lw * p0)
        brush = ctypes.c_void_p()
        if gdiplus.GdipCreateSolidFill(argb, ctypes.byref(brush)) == 0 and brush.value:
            try:
                cx = ox + float(pts[0][0]) * width
                cy = oy + float(pts[0][1]) * height
                gdiplus.GdipFillEllipse(graphics, brush, cx - diam / 2.0, cy - diam / 2.0, diam, diam)
            finally:
                gdiplus.GdipDeleteBrush(brush)
        return

    has_pressure = any(len(p) >= 3 for p in pts)
    if not has_pressure:
        pen = ctypes.c_void_p()
        if gdiplus.GdipCreatePen1(argb, lw, 2, ctypes.byref(pen)) != 0 or not pen.value:
            return
        try:
            gdiplus.GdipSetPenStartCap(pen, LINE_CAP_ROUND)
            gdiplus.GdipSetPenEndCap(pen, LINE_CAP_ROUND)
            gdiplus.GdipSetPenLineJoin(pen, LINE_JOIN_ROUND)
            if len(pts) >= 3:
                # Smooth midpoint quadratic Bezier subdivision (3 steps/curve) for crisp strokes
                smooth_pts: list[_PointF] = []
                cur_x = ox + float(pts[0][0]) * width
                cur_y = oy + float(pts[0][1]) * height
                smooth_pts.append(_PointF(cur_x, cur_y))
                for idx in range(1, len(pts) - 1):
                    qx = ox + float(pts[idx][0]) * width
                    qy = oy + float(pts[idx][1]) * height
                    nx = (qx + ox + float(pts[idx + 1][0]) * width) * 0.5
                    ny = (qy + oy + float(pts[idx + 1][1]) * height) * 0.5
                    for t in (1.0 / 3.0, 2.0 / 3.0, 1.0):
                        u = 1.0 - t
                        sx = u * u * cur_x + 2.0 * u * t * qx + t * t * nx
                        sy = u * u * cur_y + 2.0 * u * t * qy + t * t * ny
                        smooth_pts.append(_PointF(sx, sy))
                    cur_x, cur_y = nx, ny
                smooth_pts.append(
                    _PointF(ox + float(pts[-1][0]) * width, oy + float(pts[-1][1]) * height)
                )
                arr = (_PointF * len(smooth_pts))(*smooth_pts)
                gdiplus.GdipDrawLines(graphics, pen, arr, len(smooth_pts))
            else:
                arr = (_PointF * len(pts))(
                    *(_PointF(ox + float(p[0]) * width, oy + float(p[1]) * height) for p in pts)
                )
                gdiplus.GdipDrawLines(graphics, pen, arr, len(pts))
        finally:
            gdiplus.GdipDeletePen(pen)
        return

    # Variable-pressure per-segment rendering (preserves stylus pressure modulation).
    for idx in range(len(pts) - 1):
        a = pts[idx]
        b = pts[idx + 1]
        pa = float(a[2]) if len(a) >= 3 else 1.0
        pb = float(b[2]) if len(b) >= 3 else 1.0
        seg_w = max(1.5, lw * ((pa + pb) * 0.5))
        seg_pen = ctypes.c_void_p()
        if gdiplus.GdipCreatePen1(argb, seg_w, 2, ctypes.byref(seg_pen)) != 0 or not seg_pen.value:
            continue
        try:
            gdiplus.GdipSetPenStartCap(seg_pen, LINE_CAP_ROUND)
            gdiplus.GdipSetPenEndCap(seg_pen, LINE_CAP_ROUND)
            gdiplus.GdipSetPenLineJoin(seg_pen, LINE_JOIN_ROUND)
            seg_arr = (_PointF * 2)(
                _PointF(ox + float(a[0]) * width, oy + float(a[1]) * height),
                _PointF(ox + float(b[0]) * width, oy + float(b[1]) * height),
            )
            gdiplus.GdipDrawLines(graphics, seg_pen, seg_arr, 2)
        finally:
            gdiplus.GdipDeletePen(seg_pen)


def _draw_gdiplus_author_pills(
    gdiplus: Any,
    graphics: Any,
    active_drawers: list[dict[str, Any]],
    width: int,
    height: int,
    scale: float,
    ox: float = 0.0,
    oy: float = 0.0,
) -> None:
    """Draw a compact colored Miro-style author indicator dot/pill near active stroke tips."""
    if not active_drawers:
        return
    badge_r = max(6.0, scale * 0.008)
    for drawer in active_drawers[:6]:
        if not str(drawer.get("client_name") or "").strip():
            continue
        color = str(drawer.get("color", "#3b82f6"))
        cx = ox + min(
            max(badge_r + 6.0, float(drawer.get("x", 0.5)) * width + 14.0), width - badge_r - 6.0
        )
        cy = oy + min(
            max(badge_r + 6.0, float(drawer.get("y", 0.5)) * height - 14.0), height - badge_r - 6.0
        )
        argb = hex_to_argb(color, 235)
        brush = ctypes.c_void_p()
        if gdiplus.GdipCreateSolidFill(argb, ctypes.byref(brush)) == 0 and brush.value:
            try:
                gdiplus.GdipFillEllipse(
                    graphics, brush, cx - badge_r, cy - badge_r, badge_r * 2.0, badge_r * 2.0
                )
            finally:
                gdiplus.GdipDeleteBrush(brush)


def _draw_gdiplus_laser(
    gdiplus: Any,
    graphics: Any,
    laser: dict[str, Any],
    width: int,
    height: int,
    scale: float,
    ox: float = 0.0,
    oy: float = 0.0,
) -> None:
    if not laser.get("active"):
        return
    color = str(laser.get("color", "#ef4444"))
    size_mul = max(0.5, min(2.2, float(laser.get("size", 1.0))))
    outer_r = max(10.0, scale * 0.022 * size_mul)
    lx = ox + float(laser.get("x", 0.5)) * width
    ly = oy + float(laser.get("y", 0.5)) * height
    rings = (
        (outer_r, hex_to_argb(color, 65)),
        (outer_r * 0.62, hex_to_argb(color, 170)),
        (outer_r * 0.34, hex_to_argb(color, 245)),
        (outer_r * 0.16, 0xFFFDF2F2),
    )
    for radius, argb in rings:
        brush = ctypes.c_void_p()
        if gdiplus.GdipCreateSolidFill(argb, ctypes.byref(brush)) == 0 and brush.value:
            try:
                gdiplus.GdipFillEllipse(
                    graphics, brush, lx - radius, ly - radius, radius * 2.0, radius * 2.0
                )
            finally:
                gdiplus.GdipDeleteBrush(brush)


def render_overlay_to_graphics(
    gdiplus: Any,
    graphics: Any,
    width: int,
    height: int,
    strokes: list[dict[str, Any]],
    laser: dict[str, Any],
    active_drawers: list[dict[str, Any]] | None = None,
    content_aspect: float | None = None,
) -> None:
    """Clear *graphics* to transparent and draw highlighters, pen strokes, author pills, and laser."""
    gdiplus.GdipGraphicsClear(graphics, 0x00000000)
    gdiplus.GdipSetSmoothingMode(graphics, SMOOTHING_MODE_ANTIALIAS)
    ox, oy, cw, ch = _fit_content_rect(width, height, content_aspect)
    scale = max(1.0, float(min(cw, ch)))
    ordered = [s for s in strokes if s.get("tool") == "highlighter"] + [
        s for s in strokes if s.get("tool") != "highlighter"
    ]
    for stroke in ordered:
        _draw_gdiplus_stroke(gdiplus, graphics, stroke, cw, ch, scale, ox, oy)
    _draw_gdiplus_laser(gdiplus, graphics, laser, cw, ch, scale, ox, oy)
    if active_drawers:
        _draw_gdiplus_author_pills(gdiplus, graphics, active_drawers, cw, ch, scale, ox, oy)


class Win32OverlayWindow:  # pragma: no cover - Win32 runtime
    """Full-screen click-through Win32 layered window running on a dedicated GUI thread."""

    def __init__(self, *, on_panic_clear: Callable[[], Any] | None = None) -> None:
        self._lock = threading.Lock()
        self._on_panic_clear = on_panic_clear
        self._target_monitor: str = "auto"
        self._target_rect: tuple[int, int, int, int] | None = None
        self._content_aspect: float | None = None
        self._bounds: tuple[int, int, int, int] = (0, 0, 1920, 1080)
        self._latest_snapshot: dict[str, Any] = {"strokes": [], "laser": {"active": False}}
        self._hwnd: int = 0
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._start_error: str | None = None
        self._user32: Any = None
        self._gdi32: Any = None
        self._gdiplus: Any = None
        self._buf_dc: Any = None
        self._buf_bmp: Any = None
        self._buf_old: Any = None
        self._buf_graphics: ctypes.c_void_p | None = None
        self._buf_size: tuple[int, int] = (0, 0)
        if sys.platform != "win32":
            raise RuntimeError("Win32OverlayWindow is only supported on Windows")

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._start_error = None
        self._thread = threading.Thread(
            target=self._run_message_loop,
            name="slider-overlay-win32",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=3.0)
        if self._start_error:
            raise RuntimeError(self._start_error)
        if not self._hwnd:
            raise RuntimeError("Win32 overlay window failed to initialize")

    def set_target_monitor(
        self, monitor_id: str, *, rect: tuple[int, int, int, int] | None = None
    ) -> None:
        """Reposition the DPI-aware layered overlay window onto *monitor_id* (or *rect*)."""
        with self._lock:
            self._target_monitor = (monitor_id or "auto").strip() or "auto"
            self._target_rect = rect
            hwnd = self._hwnd
            user32 = self._user32
        if hwnd and user32 is not None:
            with contextlib.suppress(Exception):
                user32.PostMessageW(hwnd, WM_APP_MONITOR, 0, 0)

    def set_content_aspect(self, aspect: float | None) -> None:
        """Set optional fitted slide aspect ratio for letterbox-aligned rendering."""
        with self._lock:
            self._content_aspect = (
                float(aspect) if (aspect is not None and 0.4 <= float(aspect) <= 3.0) else None
            )
            hwnd = self._hwnd
            user32 = self._user32
        if hwnd and user32 is not None:
            with contextlib.suppress(Exception):
                user32.PostMessageW(hwnd, WM_APP_RENDER, 0, 0)

    def push_state(self, snapshot: dict[str, Any]) -> None:
        with self._lock:
            self._latest_snapshot = {
                "strokes": snapshot.get("strokes", []),
                "laser": snapshot.get("laser", {"active": False}),
                "active_drawers": snapshot.get("active_drawers", []),
            }
            hwnd = self._hwnd
            user32 = self._user32
        if hwnd and user32 is not None:
            with contextlib.suppress(Exception):
                user32.PostMessageW(hwnd, WM_APP_RENDER, 0, 0)

    def push_delta(self, delta: dict[str, Any]) -> None:
        with self._lock:
            strokes = list(self._latest_snapshot.get("strokes") or [])
            op = delta.get("op")
            if op == "begin" and isinstance(delta.get("stroke"), dict):
                stroke = dict(delta["stroke"])
                stroke["points"] = [list(pt) for pt in stroke.get("points") or []]
                sid = stroke.get("id")
                strokes = [s for s in strokes if s.get("id") != sid]
                strokes.append(stroke)
            elif op == "append":
                sid = delta.get("id")
                pts = delta.get("points") or []
                for s in reversed(strokes):
                    if s.get("id") == sid:
                        s.setdefault("points", []).extend(pts)
                        break
            self._latest_snapshot = {
                "strokes": strokes,
                "laser": self._latest_snapshot.get("laser", {"active": False}),
                "active_drawers": delta.get(
                    "active_drawers", self._latest_snapshot.get("active_drawers", [])
                ),
            }
            hwnd = self._hwnd
            user32 = self._user32
        if hwnd and user32 is not None:
            with contextlib.suppress(Exception):
                user32.PostMessageW(hwnd, WM_APP_RENDER, 0, 0)

    def push_laser(self, laser: dict[str, Any]) -> None:
        with self._lock:
            self._latest_snapshot = {
                "strokes": self._latest_snapshot.get("strokes", []),
                "laser": dict(laser),
                "active_drawers": self._latest_snapshot.get("active_drawers", []),
            }
            hwnd = self._hwnd
            user32 = self._user32
        if hwnd and user32 is not None:
            with contextlib.suppress(Exception):
                user32.PostMessageW(hwnd, WM_APP_RENDER, 0, 0)

    def stop(self) -> None:
        with self._lock:
            hwnd = self._hwnd
            user32 = self._user32
        if hwnd and user32 is not None:
            with contextlib.suppress(Exception):
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def _release_frame_buffer(self) -> None:
        if self._buf_graphics is not None and self._buf_graphics.value and self._gdiplus is not None:
            self._gdiplus.GdipDeleteGraphics(self._buf_graphics)
        self._buf_graphics = None
        if self._buf_dc and self._buf_old and self._gdi32 is not None:
            self._gdi32.SelectObject(self._buf_dc, self._buf_old)
        self._buf_old = None
        if self._buf_bmp and self._gdi32 is not None:
            self._gdi32.DeleteObject(self._buf_bmp)
        self._buf_bmp = None
        if self._buf_dc and self._gdi32 is not None:
            self._gdi32.DeleteDC(self._buf_dc)
        self._buf_dc = None
        self._buf_size = (0, 0)

    def _ensure_frame_buffer(self, screen_dc: Any, width: int, height: int) -> bool:
        if (
            self._buf_size == (width, height)
            and self._buf_dc
            and self._buf_graphics is not None
            and self._buf_graphics.value
        ):
            return True
        self._release_frame_buffer()
        mem_dc = self._gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            return False
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down 32-bit BGRA DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bits_ptr = ctypes.c_void_p()
        hbmp = self._gdi32.CreateDIBSection(
            mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0
        )
        if not hbmp or not bits_ptr.value:
            if hbmp:
                self._gdi32.DeleteObject(hbmp)
            self._gdi32.DeleteDC(mem_dc)
            return False
        old_obj = self._gdi32.SelectObject(mem_dc, hbmp)
        graphics = ctypes.c_void_p()
        if self._gdiplus.GdipCreateFromHDC(mem_dc, ctypes.byref(graphics)) != 0 or not graphics.value:
            if old_obj:
                self._gdi32.SelectObject(mem_dc, old_obj)
            self._gdi32.DeleteObject(hbmp)
            self._gdi32.DeleteDC(mem_dc)
            return False
        self._buf_dc = mem_dc
        self._buf_bmp = hbmp
        self._buf_old = old_obj
        self._buf_graphics = graphics
        self._buf_size = (width, height)
        return True

    def _resolve_monitor_bounds(self, user32: Any) -> tuple[int, int, int, int]:
        from .preview import _enumerate_win32_monitors
        from .window_info import _enable_windows_dpi_awareness

        _enable_windows_dpi_awareness(user32)
        with self._lock:
            target = self._target_monitor.lower()
            target_rect = self._target_rect
        monitors = _enumerate_win32_monitors(user32)
        if monitors:
            if target not in ("", "auto"):
                for mon_id, _lbl, rect, is_primary in monitors:
                    if target == mon_id.lower() or (target == "primary" and is_primary):
                        return rect
            if target_rect is not None and len(target_rect) == 4:
                tx, ty, tw, th = target_rect
                if tw > 0 and th > 0:
                    cx = tx + tw * 0.5
                    cy = ty + th * 0.5
                    for _mon_id, _lbl, rect, _is_primary in monitors:
                        rx, ry, rw, rh = rect
                        if rx <= cx < rx + rw and ry <= cy < ry + rh:
                            return rect
            for _mon_id, _lbl, rect, is_primary in monitors:
                if is_primary:
                    return rect
            return monitors[0][2]
        w = max(1, int(user32.GetSystemMetrics(SM_CXSCREEN)))
        h = max(1, int(user32.GetSystemMetrics(SM_CYSCREEN)))
        return 0, 0, w, h

    def _present_frame(self, hwnd: int, width: int, height: int) -> None:
        with self._lock:
            snap = dict(self._latest_snapshot)
            left, top, bw, bh = self._bounds
            content_aspect = self._content_aspect
        width = max(1, bw or width)
        height = max(1, bh or height)
        screen_dc = self._user32.GetDC(None)
        if not screen_dc:
            return
        try:
            if not self._ensure_frame_buffer(screen_dc, width, height):
                return
            render_overlay_to_graphics(
                self._gdiplus,
                self._buf_graphics,
                width,
                height,
                snap.get("strokes", []),
                snap.get("laser", {"active": False}),
                snap.get("active_drawers", []),
                content_aspect=content_aspect,
            )
            dst_pt = _POINT(left, top)
            src_pt = _POINT(0, 0)
            size = _SIZE(width, height)
            blend = _BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            self._user32.UpdateLayeredWindow(
                hwnd,
                screen_dc,
                ctypes.byref(dst_pt),
                ctypes.byref(size),
                self._buf_dc,
                ctypes.byref(src_pt),
                0,
                ctypes.byref(blend),
                ULW_ALPHA,
            )
        finally:
            self._user32.ReleaseDC(None, screen_dc)

    def _run_message_loop(self) -> None:
        if sys.platform != "win32":
            self._ready.set()
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        gdiplus = ctypes.WinDLL("gdiplus", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        bind_win32_overlay_apis(user32, gdi32, gdiplus, kernel32)
        self._user32 = user32
        self._gdi32 = gdi32
        self._gdiplus = gdiplus

        gdip_token = ctypes.c_void_p()
        startup = _GdiplusStartupInput(1, None, 0, 0)
        if gdiplus.GdiplusStartup(ctypes.byref(gdip_token), ctypes.byref(startup), None) != 0:
            self._start_error = "GdiplusStartup failed"
            self._ready.set()
            return

        left, top, width, height = self._resolve_monitor_bounds(user32)
        with self._lock:
            self._bounds = (left, top, width, height)

        wndproc_t = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_size_t, ctypes.c_ssize_t
        )

        def wndproc(hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_APP_RENDER:
                self._present_frame(int(hwnd), width, height)
                return 0
            if msg == WM_APP_MONITOR:
                new_bounds = self._resolve_monitor_bounds(user32)
                with self._lock:
                    self._bounds = new_bounds
                nl, nt, nw, nh = new_bounds
                if hasattr(user32, "SetWindowPos"):
                    hwnd_topmost = ctypes.c_void_p(-1)
                    user32.SetWindowPos(hwnd, hwnd_topmost, nl, nt, nw, nh, SWP_NOACTIVATE)
                self._present_frame(int(hwnd), nw, nh)
                return 0
            if msg == WM_HOTKEY and int(wparam) == PANIC_HOTKEY_ID:
                if self._on_panic_clear is not None:
                    with contextlib.suppress(Exception):
                        self._on_panic_clear()
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        wndproc_cb = wndproc_t(wndproc)

        class _WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", ctypes.c_uint32),
                ("style", ctypes.c_uint32),
                ("lpfnWndProc", wndproc_t),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", ctypes.c_void_p),
                ("hIcon", ctypes.c_void_p),
                ("hCursor", ctypes.c_void_p),
                ("hbrBackground", ctypes.c_void_p),
                ("lpszMenuName", ctypes.c_wchar_p),
                ("lpszClassName", ctypes.c_wchar_p),
                ("hIconSm", ctypes.c_void_p),
            ]

        class_name = "SliderScreenOverlayClass"
        hinstance = kernel32.GetModuleHandleW(None)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wndproc_cb
        wc.hInstance = hinstance
        wc.lpszClassName = class_name
        registered = bool(user32.RegisterClassExW(ctypes.byref(wc)))

        ex_style = (
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        )
        hwnd: Any = 0
        hotkey_registered = False
        try:
            hwnd = user32.CreateWindowExW(
                ex_style,
                class_name,
                "Slider Overlay",
                WS_POPUP | WS_VISIBLE,
                left,
                top,
                width,
                height,
                None,
                None,
                hinstance,
                None,
            )
            if not hwnd:
                self._start_error = f"CreateWindowExW failed (err={ctypes.get_last_error()})"
                self._ready.set()
                return

            with self._lock:
                self._hwnd = int(hwnd)
            hotkey_registered = False
            if hasattr(user32, "RegisterHotKey"):
                hotkey_registered = bool(
                    user32.RegisterHotKey(
                        hwnd,
                        PANIC_HOTKEY_ID,
                        MOD_CONTROL | MOD_SHIFT | MOD_ALT,
                        VK_X,
                    )
                )
            self._present_frame(int(hwnd), width, height)
            self._ready.set()

            msg = _MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if hotkey_registered and hwnd and hasattr(user32, "UnregisterHotKey"):
                with contextlib.suppress(Exception):
                    user32.UnregisterHotKey(hwnd, PANIC_HOTKEY_ID)
            with self._lock:
                self._hwnd = 0
            self._release_frame_buffer()
            if registered and hasattr(user32, "UnregisterClassW"):
                user32.UnregisterClassW(class_name, hinstance)
            gdiplus.GdiplusShutdown(gdip_token)
