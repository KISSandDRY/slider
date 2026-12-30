"""Home Page — Unified Setup & Large QR Hub with Simple / Advanced UI Layout Profiles."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from typing import Any, cast

from PySide6 import QtCore, QtGui, QtWidgets

from ..config import MODES, VALID_JOIN_POLICIES
from ..retention import purge_all_local_traces
from .animations import MotionConfig, animate_qr_reveal, pulse_card_feedback
from .bridge import (
    CockpitBackend,
    InProcessBackend,
    as_dict,
    build_sanitized_debug_summary,
)
from .dialogs import JoinPinDialog, OneUseInviteDialog
from .icons import get_icon, qt_text, render_qr_matrix_to_pixmap
from .theme import VALID_UI_PROFILES, ThemeTokens, parse_qcolor
from .widgets import (
    AnimatedCollapsibleSection,
    AnimatedRevealContainer,
    CardFrame,
    ElidedLabel,
    FlowContainer,
    HelpHintButton,
    PillBadge,
    SegmentedControl,
    StyledComboBox,
    ToggleSwitch,
    confirm_danger,
)

QR_ROLES: tuple[tuple[str, str], ...] = (
    ("remote", "Automatic"),
    ("admin", "Admin (1st Scan Claims)"),
    ("co_presenter", "Co-Presenter"),
    ("moderator", "Moderator (Q&A)"),
    ("viewer", "Viewer / Q&A"),
)

MODE_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("presentation", "Presentation"),
    ("remote", "Remote"),
    ("media", "Media"),
    ("navigation", "Nav"),
    ("simple", "Simple"),
)

MODE_ICONS: dict[str, str] = {
    "presentation": "mode_presentation",
    "remote": "mode_remote",
    "media": "mode_media",
    "navigation": "mode_navigation",
    "simple": "mode_simple",
}

MODE_PREVIEW_META: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "presentation": (
        "Presentation Mode",
        "Slide previews, speaker notes, laser pointer, live drawing, and audience Q&A.",
        ("Slides", "Laser & Ink", "Q&A"),
    ),
    "remote": (
        "Desktop Remote Mode",
        "Live screen streaming with touch trackpad, tap-to-click, zoom minimap, and host audio.",
        ("Screen", "Trackpad", "Audio"),
    ),
    "media": (
        "Media Controller",
        "Play / Pause hero pad, track skip, sink-aware volume slider with 60% ear guard, and live spectrogram.",
        ("Play / Pause", "Vol Slider", "Sink Icon"),
    ),
    "navigation": (
        "Navigation Remote",
        "Cross arrow keys (Up, Down, Left, Right, Enter) with Space/Esc — or switch to virtual Joystick in Settings.",
        ("Arrows / Stick", "Enter", "Esc"),
    ),
    "simple": (
        "Simple Clicker",
        "Distraction-free full-screen Previous and Next tap zones for effortless slides.",
        ("Prev / Next", "Minimal UI"),
    ),
}

ROOM_ACCESS_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("single", "Single-Client"),
    ("multi", "Multi-Client"),
)

POLICY_SEGMENTS: tuple[tuple[str, str], ...] = (
    ("allow", "Allow"),
    ("viewer", "Viewer"),
    ("muted", "Mute"),
    ("reject", "Reject"),
)

_ROLE_HINTS: dict[str, str] = {
    "remote": "Automatic: 1st device claims Admin; additional devices join under the room's Join Policy.",
    "admin": "Single-use Admin QR (1st scan claims Admin; blocked for others until Reset Admin).",
    "co_presenter": "Co-Presenter link (slides, pointer & stage handoff).",
    "moderator": "Moderator link (Live Q&A approval & paint moderation).",
    "viewer": "Read-only Viewer & Live Audience Q&A link.",
    "one_use": "Single-use 3-minute invite token (bypasses Join PIN for one guest device).",
}

_MODE_FEATURE_TITLES: dict[str, str] = {
    "presentation": "PRESENTATION TOOLS",
    "remote": "REMOTE DESKTOP TOOLS",
    "media": "MEDIA CONTROLS",
    "navigation": "NAVIGATION MODE",
    "simple": "SIMPLE MODE",
}


class _ModeSchematicCanvas(QtWidgets.QWidget):
    """Crisp QPainter miniature phone-screen mockup illustrating a Slider remote mode."""

    def __init__(self, mode: str, tokens: ThemeTokens, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._mode = mode
        self._tokens = tokens
        self.setFixedSize(108, 152)

    def set_mode(self, mode: str, tokens: ThemeTokens) -> None:
        self._mode = mode
        self._tokens = tokens
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)

        bg = parse_qcolor(self._tokens.surface_well, QtGui)
        surf = parse_qcolor(self._tokens.surface_2, QtGui)
        bd = parse_qcolor(self._tokens.border_strong, QtGui)
        acc = parse_qcolor(self._tokens.accent, QtGui)
        acc_soft = parse_qcolor(self._tokens.accent_soft, QtGui)
        txt = parse_qcolor(self._tokens.text, QtGui)
        muted = parse_qcolor(self._tokens.muted, QtGui)
        ok = parse_qcolor(self._tokens.ok, QtGui)

        # Phone outer shell
        shell = QtCore.QRectF(2.0, 2.0, self.width() - 4.0, self.height() - 4.0)
        p.setBrush(bg)
        p.setPen(QtGui.QPen(bd, 1.5))
        p.drawRoundedRect(shell, 14.0, 14.0)

        # Top speaker notch
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(bd)
        p.drawRoundedRect(QtCore.QRectF(40.0, 7.0, 28.0, 3.0), 1.5, 1.5)

        screen = QtCore.QRectF(8.0, 14.0, self.width() - 16.0, self.height() - 22.0)
        sx, sy, sw, sh = screen.x(), screen.y(), screen.width(), screen.height()

        # Mini top status bar
        p.setBrush(ok)
        p.drawEllipse(QtCore.QRectF(sx + 3.0, sy + 2.5, 4.5, 4.5))
        p.setBrush(surf)
        p.drawRoundedRect(QtCore.QRectF(sx + 11.0, sy + 2.5, 34.0, 4.5), 2.0, 2.0)
        p.drawRoundedRect(QtCore.QRectF(sx + sw - 16.0, sy + 2.0, 13.0, 5.5), 2.5, 2.5)

        body_y = sy + 12.0
        body_h = sh - 14.0

        if self._mode == "presentation":
            # Slide preview box
            slide_r = QtCore.QRectF(sx + 2.0, body_y, sw - 4.0, 48.0)
            p.setBrush(surf)
            p.setPen(QtGui.QPen(bd, 1.0))
            p.drawRoundedRect(slide_r, 6.0, 6.0)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(acc)
            p.drawRoundedRect(QtCore.QRectF(sx + 8.0, body_y + 8.0, 38.0, 5.0), 2.0, 2.0)
            p.setBrush(muted)
            p.drawRoundedRect(QtCore.QRectF(sx + 8.0, body_y + 18.0, 54.0, 3.5), 1.5, 1.5)
            p.drawRoundedRect(QtCore.QRectF(sx + 8.0, body_y + 25.0, 42.0, 3.5), 1.5, 1.5)
            # Mini laser dot on slide
            p.setBrush(parse_qcolor(self._tokens.err, QtGui))
            p.drawEllipse(QtCore.QRectF(sx + sw - 20.0, body_y + 26.0, 5.5, 5.5))

            # Prev / Next big action buttons
            btn_y = body_y + 54.0
            btn_w = (sw - 8.0) / 2.0
            p.setBrush(surf)
            p.drawRoundedRect(QtCore.QRectF(sx + 2.0, btn_y, btn_w, 34.0), 7.0, 7.0)
            p.setBrush(acc)
            p.drawRoundedRect(QtCore.QRectF(sx + 6.0 + btn_w, btn_y, btn_w, 34.0), 7.0, 7.0)
            p.setPen(QtGui.QPen(txt, 1.5))
            # Left arrow
            lx = sx + 2.0 + btn_w / 2.0
            ly = btn_y + 17.0
            p.drawPolyline(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(lx + 3.0, ly - 4.0),
                        QtCore.QPointF(lx - 2.5, ly),
                        QtCore.QPointF(lx + 3.0, ly + 4.0),
                    ]
                )
            )
            # Right arrow
            rx = sx + 6.0 + btn_w + btn_w / 2.0
            p.setPen(QtGui.QPen(parse_qcolor(self._tokens.text_on_accent, QtGui), 1.6))
            p.drawPolyline(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(rx - 3.0, ly - 4.0),
                        QtCore.QPointF(rx + 2.5, ly),
                        QtCore.QPointF(rx - 3.0, ly + 4.0),
                    ]
                )
            )

            # Bottom presenter tools dock (Laser, Draw, Notes, Q&A)
            dock_y = body_y + 94.0
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            pill_w = (sw - 14.0) / 4.0
            for i in range(4):
                p.setBrush(acc_soft if i == 0 else surf)
                p.drawRoundedRect(
                    QtCore.QRectF(sx + 2.0 + i * (pill_w + 3.3), dock_y, pill_w, 16.0),
                    5.0,
                    5.0,
                )

        elif self._mode == "remote":
            # Combined live desktop canvas + trackpad
            desk_r = QtCore.QRectF(sx + 2.0, body_y, sw - 4.0, 86.0)
            p.setBrush(surf)
            p.setPen(QtGui.QPen(acc, 1.1))
            p.drawRoundedRect(desk_r, 7.0, 7.0)
            # Mini window inside desktop
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(QtCore.QRectF(sx + 9.0, body_y + 9.0, sw - 22.0, 38.0), 4.0, 4.0)
            p.setBrush(acc_soft)
            p.drawRoundedRect(QtCore.QRectF(sx + 9.0, body_y + 9.0, sw - 22.0, 9.0), 3.0, 3.0)
            # Cursor triangle + touch ripple
            cx, cy = sx + sw * 0.56, body_y + 52.0
            p.setBrush(acc_soft)
            p.drawEllipse(QtCore.QRectF(cx - 9.0, cy - 9.0, 18.0, 18.0))
            p.setBrush(acc)
            p.drawPolygon(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(cx, cy),
                        QtCore.QPointF(cx, cy + 10.0),
                        QtCore.QPointF(cx + 3.5, cy + 7.5),
                        QtCore.QPointF(cx + 7.5, cy + 7.0),
                    ]
                )
            )
            # Minimap badge in corner
            p.setBrush(bg)
            p.setPen(QtGui.QPen(bd, 0.9))
            p.drawRoundedRect(QtCore.QRectF(sx + sw - 24.0, body_y + 66.0, 18.0, 14.0), 3.0, 3.0)
            # Bottom quick click/keyboard bar
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            bar_y = body_y + 92.0
            for i in range(3):
                cw = (sw - 10.0) / 3.0
                p.setBrush(surf)
                p.drawRoundedRect(QtCore.QRectF(sx + 2.0 + i * (cw + 3.0), bar_y, cw, 18.0), 5.0, 5.0)

        elif self._mode == "media":
            # Realistic stylized Media Remote: optional subtle spectrogram + green Play hero + Prev/Next + Sink Volume Slider
            play_col = QtGui.QColor("#2e7d32")
            err_col = parse_qcolor(self._tokens.err, QtGui)
            # Subtle spectrogram wave strip at top (live when Host Audio Stream is on)
            spec_r = QtCore.QRectF(sx + 2.0, body_y, sw - 4.0, 16.0)
            p.setBrush(acc_soft)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawRoundedRect(spec_r, 5.0, 5.0)
            for idx, bh in enumerate((4.0, 8.0, 11.0, 7.0, 10.0, 6.0, 9.0, 5.0)):
                bx = sx + 8.0 + idx * 10.0
                p.setBrush(acc)
                p.drawRoundedRect(QtCore.QRectF(bx, body_y + 14.0 - bh, 4.5, bh), 2.0, 2.0)

            # Big green Play / Pause hero pad (matching actual Media Remote!)
            hero_r = QtCore.QRectF(sx + 2.0, body_y + 20.0, sw - 4.0, 46.0)
            p.setBrush(play_col)
            p.drawRoundedRect(hero_r, 8.0, 8.0)
            cx = sx + sw / 2.0
            cy = body_y + 43.0
            p.setBrush(parse_qcolor(self._tokens.text_on_accent, QtGui))
            p.drawPolygon(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(cx - 5.0, cy - 7.5),
                        QtCore.QPointF(cx + 7.5, cy),
                        QtCore.QPointF(cx - 5.0, cy + 7.5),
                    ]
                )
            )

            # Prev / Next row
            pn_y = body_y + 70.0
            pn_w = (sw - 8.0) / 2.0
            p.setBrush(surf)
            p.drawRoundedRect(QtCore.QRectF(sx + 2.0, pn_y, pn_w, 17.0), 5.0, 5.0)
            p.drawRoundedRect(QtCore.QRectF(sx + 6.0 + pn_w, pn_y, pn_w, 17.0), 5.0, 5.0)

            # Bottom Volume Slider card with audio sink icon + >60% ear-safety zone
            vol_box = QtCore.QRectF(sx + 2.0, body_y + 91.0, sw - 4.0, 22.0)
            p.setBrush(surf)
            p.drawRoundedRect(vol_box, 6.0, 6.0)
            # Mini headphones / sink indicator circle on left
            p.setBrush(acc_soft)
            p.drawEllipse(QtCore.QRectF(sx + 6.0, body_y + 96.0, 12.0, 12.0))
            p.setBrush(acc)
            p.drawEllipse(QtCore.QRectF(sx + 9.5, body_y + 99.5, 5.0, 5.0))
            # Slider track with 60% ear-safety amber/red tail
            tx = sx + 22.0
            tw = sw - 29.0
            ty = body_y + 99.5
            p.setBrush(bg)
            p.drawRoundedRect(QtCore.QRectF(tx, ty, tw, 5.0), 2.5, 2.5)
            # Danger zone tail (>60%)
            p.setBrush(err_col)
            p.setOpacity(0.55)
            p.drawRoundedRect(QtCore.QRectF(tx + tw * 0.60, ty, tw * 0.40, 5.0), 2.5, 2.5)
            p.setOpacity(1.0)
            # Active fill up to ~52%
            p.setBrush(acc)
            p.drawRoundedRect(QtCore.QRectF(tx, ty, tw * 0.52, 5.0), 2.5, 2.5)
            # Thumb dot
            p.setBrush(txt)
            p.drawEllipse(QtCore.QRectF(tx + tw * 0.52 - 4.0, ty - 2.0, 9.0, 9.0))

        elif self._mode == "navigation":
            # Realistic cross-arrow Navigation Remote (Up / Left-Enter-Right / Down + Space & Esc)
            enter_col = QtGui.QColor("#2e7d32")
            esc_col = QtGui.QColor("#b71c1c")
            col_w = (sw - 10.0) / 3.0
            row_h = 25.0
            top_y = body_y + 2.0
            # Up (center col, row 0)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(surf)
            p.drawRoundedRect(QtCore.QRectF(sx + 5.0 + col_w, top_y, col_w, row_h), 5.0, 5.0)
            # Middle row: Left (accent), Enter (green), Right (accent)
            mid_y = top_y + row_h + 4.0
            p.setBrush(acc)
            p.drawRoundedRect(QtCore.QRectF(sx + 2.0, mid_y, col_w, row_h), 5.0, 5.0)
            p.setBrush(enter_col)
            p.drawRoundedRect(QtCore.QRectF(sx + 5.0 + col_w, mid_y, col_w, row_h), 5.0, 5.0)
            p.setBrush(acc)
            p.drawRoundedRect(QtCore.QRectF(sx + 8.0 + col_w * 2.0, mid_y, col_w, row_h), 5.0, 5.0)
            # Down (center col, row 2)
            bot_y = mid_y + row_h + 4.0
            p.setBrush(surf)
            p.drawRoundedRect(QtCore.QRectF(sx + 5.0 + col_w, bot_y, col_w, row_h), 5.0, 5.0)
            # Bottom Space / Esc bar
            bar_y = bot_y + row_h + 6.0
            bw = (sw - 8.0) / 2.0
            p.setBrush(surf)
            p.drawRoundedRect(QtCore.QRectF(sx + 2.0, bar_y, bw, 17.0), 5.0, 5.0)
            p.setBrush(esc_col)
            p.drawRoundedRect(QtCore.QRectF(sx + 6.0 + bw, bar_y, bw, 17.0), 5.0, 5.0)

        else:
            # Simple full-bleed Prev / Next split zones
            half_h = (body_h - 6.0) / 2.0
            p.setBrush(surf)
            p.setPen(QtGui.QPen(bd, 1.0))
            p.drawRoundedRect(QtCore.QRectF(sx + 2.0, body_y, sw - 4.0, half_h), 8.0, 8.0)
            p.setBrush(acc)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawRoundedRect(QtCore.QRectF(sx + 2.0, body_y + half_h + 6.0, sw - 4.0, half_h), 8.0, 8.0)
            # Arrows inside both zones
            cx = sx + sw / 2.0
            y1 = body_y + half_h / 2.0
            y2 = body_y + half_h + 6.0 + half_h / 2.0
            p.setPen(QtGui.QPen(txt, 1.8))
            p.drawPolyline(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(cx + 4.0, y1 - 6.0),
                        QtCore.QPointF(cx - 4.0, y1),
                        QtCore.QPointF(cx + 4.0, y1 + 6.0),
                    ]
                )
            )
            p.setPen(QtGui.QPen(parse_qcolor(self._tokens.text_on_accent, QtGui), 2.0))
            p.drawPolyline(
                QtGui.QPolygonF(
                    [
                        QtCore.QPointF(cx - 4.0, y2 - 6.0),
                        QtCore.QPointF(cx + 4.0, y2),
                        QtCore.QPointF(cx - 4.0, y2 + 6.0),
                    ]
                )
            )
        p.end()


class ModePreviewPopover(QtWidgets.QWidget):
    """Wayland-safe animated hover preview card showing how each Session Mode looks on mobile."""

    _SLIDE_PAD = 8

    def __init__(
        self,
        host_window: QtWidgets.QWidget,
        motion: MotionConfig,
        tokens: ThemeTokens,
    ) -> None:
        super().__init__(host_window)
        self._host = host_window
        self._motion = motion
        self._tokens = tokens
        self._closing = False
        self._slide_dy = 6
        self._anim_group: QtCore.QParallelAnimationGroup | None = None
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._card = QtWidgets.QFrame(self)
        self._card.setObjectName("ModePreviewCard")
        row = QtWidgets.QHBoxLayout(self._card)
        row.setContentsMargins(12, 12, 14, 12)
        row.setSpacing(12)

        self._canvas = _ModeSchematicCanvas("presentation", tokens, self._card)
        row.addWidget(self._canvas, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)

        info = QtWidgets.QVBoxLayout()
        info.setContentsMargins(0, 2, 0, 2)
        info.setSpacing(6)
        self._title_lbl = QtWidgets.QLabel("Presentation Mode", self._card)
        self._title_lbl.setObjectName("CardTitle")
        self._desc_lbl = QtWidgets.QLabel("", self._card)
        self._desc_lbl.setObjectName("MutedLabel")
        self._desc_lbl.setWordWrap(True)
        self._desc_lbl.setMinimumWidth(220)
        self._desc_lbl.setMaximumWidth(250)

        self._chips_row = QtWidgets.QHBoxLayout()
        self._chips_row.setContentsMargins(0, 4, 0, 0)
        self._chips_row.setSpacing(5)
        self._chip_widgets: list[PillBadge] = []

        info.addWidget(self._title_lbl)
        info.addWidget(self._desc_lbl)
        info.addLayout(self._chips_row)
        info.addStretch(1)
        row.addLayout(info, 1)
        self.hide()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for chip in self._chip_widgets:
            chip.set_theme(tokens)

    def show_mode(self, mode: str, anchor: QtWidgets.QWidget, seg_rect: QtCore.QRect) -> None:
        if not self._host.isVisible():
            return
        meta = MODE_PREVIEW_META.get(mode, MODE_PREVIEW_META["presentation"])
        title, desc, chips = meta
        self._canvas.set_mode(mode, self._tokens)
        self._title_lbl.setText(title)
        self._desc_lbl.setText(desc)

        while self._chips_row.count():
            item = self._chips_row.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._chip_widgets.clear()
        for label in chips[:3]:
            b = PillBadge(label, self._tokens, tone="accent", parent=self._card)
            b.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
            self._chips_row.addWidget(b)
            self._chip_widgets.append(b)
        self._chips_row.addStretch(1)

        pad = self._SLIDE_PAD
        self._card.adjustSize()
        sh = self._card.sizeHint()
        card_w = max(376, min(430, sh.width() + 6))
        card_h = max(178, sh.height() + 4)
        host_w = max(360, self._host.width())
        host_h = max(240, self._host.height())

        seg_top_left = anchor.mapTo(self._host, seg_rect.topLeft())
        cx = seg_top_left.x() + seg_rect.width() // 2
        card_x = max(10, min(cx - card_w // 2, host_w - card_w - 10))

        below_y = seg_top_left.y() + seg_rect.height() + 8
        above_y = seg_top_left.y() - card_h - 8
        if below_y + card_h <= host_h - 10:
            card_y = below_y
            self._slide_dy = -6
        else:
            card_y = max(10, above_y)
            self._slide_dy = 6

        was_visible = self.isVisible() and not self._closing
        self._closing = False
        if self._anim_group is not None:
            self._anim_group.stop()
            self._anim_group = None

        self.setGeometry(card_x - pad, card_y - pad, card_w + pad * 2, card_h + pad * 2)
        self._card.setGeometry(pad, pad, card_w, card_h)
        self.show()
        self.raise_()

        dur = self._motion.duration(140)
        if dur <= 0 or was_visible:
            self._card.setGraphicsEffect(cast(Any, None))
            return

        effect = QtWidgets.QGraphicsOpacityEffect(self._card)
        effect.setOpacity(0.0)
        self._card.setGraphicsEffect(effect)
        start_pos = QtCore.QPoint(pad, pad + self._slide_dy)
        end_pos = QtCore.QPoint(pad, pad)
        self._card.move(start_pos)

        grp = QtCore.QParallelAnimationGroup(self)
        fade = QtCore.QPropertyAnimation(effect, b"opacity", grp)
        fade.setDuration(dur)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        slide = QtCore.QPropertyAnimation(self._card, b"pos", grp)
        slide.setDuration(dur)
        slide.setStartValue(start_pos)
        slide.setEndValue(end_pos)
        slide.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        grp.addAnimation(fade)
        grp.addAnimation(slide)

        def _done() -> None:
            if not self._closing:
                with contextlib.suppress(RuntimeError):
                    self._card.setGraphicsEffect(cast(Any, None))

        grp.finished.connect(_done)
        self._anim_group = grp
        grp.start()

    def hide_animated(self) -> None:
        if not self.isVisible() or self._closing:
            return
        self._closing = True
        if self._anim_group is not None:
            self._anim_group.stop()
            self._anim_group = None
        dur = self._motion.duration(105)
        if dur <= 0:
            self.hide()
            return
        pad = self._SLIDE_PAD
        effect = QtWidgets.QGraphicsOpacityEffect(self._card)
        effect.setOpacity(1.0)
        self._card.setGraphicsEffect(effect)
        start_pos = self._card.pos()
        end_pos = QtCore.QPoint(pad, pad + self._slide_dy)
        grp = QtCore.QParallelAnimationGroup(self)
        fade = QtCore.QPropertyAnimation(effect, b"opacity", grp)
        fade.setDuration(dur)
        fade.setStartValue(1.0)
        fade.setEndValue(0.0)
        fade.setEasingCurve(QtCore.QEasingCurve.Type.InCubic)
        slide = QtCore.QPropertyAnimation(self._card, b"pos", grp)
        slide.setDuration(dur)
        slide.setStartValue(start_pos)
        slide.setEndValue(end_pos)
        slide.setEasingCurve(QtCore.QEasingCurve.Type.InCubic)
        grp.addAnimation(fade)
        grp.addAnimation(slide)

        def _finish() -> None:
            with contextlib.suppress(RuntimeError):
                self._card.setGraphicsEffect(cast(Any, None))
                self.hide()

        grp.finished.connect(_finish)
        self._anim_group = grp
        grp.start()


class SessionHomePage(QtWidgets.QWidget):
    """Unified landing view: Setup controls on the left, large QR Hub on the right."""

    def __init__(
        self,
        backend_getter: Callable[[], CockpitBackend],
        motion: MotionConfig,
        tokens: ThemeTokens,
        task_runner: Any,
        notify: Callable[[str, str], None],
        on_state_mutated: Callable[[], None],
        on_open_updater: Callable[[], None],
        on_attach_daemon: Callable[[], None],
        parent: QtWidgets.QWidget | None = None,
        *,
        on_open_settings: Callable[[], None] | None = None,
        on_toggle_standby: Callable[[], None] | None = None,
        on_inspect_tls: Callable[[], None] | None = None,
        ui_profile: str = "simple",
    ) -> None:
        super().__init__(parent)
        self._get_backend = backend_getter
        self._motion = motion
        self._tokens = tokens
        self._runner = task_runner
        self._notify = notify
        self._on_mutated = on_state_mutated
        self._on_open_updater = on_open_updater
        self._on_attach_daemon = on_attach_daemon
        self._on_open_settings = on_open_settings
        self._on_toggle_standby = on_toggle_standby
        self._on_inspect_tls = on_inspect_tls
        self._ui_profile = ui_profile if ui_profile in VALID_UI_PROFILES else "simple"
        self._urls: dict[str, Any] = {}
        self._one_use_url = ""
        self._last_qr_url = ""
        self._qr_px = 344
        self._layout_mode = "wide"
        self._syncing = False
        self._lock_ip_active = True
        self._admin_claimed = False
        self._pin_enabled = False
        self._current_pin = ""
        self._current_mode = "presentation"
        self._monitors_loaded = False
        self._mode_preview_popup: ModePreviewPopover | None = None
        self._pending_hover_mode: tuple[str, QtCore.QRect] | None = None
        self._mode_hover_timer = QtCore.QTimer(self)
        self._mode_hover_timer.setSingleShot(True)
        self._mode_hover_timer.setInterval(170)
        self._mode_hover_timer.timeout.connect(self._show_pending_mode_preview)
        self._qr_resize_timer = QtCore.QTimer(self)
        self._qr_resize_timer.setSingleShot(True)
        self._qr_resize_timer.setInterval(40)
        self._qr_resize_timer.timeout.connect(self._recompute_responsive_qr_size)

        self._build_ui()
        self.set_ui_profile(self._ui_profile)
        self._sync_mode_features_view("presentation")

    def _build_ui(self) -> None:
        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        # Keep right scrollbar gutter permanently reserved (track is transparent in QSS)
        # so expanding Session Actions never causes a mid-animation 12px horizontal reflow.
        scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        body = QtWidgets.QWidget()
        scroll.setWidget(body)
        root = QtWidgets.QVBoxLayout(body)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(14)

        self.page_title_lbl = QtWidgets.QLabel("Setup", body)
        self.page_title_lbl.setObjectName("PageTitle")
        root.addWidget(self.page_title_lbl)

        # Single unified hero card combining Setup (left) and Big QR (right)
        self.home_card = CardFrame("", "")
        self.qr_card = self.home_card
        self.controls_card = self.home_card

        self._split_grid = QtWidgets.QGridLayout()
        self._split_grid.setContentsMargins(0, 0, 0, 0)
        self._split_grid.setHorizontalSpacing(22)
        self._split_grid.setVerticalSpacing(16)

        self._setup_pane = self._build_setup_pane()
        self._split_divider = QtWidgets.QFrame(self.home_card)
        self._split_divider.setFixedWidth(1)
        self._split_divider.setStyleSheet(f"background: {self._tokens.border};")
        self._qr_pane = self._build_qr_pane()

        self._split_grid.addWidget(self._setup_pane, 0, 0)
        self._split_grid.addWidget(self._split_divider, 0, 1)
        self._split_grid.addWidget(self._qr_pane, 0, 2)
        self._split_grid.setColumnStretch(0, 10)
        self._split_grid.setColumnStretch(1, 0)
        self._split_grid.setColumnStretch(2, 11)
        self.home_card.body_layout.addLayout(self._split_grid)

        root.addWidget(self.home_card)
        root.addStretch(1)

    @staticmethod
    def _make_toggle_cell(
        toggle: QtWidgets.QWidget, hint: str, parent: QtWidgets.QWidget
    ) -> QtWidgets.QWidget:
        cell = QtWidgets.QWidget(parent)
        row = QtWidgets.QHBoxLayout(cell)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(toggle)
        row.addWidget(HelpHintButton(hint, cell))
        row.addStretch(1)
        return cell

    def _build_setup_pane(self) -> QtWidgets.QWidget:
        pane = QtWidgets.QWidget(self.home_card)
        lay = QtWidgets.QVBoxLayout(pane)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        self.setup_title_lbl = QtWidgets.QLabel("Quick Setup", pane)
        self.setup_title_lbl.setObjectName("CardTitle")
        self.setup_sub_lbl = QtWidgets.QLabel(
            "1. Pick what you want to control.  2. Scan the QR code with your phone.",
            pane,
        )
        self.setup_sub_lbl.setObjectName("MutedLabel")
        self.setup_sub_lbl.setWordWrap(True)
        lay.addWidget(self.setup_title_lbl)
        lay.addWidget(self.setup_sub_lbl)

        # 1. Session Mode with crisp icons + animated hover preview cards
        mode_hdr = QtWidgets.QHBoxLayout()
        mode_hdr.setSpacing(6)
        mode_lbl = QtWidgets.QLabel("SESSION MODE", pane)
        mode_lbl.setObjectName("SectionEyebrow")
        mode_hdr.addWidget(mode_lbl)
        mode_hdr.addWidget(
            HelpHintButton(
                "Hover any mode to preview its mobile layout. Switching modes updates connected phones live.",
                pane,
            )
        )
        mode_hdr.addStretch(1)
        lay.addLayout(mode_hdr)

        self.mode_seg = SegmentedControl(
            MODE_SEGMENTS,
            self._motion,
            self._tokens,
            pane,
            icons=MODE_ICONS,
        )
        self.mode_seg.selectionChanged.connect(self._on_mode_changed)
        self.mode_seg.segmentHovered.connect(self._on_mode_segment_hovered)
        self.mode_seg.segmentHoverLeft.connect(self._on_mode_segment_hover_left)
        self.mode_combo = StyledComboBox(pane, min_width=135, max_width=215)
        self.mode_combo.addItems(sorted(MODES))
        self.mode_combo.setVisible(False)
        self.mode_combo.currentTextChanged.connect(self._on_mode_changed)
        lay.addWidget(self.mode_seg)

        # 2. Room Access
        access_hdr = QtWidgets.QHBoxLayout()
        access_hdr.setSpacing(6)
        access_lbl = QtWidgets.QLabel("ROOM ACCESS", pane)
        access_lbl.setObjectName("SectionEyebrow")
        access_hdr.addWidget(access_lbl)
        access_hdr.addWidget(
            HelpHintButton(
                "Single-Client locks control to one phone or tablet. "
                "Multi-Client lets multiple people join with role links (Admin, Co-Presenter, Moderator, Viewer).",
                pane,
            )
        )
        access_hdr.addStretch(1)
        lay.addLayout(access_hdr)

        self.room_mode_seg = SegmentedControl(ROOM_ACCESS_SEGMENTS, self._motion, self._tokens, pane)
        self.room_mode_seg.selectionChanged.connect(self._on_room_mode_changed)
        lay.addWidget(self.room_mode_seg)

        # 2b. New Joiners Policy (smooth animated reveal in Multi-Client mode)
        self._policy_container = QtWidgets.QWidget(pane)
        pol_lay = QtWidgets.QVBoxLayout(self._policy_container)
        pol_lay.setContentsMargins(0, 2, 0, 0)
        pol_lay.setSpacing(6)
        pol_lbl = QtWidgets.QLabel("NEW JOINERS POLICY", self._policy_container)
        pol_lbl.setObjectName("SectionEyebrow")
        self.policy_seg = SegmentedControl(
            POLICY_SEGMENTS, self._motion, self._tokens, self._policy_container
        )
        self.policy_seg.selectionChanged.connect(self._on_policy_changed)
        self.policy_combo = StyledComboBox(self._policy_container, min_width=135, max_width=215)
        self.policy_combo.addItems(sorted(VALID_JOIN_POLICIES))
        self.policy_combo.setVisible(False)
        self.policy_combo.currentTextChanged.connect(self._on_policy_changed)
        pol_lay.addWidget(pol_lbl)
        pol_lay.addWidget(self.policy_seg)
        self._policy_reveal = AnimatedRevealContainer(
            self._policy_container, self._motion, initially_visible=False, parent=pane
        )
        lay.addWidget(self._policy_reveal)

        # 3. Structured, Dynamic Live Features (organized sub-blocks adapting to selected mode + profile)
        self._live_features_wrap = QtWidgets.QWidget(pane)
        self._live_features_wrap.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        lf_lay = QtWidgets.QVBoxLayout(self._live_features_wrap)
        lf_lay.setContentsMargins(0, 2, 0, 0)
        lf_lay.setSpacing(8)

        # Sub-block A: Dynamic Mode Controls
        self._mode_features_card = QtWidgets.QFrame(self._live_features_wrap)
        self._mode_features_card.setObjectName("SubCard")
        self._mode_features_card.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        mf_lay = QtWidgets.QVBoxLayout(self._mode_features_card)
        mf_lay.setContentsMargins(12, 10, 12, 10)
        mf_lay.setSpacing(8)

        self._mode_features_hdr = QtWidgets.QLabel("PRESENTATION TOOLS", self._mode_features_card)
        self._mode_features_hdr.setObjectName("SectionEyebrow")
        mf_lay.addWidget(self._mode_features_hdr)

        # Presentation mode controls (clean single horizontal flow row)
        self._pres_features_w = FlowContainer(h_spacing=14, v_spacing=8, parent=self._mode_features_card)

        self.quick_qa_chk = ToggleSwitch(qt_text("Live Q&A"), self._pres_features_w, motion=self._motion)
        self.quick_qa_chk.toggled.connect(self._on_quick_qa_toggled)
        self.quick_rehearsal_chk = ToggleSwitch("Rehearsal", self._pres_features_w, motion=self._motion)
        self.quick_rehearsal_chk.toggled.connect(self._on_quick_rehearsal_toggled)
        self.quick_paint_chk = ToggleSwitch("Client Drawing", self._pres_features_w, motion=self._motion)
        self.quick_paint_chk.toggled.connect(
            lambda checked: self._on_flag_toggled("client_paint", checked, "Client drawing")
        )
        self.quick_reactions_chk = ToggleSwitch("Reactions", self._pres_features_w, motion=self._motion)
        self.quick_reactions_chk.toggled.connect(
            lambda checked: self._on_flag_toggled("reactions", checked, "Audience reactions")
        )

        self._qa_cell = self._make_toggle_cell(
            self.quick_qa_chk,
            "Allows audience members to submit and upvote questions from their phones (Multi-Client Presentation mode).",
            self._pres_features_w,
        )
        self._pres_features_w.add_widget(self._qa_cell)
        self._pres_features_w.add_widget(
            self._make_toggle_cell(
                self.quick_rehearsal_chk,
                "Tracks per-slide timing and pacing against your target duration in the Stage tab.",
                self._pres_features_w,
            )
        )
        self._paint_cell = self._make_toggle_cell(
            self.quick_paint_chk,
            "Lets connected presenter clients draw live ink annotations onto your presentation screen.",
            self._pres_features_w,
        )
        self._pres_features_w.add_widget(self._paint_cell)
        self._reactions_cell = self._make_toggle_cell(
            self.quick_reactions_chk,
            "Enables ephemeral audience quick reaction pulses (thumbs up, question, faster, slower).",
            self._pres_features_w,
        )
        self._pres_features_w.add_widget(self._reactions_cell)
        self._sync_pres_feature_cells()
        mf_lay.addWidget(self._pres_features_w)

        # Remote Desktop mode controls
        self._remote_features_w = QtWidgets.QWidget(self._mode_features_card)
        rem_grid = QtWidgets.QGridLayout(self._remote_features_w)
        rem_grid.setContentsMargins(0, 0, 0, 0)
        rem_grid.setHorizontalSpacing(14)
        rem_grid.setVerticalSpacing(8)
        self.quick_remote_audio_chk = ToggleSwitch(
            "Host Audio", self._remote_features_w, motion=self._motion
        )
        self.quick_remote_audio_chk.toggled.connect(
            lambda checked: self._on_flag_toggled("audio_stream", checked, "Host audio streaming")
        )
        self.quick_clipboard_chk = ToggleSwitch(
            "Clipboard Sync", self._remote_features_w, motion=self._motion
        )
        self.quick_clipboard_chk.toggled.connect(
            lambda checked: self._on_flag_toggled("clipboard", checked, "Admin clipboard sync")
        )
        rem_grid.addWidget(
            self._make_toggle_cell(
                self.quick_remote_audio_chk,
                "Streams live host desktop audio to the connected remote client over LAN.",
                self._remote_features_w,
            ),
            0,
            0,
        )
        rem_grid.addWidget(
            self._make_toggle_cell(
                self.quick_clipboard_chk,
                "Allows the Admin client to copy and paste text bidirectionally with this computer.",
                self._remote_features_w,
            ),
            0,
            1,
        )
        rem_grid.setColumnStretch(0, 1)
        rem_grid.setColumnStretch(1, 1)
        self._remote_features_w.setVisible(False)
        mf_lay.addWidget(self._remote_features_w)

        # Media mode controls
        self._media_features_w = QtWidgets.QWidget(self._mode_features_card)
        med_lay = QtWidgets.QHBoxLayout(self._media_features_w)
        med_lay.setContentsMargins(0, 0, 0, 0)
        med_lay.setSpacing(8)
        self.quick_media_audio_chk = ToggleSwitch(
            "Host Audio", self._media_features_w, motion=self._motion
        )
        self.quick_media_audio_chk.toggled.connect(
            lambda checked: self._on_flag_toggled("audio_stream", checked, "Host audio streaming")
        )
        med_lay.addWidget(
            self._make_toggle_cell(
                self.quick_media_audio_chk,
                "Streams host playback audio directly to your phone or tablet.",
                self._media_features_w,
            )
        )
        med_lay.addStretch(1)
        self._media_features_w.setVisible(False)
        mf_lay.addWidget(self._media_features_w)

        # Navigation / Simple lightweight mode note (+ Privacy Guard in Advanced)
        self._minimal_features_w = QtWidgets.QWidget(self._mode_features_card)
        min_lay = QtWidgets.QVBoxLayout(self._minimal_features_w)
        min_lay.setContentsMargins(0, 0, 0, 0)
        min_lay.setSpacing(6)
        self._minimal_mode_note = QtWidgets.QLabel(
            "Lightweight key-control mode — ready to scan with zero extra room overlays.",
            self._minimal_features_w,
        )
        self._minimal_mode_note.setObjectName("MutedLabel")
        self._minimal_mode_note.setWordWrap(True)
        self.quick_privacy_chk = ToggleSwitch(
            "Privacy Guard", self._minimal_features_w, motion=self._motion
        )
        self.quick_privacy_chk.toggled.connect(
            lambda checked: self._on_flag_toggled("privacy_guard", checked, "Host privacy guard")
        )
        self._privacy_cell = self._make_toggle_cell(
            self.quick_privacy_chk,
            "Mutes host desktop notifications (Do-Not-Disturb) and system alerts while presenting.",
            self._minimal_features_w,
        )
        min_lay.addWidget(self._minimal_mode_note)
        min_lay.addWidget(self._privacy_cell)
        self._minimal_features_w.setVisible(False)
        mf_lay.addWidget(self._minimal_features_w)

        lf_lay.addWidget(self._mode_features_card)

        # Sub-block B: Security (Advanced profile ONLY — hidden in Simple mode)
        self._security_features_card = QtWidgets.QFrame(self._live_features_wrap)
        self._security_features_card.setObjectName("SubCard")
        self._security_features_card.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        sec_lay = QtWidgets.QVBoxLayout(self._security_features_card)
        sec_lay.setContentsMargins(12, 10, 12, 10)
        sec_lay.setSpacing(8)

        sec_hdr = QtWidgets.QLabel("CONNECTION SECURITY", self._security_features_card)
        sec_hdr.setObjectName("SectionEyebrow")
        sec_lay.addWidget(sec_hdr)

        tls_row = QtWidgets.QHBoxLayout()
        tls_row.setSpacing(8)
        self.quick_tls_chk = ToggleSwitch(
            "HTTPS / TLS", self._security_features_card, motion=self._motion
        )
        self.quick_tls_chk.toggled.connect(self._on_quick_tls_toggled)
        tls_row.addWidget(self.quick_tls_chk)
        tls_row.addWidget(
            HelpHintButton(
                "Encrypts LAN traffic with Slider's automatic Local CA certificate. "
                "Toggling while running applies on next Stop -> Start.",
                self._security_features_card,
            )
        )
        tls_row.addStretch(1)
        self.tls_inspect_btn = QtWidgets.QPushButton("Inspect Cert", self._security_features_card)
        self.tls_inspect_btn.setObjectName("ChipBtn")
        self.tls_inspect_btn.setIcon(get_icon("lock", color=self._tokens.ok))
        self.tls_inspect_btn.setVisible(False)
        if self._on_inspect_tls is not None:
            self.tls_inspect_btn.clicked.connect(self._on_inspect_tls)
        tls_row.addWidget(self.tls_inspect_btn)
        sec_lay.addLayout(tls_row)

        lf_lay.addWidget(self._security_features_card)
        lay.addWidget(self._live_features_wrap)

        # 4. Animated Collapsible Session Actions (available in BOTH Simple and Advanced profiles!)
        self.session_actions_drawer = AnimatedCollapsibleSection(
            "Session Actions",
            self._motion,
            self._tokens,
            hint_text="Quick controls to rotate the session token, reset Admin, clear screen drawings, or purge session data.",
            parent=pane,
        )
        self.session_actions_toggle = self.session_actions_drawer.toggle_btn
        self._session_actions_panel = self.session_actions_drawer.panel
        panel_lay = self.session_actions_drawer.panel_layout

        # Core Row 1: Rotate Token + Kick Clients toggle + (?) explanation
        rot_row = QtWidgets.QHBoxLayout()
        rot_row.setSpacing(8)
        self.rotate_btn = QtWidgets.QPushButton("Rotate Token", self._session_actions_panel)
        self.rotate_btn.setObjectName("ChipBtn")
        self.rotate_btn.setMinimumHeight(32)
        self.rotate_btn.setIcon(get_icon("refresh", color=self._tokens.text))
        self.rotate_btn.clicked.connect(self._rotate_token)
        self.kick_chk = ToggleSwitch(
            "Disconnect clients on rotate",
            self._session_actions_panel,
            motion=self._motion,
        )
        rot_row.addWidget(self.rotate_btn)
        rot_row.addWidget(self.kick_chk)
        rot_row.addWidget(
            HelpHintButton(
                "Disconnects all connected non-admin clients (co-presenters, moderators, and viewers) "
                "immediately instead of giving them a 60-second grace window.",
                self._session_actions_panel,
            )
        )
        rot_row.addStretch(1)
        panel_lay.addLayout(rot_row)

        # Core Row 2: Reset Admin / Panic Clear Overlay / Purge Session (clean aligned action bar)
        core_sep = QtWidgets.QFrame(self._session_actions_panel)
        core_sep.setFixedHeight(1)
        core_sep.setStyleSheet(f"background: {self._tokens.border};")
        self._core_actions_sep = core_sep
        panel_lay.addWidget(core_sep)

        self._action_rows_flow = FlowContainer(
            h_spacing=12, v_spacing=8, parent=self._session_actions_panel
        )

        self.reset_admin_btn = QtWidgets.QPushButton("Reset Admin", self._action_rows_flow)
        self.reset_admin_btn.setObjectName("ChipBtn")
        self.reset_admin_btn.setMinimumHeight(32)
        self.reset_admin_btn.setIcon(get_icon("shield", color=self._tokens.text))
        self.reset_admin_btn.clicked.connect(self._reset_admin_claim)

        self.panic_btn = QtWidgets.QPushButton("Clear Overlay", self._action_rows_flow)
        self.panic_btn.setObjectName("WarnBtn")
        self.panic_btn.setMinimumHeight(32)
        self.panic_btn.setIcon(get_icon("eraser", color=self._tokens.warn_text))
        self.panic_btn.clicked.connect(self._panic_clear)

        self.purge_btn = QtWidgets.QPushButton("Clear Session Data", self._action_rows_flow)
        self.purge_btn.setObjectName("DangerBtn")
        self.purge_btn.setMinimumHeight(32)
        self.purge_btn.setIcon(get_icon("trash", color=self._tokens.err_text))
        self.purge_btn.setToolTip("Wipes Q&A, drawings, and logs; keeps connected clients")
        self.purge_btn.clicked.connect(self._purge_session)

        action_specs = (
            (
                self.reset_admin_btn,
                "Clears the active Admin claim so the next Admin QR scan can claim Admin rights.",
            ),
            (
                self.panic_btn,
                "Immediately erases all slide drawings and turns off the laser pointer on your screen.",
            ),
            (
                self.purge_btn,
                "Wipes Q&A, drawings, and logs; keeps connected clients.",
            ),
        )
        self._sec_buttons = (self.reset_admin_btn, self.panic_btn, self.purge_btn)
        for btn, tip in action_specs:
            pair = QtWidgets.QWidget(self._action_rows_flow)
            pair_lay = QtWidgets.QHBoxLayout(pair)
            pair_lay.setContentsMargins(0, 0, 0, 0)
            pair_lay.setSpacing(6)
            pair_lay.addWidget(btn)
            pair_lay.addWidget(HelpHintButton(tip, pair))
            self._action_rows_flow.add_widget(pair)
        panel_lay.addWidget(self._action_rows_flow)

        # Advanced-only organizer controls inside Session Actions
        self._adv_actions_box = QtWidgets.QWidget(self._session_actions_panel)
        adv_lay = QtWidgets.QVBoxLayout(self._adv_actions_box)
        adv_lay.setContentsMargins(0, 4, 0, 0)
        adv_lay.setSpacing(8)

        adv_sep = QtWidgets.QFrame(self._adv_actions_box)
        adv_sep.setFixedHeight(1)
        adv_sep.setStyleSheet(f"background: {self._tokens.border};")
        self._adv_actions_sep = adv_sep
        adv_lay.addWidget(adv_sep)

        adv_hdr = QtWidgets.QLabel("ADVANCED ORGANIZER CONTROLS", self._adv_actions_box)
        adv_hdr.setObjectName("SectionEyebrow")
        adv_lay.addWidget(adv_hdr)

        adv_grid = QtWidgets.QGridLayout()
        adv_grid.setHorizontalSpacing(14)
        adv_grid.setVerticalSpacing(8)

        self.adv_pin_btn = QtWidgets.QPushButton("Join PIN: Off", self._adv_actions_box)
        self.adv_pin_btn.setObjectName("ChipBtn")
        self.adv_pin_btn.setMinimumHeight(32)
        self.adv_pin_btn.setIcon(get_icon("key", color=self._tokens.text))
        self.adv_pin_btn.clicked.connect(self._open_pin_dialog)

        self.adv_mdns_chk = ToggleSwitch("mDNS (.local)", self._adv_actions_box, motion=self._motion)
        self.adv_mdns_chk.toggled.connect(
            lambda checked: self._on_flag_toggled("mdns", checked, "mDNS (.local) discovery")
        )

        mon_wrap = QtWidgets.QWidget(self._adv_actions_box)
        mon_row = QtWidgets.QHBoxLayout(mon_wrap)
        mon_row.setContentsMargins(0, 0, 0, 0)
        mon_row.setSpacing(6)
        mon_lbl = QtWidgets.QLabel("Monitor:", mon_wrap)
        mon_lbl.setObjectName("MutedLabel")
        self.adv_monitor_combo = StyledComboBox(mon_wrap, min_width=112, max_width=155)
        self.adv_monitor_combo.addItem("auto", "auto")
        self.adv_monitor_combo.addItem("primary", "primary")
        self.adv_monitor_combo.currentIndexChanged.connect(self._on_adv_monitor_changed)
        mon_row.addWidget(mon_lbl)
        mon_row.addWidget(self.adv_monitor_combo)
        mon_row.addWidget(
            HelpHintButton(
                "Chooses which display is captured for live previews and click-through ink overlays.",
                mon_wrap,
            )
        )
        mon_row.addStretch(1)

        self.adv_copy_debug_btn = QtWidgets.QPushButton("Copy Debug JSON", self._adv_actions_box)
        self.adv_copy_debug_btn.setObjectName("ChipBtn")
        self.adv_copy_debug_btn.setMinimumHeight(32)
        self.adv_copy_debug_btn.setIcon(get_icon("copy", color=self._tokens.text))
        self.adv_copy_debug_btn.clicked.connect(self._copy_debug)

        adv_grid.addWidget(
            self._make_toggle_cell(
                self.adv_pin_btn,
                "Require a 4-8 digit Join PIN for new phones/tablets connecting to the room.",
                self._adv_actions_box,
            ),
            0,
            0,
        )
        adv_grid.addWidget(
            self._make_toggle_cell(
                self.adv_mdns_chk,
                "Advertises a friendly .local LAN address (off by default for locked-down networks).",
                self._adv_actions_box,
            ),
            0,
            1,
        )
        adv_grid.addWidget(mon_wrap, 1, 0)
        adv_grid.addWidget(
            self._make_toggle_cell(
                self.adv_copy_debug_btn,
                "Copies a redacted diagnostic snapshot (no tokens or PINs) to your clipboard.",
                self._adv_actions_box,
            ),
            1,
            1,
        )
        adv_grid.setColumnStretch(0, 1)
        adv_grid.setColumnStretch(1, 1)
        adv_lay.addLayout(adv_grid)
        panel_lay.addWidget(self._adv_actions_box)

        lay.addWidget(self.session_actions_drawer)

        lay.addStretch(1)

        # Compact footer link to full Settings
        footer = QtWidgets.QHBoxLayout()
        footer.setSpacing(8)
        self._footer_hint = QtWidgets.QLabel(
            "Join PIN, monitor, mDNS, TLS certs & more live in Settings.", pane
        )
        self._footer_hint.setObjectName("MutedLabel")
        self._footer_hint.setWordWrap(True)
        self.full_settings_btn = QtWidgets.QPushButton("All Settings →", pane)
        self.full_settings_btn.setObjectName("ChipBtn")
        self.full_settings_btn.setIcon(get_icon("settings", color=self._tokens.text))
        if self._on_open_settings is not None:
            self.full_settings_btn.clicked.connect(self._on_open_settings)
        footer.addWidget(self._footer_hint, 1)
        footer.addWidget(self.full_settings_btn)
        lay.addLayout(footer)
        return pane

    def _build_qr_pane(self) -> QtWidgets.QWidget:
        pane = QtWidgets.QWidget(self.home_card)
        lay = QtWidgets.QVBoxLayout(pane)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)

        qr_title = QtWidgets.QLabel("Scan to Connect", pane)
        qr_title.setObjectName("CardTitle")
        qr_title.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(qr_title)

        # Compact role selector (smooth animated reveal in Multi-Client mode)
        self._role_row_widget = QtWidgets.QWidget(pane)
        role_row = QtWidgets.QHBoxLayout(self._role_row_widget)
        role_row.setContentsMargins(0, 0, 0, 0)
        role_row.setSpacing(6)
        role_row.addStretch(1)
        role_lbl = QtWidgets.QLabel("QR Link:", self._role_row_widget)
        role_lbl.setObjectName("MutedLabel")
        self.role_combo = StyledComboBox(self._role_row_widget, min_width=205, max_width=265)
        for key, label in QR_ROLES:
            self.role_combo.addItem(qt_text(label), key)
        self.role_combo.currentIndexChanged.connect(self._on_role_combo_changed)
        self._qr_role_help_btn = HelpHintButton(
            "• Automatic: 1st scanner claims Admin; additional devices join under your Join Policy (Allow / Viewer / Mute / Reject).\n"
            "• Admin: Grants Admin to one device only — won't work for a 2nd device until you click Reset Admin.\n"
            "• Co-Presenter / Moderator / Viewer: Assigns that exact role directly.",
            self._role_row_widget,
        )
        self.mint_btn = QtWidgets.QPushButton("1-Use Invite", self._role_row_widget)
        self.mint_btn.setObjectName("ChipBtn")
        self.mint_btn.setMinimumHeight(34)
        self.mint_btn.setIcon(get_icon("key", color=self._tokens.text))
        self.mint_btn.clicked.connect(self._open_one_use_dialog)
        role_row.addWidget(role_lbl)
        role_row.addWidget(self.role_combo)
        role_row.addWidget(self._qr_role_help_btn)
        role_row.addWidget(self.mint_btn)
        role_row.addStretch(1)
        self._role_reveal = AnimatedRevealContainer(
            self._role_row_widget, self._motion, initially_visible=False, parent=pane
        )
        lay.addWidget(self._role_reveal)

        # Inline warning banner shown only when Admin QR is selected while an Admin is already claimed
        self._admin_claimed = False
        self._admin_claimed_banner = QtWidgets.QFrame(pane)
        self._admin_claimed_banner.setObjectName("WarnBanner")
        self._admin_claimed_banner.setVisible(False)
        acb_lay = QtWidgets.QHBoxLayout(self._admin_claimed_banner)
        acb_lay.setContentsMargins(10, 6, 10, 6)
        acb_lay.setSpacing(8)
        self._admin_claimed_lbl = QtWidgets.QLabel(
            "Admin is already claimed — this QR won't work for another device until Reset Admin.",
            self._admin_claimed_banner,
        )
        self._admin_claimed_lbl.setWordWrap(True)
        self._admin_claimed_reset_btn = QtWidgets.QPushButton("Reset Admin", self._admin_claimed_banner)
        self._admin_claimed_reset_btn.setObjectName("WarnBtn")
        self._admin_claimed_reset_btn.setMinimumHeight(26)
        self._admin_claimed_reset_btn.clicked.connect(self._reset_admin_claim)
        acb_lay.addWidget(self._admin_claimed_lbl, 1)
        acb_lay.addWidget(self._admin_claimed_reset_btn, 0)
        self._apply_admin_claimed_banner_style()
        lay.addWidget(self._admin_claimed_banner)

        # Large centered QR code card (fills available pane cleanly)
        self._qr_holder = QtWidgets.QFrame(pane)
        self._qr_holder.setObjectName("QrCard")
        qh_lay = QtWidgets.QVBoxLayout(self._qr_holder)
        qh_lay.setContentsMargins(12, 12, 12, 12)
        qh_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.qr_image = QtWidgets.QLabel("Generating QR…", self._qr_holder)
        self.qr_image.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.qr_image.setFixedSize(self._qr_px, self._qr_px)
        self.qr_image.setStyleSheet("color: #0f172a; background: #ffffff;")
        qh_lay.addWidget(self.qr_image)

        qr_center = QtWidgets.QHBoxLayout()
        qr_center.addStretch(1)
        qr_center.addWidget(self._qr_holder)
        qr_center.addStretch(1)
        lay.addLayout(qr_center)

        # Keep hidden attribute for compatibility without cluttering the QR pane
        self.qr_role_hint = QtWidgets.QLabel("", pane)
        self.qr_role_hint.setVisible(False)

        # Clean URL bar with Copy button only (no Open button)
        info_box = QtWidgets.QFrame(pane)
        info_box.setObjectName("SubCard")
        info_lay = QtWidgets.QVBoxLayout(info_box)
        info_lay.setContentsMargins(12, 10, 12, 10)
        info_lay.setSpacing(8)

        url_row = QtWidgets.QHBoxLayout()
        url_row.setSpacing(8)
        self.url_label = ElidedLabel("https://127.0.0.1:41458/…", parent=info_box)
        self.url_label.setObjectName("MonoLabel")
        self.copy_url_btn = QtWidgets.QPushButton("Copy", info_box)
        self.copy_url_btn.setObjectName("ChipBtn")
        self.copy_url_btn.setMinimumHeight(32)
        self.copy_url_btn.setIcon(get_icon("copy", color=self._tokens.text))
        self.copy_url_btn.clicked.connect(self._copy_active_url)
        url_row.addWidget(self.url_label, 1)
        url_row.addWidget(self.copy_url_btn, 0)
        info_lay.addLayout(url_row)

        self._mdns_row_widget = QtWidgets.QWidget(info_box)
        mdns_row = QtWidgets.QHBoxLayout(self._mdns_row_widget)
        mdns_row.setContentsMargins(0, 0, 0, 0)
        mdns_row.setSpacing(6)
        self.mdns_label = ElidedLabel("", parent=self._mdns_row_widget)
        self.mdns_label.setObjectName("MutedLabel")
        self.copy_mdns_btn = QtWidgets.QPushButton("Copy .local", self._mdns_row_widget)
        self.copy_mdns_btn.setObjectName("ChipBtn")
        self.copy_mdns_btn.setMinimumHeight(32)
        self.copy_mdns_btn.setIcon(get_icon("copy", color=self._tokens.text))
        self.copy_mdns_btn.clicked.connect(self._copy_mdns_url)
        mdns_row.addWidget(self.mdns_label, 1)
        mdns_row.addWidget(self.copy_mdns_btn)
        self._mdns_row_widget.setVisible(False)
        info_lay.addWidget(self._mdns_row_widget)

        lay.addWidget(info_box)
        lay.addStretch(1)
        return pane

    def _on_mode_segment_hovered(self, mode: str, seg_rect: QtCore.QRect) -> None:
        self._pending_hover_mode = (mode, seg_rect)
        if self._motion.is_reduced:
            self._show_pending_mode_preview()
        else:
            self._mode_hover_timer.start()

    def _on_mode_segment_hover_left(self) -> None:
        self._mode_hover_timer.stop()
        self._pending_hover_mode = None
        if self._mode_preview_popup is not None:
            self._mode_preview_popup.hide_animated()

    def _show_pending_mode_preview(self) -> None:
        if self._pending_hover_mode is None or not self.isVisible():
            return
        mode, seg_rect = self._pending_hover_mode
        host = self.window()
        if host is None or not host.isVisible():
            return
        if self._mode_preview_popup is None:
            self._mode_preview_popup = ModePreviewPopover(host, self._motion, self._tokens)
        self._mode_preview_popup.show_mode(mode, self.mode_seg, seg_rect)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._mode_hover_timer.stop()
        if self._mode_preview_popup is not None:
            self._mode_preview_popup.hide()
        super().hideEvent(event)

    @property
    def ui_profile(self) -> str:
        return self._ui_profile

    def _sync_pres_feature_cells(self) -> None:
        is_multi = not self._lock_ip_active
        is_adv = self._ui_profile == "advanced"
        changed = False
        for cell, want in (
            (self._qa_cell, is_multi),
            (self._paint_cell, is_multi),
            (self._reactions_cell, is_multi and is_adv),
        ):
            if cell.isHidden() == want:
                cell.setVisible(want)
                changed = True
        if changed:
            self._pres_features_w._deferred_reflow()

    def set_ui_profile(self, profile: str) -> None:
        """Switch Home between Simple (default beginner layout) and Advanced (organizer controls)."""
        clean = profile if profile in VALID_UI_PROFILES else "simple"
        self._ui_profile = clean
        is_adv = clean == "advanced"

        # HTTPS / TLS sub-block & extra organizer controls are Advanced-only
        self._security_features_card.setVisible(is_adv)
        self._sync_pres_feature_cells()
        self._privacy_cell.setVisible(is_adv)
        self._minimal_mode_note.setVisible(not is_adv)
        self._adv_actions_box.setVisible(is_adv)
        self._pres_features_w._deferred_reflow()

        if is_adv:
            self.setup_title_lbl.setText("Session Setup")
            self.setup_sub_lbl.setText(
                "Configure live mode, room access, security, and organizer controls."
            )
            self._footer_hint.setText("Deck, rehearsal timing, retention & more live in Settings.")
        else:
            self.setup_title_lbl.setText("Quick Setup")
            self.setup_sub_lbl.setText(
                "1. Pick what you want to control.  2. Scan the QR code with your phone."
            )
            self._footer_hint.setText("HTTPS/TLS, Join PIN, monitor & more live in Settings.")
        self._sync_mode_features_view(self._current_mode)
        self.session_actions_drawer.refresh_open_height()

    def _sync_mode_features_view(self, mode: str) -> None:
        clean = (mode or "presentation").strip().lower()
        self._current_mode = clean
        self._mode_features_hdr.setText(_MODE_FEATURE_TITLES.get(clean, "MODE TOOLS"))
        self._pres_features_w.setVisible(clean == "presentation")
        self._remote_features_w.setVisible(clean == "remote")
        self._media_features_w.setVisible(clean == "media")
        self._minimal_features_w.setVisible(clean not in ("presentation", "remote", "media"))

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._qr_resize_timer.start()

    def _recompute_responsive_qr_size(self) -> None:
        """Dynamically size the QR code to fill the QR pane cleanly without side gaps."""
        pane_w = self._qr_pane.width()
        if pane_w <= 60:
            pane_w = max(320, int(self.width() * (0.48 if self._layout_mode != "compact" else 0.86)))
        # Reserve padding inside _qr_holder (24px) + subtle breathing margin (16px)
        max_by_width = pane_w - 40
        role_extra = 48 if (not self._lock_ip_active) else 0
        # Reserve top page title + card padding + Scan to Connect title + URL bar
        avail_h = max(280, self.height() - (225 + role_extra))
        cap_max = 360 if self._layout_mode == "compact" else 432
        raw = min(max_by_width, avail_h, cap_max)
        snapped = max(240, (int(raw) // 8) * 8)
        self._set_qr_size(snapped)

    def set_layout_mode(self, mode: str) -> None:
        if mode == self._layout_mode:
            return
        self._layout_mode = mode
        self._split_grid.removeWidget(self._setup_pane)
        self._split_grid.removeWidget(self._split_divider)
        self._split_grid.removeWidget(self._qr_pane)
        if mode == "compact":
            self._split_divider.setVisible(False)
            self._split_grid.addWidget(self._setup_pane, 0, 0)
            self._split_grid.addWidget(self._qr_pane, 1, 0)
            self._split_grid.setColumnStretch(0, 1)
            self._split_grid.setColumnStretch(1, 0)
            self._split_grid.setColumnStretch(2, 0)
            self._set_qr_size(280)
        elif mode == "tiled":
            self._split_divider.setVisible(True)
            self._split_grid.addWidget(self._setup_pane, 0, 0)
            self._split_grid.addWidget(self._split_divider, 0, 1)
            self._split_grid.addWidget(self._qr_pane, 0, 2)
            self._split_grid.setColumnStretch(0, 10)
            self._split_grid.setColumnStretch(1, 0)
            self._split_grid.setColumnStretch(2, 11)
            self._set_qr_size(312)
        else:
            self._split_divider.setVisible(True)
            self._split_grid.addWidget(self._setup_pane, 0, 0)
            self._split_grid.addWidget(self._split_divider, 0, 1)
            self._split_grid.addWidget(self._qr_pane, 0, 2)
            self._split_grid.setColumnStretch(0, 10)
            self._split_grid.setColumnStretch(1, 0)
            self._split_grid.setColumnStretch(2, 11)
            self._set_qr_size(344)
        self._qr_resize_timer.start()

    def _set_qr_size(self, px: int) -> None:
        if px == self._qr_px:
            return
        self._qr_px = px
        self.qr_image.setFixedSize(px, px)
        self._last_qr_url = ""
        self._update_active_qr(force_animate=False)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for seg in (self.mode_seg, self.room_mode_seg, self.policy_seg):
            seg.set_theme(tokens)
        self.session_actions_drawer.set_theme(tokens)
        if self._mode_preview_popup is not None:
            self._mode_preview_popup.set_theme(tokens)
        self._split_divider.setStyleSheet(f"background: {tokens.border};")
        self._core_actions_sep.setStyleSheet(f"background: {tokens.border};")
        self._adv_actions_sep.setStyleSheet(f"background: {tokens.border};")
        self.copy_url_btn.setIcon(get_icon("copy", color=tokens.text))
        self.copy_mdns_btn.setIcon(get_icon("copy", color=tokens.text))
        self.full_settings_btn.setIcon(get_icon("settings", color=tokens.text))
        self.tls_inspect_btn.setIcon(get_icon("lock", color=tokens.ok))
        self.rotate_btn.setIcon(get_icon("refresh", color=tokens.text))
        self.reset_admin_btn.setIcon(get_icon("shield", color=tokens.text))
        self.panic_btn.setIcon(get_icon("eraser", color=tokens.warn_text))
        self.purge_btn.setIcon(get_icon("trash", color=tokens.err_text))
        self.adv_pin_btn.setIcon(get_icon("key", color=tokens.text))
        self.adv_copy_debug_btn.setIcon(get_icon("copy", color=tokens.text))
        self.mint_btn.setIcon(get_icon("key", color=tokens.text))
        self._apply_admin_claimed_banner_style()

    def _apply_admin_claimed_banner_style(self) -> None:
        tk = self._tokens
        self._admin_claimed_banner.setStyleSheet(
            f"QFrame#WarnBanner {{ background: {tk.warn_bg}; border: 1px solid {tk.warn_border}; "
            f"border-radius: 10px; }}"
        )
        self._admin_claimed_lbl.setStyleSheet(
            f"color: {tk.warn_text}; font-size: 12px; background: transparent;"
        )

    def _sync_admin_qr_claimed_ui(self) -> None:
        admin_idx = self.role_combo.findData("admin")
        if admin_idx >= 0:
            want_lbl = (
                qt_text("Admin (Claimed)") if self._admin_claimed else qt_text("Admin (1st Scan Claims)")
            )
            if self.role_combo.itemText(admin_idx) != want_lbl:
                self.role_combo.setItemText(admin_idx, want_lbl)
        show_warn = not self._lock_ip_active and self.active_qr_role() == "admin" and self._admin_claimed
        self._admin_claimed_banner.setVisible(show_warn)

    def active_qr_role(self) -> str:
        if self._lock_ip_active:
            return "remote"
        return str(self.role_combo.currentData() or "remote")

    def select_qr_role(self, role: str) -> None:
        idx = self.role_combo.findData(role)
        if idx >= 0:
            self.role_combo.setCurrentIndex(idx)

    def refresh(self, snapshot: dict[str, Any], urls: dict[str, Any]) -> None:
        self._urls = urls
        self._syncing = True
        try:
            mode = str(snapshot.get("mode") or "presentation")
            policy = str(snapshot.get("join_policy") or "allow")
            if self.mode_seg.current_key() != mode:
                self.mode_seg.set_current(mode, emit=False)
            if self.mode_combo.currentText() != mode:
                self.mode_combo.setCurrentText(mode)
            self._sync_mode_features_view(mode)

            if self.policy_seg.current_key() != policy:
                self.policy_seg.set_current(policy, emit=False)
            if self.policy_combo.currentText() != policy:
                self.policy_combo.setCurrentText(policy)

            lock_ip_on = bool(snapshot.get("lock_ip", True))
            changed_lock = lock_ip_on != self._lock_ip_active
            self._lock_ip_active = lock_ip_on
            want_room = "single" if lock_ip_on else "multi"
            if self.room_mode_seg.current_key() != want_room:
                self.room_mode_seg.set_current(want_room, emit=False)
            self._policy_reveal.set_revealed(not lock_ip_on, animate=changed_lock and self.isVisible())
            self._role_reveal.set_revealed(not lock_ip_on, animate=changed_lock and self.isVisible())
            if changed_lock:
                self._qr_resize_timer.start()
            self._sync_pres_feature_cells()

            if lock_ip_on:
                if self.role_combo.currentData() != "remote":
                    self.role_combo.blockSignals(True)
                    self.role_combo.setCurrentIndex(0)
                    self.role_combo.blockSignals(False)
                self.qr_role_hint.setText("Scan with your phone camera to connect (Single-Client mode).")
            else:
                role = str(self.role_combo.currentData() or "remote")
                self.qr_role_hint.setText(_ROLE_HINTS.get(role, _ROLE_HINTS["remote"]))

            self._admin_claimed = bool(snapshot.get("admin_claimed") or snapshot.get("admin_ip"))
            self._sync_admin_qr_claimed_ui()

            sec = as_dict(snapshot.get("security"))
            pin_info = as_dict(sec.get("pin"))
            is_tls = bool(snapshot.get("is_tls") or snapshot.get("tls_sha256") or sec.get("tls"))
            self._pin_enabled = bool(pin_info.get("enabled", sec.get("pin_enabled", False)))
            self._current_pin = str(pin_info.get("pin") or sec.get("join_pin") or "")

            self.quick_tls_chk.setChecked(is_tls)
            self.tls_inspect_btn.setVisible(is_tls and self._on_inspect_tls is not None)
            self.adv_pin_btn.setText(
                f"PIN: {self._current_pin}"
                if (self._pin_enabled and self._current_pin)
                else ("Join PIN: On" if self._pin_enabled else "Join PIN: Off")
            )

            qa_obj = as_dict(snapshot.get("qa"))
            self.quick_qa_chk.setChecked(bool(qa_obj.get("enabled", False)))
            reh_obj = as_dict(snapshot.get("rehearsal"))
            self.quick_rehearsal_chk.setChecked(bool(reh_obj.get("enabled", False)))
            self.quick_paint_chk.setChecked(bool(snapshot.get("client_paint_enabled", False)))
            react_obj = as_dict(snapshot.get("reactions"))
            self.quick_reactions_chk.setChecked(
                bool(react_obj.get("enabled", snapshot.get("reactions_enabled", True)))
            )

            audio_obj = as_dict(snapshot.get("remote_audio") or snapshot.get("audio"))
            audio_on = bool(audio_obj.get("enabled", False))
            self.quick_remote_audio_chk.setChecked(audio_on)
            self.quick_media_audio_chk.setChecked(audio_on)
            self.quick_clipboard_chk.setChecked(bool(snapshot.get("clipboard_enabled", False)))

            priv_obj = as_dict(snapshot.get("privacy_guard"))
            self.quick_privacy_chk.setChecked(bool(priv_obj.get("mute_audio") or priv_obj.get("dnd")))

            mdns_obj = as_dict(snapshot.get("mdns"))
            self.adv_mdns_chk.setChecked(bool(mdns_obj.get("active", False)))

            sel_mon = str(snapshot.get("selected_monitor") or snapshot.get("target_monitor") or "auto")
            snap_mons = snapshot.get("monitors")
            if isinstance(snap_mons, list) and snap_mons:
                self._sync_monitor_items(snap_mons)
            elif not self._monitors_loaded:
                self._monitors_loaded = True
                self._runner.submit(
                    lambda: self._get_backend().list_monitors(),
                    on_done=self._sync_monitor_items,
                )
            m_idx = self.adv_monitor_combo.findData(sel_mon)
            if m_idx >= 0 and self.adv_monitor_combo.currentIndex() != m_idx:
                self.adv_monitor_combo.setCurrentIndex(m_idx)

            mdns_url = str(urls.get("mdns") or "")
            if mdns_url:
                self.mdns_label.setText(f"mDNS: {mdns_url}")
            self._mdns_row_widget.setVisible(bool(mdns_url))

            self._update_active_qr()
        finally:
            self._syncing = False

    def _active_qr_url(self) -> str:
        role = self.active_qr_role()
        if role == "one_use":
            return self._one_use_url or str(self._urls.get("remote") or "")
        return str(self._urls.get(role) or self._urls.get("remote") or "")

    def _on_role_combo_changed(self, _index: int) -> None:
        if self._syncing:
            return
        self._on_role_selected(str(self.role_combo.currentData() or "remote"))

    def _sync_monitor_items(self, mons: Any) -> None:
        if not isinstance(mons, list):
            return
        for m in mons:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or "")
            mlbl = str(m.get("label") or mid)
            if mid and self.adv_monitor_combo.findData(mid) < 0:
                self.adv_monitor_combo.addItem(mlbl, mid)

    def _on_role_selected(self, role: str) -> None:
        self.qr_role_hint.setText(_ROLE_HINTS.get(role, ""))
        self._sync_admin_qr_claimed_ui()
        self._update_active_qr(force_animate=True)

    def _open_one_use_dialog(self) -> None:
        dlg = OneUseInviteDialog(
            on_mint=lambda role, ttl_s: self._get_backend().mint_one_use_invite(
                role=role, ttl_seconds=float(ttl_s)
            ),
            tokens=self._tokens,
            motion=self._motion,
            task_runner=self._runner,
            parent=self.window(),
        )
        dlg.exec()

    def _update_active_qr(self, *, force_animate: bool = False) -> None:
        url = self._active_qr_url()
        if not url:
            return
        self.url_label.setText(url)
        if url != self._last_qr_url or force_animate:
            self._last_qr_url = url
            pix = render_qr_matrix_to_pixmap(url, size_px=self._qr_px)
            self.qr_image.setPixmap(pix)
            animate_qr_reveal(self.qr_image, self._motion)

    def _mint_one_use(self) -> None:
        def _work() -> dict[str, Any]:
            return self._get_backend().mint_one_use_invite(role="presenter")

        def _done(res: Any) -> None:
            if isinstance(res, dict) and res.get("url"):
                self._one_use_url = str(res["url"])
                self._update_active_qr(force_animate=True)
                self._notify("Minted single-use QR invite (valid 3 min).", "ok")

        self._runner.submit(_work, on_done=_done, on_error=lambda e: self._notify(e, "err"))

    def _copy_active_url(self) -> None:
        url = self._active_qr_url()
        if url:
            QtWidgets.QApplication.clipboard().setText(url)
            self._notify("Copied URL to clipboard.", "ok")

    def _copy_mdns_url(self) -> None:
        mdns = str(self._urls.get("mdns") or "")
        if mdns:
            QtWidgets.QApplication.clipboard().setText(mdns)
            self._notify("Copied .local URL.", "ok")

    def _copy_tls_fp(self) -> None:
        fp = str(self._urls.get("tls_sha256") or "")
        if fp:
            QtWidgets.QApplication.clipboard().setText(fp)
            self._notify("Copied TLS SHA-256 fingerprint.", "ok")

    def _on_mode_changed(self, mode: str) -> None:
        if self._syncing or not mode:
            return
        self._on_mode_segment_hover_left()
        self._sync_mode_features_view(mode)

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Switched mode to {mode}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().set_mode(mode),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_room_mode_changed(self, key: str) -> None:
        if self._syncing:
            return
        want_lock = key == "single"
        if want_lock == self._lock_ip_active:
            return
        self._lock_ip_active = want_lock
        self._policy_reveal.set_revealed(not want_lock, animate=True)
        self._role_reveal.set_revealed(not want_lock, animate=True)
        self._sync_pres_feature_cells()
        self._qr_resize_timer.start()

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(
                "Single-Client mode enabled." if want_lock else "Multi-Client mode enabled.",
                "ok",
            )

        def _err(e: str) -> None:
            self._notify(e, "err")
            self._on_mutated()

        self._runner.submit(
            lambda: self._get_backend().set_lock_ip(want_lock),
            on_done=_done,
            on_error=_err,
        )

    def _on_policy_changed(self, policy: str) -> None:
        if self._syncing or not policy:
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Join policy set to {policy}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().set_join_policy(policy),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_flag_toggled(self, flag: str, checked: bool, label: str) -> None:
        if self._syncing:
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"{label} {'enabled' if checked else 'disabled'}.", "info")

        self._runner.submit(
            lambda: self._get_backend().set_feature_flag(flag, bool(checked)),
            on_done=_done,
            on_error=lambda e: (self._on_mutated(), self._notify(e, "err")),
        )

    def _on_adv_monitor_changed(self, _index: int) -> None:
        if self._syncing:
            return
        mon = str(self.adv_monitor_combo.currentData() or "auto")
        self._runner.submit(
            lambda: self._get_backend().set_monitor(mon),
            on_done=lambda _r: (self._on_mutated(), self._notify(f"Target monitor set to {mon}.", "ok")),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_quick_tls_toggled(self, checked: bool) -> None:
        if self._syncing:
            return

        def _done(res: Any) -> None:
            self._on_mutated()
            if isinstance(res, dict) and res.get("restart_required"):
                reason = str(
                    res.get("restart_reason")
                    or "TLS change saved. Stop and Start Server to apply encryption changes."
                )
                self._notify(f"TLS Restart Required: {reason}", "warn")
            else:
                self._notify(
                    "TLS Encryption: HTTPS / TLS enabled."
                    if checked
                    else "TLS Encryption: HTTP mode saved.",
                    "ok",
                )

        self._runner.submit(
            lambda: self._get_backend().apply_live_config({"tls": bool(checked)}),
            on_done=_done,
            on_error=lambda e: (self._on_mutated(), self._notify(f"TLS toggle failed: {e}", "err")),
        )

    def _on_quick_qa_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self._runner.submit(
            lambda: self._get_backend().set_qa_enabled(checked),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify("Live Q&A enabled." if checked else "Live Q&A disabled.", "info"),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_quick_rehearsal_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        act = "enable" if checked else "disable"
        self._runner.submit(
            lambda: self._get_backend().control_rehearsal(act),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(
                    "Rehearsal enabled — configure target & press Start when ready."
                    if checked
                    else "Rehearsal disabled.",
                    "info",
                ),
            ),
            on_error=lambda e: self._notify(e, "err"),
        )

    def _open_pin_dialog(self) -> None:
        dlg = JoinPinDialog(
            self._tokens,
            self._motion,
            enabled=self._pin_enabled,
            current_pin=self._current_pin,
            parent=self,
        )
        if dlg.exec() != int(QtWidgets.QDialog.DialogCode.Accepted):
            return
        if dlg.result_action == "disable":
            self._apply_pin_change(enable=False, pin=None)
        elif dlg.result_action == "enable":
            self._apply_pin_change(enable=True, pin=dlg.result_pin or None)

    def _apply_pin_change(self, *, enable: bool, pin: str | None) -> None:
        def _done(res: Any) -> None:
            self._on_mutated()
            if isinstance(res, dict) and res.get("enabled", res.get("pin_enabled")):
                code = res.get("pin") or res.get("join_pin") or "active"
                self._notify(f"Join PIN active: {code} (Admin stays unlocked)", "ok")
            else:
                self._notify("Join PIN disabled.", "info")

        self._runner.submit(
            lambda: self._get_backend().toggle_join_pin(enable=enable, pin=pin),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _toggle_pin(self) -> None:
        """Open the Join PIN configuration modal (triggered from Command Palette)."""
        self._open_pin_dialog()

    def _reset_admin_claim(self) -> None:
        if not confirm_danger(
            self,
            "Reset Claimed Admin?",
            "Clears the active Admin claim so the next Admin QR scan can claim Admin rights.",
            confirm_label="Reset Admin",
        ):
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify("Admin claim reset. Next Admin QR scan can claim Admin.", "ok")

        self._runner.submit(
            lambda: self._get_backend().reset_admin_claim(),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _rotate_token(self) -> None:
        kick = self.kick_chk.isChecked()
        if not confirm_danger(
            self,
            "Rotate Session Token?",
            "Generates a brand-new URL token and QR code."
            + (
                " Existing non-admin clients will be disconnected immediately."
                if kick
                else " Existing clients get a 60s grace window."
            ),
            confirm_label="Rotate Token",
        ):
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            pulse_card_feedback(self.home_card, self._motion)
            self._notify("Session token rotated and QR refreshed.", "ok")

        self._runner.submit(
            lambda: self._get_backend().rotate_token(kick_existing=kick),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _release_ip_lock(self) -> None:
        if self._lock_ip_active:

            def _done_release(rel: Any) -> None:
                self._on_mutated()
                self._notify(
                    f"Switched to Multi-Client mode (released {rel})."
                    if rel
                    else "Switched to Multi-Client mode.",
                    "ok",
                )

            self._runner.submit(
                lambda: self._get_backend().release_ip_lock(),
                on_done=_done_release,
                on_error=lambda e: self._notify(e, "err"),
            )
        else:

            def _done_enable(_res: Any) -> None:
                self._on_mutated()
                self._notify("Switched to Single-Client mode.", "ok")

            self._runner.submit(
                lambda: self._get_backend().set_lock_ip(True),
                on_done=_done_enable,
                on_error=lambda e: self._notify(e, "err"),
            )

    def _panic_clear(self) -> None:
        def _done(cleared: Any) -> None:
            pulse_card_feedback(self.home_card, self._motion)
            self._on_mutated()
            self._notify(f"Panic cleared overlay & {cleared} ink stroke(s).", "warn")

        self._runner.submit(
            lambda: self._get_backend().panic_clear_overlay(),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _purge_session(self) -> None:
        if not confirm_danger(
            self,
            "Clear Session Data?",
            "Wipes Q&A, drawings, and logs; keeps connected clients.",
            confirm_label="Clear Session Data",
        ):
            return

        def _done(_r: Any) -> None:
            pulse_card_feedback(self.home_card, self._motion)
            self._on_mutated()
            self._notify("Session Q&A, drawings, and logs cleared.", "ok")

        self._runner.submit(
            lambda: self._get_backend().purge_session(),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _copy_debug(self) -> None:
        backend = self._get_backend()
        if isinstance(backend, InProcessBackend):
            text = build_sanitized_debug_summary(backend.state, remote_url=backend.remote_url)
        else:
            import json

            from .bridge import sanitize_snapshot_for_export

            snap = sanitize_snapshot_for_export(backend.snapshot())
            text = json.dumps(snap, indent=2, sort_keys=True, default=str)
        QtWidgets.QApplication.clipboard().setText(text)
        self._notify("Copied sanitized debug JSON (tokens redacted).", "ok")

    def _purge_local_traces(self) -> None:
        if not confirm_danger(
            self,
            "Purge All Local Slider Traces?",
            "Deletes local deck caches, trust store, GUI preferences, logs, and session files on this computer.",
            confirm_label=qt_text("Purge All Traces"),
        ):
            return
        self._runner.submit(
            purge_all_local_traces,
            on_done=lambda r: self._notify(
                f"Purged {r.get('removed_count', 0)} local trace path(s).", "ok"
            ),
            on_error=lambda e: self._notify(f"Purge error: {e}", "err"),
        )
