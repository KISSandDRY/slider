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
    "play_round": "ph.play-circle",
    "pause": "ph.pause",
    "prev": "ph.skip-back",
    "next": "ph.skip-forward",
    "stop": "ph.stop",
    "stop_round": "ph.stop-circle",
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
    "chevron_up": "ph.caret-up",
    "folder": "ph.folder-open",
    "wifi": "ph.wifi-high",
    "sparkle": "ph.sparkle",
    "mode_presentation": "ph.presentation-chart",
    "mode_remote": "ph.desktop",
    "mode_media": "ph.play-circle",
    "mode_navigation": "ph.arrows-out-cardinal",
    "mode_simple": "ph.arrows-left-right",
    "qa": "ph.chats-circle",
    "rehearsal": "ph.timer",
    "minimize": "ph.minus",
    "maximize": "ph.corners-out",
    "restore": "ph.corners-in",
    "save": "ph.floppy-disk",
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
    "play": '<path d="M7 5.5a1.5 1.5 0 0 1 2.26-1.29l10.2 6.5a1.5 1.5 0 0 1 0 2.58l-10.2 6.5A1.5 1.5 0 0 1 7 18.5v-13z"/>',
    "play_round": '<circle cx="12" cy="12" r="9.6" stroke-width="2.2"/><path d="M9.4 8.2a0.95 0.95 0 0 1 1.46-0.80l5.4 3.55a0.95 0.95 0 0 1 0 1.60l-5.4 3.55a0.95 0.95 0 0 1-1.46-0.80V8.2z" fill="currentColor" stroke="none"/>',
    "stop_round": '<circle cx="12" cy="12" r="9.6" stroke-width="2.2"/><rect x="7.8" y="7.8" width="8.4" height="8.4" rx="2.2" fill="currentColor" stroke="none"/>',
    "pause": '<rect x="6" y="4" width="4" height="16" rx="1.4"/><rect x="14" y="4" width="4" height="16" rx="1.4"/>',
    "prev": '<polygon points="19 20 9 12 19 4 19 20"/><line x1="5" y1="19" x2="5" y2="5"/>',
    "next": '<polygon points="5 4 15 12 5 20 5 4"/><line x1="19" y1="5" x2="19" y2="19"/>',
    "check": '<polyline points="20 6 9 17 4 12"/>',
    "pin": '<path d="M12 17v5M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16h14v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1h1V4H7v2h1a1 1 0 0 1 1 1z"/>',
    "upvote": '<polyline points="18 15 12 9 6 15"/>',
    "chevron_up": '<polyline points="18 15 12 9 6 15"/>',
    "chevron_down": '<polyline points="6 9 12 15 18 9"/>',
    "minimize": '<line x1="5" y1="12" x2="19" y2="12"/>',
    "maximize": '<rect x="4" y="4" width="16" height="16" rx="2"/>',
    "restore": '<rect x="7" y="7" width="13" height="13" rx="2"/><path d="M4 15V6a2 2 0 0 1 2-2h9"/>',
    "save": '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/>',
    "search": '<circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
    "mode_presentation": '<rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>',
    "mode_remote": '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
    "mode_media": '<circle cx="12" cy="12" r="9"/><polygon points="10 8 16 12 10 16 10 8"/>',
    "mode_navigation": '<polyline points="12 2 15 5 9 5 12 2"/><polyline points="12 22 15 19 9 19 12 22"/><polyline points="2 12 5 9 5 15 2 12"/><polyline points="22 12 19 9 19 15 22 12"/>',
    "mode_simple": '<polyline points="8 7 3 12 8 17"/><polyline points="16 7 21 12 16 17"/><line x1="3" y1="12" x2="21" y2="12"/>',
    "qa": '<path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/>',
    "rehearsal": '<circle cx="12" cy="13" r="8"/><polyline points="12 9 12 13 15 15"/><line x1="9" y1="2" x2="15" y2="2"/>',
    "default": '<circle cx="12" cy="12" r="7"/>',
}

