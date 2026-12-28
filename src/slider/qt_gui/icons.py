"""Vector iconography (qtawesome + inline SVG fallback), QR pixmaps, and Qt tray icons."""

from __future__ import annotations

import logging
import os
from typing import Any

from ..qr import encode_qr_matrix

logger = logging.getLogger(__name__)


def qt_text(label: str) -> str:
    """Escape literal ``&`` so Qt never turns button/tab/menu labels into ``_`` mnemonics."""
    raw = str(label or "")
    # Avoid double-escaping strings that already contain ``&&``
    return raw.replace("&&", "\x00").replace("&", "&&").replace("\x00", "&&")


# Logical icon name -> verified Phosphor (`ph.*`) glyph name in qtawesome 1.4+
ICON_MAP: dict[str, str] = {
    "home": "ph.qr-code",
    "qr": "ph.qr-code",
    "config": "ph.sliders",
    "room": "ph.monitor-play",
    "clients": "ph.users-three",
    "reports": "ph.file-text",
    "logs": "ph.activity",
    "dev": "ph.terminal-window",
    "settings": "ph.gear-six",
    "security": "ph.shield-check",
    "copy": "ph.copy",
    "open": "ph.arrow-square-out",
    "refresh": "ph.arrows-clockwise",
    "lock": "ph.lock",
    "key": "ph.key",
    "trash": "ph.trash",
    "warn": "ph.warning",
    "ok": "ph.check-circle",
    "err": "ph.x-circle",
    "search": "ph.magnifying-glass",
    "sun": "ph.sun",
    "moon": "ph.moon",
    "contrast": "ph.circle-half",
    "command": "ph.command",
    "update": "ph.cloud-arrow-down",
    "eraser": "ph.eraser",
    "audio": "ph.speaker-high",
    "clipboard": "ph.clipboard-text",
    "mdns": "ph.broadcast",
    "play": "ph.play",
    "pause": "ph.pause",
    "prev": "ph.skip-back",
    "next": "ph.skip-forward",
    "stop": "ph.stop",
    "pin": "ph.push-pin",
    "upvote": "ph.caret-up",
    "check": "ph.check",
    "ban": "ph.prohibit",
    "mute": "ph.speaker-slash",
    "paint": "ph.paint-brush",
    "attach": "ph.plug",
    "bug": "ph.bug",
    "export": "ph.export",
    "help": "ph.question",
    "shield": "ph.shield-check",
    "close": "ph.x",
    "sidebar": "ph.list",
    "info": "ph.info",
    "book": "ph.book-open",
    "pulse": "ph.heartbeat",
    "keyboard": "ph.keyboard",
    "desktop": "ph.desktop",
    "monitor": "ph.desktop",
    "phone": "ph.device-mobile",
    "tablet": "ph.device-tablet",
    "laptop": "ph.laptop",
    "chevron_down": "ph.caret-down",
    "folder": "ph.folder-open",
    "wifi": "ph.wifi-high",
    "sparkle": "ph.sparkle",
}

_SVG_PATHS: dict[str, str] = {
    "home": '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3h-3zM18 18h3v3h-3z"/>',
    "config": '<path d="M4 6h16M4 12h16M4 18h16"/><circle cx="9" cy="6" r="2"/><circle cx="15" cy="12" r="2"/><circle cx="11" cy="18" r="2"/>',
    "room": '<rect x="2" y="4" width="20" height="14" rx="2"/><path d="M8 21h8M12 18v3"/>',
    "clients": '<circle cx="9" cy="8" r="3"/><path d="M3 20c0-3.3 2.7-6 6-6s6 2.7 6 6"/><circle cx="17" cy="9" r="2.2"/><path d="M16 14c2.8.3 5 2.5 5 6"/>',
    "reports": '<path d="M6 2h9l5 5v15H6z"/><path d="M14 2v6h6M9 13h6M9 17h6"/>',
    "logs": '<polyline points="3 12 7 12 10 5 14 19 17 12 21 12"/>',
    "dev": '<rect x="2" y="4" width="20" height="16" rx="2"/><polyline points="7 9 10 12 7 15"/><line x1="12" y1="15" x2="17" y2="15"/>',
    "settings": '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33h.08a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82v.08a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"/>',
    "phone": '<rect x="6" y="2" width="12" height="20" rx="2.5"/><line x1="12" y1="18" x2="12.01" y2="18"/>',
    "tablet": '<rect x="4" y="2" width="16" height="20" rx="2.5"/><line x1="12" y1="18" x2="12.01" y2="18"/>',
    "laptop": '<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M1 19h22"/>',
    "desktop": '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
    "monitor": '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
    "play": '<polygon points="6 4 20 12 6 20 6 4"/>',
    "pause": '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>',
    "prev": '<polygon points="19 20 9 12 19 4 19 20"/><line x1="5" y1="19" x2="5" y2="5"/>',
    "next": '<polygon points="5 4 15 12 5 20 5 4"/><line x1="19" y1="5" x2="19" y2="19"/>',
    "check": '<polyline points="20 6 9 17 4 12"/>',
    "pin": '<path d="M12 17v5M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16h14v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1h1V4H7v2h1a1 1 0 0 1 1 1z"/>',
    "upvote": '<polyline points="18 15 12 9 6 15"/>',
    "default": '<circle cx="12" cy="12" r="7"/>',
}