# Icons rendered directly via our custom bold SVGs so thin font glyphs never make them hard to read
_PREFER_CUSTOM_SVG: frozenset[str] = frozenset({"stop_round", "play_round"})

_icon_cache: dict[tuple[str, str], Any] = {}


def clear_icon_cache() -> None:
    """Clear cached QIcons (called on theme change if needed)."""
    _icon_cache.clear()


def _fallback_svg_icon(name: str, color: str) -> Any:
    from PySide6 import QtCore, QtGui

    body = _SVG_PATHS.get(name, _SVG_PATHS["default"]).replace("currentColor", color)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" '
        f'stroke-linejoin="round">{body}</svg>'
    ).encode()
    pixmap = QtGui.QPixmap(48, 48)
    pixmap.fill(QtCore.Qt.GlobalColor.transparent)
    try:
        from PySide6 import QtSvg

        renderer = QtSvg.QSvgRenderer(QtCore.QByteArray(svg))
        painter = QtGui.QPainter(pixmap)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        renderer.render(painter)
        painter.end()
    except Exception:
        painter = QtGui.QPainter(pixmap)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pen = QtGui.QPen(QtGui.QColor(color), 4.0)
        painter.setPen(pen)
        painter.drawRoundedRect(8, 8, 32, 32, 8, 8)
        painter.end()
    return QtGui.QIcon(pixmap)


def get_icon(name: str, *, color: str = "#f3f5f8") -> Any:
    """Return a crisp vector ``QIcon`` using ``qtawesome`` with custom/inline SVG support."""
    cache_key = (name, color)
    cached = _icon_cache.get(cache_key)
    if cached is not None:
        return cached

    icon_obj: Any = None
    if name not in _PREFER_CUSTOM_SVG:
        qta_name = ICON_MAP.get(name, name)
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
    status: str | None = None,
) -> Any:
    """Build a crisp split-panel Slider Qt tray/window ``QIcon`` with status dot & client badge."""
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

    # Paint the live status indicator dot (or high-contrast client count badge) in the bottom-right corner
    # (green = online/attached, orange = standby, red = offline) unless status="none".
    eff_status = (status or ("online" if is_online else "offline")).strip().lower()
    if eff_status != "none":
        if eff_status == "standby":
            dot_hex = "#f59e0b"
        elif eff_status == "offline":
            dot_hex = "#ef4444"
        else:
            dot_hex = "#22c55e"

        if client_count > 0 and eff_status in ("online", "attached", "standby"):
            label = "99+" if client_count > 99 else str(client_count)
            # Solid green/orange status dot (or pill for 2+ digits) with high-contrast bold dark numeral
            # (~9.8:1 contrast on #22c55e, ~9.2:1 on #f59e0b — clear color status + crisp legibility).
            badge_h = size * 0.48
            badge_w = badge_h if len(label) == 1 else size * (0.58 if len(label) == 2 else 0.70)
            inset = max(1.5, size * 0.025)
            bx0 = size - badge_w - inset
            by0 = size - badge_h - inset
            badge_rect = qt_core.QRectF(bx0, by0, badge_w, badge_h)
            pill_r = badge_h * 0.5

            painter.setPen(qt_gui_mod.QPen(qt_gui_mod.QColor("#0f1115"), max(1.8, size * 0.045)))
            painter.setBrush(qt_gui_mod.QColor(dot_hex))
            painter.drawRoundedRect(badge_rect, pill_r, pill_r)

            px_sz = max(
                10,
                int(size * (0.36 if len(label) == 1 else (0.30 if len(label) == 2 else 0.25))),
            )
            font = qt_gui_mod.QFont("Sans")
            if hasattr(font, "setPixelSize"):
                font.setPixelSize(px_sz)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(qt_gui_mod.QColor("#090d14"))
            painter.drawText(
                badge_rect.adjusted(0.0, -0.5, 0.0, 0.5),
                qt_core.Qt.AlignmentFlag.AlignCenter,
                label,
            )
        else:
            badge_r = size * 0.20
            bx = size - badge_r - 2
            by = size - badge_r - 2
            badge_color = qt_gui_mod.QColor(dot_hex)
            painter.setPen(qt_gui_mod.QPen(qt_gui_mod.QColor("#0f1115"), max(1.8, size * 0.045)))
            painter.setBrush(badge_color)
            painter.drawEllipse(qt_core.QPointF(bx, by), badge_r, badge_r)

    painter.end()
    return qt_gui_mod.QIcon(pixmap)


def build_clear_button_icon(
    *,
    bg_color: str,
    fg_color: str,
    border_color: str,
) -> Any:
    """Paint a crisp HiDPI rounded circular clear icon for QLineEdit clear buttons."""
    from PySide6 import QtCore, QtGui

    cache_key = ("_styled_clear", f"{bg_color}|{fg_color}|{border_color}")
    cached = _icon_cache.get(cache_key)
    if cached is not None:
        return cached

    size = 32
    pixmap = QtGui.QPixmap(size, size)
    pixmap.setDevicePixelRatio(2.0)
    pixmap.fill(QtCore.Qt.GlobalColor.transparent)

    p = QtGui.QPainter(pixmap)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    # Logical 16x16 coordinates (2x HiDPI backing store)
    circle = QtCore.QRectF(1.0, 1.0, 14.0, 14.0)
    fill = QtGui.QColor(bg_color)
    fill.setAlpha(215)
    bd = QtGui.QColor(border_color)
    bd.setAlpha(170)
    p.setBrush(fill)
    p.setPen(QtGui.QPen(bd, 0.9))
    p.drawEllipse(circle)

    cross_pen = QtGui.QPen(QtGui.QColor(fg_color), 1.65)
    cross_pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
    p.setPen(cross_pen)
    p.drawLine(QtCore.QPointF(5.4, 5.4), QtCore.QPointF(10.6, 10.6))
    p.drawLine(QtCore.QPointF(10.6, 5.4), QtCore.QPointF(5.4, 10.6))
    p.end()

    icon = QtGui.QIcon(pixmap)
    if len(_icon_cache) >= 512:
        _icon_cache.clear()
    _icon_cache[cache_key] = icon
    return icon


def enable_styled_clear_button(
    edit: Any,
    tokens: Any = None,
    *,
    fg_color: str | None = None,
) -> Any:
    """Replace Qt's default clunky clear icon with a stylized rounded trailing clear action."""
    from PySide6 import QtGui, QtWidgets

    edit.setClearButtonEnabled(False)
    if tokens is not None:
        bg_c = tokens.surface_2
        fg_c = fg_color or tokens.muted
        bd_c = tokens.border_strong
    else:
        pal = edit.palette()
        bg_c = pal.color(QtGui.QPalette.ColorRole.Button).name()
        fg_c = fg_color or pal.color(QtGui.QPalette.ColorRole.PlaceholderText).name()
        bd_c = pal.color(QtGui.QPalette.ColorRole.Mid).name()
    icon = build_clear_button_icon(bg_color=bg_c, fg_color=fg_c, border_color=bd_c)
    existing = getattr(edit, "_slider_clear_action", None)
    if existing is not None:
        existing.setIcon(icon)
        existing.setVisible(bool(edit.text()))
        return existing

    act = edit.addAction(icon, QtWidgets.QLineEdit.ActionPosition.TrailingPosition)
    act.setToolTip("Clear")
    act.setVisible(bool(edit.text()))

    def _clear_and_focus() -> None:
        edit.clear()
        edit.setFocus()

    act.triggered.connect(_clear_and_focus)
    edit.textChanged.connect(lambda txt, a=act: a.setVisible(bool(txt)))
    edit._slider_clear_action = act
    return act


def update_clear_button_theme(edit: Any, tokens: Any) -> None:
    """Refresh the stylized trailing clear button icon after a theme switch."""
    existing = getattr(edit, "_slider_clear_action", None)
    if existing is not None:
        existing.setIcon(
            build_clear_button_icon(
                bg_color=tokens.surface_2,
                fg_color=tokens.muted,
                border_color=tokens.border_strong,
            )
        )