_icon_cache: dict[tuple[str, str], Any] = {}


def clear_icon_cache() -> None:
    """Clear cached QIcons (called on theme change if needed)."""
    _icon_cache.clear()


def _fallback_svg_icon(name: str, color: str) -> Any:
    from PySide6 import QtCore, QtGui

    body = _SVG_PATHS.get(name, _SVG_PATHS["default"])
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" '
        f'stroke-linejoin="round">{body}</svg>'
    ).encode()
    pixmap = QtGui.QPixmap(24, 24)
    pixmap.fill(QtCore.Qt.GlobalColor.transparent)
    try:
        from PySide6 import QtSvg

        renderer = QtSvg.QSvgRenderer(QtCore.QByteArray(svg))
        painter = QtGui.QPainter(pixmap)
        renderer.render(painter)
        painter.end()
    except Exception:
        painter = QtGui.QPainter(pixmap)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pen = QtGui.QPen(QtGui.QColor(color), 2.0)
        painter.setPen(pen)
        painter.drawRoundedRect(4, 4, 16, 16, 4, 4)
        painter.end()
    return QtGui.QIcon(pixmap)


def get_icon(name: str, *, color: str = "#f3f5f8") -> Any:
    """Return a crisp vector ``QIcon`` using ``qtawesome`` with inline SVG fallback."""
    cache_key = (name, color)
    cached = _icon_cache.get(cache_key)
    if cached is not None:
        return cached

    qta_name = ICON_MAP.get(name, name)
    icon_obj: Any = None
    try:
        os.environ.setdefault("QT_API", "pyside6")
        import qtawesome as qta

        candidate = qta.icon(qta_name, color=color)
        if not candidate.isNull():
            icon_obj = candidate
    except Exception:
        icon_obj = None

    if icon_obj is None:
        icon_obj = _fallback_svg_icon(name, color)
    if len(_icon_cache) >= 512:
        _icon_cache.clear()
    _icon_cache[cache_key] = icon_obj
    return icon_obj


def _qt_core_or_shim() -> Any:
    """Return ``PySide6.QtCore`` when installed, or a minimal shim for mocked QtGui tests."""
    try:
        from PySide6 import QtCore

        return QtCore
    except ImportError:
        from types import SimpleNamespace

        return SimpleNamespace(
            QRectF=lambda x, y, w, h: (x, y, w, h),
            QPointF=lambda x, y: (x, y),
            Qt=SimpleNamespace(
                PenStyle=SimpleNamespace(NoPen=0),
                GlobalColor=SimpleNamespace(transparent=0),
                PenCapStyle=SimpleNamespace(RoundCap=0),
                PenJoinStyle=SimpleNamespace(RoundJoin=0),
                AspectRatioMode=SimpleNamespace(KeepAspectRatio=1),
                TransformationMode=SimpleNamespace(FastTransformation=0),
                AlignmentFlag=SimpleNamespace(AlignCenter=0),
            ),
        )


def render_qr_matrix_to_pixmap(
    url_or_matrix: str | list[list[bool]],
    qt_gui: Any | None = None,
    *,
    size_px: int = 240,
    border: int = 2,
) -> Any:
    """Render a URL or pre-encoded QR matrix into a crisp high-DPI ``QPixmap``."""
    qt_core = _qt_core_or_shim()

    if qt_gui is None:
        from PySide6 import QtGui as qt_gui_mod
    else:
        qt_gui_mod = qt_gui

    if isinstance(url_or_matrix, str):
        try:
            import qrcode

            qr = qrcode.QRCode(
                version=None,
                error_correction=qrcode.constants.ERROR_CORRECT_M,
                box_size=1,
                border=0,
            )
            qr.add_data(url_or_matrix)
            qr.make(fit=True)
            matrix: list[list[bool]] = qr.get_matrix()
        except Exception:
            matrix = encode_qr_matrix(url_or_matrix)
    else:
        matrix = url_or_matrix

    n = len(matrix)
    total_modules = n + border * 2
    scale = max(2, size_px // max(1, total_modules))
    img_px = total_modules * scale

    image = qt_gui_mod.QImage(img_px, img_px, qt_gui_mod.QImage.Format.Format_RGB32)
    image.fill(qt_gui_mod.QColor("#ffffff"))
    painter = qt_gui_mod.QPainter(image)
    painter.setPen(qt_core.Qt.PenStyle.NoPen)
    painter.setBrush(qt_gui_mod.QColor("#0f172a"))
    for row_idx, row in enumerate(matrix):
        y = (row_idx + border) * scale
        for col_idx, cell in enumerate(row):
            if cell:
                x = (col_idx + border) * scale
                painter.drawRect(x, y, scale, scale)
    painter.end()
    pixmap = qt_gui_mod.QPixmap.fromImage(image)
    if img_px != size_px:
        pixmap = pixmap.scaled(
            size_px,
            size_px,
            qt_core.Qt.AspectRatioMode.KeepAspectRatio,
            qt_core.Qt.TransformationMode.FastTransformation,
        )
    return pixmap


def build_qt_tray_icon(
    size_or_qt_gui: int | Any = 64,
    *,
    size_px: int | None = None,
    client_count: int = 0,
    is_online: bool = True,
) -> Any:
    """Build a crisp split-panel Slider Qt tray/window ``QIcon`` with optional client count badge."""
    qt_core = _qt_core_or_shim()

    if isinstance(size_or_qt_gui, int):
        size = size_px if size_px is not None else size_or_qt_gui
        from PySide6 import QtGui as qt_gui_mod
    else:
        qt_gui_mod = size_or_qt_gui
        size = size_px if size_px is not None else 64

    pixmap = qt_gui_mod.QPixmap(size, size)
    pixmap.fill(qt_core.Qt.GlobalColor.transparent)
    painter = qt_gui_mod.QPainter(pixmap)
    painter.setRenderHint(qt_gui_mod.QPainter.RenderHint.Antialiasing)

    pad = max(2, size // 16)
    rect = qt_core.QRectF(pad, pad, size - 2 * pad, size - 2 * pad)
    radius = size * 0.22
    path = qt_gui_mod.QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    painter.setClipPath(path)

    half_w = size / 2.0
    painter.fillRect(qt_core.QRectF(0, 0, half_w, size), qt_gui_mod.QColor("#1d4ed8"))
    painter.fillRect(qt_core.QRectF(half_w, 0, half_w, size), qt_gui_mod.QColor("#15803d"))

    pen = qt_gui_mod.QPen(qt_gui_mod.QColor("#ffffff"), max(2.2, size * 0.085))
    pen.setCapStyle(qt_core.Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(qt_core.Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    cy = size * 0.5
    off = size * 0.14
    painter.drawPolyline(
        qt_gui_mod.QPolygonF(
            [
                qt_core.QPointF(size * 0.34, cy - off),
                qt_core.QPointF(size * 0.20, cy),
                qt_core.QPointF(size * 0.34, cy + off),
            ]
        )
    )
    painter.drawPolyline(
        qt_gui_mod.QPolygonF(
            [
                qt_core.QPointF(size * 0.66, cy - off),
                qt_core.QPointF(size * 0.80, cy),
                qt_core.QPointF(size * 0.66, cy + off),
            ]
        )
    )
    painter.setClipping(False)

    # Status/client count badge in bottom-right corner
    if client_count > 0 or not is_online:
        badge_r = size * 0.21
        bx = size - badge_r - 2
        by = size - badge_r - 2
        badge_color = qt_gui_mod.QColor("#22c55e" if is_online else "#ef4444")
        painter.setPen(qt_gui_mod.QPen(qt_gui_mod.QColor("#0f1115"), max(1.5, size * 0.04)))
        painter.setBrush(badge_color)
        painter.drawEllipse(qt_core.QPointF(bx, by), badge_r, badge_r)
        if client_count > 0:
            font = qt_gui_mod.QFont("Sans", max(7, int(size * 0.21)))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(qt_gui_mod.QColor("#ffffff"))
            label = str(min(99, client_count))
            painter.drawText(
                qt_core.QRectF(bx - badge_r, by - badge_r, badge_r * 2, badge_r * 2),
                qt_core.Qt.AlignmentFlag.AlignCenter,
                label,
            )

    painter.end()
    return qt_gui_mod.QIcon(pixmap)
