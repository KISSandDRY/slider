"""Stage & Pacing — Video-Player-Style Live Slide Review & Rehearsal Timeline Player."""

from __future__ import annotations

from collections.abc import Callable
import math
import time
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from .animations import MotionConfig
from .bridge import CockpitBackend, as_dict
from .charts import compute_monotone_cubic_points
from .icons import get_icon
from .theme import ThemeTokens, parse_qcolor
from .widgets import (
    AnimatedActionDropdown,
    ElidedLabel,
    EmptyStateWidget,
    FlowContainer,
    PillBadge,
    PlayPauseMorphButton,
    TogglePillButton,
)

_SLIDE_PALETTE: tuple[str, ...] = (
    "#3b82f6",
    "#10b981",
    "#8b5cf6",
    "#f59e0b",
    "#06b6d4",
    "#ec4899",
    "#14b8a6",
    "#6366f1",
)


def _fmt_mmss(seconds: float) -> str:
    total = max(0, round(float(seconds)))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours:d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _fmt_duration_short(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    if sec < 60.0:
        return f"{sec:.1f}s" if sec < 10.0 else f"{round(sec)}s"
    mins, rem = divmod(round(sec), 60)
    return f"{mins}m {rem:02d}s" if rem else f"{mins}m"


class _RotatingChevron(QtWidgets.QWidget):
    """Smoothly rotating dropdown chevron indicator (0 deg closed -> 180 deg open)."""

    def __init__(self, tokens: ThemeTokens, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._angle = 0.0
        self.setFixedSize(16, 16)

    def _get_angle(self) -> float:
        return self._angle

    def _set_angle(self, val: float) -> None:
        self._angle = float(val)
        self.update()

    angle = QtCore.Property(float, _get_angle, _set_angle)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        p.translate(cx, cy)
        p.rotate(self._angle)
        pen = QtGui.QPen(parse_qcolor(self._tokens.muted, QtGui), 1.8)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        path = QtGui.QPainterPath()
        path.moveTo(-4.0, -2.0)
        path.lineTo(0.0, 2.2)
        path.lineTo(4.0, -2.0)
        p.drawPath(path)
        p.end()


class _AnimatedLiveMonitorBar(QtWidgets.QFrame):
    """Separate animated collapsible Live Host Monitor drawer for multi-monitor/live use."""

    def __init__(
        self,
        tokens: ThemeTokens,
        motion: MotionConfig,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._motion = motion
        self._expanded = False
        self._manual_override: bool | None = None
        self._hover_t = 0.0
        self.setObjectName("Card")
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Maximum)

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(12, 8, 12, 8)
        root.setSpacing(0)

        self._hdr = QtWidgets.QWidget(self)
        self._hdr.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        hdr_lay = QtWidgets.QHBoxLayout(self._hdr)
        hdr_lay.setContentsMargins(0, 0, 0, 0)
        hdr_lay.setSpacing(8)

        self._title_lbl = QtWidgets.QLabel("Live Monitor", self._hdr)
        self._title_lbl.setObjectName("CardTitle")
        self.phase_badge = PillBadge("Idle", tokens, tone="neutral", parent=self._hdr)
        self.diff_badge = PillBadge("No Deck Reload", tokens, tone="neutral", parent=self._hdr)
        self.diff_badge.setVisible(False)
        self._hint_lbl = ElidedLabel("Host deck & active window detector", parent=self._hdr)
        self._hint_lbl.setObjectName("MutedLabel")
        self._chevron = _RotatingChevron(tokens, self._hdr)

        hdr_lay.addWidget(self._title_lbl)
        hdr_lay.addWidget(self.phase_badge)
        hdr_lay.addWidget(self.diff_badge)
        hdr_lay.addSpacing(4)
        hdr_lay.addWidget(self._hint_lbl, 1)
        hdr_lay.addWidget(self._chevron)
        root.addWidget(self._hdr)

        self._drawer = QtWidgets.QWidget(self)
        self._drawer.setMaximumHeight(0)
        dr_lay = QtWidgets.QVBoxLayout(self._drawer)
        dr_lay.setContentsMargins(0, 8, 0, 2)
        dr_lay.setSpacing(6)

        self._sep = QtWidgets.QFrame(self._drawer)
        self._sep.setFrameShape(QtWidgets.QFrame.Shape.HLine)
        self._sep.setStyleSheet(f"background: {tokens.border}; max-height: 1px; border: none;")
        dr_lay.addWidget(self._sep)

        info_row = QtWidgets.QHBoxLayout()
        info_row.setSpacing(14)
        self.deck_lbl = ElidedLabel("Deck: auto-discovery active", parent=self._drawer)
        self.deck_lbl.setObjectName("MutedLabel")
        self.window_lbl = ElidedLabel("Active window: none detected", parent=self._drawer)
        self.window_lbl.setObjectName("MutedLabel")
        info_row.addWidget(self.deck_lbl, 1)
        info_row.addWidget(self.window_lbl, 1)
        dr_lay.addLayout(info_row)
        root.addWidget(self._drawer)

        self._height_anim = QtCore.QPropertyAnimation(self._drawer, b"maximumHeight", self)
        self._height_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self._height_anim.finished.connect(self._on_anim_done)

        self._chev_anim = QtCore.QPropertyAnimation(self._chevron, b"angle", self)
        self._chev_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

    def _get_hover(self) -> float:
        return self._hover_t

    def _set_hover(self, val: float) -> None:
        self._hover_t = max(0.0, min(1.0, float(val)))
        self.update()

    hoverProgress = QtCore.Property(float, _get_hover, _set_hover)

    @property
    def is_expanded(self) -> bool:
        return self._expanded

    def _on_anim_done(self) -> None:
        if self._expanded:
            self._drawer.setMaximumHeight(16777215)

    def set_expanded(self, expanded: bool, *, user_initiated: bool = False) -> None:
        want = bool(expanded)
        if user_initiated:
            self._manual_override = want
        if want == self._expanded:
            return
        self._expanded = want
        dur = self._motion.duration(180)
        target_h = max(36, self._drawer.sizeHint().height()) if want else 0
        target_ang = 180.0 if want else 0.0
        self._height_anim.stop()
        self._chev_anim.stop()
        if dur <= 0:
            self._drawer.setMaximumHeight(16777215 if want else 0)
            self._chevron._set_angle(target_ang)
        else:
            start_h = self._drawer.height() if not want else 0
            self._height_anim.setDuration(dur)
            self._height_anim.setStartValue(start_h)
            self._height_anim.setEndValue(target_h)
            self._height_anim.start()

            self._chev_anim.setDuration(dur)
            self._chev_anim.setStartValue(self._chevron._get_angle())
            self._chev_anim.setEndValue(target_ang)
            self._chev_anim.start()

    def sync_live_phase(self, phase: str, deck_text: str, win_text: str) -> None:
        self.deck_lbl.setText(deck_text)
        self.window_lbl.setText(win_text)
        is_live = phase in ("presenting", "deck_open")
        self._hint_lbl.setText(
            deck_text if is_live else "Expand to view host deck & active window status"
        )
        if self._manual_override is None:
            self.set_expanded(is_live, user_initiated=False)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.phase_badge.set_theme(tokens)
        self.diff_badge.set_theme(tokens)
        self._chevron.set_theme(tokens)
        self._sep.setStyleSheet(f"background: {tokens.border}; max-height: 1px; border: none;")
        self.update()

    def refresh_motion(self) -> None:
        if self._motion.is_reduced:
            self._height_anim.stop()
            self._chev_anim.stop()
            self._hover_anim.stop()
            self._drawer.setMaximumHeight(16777215 if self._expanded else 0)
            self._chevron._set_angle(180.0 if self._expanded else 0.0)

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        dur = self._motion.duration(130)
        self._hover_anim.stop()
        if dur <= 0:
            self._hover_t = 1.0
            self.update()
        else:
            self._hover_anim.setDuration(dur)
            self._hover_anim.setStartValue(self._hover_t)
            self._hover_anim.setEndValue(1.0)
            self._hover_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        dur = self._motion.duration(160)
        self._hover_anim.stop()
        if dur <= 0:
            self._hover_t = 0.0
            self.update()
        else:
            self._hover_anim.setDuration(dur)
            self._hover_anim.setStartValue(self._hover_t)
            self._hover_anim.setEndValue(0.0)
            self._hover_anim.start()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and self._hdr.geometry().contains(
            event.position().toPoint()
        ):
            self.set_expanded(not self._expanded, user_initiated=True)
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        if self._hover_t <= 0.01:
            return
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        bd = parse_qcolor(self._tokens.accent_border, QtGui)
        bd.setAlpha(round(160 * self._hover_t))
        p.setPen(QtGui.QPen(bd, 1.1))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(0.6, 0.6, -0.6, -0.6), 12.0, 12.0)
        p.end()


class SlideInkPreviewCanvas(QtWidgets.QFrame):
    """Theater 16:9 slide viewport with ink compositing, live author tags, morphing LIVE/REVIEW pill & click-to-play."""

    clicked = QtCore.Signal()

    def __init__(
        self,
        tokens: ThemeTokens,
        motion: MotionConfig,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._motion = motion
        self._pixmap: QtGui.QPixmap | None = None
        self._prev_pixmap: QtGui.QPixmap | None = None
        self._fade_t = 1.0
        self._hover_t = 0.0
        self._pulse_t = 0.0
        self._mode_morph = 0.0  # 0.0 = LIVE, 1.0 = REVIEW/REPLAY
        self._player_mode = "live"  # "live" | "review" | "replay"
        self._pulse_playing = False
        self._strokes: list[dict[str, Any]] = []
        self._slide_num = 1
        self._total_slides = 0
        self._slide_title = ""
        self._subtitle = ""
        self._is_idle_gap = False
        self._overlay_right_reserve = 190.0
        self.setMinimumHeight(250)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding
        )

        self._fade_anim = QtCore.QPropertyAnimation(self, b"fadeProgress", self)
        self._fade_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverProgress", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._pulse_anim = QtCore.QPropertyAnimation(self, b"pulseProgress", self)
        self._pulse_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._mode_anim = QtCore.QPropertyAnimation(self, b"modeMorph", self)
        self._mode_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

    def _get_fade(self) -> float:
        return self._fade_t

    def _set_fade(self, val: float) -> None:
        self._fade_t = max(0.0, min(1.0, float(val)))
        if self._fade_t >= 0.999:
            self._prev_pixmap = None
        self.update()

    fadeProgress = QtCore.Property(float, _get_fade, _set_fade)

    def _get_hover(self) -> float:
        return self._hover_t

    def _set_hover(self, val: float) -> None:
        self._hover_t = max(0.0, min(1.0, float(val)))
        self.update()

    hoverProgress = QtCore.Property(float, _get_hover, _set_hover)

    def _get_pulse(self) -> float:
        return self._pulse_t

    def _set_pulse(self, val: float) -> None:
        self._pulse_t = max(0.0, min(1.0, float(val)))
        self.update()

    pulseProgress = QtCore.Property(float, _get_pulse, _set_pulse)

    def _get_mode_morph(self) -> float:
        return self._mode_morph

    def _set_mode_morph(self, val: float) -> None:
        self._mode_morph = max(0.0, min(1.0, float(val)))
        self.update()

    modeMorph = QtCore.Property(float, _get_mode_morph, _set_mode_morph)

    def set_player_mode(self, mode: str) -> None:
        clean = mode if mode in ("live", "review", "replay") else "live"
        target = 0.0 if clean == "live" else 1.0
        changed = clean != self._player_mode
        self._player_mode = clean
        if not changed:
            return
        dur = self._motion.duration(220)
        self._mode_anim.stop()
        if dur <= 0:
            self._mode_morph = target
            self.update()
            return
        self._mode_anim.setDuration(dur)
        self._mode_anim.setStartValue(self._mode_morph)
        self._mode_anim.setEndValue(target)
        self._mode_anim.start()

    def set_overlay_right_reserve(self, px: float) -> None:
        self._overlay_right_reserve = max(80.0, float(px))
        self.update()

    def flash_playback_feedback(self, playing: bool) -> None:
        """Show a brief YouTube-style center play/pause badge pulse when toggling playback."""
        self._pulse_playing = bool(playing)
        dur = self._motion.duration(340)
        self._pulse_anim.stop()
        if dur <= 0:
            self._pulse_t = 0.0
            return
        self._pulse_t = 1.0
        self._pulse_anim.setDuration(dur)
        self._pulse_anim.setStartValue(1.0)
        self._pulse_anim.setEndValue(0.0)
        self._pulse_anim.start()

    def refresh_motion(self) -> None:
        if self._motion.is_reduced:
            self._fade_anim.stop()
            self._hover_anim.stop()
            self._pulse_anim.stop()
            self._mode_anim.stop()
            self._fade_t = 1.0
            self._pulse_t = 0.0
            self._mode_morph = 0.0 if self._player_mode == "live" else 1.0
            self._prev_pixmap = None
            self.update()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        dur = self._motion.duration(150)
        self._hover_anim.stop()
        if dur <= 0:
            self._hover_t = 1.0
            self.update()
        else:
            self._hover_anim.setDuration(dur)
            self._hover_anim.setStartValue(self._hover_t)
            self._hover_anim.setEndValue(1.0)
            self._hover_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        dur = self._motion.duration(200)
        self._hover_anim.stop()
        if dur <= 0:
            self._hover_t = 0.0
            self.update()
        else:
            self._hover_anim.setDuration(dur)
            self._hover_anim.setStartValue(self._hover_t)
            self._hover_anim.setEndValue(0.0)
            self._hover_anim.start()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.clicked.emit()
            return
        super().mouseReleaseEvent(event)

    def set_content(
        self,
        *,
        slide_num: int,
        title: str,
        thumbnail: bytes | None,
        strokes: list[dict[str, Any]],
        is_idle_gap: bool = False,
        subtitle: str = "",
        total_slides: int = 0,
    ) -> None:
        slide_changed = int(slide_num) != self._slide_num or bool(is_idle_gap) != self._is_idle_gap
        old_pix = self._pixmap
        self._slide_num = max(1, int(slide_num))
        self._total_slides = max(0, int(total_slides))
        self._slide_title = title
        self._subtitle = subtitle
        self._strokes = list(strokes)
        self._is_idle_gap = bool(is_idle_gap)
        if thumbnail:
            pix = QtGui.QPixmap()
            self._pixmap = pix if pix.loadFromData(thumbnail) else None
        else:
            self._pixmap = None

        dur = self._motion.duration(180)
        if slide_changed and dur > 0 and old_pix is not None and self._pixmap is not None:
            self._prev_pixmap = old_pix
            self._fade_anim.stop()
            self._fade_t = 0.0
            self._fade_anim.setDuration(dur)
            self._fade_anim.setStartValue(0.0)
            self._fade_anim.setEndValue(1.0)
            self._fade_anim.start()
        else:
            self._fade_anim.stop()
            self._fade_t = 1.0
            self._prev_pixmap = None
            self.update()

    def _compute_stage_rect(self) -> QtCore.QRectF:
        pad_x = 12.0
        pad_top = 68.0
        pad_bot = 8.0
        avail = QtCore.QRectF(
            pad_x,
            pad_top,
            max(40.0, self.width() - pad_x * 2),
            max(40.0, self.height() - pad_top - pad_bot),
        )
        if self._pixmap is not None and not self._pixmap.isNull():
            pw = float(self._pixmap.width())
            ph = float(self._pixmap.height())
            aspect = pw / max(1.0, ph)
        else:
            aspect = 16.0 / 9.0
        w = avail.width()
        h = w / aspect
        if h > avail.height():
            h = avail.height()
            w = h * aspect
        x = avail.left() + (avail.width() - w) / 2.0
        y = avail.top() + (avail.height() - h) / 2.0
        return QtCore.QRectF(x, y, w, h)

    @staticmethod
    def _draw_stroke_segments(
        target_painter: QtGui.QPainter,
        pts: list[Any],
        stage: QtCore.QRectF,
        color: QtGui.QColor,
        base_w: float,
        ox: float,
        oy: float,
    ) -> None:
        pen = QtGui.QPen(color, base_w)
        pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
        if len(pts) == 1:
            p0 = float(pts[0][2]) if len(pts[0]) >= 3 else 1.0
            pen.setWidthF(max(1.4, base_w * p0))
            target_painter.setPen(pen)
            target_painter.drawPoint(
                QtCore.QPointF(
                    ox + float(pts[0][0]) * stage.width(),
                    oy + float(pts[0][1]) * stage.height(),
                )
            )
            return
        if not any(len(pt) >= 3 for pt in pts):
            target_painter.setPen(pen)
            path = QtGui.QPainterPath(
                QtCore.QPointF(
                    ox + float(pts[0][0]) * stage.width(), oy + float(pts[0][1]) * stage.height()
                )
            )
            if len(pts) >= 3:
                for idx in range(1, len(pts) - 1):
                    qx = ox + float(pts[idx][0]) * stage.width()
                    qy = oy + float(pts[idx][1]) * stage.height()
                    nx = (qx + ox + float(pts[idx + 1][0]) * stage.width()) * 0.5
                    ny = (qy + oy + float(pts[idx + 1][1]) * stage.height()) * 0.5
                    path.quadTo(qx, qy, nx, ny)
                path.lineTo(
                    ox + float(pts[-1][0]) * stage.width(),
                    oy + float(pts[-1][1]) * stage.height(),
                )
            else:
                path.lineTo(
                    ox + float(pts[1][0]) * stage.width(),
                    oy + float(pts[1][1]) * stage.height(),
                )
            target_painter.drawPath(path)
            return
        prev_mx = ox + float(pts[0][0]) * stage.width()
        prev_my = oy + float(pts[0][1]) * stage.height()
        for idx in range(1, len(pts)):
            a, b = pts[idx - 1], pts[idx]
            pa = float(a[2]) if len(a) >= 3 else 1.0
            pb = float(b[2]) if len(b) >= 3 else 1.0
            qx = ox + float(b[0]) * stage.width()
            qy = oy + float(b[1]) * stage.height()
            if idx + 1 < len(pts):
                next_mx = (qx + ox + float(pts[idx + 1][0]) * stage.width()) * 0.5
                next_my = (qy + oy + float(pts[idx + 1][1]) * stage.height()) * 0.5
            else:
                next_mx, next_my = qx, qy
            pen.setWidthF(max(1.4, base_w * ((pa + pb) * 0.5)))
            target_painter.setPen(pen)
            seg_path = QtGui.QPainterPath(QtCore.QPointF(prev_mx, prev_my))
            if idx + 1 < len(pts):
                seg_path.quadTo(qx, qy, next_mx, next_my)
            else:
                seg_path.lineTo(next_mx, next_my)
            target_painter.drawPath(seg_path)
            prev_mx, prev_my = next_mx, next_my

    def _draw_live_author_tags(self, painter: QtGui.QPainter, stage: QtCore.QRectF) -> None:
        """Draw floating per-client author pills near each drawer's latest stroke in LIVE mode."""
        if self._player_mode != "live" or not self._strokes or self._is_idle_gap:
            return
        latest_by_author: dict[str, tuple[str, str, float, float]] = {}
        for s in self._strokes:
            pts = s.get("points") or []
            if not pts or not isinstance(pts[-1], (list, tuple)) or len(pts[-1]) < 2:
                continue
            author_key = str(s.get("client_id") or s.get("client_name") or "").strip()
            author_name = str(s.get("client_name") or author_key).strip()[:18]
            if not author_name:
                continue
            col_hex = str(s.get("color") or "#3b82f6")
            nx = max(0.0, min(1.0, float(pts[-1][0])))
            ny = max(0.0, min(1.0, float(pts[-1][1])))
            latest_by_author[author_key or author_name] = (author_name, col_hex, nx, ny)
        if not latest_by_author:
            return
        tag_font = QtGui.QFont(self.font())
        tag_font.setPixelSize(11)
        tag_font.setWeight(QtGui.QFont.Weight.Bold)
        fm = QtGui.QFontMetrics(tag_font)
        painter.save()
        painter.setFont(tag_font)
        for name, col_hex, nx, ny in list(latest_by_author.values())[:6]:
            bg = QtGui.QColor(col_hex)
            if not bg.isValid():
                bg = parse_qcolor(self._tokens.accent, QtGui)
            bg.setAlpha(232)
            pw = float(fm.horizontalAdvance(name) + 16)
            ph = 20.0
            tx = stage.left() + nx * stage.width() + 8.0
            ty = stage.top() + ny * stage.height() - ph - 6.0
            tx = max(stage.left() + 6.0, min(stage.right() - pw - 6.0, tx))
            ty = max(stage.top() + 6.0, min(stage.bottom() - ph - 6.0, ty))
            pill = QtCore.QRectF(tx, ty, pw, ph)
            painter.setBrush(bg)
            painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 130), 1.0))
            painter.drawRoundedRect(pill, ph / 2.0, ph / 2.0)
            lum = 0.299 * bg.red() + 0.587 * bg.green() + 0.114 * bg.blue()
            painter.setPen(QtGui.QColor("#0f172a" if lum > 158 else "#ffffff"))
            painter.drawText(pill, int(QtCore.Qt.AlignmentFlag.AlignCenter), name)
        painter.restore()

    def _draw_top_left_title_overlay(
        self, painter: QtGui.QPainter, bounds: QtCore.QRectF, stroke_reserve: float
    ) -> None:
        """Render morphing LIVE/REVIEW pill + YouTube-style top-left slide title & subtitle."""
        if self._is_idle_gap:
            heading = "Not Presenting"
            sub = "Slideshow paused or inactive at this point"
        else:
            tot_part = f"/{self._total_slides}" if self._total_slides > 0 else ""
            slide_tag = f"Slide {self._slide_num}{tot_part}"
            heading = f"{slide_tag}  ·  {self._slide_title}" if self._slide_title else slide_tag
            sub = self._subtitle

        scrim_h = 74.0 if sub else 50.0
        scrim_rect = QtCore.QRectF(bounds.left(), bounds.top(), bounds.width(), scrim_h)
        grad = QtGui.QLinearGradient(0.0, scrim_rect.top(), 0.0, scrim_rect.bottom())
        base_scrim = QtGui.QColor(8, 10, 15) if self._tokens.is_dark else QtGui.QColor(244, 246, 250)
        top_alpha = round((192 if self._tokens.is_dark else 220) + 30 * self._hover_t)
        mid_alpha = round((102 if self._tokens.is_dark else 148) + 24 * self._hover_t)
        c0 = QtGui.QColor(base_scrim)
        c0.setAlpha(min(255, top_alpha))
        c1 = QtGui.QColor(base_scrim)
        c1.setAlpha(min(255, mid_alpha))
        c2 = QtGui.QColor(base_scrim)
        c2.setAlpha(0)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(0.62, c1)
        grad.setColorAt(1.0, c2)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawRect(scrim_rect)

        # Morphing LIVE <-> REVIEW/REPLAY liquid status pill
        m = self._mode_morph
        live_col = parse_qcolor(self._tokens.ok, QtGui)
        rev_col = parse_qcolor(
            self._tokens.accent if self._player_mode == "replay" else self._tokens.warn, QtGui
        )
        pill_col = QtGui.QColor(
            round(live_col.red() * (1.0 - m) + rev_col.red() * m),
            round(live_col.green() * (1.0 - m) + rev_col.green() * m),
            round(live_col.blue() * (1.0 - m) + rev_col.blue() * m),
        )
        pill_bg = QtGui.QColor(pill_col)
        pill_bg.setAlpha(44 if self._tokens.is_dark else 36)
        pill_text = (
            "LIVE"
            if self._player_mode == "live"
            else ("REPLAY" if self._player_mode == "replay" else "REVIEW")
        )
        pill_font = QtGui.QFont(self.font())
        pill_font.setPixelSize(12)
        pill_font.setWeight(QtGui.QFont.Weight.Bold)
        fm_pill = QtGui.QFontMetrics(pill_font)
        # Smooth width morph between compact LIVE and wider REVIEW/REPLAY
        target_pw = float(fm_pill.horizontalAdvance(pill_text) + 28)
        pill_w = target_pw
        pill_r = QtCore.QRectF(bounds.left() + 14.0, bounds.top() + 10.0, pill_w, 24.0)
        painter.setBrush(pill_bg)
        painter.setPen(QtGui.QPen(pill_col, 1.1))
        painter.drawRoundedRect(pill_r, 12.0, 12.0)
        # Leading glowing status dot inside the pill
        dot_r = 3.6 + 0.6 * (1.0 - m)
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(pill_col)
        painter.drawEllipse(QtCore.QPointF(pill_r.left() + 10.5, pill_r.center().y()), dot_r, dot_r)
        painter.setFont(pill_font)
        painter.setPen(pill_col.lighter(130) if self._tokens.is_dark else pill_col.darker(120))
        painter.drawText(
            pill_r.adjusted(17.0, 0.0, -6.0, 0.0),
            int(QtCore.Qt.AlignmentFlag.AlignCenter),
            pill_text,
        )

        title_x = pill_r.right() + 10.0
        max_text_w = max(80.0, bounds.width() - (title_x - bounds.left()) - stroke_reserve - 16.0)
        title_font = QtGui.QFont(self.font())
        base_px = title_font.pixelSize()
        title_font.setPixelSize(max(16, base_px + 3) if base_px > 0 else 18)
        title_font.setWeight(QtGui.QFont.Weight.DemiBold)
        fm_title = QtGui.QFontMetrics(title_font)
        elided_title = fm_title.elidedText(
            heading, QtCore.Qt.TextElideMode.ElideRight, round(max_text_w)
        )
        painter.setFont(title_font)
        fg_title = parse_qcolor(self._tokens.text, QtGui)
        fg_title.setAlpha(round(235 + 20 * self._hover_t))
        painter.setPen(fg_title)
        painter.drawText(
            QtCore.QRectF(title_x, bounds.top() + 9.0, max_text_w, 26.0),
            int(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter),
            elided_title,
        )

        if sub:
            sub_font = QtGui.QFont(self.font())
            sub_font.setPixelSize(max(13, base_px) if base_px > 0 else 14)
            fm_sub = QtGui.QFontMetrics(sub_font)
            sub_max_w = max(80.0, bounds.width() - 28.0 - stroke_reserve)
            elided_sub = fm_sub.elidedText(sub, QtCore.Qt.TextElideMode.ElideRight, round(sub_max_w))
            painter.setFont(sub_font)
            fg_sub = parse_qcolor(self._tokens.muted, QtGui)
            fg_sub.setAlpha(round(220 + 35 * self._hover_t))
            painter.setPen(fg_sub)
            painter.drawText(
                QtCore.QRectF(bounds.left() + 14.0, bounds.top() + 38.0, sub_max_w, 22.0),
                int(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter),
                elided_sub,
            )

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)

        full_rect = QtCore.QRectF(self.rect())
        cinema_bg = parse_qcolor(self._tokens.surface_well, QtGui)
        outer_clip = QtGui.QPainterPath()
        outer_clip.addRoundedRect(full_rect, 11.0, 11.0)
        painter.save()
        painter.setClipPath(outer_clip)
        painter.fillRect(full_rect, cinema_bg)

        stage = self._compute_stage_rect()
        stage_clip = QtGui.QPainterPath()
        stage_clip.addRoundedRect(stage, 8.0, 8.0)
        painter.save()
        painter.setClipPath(stage_clip)

        if self._is_idle_gap:
            painter.fillRect(stage, parse_qcolor(self._tokens.surface_2, QtGui))
            painter.setPen(parse_qcolor(self._tokens.muted, QtGui))
            painter.drawText(
                stage.adjusted(16, 12, -16, -12),
                int(QtCore.Qt.AlignmentFlag.AlignCenter | QtCore.Qt.TextFlag.TextWordWrap),
                "Not Presenting — Slideshow paused or inactive at this point in the timeline.",
            )
        elif self._pixmap is not None and not self._pixmap.isNull():
            if self._prev_pixmap is not None and self._fade_t < 0.999:
                painter.drawPixmap(stage.toRect(), self._prev_pixmap)
                painter.save()
                painter.setOpacity(self._fade_t)
                painter.drawPixmap(stage.toRect(), self._pixmap)
                painter.restore()
            else:
                painter.drawPixmap(stage.toRect(), self._pixmap)
        else:
            painter.fillRect(stage, parse_qcolor(self._tokens.surface, QtGui))
            painter.setPen(parse_qcolor(self._tokens.muted, QtGui))
            caption = (
                f"Slide {self._slide_num}" + (f" · {self._slide_title}" if self._slide_title else "")
                if self._strokes
                else "Open a .pptx, .odp, or .pdf deck to inspect slides and ink annotations here."
            )
            painter.drawText(
                stage.adjusted(16, 12, -16, -12),
                int(QtCore.Qt.AlignmentFlag.AlignCenter | QtCore.Qt.TextFlag.TextWordWrap),
                caption,
            )

        if not self._is_idle_gap:
            ordered = [s for s in self._strokes if s.get("tool") == "highlighter"] + [
                s for s in self._strokes if s.get("tool") != "highlighter"
            ]
            for stroke in ordered:
                pts = [
                    pt
                    for pt in (stroke.get("points") or [])
                    if isinstance(pt, (list, tuple)) and len(pt) >= 2
                ]
                if not pts:
                    continue
                tool = str(stroke.get("tool") or "pen")
                col = QtGui.QColor(str(stroke.get("color") or "#ef4444"))
                width_norm = float(stroke.get("width") or (0.028 if tool == "highlighter" else 0.005))
                base_w = max(1.6, width_norm * stage.height())
                if tool == "highlighter":
                    sw = max(1, round(stage.width()))
                    sh = max(1, round(stage.height()))
                    layer = QtGui.QImage(sw, sh, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
                    layer.fill(0)
                    lp = QtGui.QPainter(layer)
                    lp.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
                    opaque = QtGui.QColor(col)
                    opaque.setAlpha(255)
                    self._draw_stroke_segments(lp, pts, stage, opaque, base_w, 0.0, 0.0)
                    lp.end()
                    painter.save()
                    painter.setOpacity(0.36)
                    painter.drawImage(stage.topLeft(), layer)
                    painter.restore()
                else:
                    self._draw_stroke_segments(
                        painter, pts, stage, col, base_w, stage.left(), stage.top()
                    )

            self._draw_live_author_tags(painter, stage)

        painter.restore()

        # YouTube-style top-left morphing LIVE/REVIEW pill + slide title scrim
        self._draw_top_left_title_overlay(painter, full_rect, self._overlay_right_reserve)

        # Brief YouTube-style center playback pulse icon
        if self._pulse_t > 0.02:
            scale = 0.85 + 0.35 * (1.0 - self._pulse_t)
            r = 26.0 * scale
            cx, cy = full_rect.center().x(), full_rect.center().y()
            painter.save()
            painter.setOpacity(self._pulse_t * 0.9)
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(QtGui.QColor(15, 23, 42, 200))
            painter.drawEllipse(QtCore.QPointF(cx, cy), r, r)
            painter.setBrush(QtGui.QColor("#f8fafc"))
            if self._pulse_playing:
                tri = QtGui.QPainterPath()
                tri.moveTo(cx - 5.5 * scale, cy - 8.5 * scale)
                tri.lineTo(cx + 9.5 * scale, cy)
                tri.lineTo(cx - 5.5 * scale, cy + 8.5 * scale)
                tri.closeSubpath()
                painter.drawPath(tri)
            else:
                bw = 4.2 * scale
                bh = 15.0 * scale
                painter.drawRoundedRect(QtCore.QRectF(cx - bw * 1.6, cy - bh / 2.0, bw, bh), 1.5, 1.5)
                painter.drawRoundedRect(QtCore.QRectF(cx + bw * 0.6, cy - bh / 2.0, bw, bh), 1.5, 1.5)
            painter.restore()

        painter.restore()
        painter.end()


class RehearsalTimelineTrack(QtWidgets.QWidget):
    """Video-player timeline with pacing sparkline, slide+red overtime hatch & goo/liquid morphing playhead."""

    scrubbed = QtCore.Signal(float)

    def __init__(
        self,
        tokens: ThemeTokens,
        motion: MotionConfig,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._motion = motion
        self._segments: list[dict[str, Any]] = []
        self._total_s = 0.0
        self._target_s: float | None = None
        self._playhead_s = 0.0
        self._goo_playhead_s = 0.0
        self._mode_morph = 0.0  # 0.0 = LIVE, 1.0 = REVIEW/REPLAY
        self._dragging = False
        self._hover_x: float | None = None
        self._goo_hover_x: float | None = None
        self._hover_alpha = 0.0
        self._thumb_scale = 0.0

        self.setMinimumHeight(96)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverAlpha", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._thumb_anim = QtCore.QPropertyAnimation(self, b"thumbScale", self)
        self._thumb_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._goo_playhead_anim = QtCore.QPropertyAnimation(self, b"gooPlayhead", self)
        self._goo_playhead_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._mode_anim = QtCore.QPropertyAnimation(self, b"modeMorph", self)
        self._mode_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

    def _get_hover_alpha(self) -> float:
        return self._hover_alpha

    def _set_hover_alpha(self, v: float) -> None:
        self._hover_alpha = max(0.0, min(1.0, float(v)))
        self.update()

    hoverAlpha = QtCore.Property(float, _get_hover_alpha, _set_hover_alpha)

    def _get_thumb_scale(self) -> float:
        return self._thumb_scale

    def _set_thumb_scale(self, v: float) -> None:
        self._thumb_scale = max(0.0, min(1.0, float(v)))
        self.update()

    thumbScale = QtCore.Property(float, _get_thumb_scale, _set_thumb_scale)

    def _get_goo_playhead(self) -> float:
        return self._goo_playhead_s

    def _set_goo_playhead(self, v: float) -> None:
        self._goo_playhead_s = max(0.0, float(v))
        self.update()

    gooPlayhead = QtCore.Property(float, _get_goo_playhead, _set_goo_playhead)

    def _get_mode_morph(self) -> float:
        return self._mode_morph

    def _set_mode_morph(self, v: float) -> None:
        self._mode_morph = max(0.0, min(1.0, float(v)))
        self.update()

    modeMorph = QtCore.Property(float, _get_mode_morph, _set_mode_morph)

    def set_live_mode(self, is_live: bool) -> None:
        target = 0.0 if is_live else 1.0
        if abs(target - self._mode_morph) < 0.01:
            return
        dur = self._motion.duration(220)
        self._mode_anim.stop()
        if dur <= 0:
            self._mode_morph = target
            self.update()
            return
        self._mode_anim.setDuration(dur)
        self._mode_anim.setStartValue(self._mode_morph)
        self._mode_anim.setEndValue(target)
        self._mode_anim.start()

    def refresh_motion(self) -> None:
        if self._motion.is_reduced:
            self._hover_anim.stop()
            self._thumb_anim.stop()
            self._goo_playhead_anim.stop()
            self._mode_anim.stop()
            self._goo_playhead_s = self._playhead_s
            self._hover_alpha = 1.0 if self._hover_x is not None else 0.0
            self._thumb_scale = 1.0 if (self._hover_x is not None or self._dragging) else 0.0
            self.update()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_timeline_data(
        self,
        *,
        segments: list[dict[str, Any]],
        total_s: float,
        target_s: float | None,
        playhead_s: float,
    ) -> None:
        self._segments = list(segments)
        self._total_s = max(0.0, float(total_s))
        self._target_s = float(target_s) if (target_s is not None and target_s > 0) else None
        clamped = max(0.0, min(self._total_s, float(playhead_s)))
        self._playhead_s = clamped
        if self._dragging or self._motion.is_reduced or abs(clamped - self._goo_playhead_s) < 0.35:
            self._goo_playhead_anim.stop()
            self._goo_playhead_s = clamped
        self.update()

    def set_playhead(self, seconds: float, *, animate: bool = False) -> None:
        clamped = max(0.0, min(self._total_s, float(seconds)))
        if abs(clamped - self._playhead_s) <= 1e-4:
            return
        self._playhead_s = clamped
        dur = self._motion.duration(210) if animate and not self._dragging else 0
        self._goo_playhead_anim.stop()
        if dur <= 0:
            self._goo_playhead_s = clamped
            self.update()
            return
        self._goo_playhead_anim.setDuration(dur)
        self._goo_playhead_anim.setStartValue(self._goo_playhead_s)
        self._goo_playhead_anim.setEndValue(clamped)
        self._goo_playhead_anim.start()

    def _scale_seconds(self) -> float:
        base = self._total_s
        if self._target_s is not None:
            base = max(base, self._target_s)
        return max(1.0, base)

    def _track_rect(self) -> QtCore.QRectF:
        pad_x = 14.0
        w = max(52.0, float(self.width()) - pad_x * 2)
        return QtCore.QRectF(pad_x, 48.0, w, 15.0)

    def _spark_rect(self) -> QtCore.QRectF:
        tr = self._track_rect()
        return QtCore.QRectF(tr.left(), 26.0, tr.width(), 19.0)

    def _x_to_seconds(self, x: float) -> float:
        tr = self._track_rect()
        if tr.width() <= 0:
            return 0.0
        frac = max(0.0, min(1.0, (x - tr.left()) / tr.width()))
        return float(min(self._total_s, frac * self._scale_seconds()))

    def segment_at(self, seconds: float) -> dict[str, Any] | None:
        if not self._segments:
            return None
        for seg in self._segments:
            st = float(seg.get("start_s") or 0.0)
            en = float(seg.get("end_s") or st)
            if st <= seconds <= en + 1e-3:
                return seg
        return (
            self._segments[-1]
            if seconds >= float(self._segments[-1].get("start_s") or 0.0)
            else self._segments[0]
        )

    def _color_for_segment(self, seg: dict[str, Any], *, overtime: bool = False) -> QtGui.QColor:
        """Preserve each slide's unique palette color; blend a subtle red tint when in overtime."""
        if str(seg.get("kind") or "slide") == "idle" or seg.get("slide") is None:
            base = QtGui.QColor("#334155" if self._tokens.is_dark else "#64748b")
        else:
            slide_num = max(1, int(seg.get("slide") or 1))
            base = QtGui.QColor(_SLIDE_PALETTE[(slide_num - 1) % len(_SLIDE_PALETTE)])
        if overtime:
            # Blend 22% red into the slide color so the slide hue remains distinct alongside overtime cue
            red = QtGui.QColor("#ef4444")
            r = round(base.red() * 0.78 + red.red() * 0.22)
            g = round(base.green() * 0.78 + red.green() * 0.22)
            b = round(base.blue() * 0.78 + red.blue() * 0.22)
            return QtGui.QColor(r, g, b)
        return base

    @staticmethod
    def _draw_overtime_overlay(
        p: QtGui.QPainter,
        rect: QtCore.QRectF,
        *,
        watched: bool,
    ) -> None:
        """Paint crisp diagonal red stripes + bright red top rail over overtime slide slices."""
        p.save()
        p.setClipRect(rect)
        # Diagonal translucent red hatch
        stripe_col = QtGui.QColor(239, 68, 68, 138 if watched else 72)
        p.setPen(QtGui.QPen(stripe_col, 2.0))
        step = 7.0
        h = rect.height()
        x = rect.left() - h
        while x < rect.right() + h:
            p.drawLine(
                QtCore.QPointF(x, rect.bottom() + 1.0),
                QtCore.QPointF(x + h + 2.0, rect.top() - 1.0),
            )
            x += step
        # Crisp red top warning rail
        rail_col = QtGui.QColor(239, 68, 68, 240 if watched else 135)
        p.fillRect(QtCore.QRectF(rect.left(), rect.top(), rect.width(), 3.0), rail_col)
        p.restore()

    def _animate_hover_state(self, active: bool) -> None:
        target = 1.0 if active else 0.0
        dur = self._motion.duration(140 if active else 170)
        self._hover_anim.stop()
        self._thumb_anim.stop()
        if dur <= 0:
            self._hover_alpha = target
            self._thumb_scale = target
            self.update()
            return
        self._hover_anim.setDuration(dur)
        self._hover_anim.setStartValue(self._hover_alpha)
        self._hover_anim.setEndValue(target)
        self._hover_anim.start()
        self._thumb_anim.setDuration(dur)
        self._thumb_anim.setStartValue(self._thumb_scale)
        self._thumb_anim.setEndValue(target)
        self._thumb_anim.start()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._animate_hover_state(True)
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hover_x = None
        self._goo_hover_x = None
        if not self._dragging:
            self._animate_hover_state(False)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and self._total_s > 0.0:
            self._dragging = True
            self._hover_x = float(event.position().x())
            self._goo_hover_x = self._hover_x
            t_sec = self._x_to_seconds(self._hover_x)
            self._playhead_s = t_sec
            self._goo_playhead_anim.stop()
            self._goo_playhead_s = t_sec
            self.scrubbed.emit(t_sec)
            self.update()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        raw_x = float(event.position().x())
        self._hover_x = raw_x
        if self._goo_hover_x is None or self._motion.is_reduced:
            self._goo_hover_x = raw_x
        else:
            # Smooth spring-damped liquid tracking for the floating tooltip pill
            self._goo_hover_x = self._goo_hover_x + (raw_x - self._goo_hover_x) * 0.42
        if self._dragging and self._total_s > 0.0:
            t_sec = self._x_to_seconds(raw_x)
            self._playhead_s = t_sec
            self._goo_playhead_s = t_sec
            self.scrubbed.emit(t_sec)
        self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            if self._hover_x is None:
                self._animate_hover_state(False)
            self.update()
            return
        super().mouseReleaseEvent(event)

    def _split_overtime_slices(self, seg: dict[str, Any]) -> list[tuple[float, float, bool]]:
        st = float(seg.get("start_s") or 0.0)
        en = max(st, float(seg.get("end_s") or st))
        if self._target_s is None or en <= self._target_s:
            return [(st, en, False)]
        if st >= self._target_s:
            return [(st, en, True)]
        return [(st, self._target_s, False), (self._target_s, en, True)]

    def _draw_pacing_sparkline(
        self,
        p: QtGui.QPainter,
        spark: QtCore.QRectF,
        scale_s: float,
        play_x: float,
    ) -> None:
        if len(self._segments) < 1 or self._total_s <= 0.0:
            return
        durs = [max(0.1, float(s.get("duration_s") or 0.1)) for s in self._segments]
        max_d = max(10.0, max(durs) * 1.15)
        coords: list[tuple[float, float]] = []
        for idx, seg in enumerate(self._segments):
            st = float(seg.get("start_s") or 0.0)
            en = float(seg.get("end_s") or st)
            mid_s = (st + en) * 0.5
            x = spark.left() + (mid_s / scale_s) * spark.width()
            y = spark.bottom() - (durs[idx] / max_d) * (spark.height() - 4.0) - 2.0
            coords.append((x, y))
        if len(coords) == 1:
            x0, y0 = coords[0]
            coords = [(spark.left(), y0), (max(x0, spark.left() + 6.0), y0)]

        path = QtGui.QPainterPath(QtCore.QPointF(coords[0][0], coords[0][1]))
        for c1, c2, end in compute_monotone_cubic_points(coords):
            path.cubicTo(c1[0], c1[1], c2[0], c2[1], end[0], end[1])

        area = QtGui.QPainterPath(path)
        area.lineTo(coords[-1][0], spark.bottom())
        area.lineTo(coords[0][0], spark.bottom())
        area.closeSubpath()

        accent = parse_qcolor(self._tokens.accent_hover, QtGui)
        for is_left, alpha_mul in ((True, 1.0), (False, 0.32)):
            p.save()
            if is_left:
                p.setClipRect(
                    QtCore.QRectF(
                        spark.left(),
                        spark.top() - 2,
                        max(0.0, play_x - spark.left()),
                        spark.height() + 4,
                    )
                )
            else:
                p.setClipRect(
                    QtCore.QRectF(
                        play_x, spark.top() - 2, max(0.0, spark.right() - play_x), spark.height() + 4
                    )
                )
            grad = QtGui.QLinearGradient(0.0, spark.top(), 0.0, spark.bottom())
            c_top = QtGui.QColor(accent)
            c_top.setAlpha(round(52 * alpha_mul))
            c_bot = QtGui.QColor(accent)
            c_bot.setAlpha(4)
            grad.setColorAt(0.0, c_top)
            grad.setColorAt(1.0, c_bot)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawPath(area)

            line_col = QtGui.QColor(accent)
            line_col.setAlpha(round(210 * alpha_mul))
            pen = QtGui.QPen(line_col, 1.7)
            pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            p.restore()

    def _draw_hover_tooltip(
        self,
        p: QtGui.QPainter,
        tr: QtCore.QRectF,
        scale_s: float,
    ) -> None:
        if self._hover_x is None or self._hover_alpha <= 0.02 or not self._segments:
            return
        hx = max(tr.left(), min(tr.right(), self._hover_x))
        pill_cx = max(
            tr.left(), min(tr.right(), self._goo_hover_x if self._goo_hover_x is not None else hx)
        )
        hover_s = ((hx - tr.left()) / max(1.0, tr.width())) * scale_s
        if hover_s > self._total_s + 0.2:
            return
        seg = self.segment_at(min(self._total_s, hover_s))
        if seg is None:
            return

        kind = str(seg.get("kind") or "slide")
        is_over = bool(self._target_s is not None and hover_s > self._target_s)
        dur_txt = _fmt_duration_short(float(seg.get("duration_s") or 0.0))
        if kind == "idle" or seg.get("slide") is None:
            head = "Not Presenting"
        else:
            s_num = int(seg.get("slide") or 1)
            s_title = str(seg.get("title") or "").strip()
            head = f"Slide {s_num}" + (f" · {s_title[:24]}" if s_title else "")
        tip = f"{head}  ·  {_fmt_mmss(hover_s)}  ({dur_txt})" + ("  ·  OVERTIME" if is_over else "")

        p.save()
        p.setOpacity(self._hover_alpha)
        hair = parse_qcolor(self._tokens.text, QtGui)
        hair.setAlpha(115)
        p.setPen(QtGui.QPen(hair, 1.0, QtCore.Qt.PenStyle.DashLine))
        p.drawLine(QtCore.QPointF(hx, 27.0), QtCore.QPointF(hx, tr.bottom() + 2.0))

        tip_font = QtGui.QFont(self.font())
        tip_font.setPixelSize(13)
        tip_font.setWeight(QtGui.QFont.Weight.DemiBold)
        p.setFont(tip_font)
        fm = QtGui.QFontMetrics(tip_font)
        tw = fm.horizontalAdvance(tip) + 22.0
        th = 25.0
        tx = max(tr.left(), min(tr.right() - tw, pill_cx - tw / 2.0))
        ty = 1.0
        pill = QtCore.QRectF(tx, ty, tw, th)
        bd_col = (
            parse_qcolor(self._tokens.err, QtGui)
            if is_over
            else parse_qcolor(self._tokens.border_strong, QtGui)
        )
        p.setPen(QtGui.QPen(bd_col, 1.0))
        p.setBrush(parse_qcolor(self._tokens.surface, QtGui))
        p.drawRoundedRect(pill, 12.5, 12.5)
        p.setPen(parse_qcolor(self._tokens.err_text if is_over else self._tokens.text, QtGui))
        p.drawText(pill, int(QtCore.Qt.AlignmentFlag.AlignCenter), tip)
        p.restore()

    def _draw_goo_playhead(
        self,
        p: QtGui.QPainter,
        tr: QtCore.QRectF,
        play_x: float,
        target_x: float,
    ) -> None:
        """Paint classic YouTube-style vertical playhead stem + smooth circular thumb (never covering rectangles)."""
        m = self._mode_morph
        live_c = parse_qcolor(self._tokens.ok, QtGui)
        rev_c = parse_qcolor(self._tokens.accent_hover, QtGui)
        is_over = bool(self._target_s is not None and self._goo_playhead_s > self._target_s)
        if is_over:
            accent_col = parse_qcolor(self._tokens.err, QtGui)
        else:
            accent_col = QtGui.QColor(
                round(live_c.red() * (1.0 - m) + rev_c.red() * m),
                round(live_c.green() * (1.0 - m) + rev_c.green() * m),
                round(live_c.blue() * (1.0 - m) + rev_c.blue() * m),
            )

        # Crisp vertical YouTube-style playhead line from sparkline through the segmented track
        stem_col = (
            QtGui.QColor("#ffffff") if self._tokens.is_dark else parse_qcolor(self._tokens.text, QtGui)
        )
        stem_col.setAlpha(235)
        p.setPen(QtGui.QPen(stem_col, 1.8))
        p.drawLine(QtCore.QPointF(play_x, 22.0), QtCore.QPointF(play_x, tr.bottom() + 2.0))

        # Smoothly scaling circular scrubber knob centered on the track
        cy = tr.center().y()
        r = 6.0 + 2.4 * self._thumb_scale
        if self._thumb_scale > 0.05:
            halo = QtGui.QColor(accent_col)
            halo.setAlpha(round(75 * self._thumb_scale))
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QtCore.QPointF(play_x, cy), r + 3.5, r + 3.5)

        p.setBrush(accent_col)
        p.setPen(QtGui.QPen(QtGui.QColor("#ffffff"), 1.8))
        p.drawEllipse(QtCore.QPointF(play_x, cy), r, r)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        tr = self._track_rect()
        spark = self._spark_rect()
        scale_s = self._scale_seconds()
        vis_s = min(scale_s, self._goo_playhead_s)
        play_x = tr.left() + (vis_s / scale_s) * tr.width()
        target_x = tr.left() + (min(self._playhead_s, scale_s) / scale_s) * tr.width()

        track_clip = QtGui.QPainterPath()
        track_clip.addRoundedRect(tr, 8.0, 8.0)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(parse_qcolor(self._tokens.surface_2, QtGui))
        p.drawPath(track_clip)

        if not self._segments or self._total_s <= 0.0:
            p.setPen(parse_qcolor(self._tokens.muted, QtGui))
            f = QtGui.QFont(self.font())
            f.setPixelSize(13)
            p.setFont(f)
            p.drawText(
                QtCore.QRectF(tr.left(), 24.0, tr.width(), 52.0),
                int(QtCore.Qt.AlignmentFlag.AlignCenter),
                "Open Rehearsal inside the player (or Web Admin Console) to record the pacing timeline.",
            )
            p.end()
            return

        # 1. Integrated pacing sparkline
        self._draw_pacing_sparkline(p, spark, scale_s, play_x)

        # 2. Multi-colored segmented track (watched left = vivid, unwatched right = dimmed)
        #    Hovered segment swells organically with liquid lift.
        hovered_seg = (
            self.segment_at(self._x_to_seconds(self._hover_x)) if self._hover_x is not None else None
        )
        lift_px = 3.6 * self._hover_alpha
        for seg in self._segments:
            is_hov = hovered_seg is seg and self._hover_alpha > 0.05
            seg_rect_top = tr.top() - (lift_px if is_hov else 0.0)
            seg_rect_h = tr.height() + (lift_px * 1.25 if is_hov else 0.0)
            seg_clip = QtGui.QPainterPath()
            seg_clip.addRoundedRect(
                QtCore.QRectF(tr.left(), seg_rect_top, tr.width(), seg_rect_h), 8.0, 8.0
            )
            p.save()
            p.setClipPath(seg_clip)
            for s0, s1, is_over in self._split_overtime_slices(seg):
                x0 = tr.left() + (s0 / scale_s) * tr.width()
                x1 = tr.left() + (s1 / scale_s) * tr.width()
                if x1 - x0 < 0.8:
                    continue
                base_col = self._color_for_segment(seg, overtime=is_over)
                if is_hov:
                    base_col = base_col.lighter(118)
                if x1 <= play_x:
                    r_w = QtCore.QRectF(x0, seg_rect_top, x1 - x0, seg_rect_h)
                    p.fillRect(r_w, base_col)
                    if is_over:
                        self._draw_overtime_overlay(p, r_w, watched=True)
                elif x0 >= play_x:
                    dim = QtGui.QColor(base_col)
                    dim.setAlpha(92)
                    r_u = QtCore.QRectF(x0, seg_rect_top, x1 - x0, seg_rect_h)
                    p.fillRect(r_u, dim)
                    if is_over:
                        self._draw_overtime_overlay(p, r_u, watched=False)
                else:
                    r_w = QtCore.QRectF(x0, seg_rect_top, play_x - x0, seg_rect_h)
                    p.fillRect(r_w, base_col)
                    if is_over:
                        self._draw_overtime_overlay(p, r_w, watched=True)
                    dim = QtGui.QColor(base_col)
                    dim.setAlpha(92)
                    r_u = QtCore.QRectF(play_x, seg_rect_top, x1 - play_x, seg_rect_h)
                    p.fillRect(r_u, dim)
                    if is_over:
                        self._draw_overtime_overlay(p, r_u, watched=False)
            seg_end_x = tr.left() + (float(seg.get("end_s") or 0.0) / scale_s) * tr.width()
            if tr.left() + 2 < seg_end_x < tr.right() - 2:
                p.setPen(QtGui.QPen(QtGui.QColor(9, 11, 16, 210), 1.5))
                p.drawLine(
                    QtCore.QPointF(seg_end_x, seg_rect_top),
                    QtCore.QPointF(seg_end_x, tr.bottom()),
                )
            p.restore()

        # 3. Target duration vertical marker & label
        if self._target_s is not None and self._target_s > 0.0:
            tx = tr.left() + min(1.0, self._target_s / scale_s) * tr.width()
            is_over_t = self._total_s > self._target_s
            t_col = parse_qcolor(self._tokens.err if is_over_t else self._tokens.warn, QtGui)
            p.setPen(QtGui.QPen(t_col, 1.5, QtCore.Qt.PenStyle.DashLine))
            p.drawLine(QtCore.QPointF(tx, 27.0), QtCore.QPointF(tx, tr.bottom() + 1.0))
            if self._hover_alpha <= 0.15:
                tf = QtGui.QFont(self.font())
                tf.setPixelSize(12)
                tf.setWeight(QtGui.QFont.Weight.DemiBold)
                p.setFont(tf)
                t_lbl = f"Target {_fmt_mmss(self._target_s)}"
                fm = QtGui.QFontMetrics(tf)
                tw = fm.horizontalAdvance(t_lbl) + 14.0
                lx = max(tr.left(), min(tr.right() - tw, tx - tw / 2.0))
                tpill = QtCore.QRectF(lx, 2.0, tw, 22.0)
                p.setBrush(
                    parse_qcolor(self._tokens.err_bg if is_over_t else self._tokens.warn_bg, QtGui)
                )
                p.setPen(QtGui.QPen(t_col, 0.9))
                p.drawRoundedRect(tpill, 7.0, 7.0)
                p.setPen(
                    parse_qcolor(self._tokens.err_text if is_over_t else self._tokens.warn_text, QtGui)
                )
                p.drawText(tpill, int(QtCore.Qt.AlignmentFlag.AlignCenter), t_lbl)

        # 4. Goo/liquid-morphing playhead scrubber
        self._draw_goo_playhead(p, tr, play_x, target_x)

        # 5. Ruler start/end ticks
        rf = QtGui.QFont(self.font())
        rf.setPixelSize(12)
        rf.setWeight(QtGui.QFont.Weight.Medium)
        p.setFont(rf)
        p.setPen(parse_qcolor(self._tokens.muted, QtGui))
        p.drawText(
            QtCore.QRectF(tr.left(), tr.bottom() + 3.0, 70.0, 18.0),
            int(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter),
            "00:00",
        )
        p.drawText(
            QtCore.QRectF(tr.right() - 80.0, tr.bottom() + 3.0, 80.0, 18.0),
            int(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter),
            _fmt_mmss(scale_s),
        )

        # 6. Animated floating hover tooltip
        self._draw_hover_tooltip(p, tr, scale_s)
        p.end()


class RoomToolsPage(QtWidgets.QWidget):
    """Unified Cinema Video-Player Stage Preview, Ink Review & Rehearsal Pacing Timeline."""

    _SPEED_STEPS: tuple[float, ...] = (1.0, 2.0, 4.0)

    def __init__(
        self,
        backend_getter: Callable[[], CockpitBackend],
        motion: MotionConfig,
        tokens: ThemeTokens,
        task_runner: Any,
        notify: Callable[[str, str], None],
        on_state_mutated: Callable[[], None],
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_backend = backend_getter
        self._motion = motion
        self._tokens = tokens
        self._runner = task_runner
        self._notify = notify
        self._on_mutated = on_state_mutated
        self._syncing = False
        self._layout_mode = "wide"
        self._follow_live = True
        self._review_slide = 1
        self._review_idle = False
        self._live_slide = 1
        self._total_slides = 1
        self._timeline_total_s = 0.0
        self._playhead_s = 0.0
        self._playing = False
        self._speed_idx = 0
        self._last_play_mono = 0.0
        self._last_snapshot: dict[str, Any] = {}
        self._loaded_replay: dict[str, Any] | None = None
        self._last_strokes_sig: tuple[Any, ...] = ()

        self._play_timer = QtCore.QTimer(self)
        self._play_timer.setInterval(33)
        self._play_timer.timeout.connect(self._on_playback_tick)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)
        self._build_ui()

    def _build_ui(self) -> None:
        self._draw_drawer_open = False
        self._has_draw_mod_items = False
        self._drawer_slide_anim: QtCore.QPropertyAnimation | None = None

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 4, 0, 6)
        outer.setSpacing(0)

        # Integrated Cinema Stage Player fills 100% of the tab — no external top bar or bottom card
        # ever steals vertical space from the slide preview viewport!
        self._player_card = QtWidgets.QFrame(self)
        self._player_card.setObjectName("StagePlayerCard")
        self._apply_player_chrome_style()
        p_lay = QtWidgets.QVBoxLayout(self._player_card)
        p_lay.setContentsMargins(0, 0, 0, 0)
        p_lay.setSpacing(0)

        self.preview_canvas = SlideInkPreviewCanvas(self._tokens, self._motion, self._player_card)
        self.preview_canvas.clicked.connect(self._toggle_playback)
        self.preview_canvas.installEventFilter(self)
        p_lay.addWidget(self.preview_canvas, 1)

        # Floating top-right overlay bar INSIDE preview_canvas (Drawings Moderation chip + Rehearsal menu)
        self._canvas_top_bar = QtWidgets.QWidget(self.preview_canvas)
        self._canvas_top_bar.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        ct_lay = QtWidgets.QHBoxLayout(self._canvas_top_bar)
        ct_lay.setContentsMargins(0, 0, 0, 0)
        ct_lay.setSpacing(6)

        self.draw_mod_toggle_btn = QtWidgets.QPushButton("Drawings (0)", self._canvas_top_bar)
        self.draw_mod_toggle_btn.setObjectName("ChipBtn")
        self.draw_mod_toggle_btn.setMinimumHeight(28)
        self.draw_mod_toggle_btn.setIcon(get_icon("paint", color=self._tokens.accent_text))
        self.draw_mod_toggle_btn.setToolTip("Open in-player Live Drawing Moderation drawer")
        self.draw_mod_toggle_btn.setVisible(False)
        self.draw_mod_toggle_btn.clicked.connect(self._toggle_draw_mod_drawer)

        self.exit_replay_btn = QtWidgets.QPushButton("Exit Replay", self._canvas_top_bar)
        self.exit_replay_btn.setObjectName("WarnBtn")
        self.exit_replay_btn.setMinimumHeight(28)
        self.exit_replay_btn.setVisible(False)
        self.exit_replay_btn.clicked.connect(self._exit_loaded_replay)

        self.rehearsal_menu_btn = AnimatedActionDropdown(
            "Rehearsal",
            icon_name="rehearsal",
            items_provider=self._build_rehearsal_menu_items,
            tokens=self._tokens,
            motion=self._motion,
            parent=self._canvas_top_bar,
        )
        self.rehearsal_menu_btn.setToolTip("Start/Pause Rehearsal, Reset, or Save/Load Replay")

        ct_lay.addWidget(self.draw_mod_toggle_btn)
        ct_lay.addWidget(self.exit_replay_btn)
        ct_lay.addWidget(self.rehearsal_menu_btn)

        # Hidden compatibility action buttons kept wired for programmatic/test triggers
        self.reh_start_btn = QtWidgets.QPushButton("Start Rehearsal", self)
        self.reh_start_btn.setVisible(False)
        self.reh_start_btn.clicked.connect(self._toggle_rehearsal_live)
        self.reh_reset_btn = QtWidgets.QPushButton("Reset", self)
        self.reh_reset_btn.setVisible(False)
        self.reh_reset_btn.clicked.connect(self._reset_rehearsal_live)
        self.save_replay_btn = QtWidgets.QPushButton("Save Replay", self)
        self.save_replay_btn.setVisible(False)
        self.save_replay_btn.clicked.connect(self._save_replay)
        self.load_replay_btn = QtWidgets.QPushButton("Load Replay", self)
        self.load_replay_btn.setVisible(False)
        self.load_replay_btn.clicked.connect(self._load_replay)

        # In-player sliding Live Drawing Moderation overlay drawer (child of preview_canvas -> ZERO slide shrink!)
        self.draw_mod_card = QtWidgets.QFrame(self.preview_canvas)
        self.draw_mod_card.setObjectName("StageModDrawer")
        self.draw_mod_card.setVisible(False)
        dm_lay = QtWidgets.QVBoxLayout(self.draw_mod_card)
        dm_lay.setContentsMargins(12, 10, 12, 10)
        dm_lay.setSpacing(8)

        dm_hdr = QtWidgets.QHBoxLayout()
        dm_hdr.setSpacing(6)
        dm_title = QtWidgets.QLabel("Drawing Moderation", self.draw_mod_card)
        dm_title.setObjectName("CardTitle")
        self.draw_mod_count = PillBadge(
            "0 strokes", self._tokens, tone="info", parent=self.draw_mod_card
        )
        dm_close = QtWidgets.QPushButton("", self.draw_mod_card)
        dm_close.setObjectName("GhostBtn")
        dm_close.setFixedSize(26, 26)
        dm_close.setIcon(get_icon("close", color=self._tokens.muted))
        dm_close.setToolTip("Hide moderation drawer")
        dm_close.clicked.connect(lambda: self._set_draw_mod_drawer_open(False))
        self._draw_mod_close_btn = dm_close
        dm_hdr.addWidget(dm_title)
        dm_hdr.addWidget(self.draw_mod_count)
        dm_hdr.addStretch(1)
        dm_hdr.addWidget(dm_close)
        dm_lay.addLayout(dm_hdr)

        dm_scroll = QtWidgets.QScrollArea(self.draw_mod_card)
        dm_scroll.setWidgetResizable(True)
        dm_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        dm_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        dm_inner = QtWidgets.QWidget()
        self._draw_mod_rows_lay = QtWidgets.QVBoxLayout(dm_inner)
        self._draw_mod_rows_lay.setContentsMargins(0, 0, 0, 0)
        self._draw_mod_rows_lay.setSpacing(6)
        dm_scroll.setWidget(dm_inner)
        dm_lay.addWidget(dm_scroll, 1)

        self.draw_clear_all_btn = QtWidgets.QPushButton("Clear All Drawings", self.draw_mod_card)
        self.draw_clear_all_btn.setObjectName("DangerBtn")
        self.draw_clear_all_btn.setMinimumHeight(30)
        self.draw_clear_all_btn.setIcon(get_icon("eraser", color=self._tokens.err_text))
        self.draw_clear_all_btn.clicked.connect(self._panic_clear_drawings)
        dm_lay.addWidget(self.draw_clear_all_btn)

        # Classic YouTube-style two-row dock beneath the preview canvas:
        # Row 1: Full-width segmented timeline track (vivid colored rectangles + sparkline)
        # Row 2: Transport controls (Play, Prev, Next, 1x, timecode) & pacing pills + Follow Live
        self._player_dock = QtWidgets.QFrame(self._player_card)
        self._player_dock.setObjectName("StagePlayerDock")
        dock_lay = QtWidgets.QVBoxLayout(self._player_dock)
        dock_lay.setContentsMargins(10, 4, 10, 10)
        dock_lay.setSpacing(6)

        self.timeline_track = RehearsalTimelineTrack(self._tokens, self._motion, self._player_dock)
        self.timeline_track.setFixedHeight(88)
        self.timeline_track.scrubbed.connect(self._on_timeline_scrubbed)
        dock_lay.addWidget(self.timeline_track)

        ctrl_row = QtWidgets.QHBoxLayout()
        ctrl_row.setContentsMargins(4, 0, 4, 0)
        ctrl_row.setSpacing(8)

        self.play_btn = PlayPauseMorphButton(self._motion, self._tokens, self._player_dock)
        self.play_btn.setToolTip("Play or pause timeline replay (Space)")
        self.play_btn.clicked.connect(self._toggle_playback)

        self.prev_review_btn = QtWidgets.QPushButton("", self._player_dock)
        self.prev_review_btn.setObjectName("ChipBtn")
        self.prev_review_btn.setFixedSize(32, 32)
        self.prev_review_btn.setIcon(get_icon("prev", color=self._tokens.text))
        self.prev_review_btn.setToolTip("Previous slide (Left Arrow)")
        self.prev_review_btn.clicked.connect(lambda: self._step_review_slide(-1))

        self.next_review_btn = QtWidgets.QPushButton("", self._player_dock)
        self.next_review_btn.setObjectName("ChipBtn")
        self.next_review_btn.setFixedSize(32, 32)
        self.next_review_btn.setIcon(get_icon("next", color=self._tokens.text))
        self.next_review_btn.setToolTip("Next slide (Right Arrow)")
        self.next_review_btn.clicked.connect(lambda: self._step_review_slide(1))

        self.speed_btn = QtWidgets.QPushButton("1x", self._player_dock)
        self.speed_btn.setObjectName("ChipBtn")
        self.speed_btn.setMinimumHeight(32)
        self.speed_btn.setMinimumWidth(42)
        self.speed_btn.setToolTip("Cycle replay speed (1x / 2x / 4x)")
        self.speed_btn.clicked.connect(self._cycle_speed)

        self.timecode_lbl = QtWidgets.QLabel("00:00 / 00:00", self._player_dock)
        self.timecode_lbl.setObjectName("MonoLabel")

        self.visited_badge = PillBadge(
            "0 visited", self._tokens, tone="neutral", parent=self._player_dock
        )
        self.annotated_badge = PillBadge(
            "0 annotated", self._tokens, tone="info", parent=self._player_dock
        )
        self.remaining_pill = PillBadge("00:00", self._tokens, tone="neutral", parent=self._player_dock)
        self.remaining_pill.setToolTip("Remaining time before target (or total recorded duration)")
        self.pace_badge = PillBadge("No Target", self._tokens, tone="neutral", parent=self._player_dock)
        self.pace_badge.setVisible(False)

        self.follow_live_btn = TogglePillButton("Follow Live", self._player_dock)
        self.follow_live_btn.setChecked(True)
        self.follow_live_btn.setMinimumHeight(32)
        self.follow_live_btn.setToolTip("Keep playhead synced to the presenter's live slide")
        self.follow_live_btn.toggled.connect(self._on_follow_live_toggled)

        # Hidden semantic compatibility holders
        self.phase_badge = PillBadge("Idle", self._tokens, tone="neutral", parent=self._player_dock)
        self.phase_badge.setVisible(False)
        self.diff_badge = PillBadge(
            "No Deck Reload", self._tokens, tone="neutral", parent=self._player_dock
        )
        self.diff_badge.setVisible(False)
        self.deck_lbl = QtWidgets.QLabel("Deck: auto-discovery active", self._player_dock)
        self.deck_lbl.setVisible(False)
        self.window_lbl = QtWidgets.QLabel("", self._player_dock)
        self.window_lbl.setVisible(False)
        self.scrubber_lbl = QtWidgets.QLabel("Slide 1 / ?", self._player_dock)
        self.scrubber_lbl.setVisible(False)

        for w in (
            self.play_btn,
            self.prev_review_btn,
            self.next_review_btn,
            self.speed_btn,
            self.timecode_lbl,
        ):
            ctrl_row.addWidget(w)
        ctrl_row.addStretch(1)
        for w in (
            self.visited_badge,
            self.annotated_badge,
            self.remaining_pill,
            self.pace_badge,
            self.follow_live_btn,
        ):
            ctrl_row.addWidget(w)

        dock_lay.addLayout(ctrl_row)
        p_lay.addWidget(self._player_dock)

        # Kept hidden as semantic data holder
        self.slide_activity_lbl = ElidedLabel(
            "Slide 1 · Time 00:00 · Visits: 0 · 0 stroke(s)", parent=self._player_card
        )
        self.slide_activity_lbl.setVisible(False)

        self.toggles_card = self._player_card
        outer.addWidget(self._player_card, 1)
        self._position_canvas_overlays()

    def _position_canvas_overlays(self) -> None:
        cw = self.preview_canvas.width()
        ch = self.preview_canvas.height()
        if cw <= 40 or ch <= 40:
            return
        self._canvas_top_bar.adjustSize()
        bar_sz = self._canvas_top_bar.sizeHint()
        bx = max(12, cw - bar_sz.width() - 12)
        self._canvas_top_bar.setGeometry(bx, 10, bar_sz.width(), max(30, bar_sz.height()))
        self._canvas_top_bar.raise_()
        self.preview_canvas.set_overlay_right_reserve(bar_sz.width() + 24.0)

        dw = min(332, max(240, cw - 28))
        dh = min(max(168, int(ch * 0.62)), max(168, ch - 64))
        dy = max(48, ch - dh - 12)
        dx = cw - dw - 12 if self._draw_drawer_open else cw + 12
        self.draw_mod_card.setGeometry(dx, dy, dw, dh)
        if self._draw_drawer_open:
            self.draw_mod_card.raise_()

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if watched is self.preview_canvas and event.type() == QtCore.QEvent.Type.Resize:
            self._position_canvas_overlays()
        return bool(super().eventFilter(watched, event))

    def _toggle_draw_mod_drawer(self) -> None:
        self._set_draw_mod_drawer_open(not self._draw_drawer_open)

    def _set_draw_mod_drawer_open(self, want_open: bool) -> None:
        want = bool(want_open) and self._has_draw_mod_items and self._loaded_replay is None
        if want == self._draw_drawer_open and self.draw_mod_card.isVisible() == want:
            return
        self._draw_drawer_open = want
        cw = self.preview_canvas.width()
        ch = self.preview_canvas.height()
        if cw <= 40 or ch <= 40:
            self.draw_mod_card.setVisible(want)
            return
        dw = min(332, max(240, cw - 28))
        dh = min(max(168, int(ch * 0.62)), max(168, ch - 64))
        dy = max(48, ch - dh - 12)
        open_rect = QtCore.QRect(cw - dw - 12, dy, dw, dh)
        closed_rect = QtCore.QRect(cw + 16, dy, dw, dh)

        if self._drawer_slide_anim is not None:
            self._drawer_slide_anim.stop()
            self._drawer_slide_anim = None

        dur = self._motion.duration(200)
        if dur <= 0:
            self.draw_mod_card.setGeometry(open_rect if want else closed_rect)
            self.draw_mod_card.setVisible(want)
            if want:
                self.draw_mod_card.raise_()
            return

        if want:
            self.draw_mod_card.setGeometry(closed_rect)
            self.draw_mod_card.setVisible(True)
            self.draw_mod_card.raise_()
        anim = QtCore.QPropertyAnimation(self.draw_mod_card, b"geometry", self)
        anim.setDuration(dur)
        anim.setStartValue(self.draw_mod_card.geometry())
        anim.setEndValue(open_rect if want else closed_rect)
        anim.setEasingCurve(
            QtCore.QEasingCurve.Type.OutCubic if want else QtCore.QEasingCurve.Type.InCubic
        )

        def _done() -> None:
            if not self._draw_drawer_open:
                self.draw_mod_card.setVisible(False)

        anim.finished.connect(_done)
        self._drawer_slide_anim = anim
        anim.start()

    def _build_rehearsal_menu_items(self) -> list[tuple[str, str, Callable[[], None], str]]:
        reh = as_dict(self._last_snapshot.get("rehearsal"))
        running = bool(reh.get("running") and not reh.get("paused"))
        items: list[tuple[str, str, Callable[[], None], str]] = [
            (
                "Pause Rehearsal" if running else "Start Rehearsal",
                "pause" if running else "play_round",
                self._toggle_rehearsal_live,
                "accent" if not running else "default",
            ),
            ("Reset Rehearsal Timer", "refresh", self._reset_rehearsal_live, "default"),
            ("", "", lambda: None, "sep"),
            ("Save Replay…", "save", self._save_replay, "default"),
            ("Load Replay…", "folder", self._load_replay, "default"),
        ]
        if self._loaded_replay is not None:
            items.append(("", "", lambda: None, "sep"))
            items.append(("Exit Loaded Replay", "close", self._exit_loaded_replay, "warn"))
        return items

    def _open_rehearsal_menu(self) -> None:
        self.rehearsal_menu_btn.open_menu()

    def _apply_player_chrome_style(self) -> None:
        tk = self._tokens
        bw = tk.border_width
        drawer_bg = "rgba(15, 23, 42, 238)" if tk.is_dark else "rgba(255, 255, 255, 244)"
        self._player_card.setStyleSheet(
            f"QFrame#StagePlayerCard {{"
            f" background: {tk.surface_well};"
            f" border: {bw}px solid {tk.border_strong};"
            f" border-radius: 13px;"
            f"}}"
            f"QFrame#StagePlayerDock {{"
            f" background: {tk.surface};"
            f" border-top: {bw}px solid {tk.border};"
            f" border-bottom-left-radius: 12px;"
            f" border-bottom-right-radius: 12px;"
            f"}}"
            f"QFrame#StageModDrawer {{"
            f" background: {drawer_bg};"
            f" border: {bw}px solid {tk.border_strong};"
            f" border-radius: 12px;"
            f"}}"
        )

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        key = event.key()
        if key == QtCore.Qt.Key.Key_Space:
            self._toggle_playback()
            event.accept()
            return
        if key == QtCore.Qt.Key.Key_Left:
            self._step_review_slide(-1)
            event.accept()
            return
        if key == QtCore.Qt.Key.Key_Right:
            self._step_review_slide(1)
            event.accept()
            return
        super().keyPressEvent(event)

    def set_layout_mode(self, mode: str) -> None:
        self._layout_mode = mode
        compact = mode == "compact"
        self.speed_btn.setVisible(not compact)
        self.visited_badge.setVisible(not compact)
        self.annotated_badge.setVisible(not compact)

    def refresh_motion(self) -> None:
        self.preview_canvas.refresh_motion()
        self.timeline_track.refresh_motion()

    def _toggle_rehearsal_live(self) -> None:
        reh = as_dict(self._last_snapshot.get("rehearsal"))
        running = bool(reh.get("running") and not reh.get("paused"))
        action = "pause" if running else "start"
        self._runner.submit(
            lambda: self._get_backend().control_rehearsal(action),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify("Rehearsal paused." if running else "Rehearsal started.", "ok"),
            ),
            on_error=lambda e: self._notify(f"Rehearsal error: {e}", "err"),
        )

    def _reset_rehearsal_live(self) -> None:
        self._runner.submit(
            lambda: self._get_backend().control_rehearsal("reset"),
            on_done=lambda _r: (self._on_mutated(), self._notify("Rehearsal timer reset.", "info")),
            on_error=lambda e: self._notify(f"Rehearsal reset failed: {e}", "err"),
        )

    def _save_replay(self) -> None:
        import json as _json
        from pathlib import Path

        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save Rehearsal Replay", "slider-replay.json", "Slider Replay (*.json)"
        )
        if not dest:
            return
        backend = self._get_backend()
        exporter = getattr(backend, "export_rehearsal_replay", None)
        if callable(exporter):
            payload = exporter()
        else:
            reh = as_dict(self._last_snapshot.get("rehearsal"))
            payload = {
                "schema_version": 1,
                "kind": "slider_rehearsal_replay",
                "deck_name": str(
                    as_dict(self._last_snapshot.get("presentation")).get("deck_name") or ""
                ),
                "total_slides": self._total_slides,
                "target_minutes": reh.get("target_minutes"),
                "elapsed_s": reh.get("elapsed_s", 0.0),
                "timeline_total_s": reh.get("timeline_total_s", self._timeline_total_s),
                "segments": list(reh.get("segments") or []),
                "slides": list(reh.get("slides") or []),
                "slide_strokes": {},
                "slide_thumbnails": {},
            }
        try:
            Path(dest).write_text(_json.dumps(payload, indent=2), encoding="utf-8")
            self._notify(f"Saved replay to {Path(dest).name}.", "ok")
        except OSError as exc:
            self._notify(f"Could not save replay: {exc}", "err")

    def _load_replay(self) -> None:
        import json as _json
        from pathlib import Path

        src, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Load Rehearsal Replay", "", "Slider Replay (*.json);;All Files (*)"
        )
        if not src:
            return
        try:
            payload = _json.loads(Path(src).read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or payload.get("kind") != "slider_rehearsal_replay":
                raise ValueError("Selected file is not a Slider rehearsal replay.")
        except Exception as exc:
            self._notify(f"Could not load replay: {exc}", "err")
            return
        self._set_playing(False)
        self._loaded_replay = payload
        self._follow_live = False
        self.follow_live_btn.blockSignals(True)
        self.follow_live_btn.setChecked(False)
        self.follow_live_btn.blockSignals(False)
        self.exit_replay_btn.setVisible(True)
        self._playhead_s = 0.0
        self._apply_loaded_replay_view()
        self._notify(f"Loaded replay: {Path(src).name}", "ok")

    def _exit_loaded_replay(self) -> None:
        self._set_playing(False)
        self._loaded_replay = None
        self.exit_replay_btn.setVisible(False)
        self._follow_live = True
        self.follow_live_btn.blockSignals(True)
        self.follow_live_btn.setChecked(True)
        self.follow_live_btn.blockSignals(False)
        self.refresh(self._last_snapshot)

    def _apply_loaded_replay_view(self) -> None:
        rep = self._loaded_replay
        if rep is None:
            return
        segs = [s for s in (rep.get("segments") or []) if isinstance(s, dict)]
        slides = [s for s in (rep.get("slides") or []) if isinstance(s, dict)]
        tl_total = float(rep.get("timeline_total_s") or rep.get("elapsed_s") or 0.0)
        if segs:
            tl_total = max(tl_total, float(segs[-1].get("end_s") or 0.0))
        self._timeline_total_s = tl_total
        self._total_slides = max(1, int(rep.get("total_slides") or len(slides) or 1))
        tm = rep.get("target_minutes")
        target_s = float(tm) * 60.0 if isinstance(tm, (int, float)) and tm > 0 else None
        self.phase_badge.setText("Replay")
        self.phase_badge.apply_tone("info", self._tokens)
        self.deck_lbl.setText(f"Replay: {rep.get('deck_name') or 'Recorded Talk'}")
        self.timeline_track.set_timeline_data(
            segments=segs,
            total_s=tl_total,
            target_s=target_s,
            playhead_s=self._playhead_s,
        )
        self.play_btn.setEnabled(tl_total > 0.05)
        self._sync_slide_from_playhead()

    def _panic_clear_drawings(self) -> None:
        self._runner.submit(
            lambda: self._get_backend().panic_clear_overlay(),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify("Cleared all slide drawings.", "info"),
            ),
            on_error=lambda e: self._notify(f"Clear drawings failed: {e}", "err"),
        )

    def _delete_single_stroke(self, stroke_id: str, slide_key: str) -> None:
        self._runner.submit(
            lambda: self._get_backend().delete_stroke(stroke_id, slide_key=slide_key),
            on_done=lambda _r: (self._on_mutated(), self._notify("Deleted drawing stroke.", "info")),
            on_error=lambda e: self._notify(f"Delete stroke failed: {e}", "err"),
        )

    def _clear_author_drawings(self, ip: str) -> None:
        self._runner.submit(
            lambda: self._get_backend().clear_client_paints(ip),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(f"Cleared drawings from {ip}.", "info"),
            ),
            on_error=lambda e: self._notify(f"Clear failed: {e}", "err"),
        )

    def _toggle_author_paint_block(self, ip: str, block: bool) -> None:
        self._runner.submit(
            lambda: self._get_backend().set_client_paint_blocked(ip, block),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(
                    f"{'Blocked' if block else 'Restored'} drawing for {ip}.",
                    "warn" if block else "ok",
                ),
            ),
            on_error=lambda e: self._notify(f"Drawing moderation failed: {e}", "err"),
        )

    def _refresh_drawing_moderation(
        self, strokes: list[dict[str, Any]], snapshot: dict[str, Any]
    ) -> None:
        clients = [c for c in (snapshot.get("clients") or []) if isinstance(c, dict)]
        blocked_clients = [c for c in clients if c.get("paint_blocked")]
        by_author: dict[str, tuple[str, list[dict[str, Any]]]] = {}
        for s in strokes:
            ip = str(s.get("client_id") or "")
            name = str(s.get("client_name") or ip or "Client")
            if ip not in by_author:
                by_author[ip] = (name, [])
            by_author[ip][1].append(s)
        for c in blocked_clients:
            ip = str(c.get("ip") or "")
            if ip and ip not in by_author:
                by_author[ip] = (str(c.get("display_name") or ip), [])

        sig = (
            self._review_slide,
            tuple(
                (
                    ip,
                    nm,
                    tuple(str(s.get("id") or "") for s in sts),
                    any(str(c.get("ip") or "") == ip for c in blocked_clients),
                )
                for ip, (nm, sts) in sorted(by_author.items())
            ),
            len(strokes),
            self._tokens.name,
        )
        if sig == self._last_strokes_sig:
            return
        self._last_strokes_sig = sig

        while self._draw_mod_rows_lay.count():
            item = self._draw_mod_rows_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        has_any = bool(strokes or blocked_clients)
        self._has_draw_mod_items = has_any and self._loaded_replay is None
        self.draw_mod_toggle_btn.setVisible(self._has_draw_mod_items)
        draw_word = "drawing" if len(strokes) == 1 else "drawings"
        self.draw_mod_toggle_btn.setText(
            f"Moderate ({len(strokes)} {draw_word})"
            if strokes
            else f"Moderate ({len(blocked_clients)} blocked)"
        )
        self.draw_mod_count.setText(f"{len(strokes)} stroke(s)")
        self.draw_mod_count.apply_tone("info" if strokes else "neutral", self._tokens)
        if not self._has_draw_mod_items:
            self._set_draw_mod_drawer_open(False)
            self._position_canvas_overlays()
            return

        blocked_ips = {str(c.get("ip") or "") for c in blocked_clients}
        slide_key = str(self._review_slide)
        for ip, (name, author_strokes) in sorted(by_author.items()):
            row_w = QtWidgets.QFrame(self.draw_mod_card)
            row_w.setObjectName("SubCard")
            rl = QtWidgets.QVBoxLayout(row_w)
            rl.setContentsMargins(10, 7, 10, 7)
            rl.setSpacing(6)
            top_line = QtWidgets.QHBoxLayout()
            top_line.setSpacing(6)
            swatch_col = (
                str(author_strokes[-1].get("color") or "#3b82f6")
                if author_strokes
                else self._tokens.warn
            )
            swatch = QtWidgets.QFrame(row_w)
            swatch.setFixedSize(10, 10)
            swatch.setStyleSheet(f"background: {swatch_col}; border-radius: 5px;")
            is_blk = ip in blocked_ips
            lbl = QtWidgets.QLabel(f"{name}  ·  {len(author_strokes)} stroke(s)", row_w)
            lbl.setObjectName("CardTitle")
            top_line.addWidget(swatch)
            top_line.addWidget(lbl, 1)
            if is_blk:
                blk_badge = PillBadge("Blocked", self._tokens, tone="warn", parent=row_w)
                top_line.addWidget(blk_badge)
            rl.addLayout(top_line)

            btn_line = QtWidgets.QHBoxLayout()
            btn_line.setSpacing(6)
            if author_strokes:
                last_sid = str(author_strokes[-1].get("id") or "")
                if last_sid:
                    undo_btn = QtWidgets.QPushButton("Remove Last", row_w)
                    undo_btn.setObjectName("ChipBtn")
                    undo_btn.setMinimumHeight(28)
                    undo_btn.clicked.connect(
                        lambda _c=False, sid=last_sid, sk=slide_key: self._delete_single_stroke(sid, sk)
                    )
                    btn_line.addWidget(undo_btn)
                clr_btn = QtWidgets.QPushButton("Clear", row_w)
                clr_btn.setObjectName("ChipBtn")
                clr_btn.setMinimumHeight(28)
                clr_btn.clicked.connect(lambda _c=False, target=ip: self._clear_author_drawings(target))
                btn_line.addWidget(clr_btn)
            if ip:
                blk_btn = QtWidgets.QPushButton("Unblock" if is_blk else "Block", row_w)
                blk_btn.setObjectName("WarnBtn" if not is_blk else "ChipBtn")
                blk_btn.setMinimumHeight(28)
                blk_btn.clicked.connect(
                    lambda _c=False, target=ip, want=not is_blk: self._toggle_author_paint_block(
                        target, want
                    )
                )
                btn_line.addWidget(blk_btn)
            btn_line.addStretch(1)
            rl.addLayout(btn_line)
            self._draw_mod_rows_lay.addWidget(row_w)
        self._position_canvas_overlays()

    def _sync_play_btn(self) -> None:
        self.play_btn.set_playing(self._playing, animate=True)
        self.play_btn.setToolTip(
            "Pause timeline replay (Space)" if self._playing else "Play timeline replay (Space)"
        )

    def _update_remaining_pill(self) -> None:
        target_s = self.timeline_track._target_s
        cur_s = self._playhead_s
        tot_s = self._timeline_total_s
        if target_s is not None and target_s > 0:
            diff = target_s - cur_s
            if diff < -0.5:
                self.remaining_pill.setText(f"+{_fmt_mmss(abs(diff))}")
                self.remaining_pill.apply_tone("err", self._tokens)
                self.remaining_pill.setToolTip(
                    f"Over target ({_fmt_mmss(target_s)}) by {_fmt_mmss(abs(diff))}"
                )
            else:
                rem = max(0.0, diff)
                self.remaining_pill.setText(f"-{_fmt_mmss(rem)}")
                pct = (cur_s / target_s) * 100.0
                self.remaining_pill.apply_tone("warn" if pct >= 90.0 else "ok", self._tokens)
                self.remaining_pill.setToolTip(
                    f"{_fmt_mmss(rem)} left before {_fmt_mmss(target_s)} target"
                )
        else:
            self.remaining_pill.setText(_fmt_mmss(tot_s))
            self.remaining_pill.apply_tone("neutral", self._tokens)
            self.remaining_pill.setToolTip("Total recorded timeline duration")

    def _set_playing(self, playing: bool) -> None:
        want = bool(playing) and self._timeline_total_s > 0.05
        if want == self._playing:
            return
        self._playing = want
        if self._playing:
            if self._follow_live:
                self._follow_live = False
                self.follow_live_btn.blockSignals(True)
                self.follow_live_btn.setChecked(False)
                self.follow_live_btn.blockSignals(False)
            if self._playhead_s >= self._timeline_total_s - 0.05:
                self._playhead_s = 0.0
            self._last_play_mono = time.monotonic()
            self._play_timer.start()
        else:
            self._play_timer.stop()
        self.preview_canvas.flash_playback_feedback(self._playing)
        self._sync_play_btn()

    def _toggle_playback(self) -> None:
        if self._timeline_total_s <= 0.05:
            self._notify("No recorded timeline yet — start Rehearsal from Web Admin Console.", "info")
            return
        self._set_playing(not self._playing)

    def _cycle_speed(self) -> None:
        self._speed_idx = (self._speed_idx + 1) % len(self._SPEED_STEPS)
        spd = self._SPEED_STEPS[self._speed_idx]
        self.speed_btn.setText(f"{int(spd)}x" if spd == int(spd) else f"{spd:.1f}x")

    def _on_playback_tick(self) -> None:
        now = time.monotonic()
        dt = max(0.01, min(0.2, now - self._last_play_mono))
        self._last_play_mono = now
        spd = self._SPEED_STEPS[self._speed_idx]
        nxt = self._playhead_s + dt * spd
        if nxt >= self._timeline_total_s:
            self._playhead_s = self._timeline_total_s
            self.timeline_track.set_playhead(self._playhead_s)
            self._sync_slide_from_playhead()
            self._set_playing(False)
            return
        self._playhead_s = nxt
        self.timeline_track.set_playhead(self._playhead_s)
        self._sync_slide_from_playhead()

    def _on_timeline_scrubbed(self, seconds: float) -> None:
        self._playhead_s = max(0.0, min(self._timeline_total_s, float(seconds)))
        self.timeline_track.set_playhead(self._playhead_s)
        if self._follow_live:
            self._follow_live = False
            self.follow_live_btn.blockSignals(True)
            self.follow_live_btn.setChecked(False)
            self.follow_live_btn.blockSignals(False)
        self._sync_slide_from_playhead()

    def _sync_slide_from_playhead(self) -> None:
        seg = self.timeline_track.segment_at(self._playhead_s)
        if seg is not None:
            is_idle = str(seg.get("kind") or "slide") == "idle" or seg.get("slide") is None
            self._review_idle = is_idle
            if not is_idle:
                self._review_slide = max(1, int(seg.get("slide") or 1))
        else:
            self._review_idle = False
        self.timecode_lbl.setText(f"{_fmt_mmss(self._playhead_s)} / {_fmt_mmss(self._timeline_total_s)}")
        self._update_remaining_pill()
        self._refresh_review_canvas(self._last_snapshot)

    def _step_review_slide(self, delta: int) -> None:
        self._set_playing(False)
        max_slide = max(1, self._total_slides, self._live_slide)
        target = max(1, min(max_slide, self._review_slide + delta))
        self._review_slide = target
        self._review_idle = False
        if self._follow_live:
            self._follow_live = False
            self.follow_live_btn.blockSignals(True)
            self.follow_live_btn.setChecked(False)
            self.follow_live_btn.blockSignals(False)
        for seg in self.timeline_track._segments:
            if seg.get("slide") == target:
                self._playhead_s = float(seg.get("start_s") or 0.0)
                self.timeline_track.set_playhead(self._playhead_s, animate=True)
                break
        self.timecode_lbl.setText(f"{_fmt_mmss(self._playhead_s)} / {_fmt_mmss(self._timeline_total_s)}")
        self._update_remaining_pill()
        self._refresh_review_canvas(self._last_snapshot)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        if getattr(self, "_playing", False):
            self._set_playing(False)
        super().hideEvent(event)

    def _on_follow_live_toggled(self, checked: bool) -> None:
        if checked and self._loaded_replay is not None:
            self._exit_loaded_replay()
            return
        self._follow_live = bool(checked)
        if self._follow_live:
            self._set_playing(False)
            self._review_slide = self._live_slide
            self._review_idle = False
            self._playhead_s = self._timeline_total_s
            self.timeline_track.set_playhead(self._playhead_s, animate=True)
            self.timecode_lbl.setText(
                f"{_fmt_mmss(self._playhead_s)} / {_fmt_mmss(self._timeline_total_s)}"
            )
        self._refresh_review_canvas(self._last_snapshot)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._apply_player_chrome_style()
        for badge in (
            self.phase_badge,
            self.diff_badge,
            self.visited_badge,
            self.annotated_badge,
            self.pace_badge,
            self.remaining_pill,
            self.draw_mod_count,
        ):
            badge.set_theme(tokens)
        self.prev_review_btn.setIcon(get_icon("prev", color=tokens.text))
        self.next_review_btn.setIcon(get_icon("next", color=tokens.text))
        self.rehearsal_menu_btn.set_theme(tokens)
        self.draw_mod_toggle_btn.setIcon(get_icon("paint", color=tokens.accent_text))
        self._draw_mod_close_btn.setIcon(get_icon("close", color=tokens.muted))
        self.draw_clear_all_btn.setIcon(get_icon("eraser", color=tokens.err_text))
        self.preview_canvas.set_theme(tokens)
        self.timeline_track.set_theme(tokens)
        self.play_btn.set_theme(tokens)
        self._sync_play_btn()
        self._last_strokes_sig = ()

    def _refresh_review_canvas(self, snapshot: dict[str, Any]) -> None:
        if self._loaded_replay is not None:
            import base64

            rep = self._loaded_replay
            slide_num = self._review_slide
            total = int(rep.get("total_slides") or self._total_slides or 1)
            raw_strokes = rep.get("slide_strokes") or {}
            strokes = (
                list(raw_strokes.get(str(slide_num)) or []) if isinstance(raw_strokes, dict) else []
            )
            raw_titles = rep.get("slide_titles") or {}
            title = str(raw_titles.get(str(slide_num)) or "") if isinstance(raw_titles, dict) else ""
            raw_thumbs = rep.get("slide_thumbnails") or {}
            b64 = raw_thumbs.get(str(slide_num)) if isinstance(raw_thumbs, dict) else ""
            thumb_bytes: bytes | None = None
            if isinstance(b64, str) and b64:
                try:
                    thumb_bytes = base64.b64decode(b64)
                except (ValueError, TypeError):
                    thumb_bytes = None
            ann_slides = len(raw_strokes) if isinstance(raw_strokes, dict) else 0
            raw_times = rep.get("slide_times") or {}
            sec = float(raw_times.get(str(slide_num)) or 0.0) if isinstance(raw_times, dict) else 0.0
            raw_visits = rep.get("slide_visits") or {}
            visits = int(raw_visits.get(str(slide_num)) or 0) if isinstance(raw_visits, dict) else 0
            subtitle = (
                "Not presenting during this interval"
                if self._review_idle
                else f"Replay  ·  Time {_fmt_mmss(sec)}  ·  Visits: {visits}  ·  {len(strokes)} drawing(s)"
            )
            self.preview_canvas.set_player_mode("replay")
            self.timeline_track.set_live_mode(False)
            self.preview_canvas.set_content(
                slide_num=slide_num,
                title=title,
                thumbnail=thumb_bytes,
                strokes=strokes,
                is_idle_gap=self._review_idle,
                subtitle=subtitle,
                total_slides=total,
            )
            self.prev_review_btn.setEnabled(slide_num > 1)
            self.next_review_btn.setEnabled(slide_num < max(total, 1))
            self.annotated_badge.setText(f"{ann_slides} annotated")
            self._has_draw_mod_items = False
            self.draw_mod_toggle_btn.setVisible(False)
            self._set_draw_mod_drawer_open(False)
            self._position_canvas_overlays()
            return

        data = self._get_backend().slide_review_data(self._review_slide)
        slide_num = int(data.get("slide") or self._review_slide)
        total = int(data.get("total_slides") or self._total_slides or 0)
        strokes = list(data.get("strokes") or [])
        title = str(data.get("title") or "")
        thumb = data.get("thumbnail")
        thumb_bytes = bytes(thumb) if isinstance(thumb, (bytes, bytearray)) else None
        self._refresh_drawing_moderation(strokes, snapshot)

        reh = as_dict(snapshot.get("rehearsal"))
        slides_stats = [s for s in (reh.get("slides") or []) if isinstance(s, dict)]
        stat = next((s for s in slides_stats if int(s.get("slide") or 0) == slide_num), None)
        sec = float(stat.get("seconds") or 0.0) if stat else 0.0
        visits = int(stat.get("visits") or 0) if stat else 0
        drawers = sorted(
            {
                str(s.get("client_name") or s.get("client_id") or "").strip()
                for s in strokes
                if s.get("client_name") or s.get("client_id")
            }
        )
        drawer_note = f" ({', '.join(drawers[:2])})" if drawers else ""
        is_live_view = bool(self._follow_live and slide_num == self._live_slide)
        mode_tag = "Live" if is_live_view else "Review"
        self.preview_canvas.set_player_mode("live" if is_live_view else "review")
        self.timeline_track.set_live_mode(is_live_view)
        draw_word = "drawing" if len(strokes) == 1 else "drawings"
        visited_note = f"  ·  {len(slides_stats)} visited" if slides_stats else ""
        subtitle = (
            "Not presenting during this interval"
            if self._review_idle
            else f"{mode_tag}  ·  Time {_fmt_mmss(sec)}  ·  Visits: {visits}{visited_note}  ·  {len(strokes)} {draw_word}{drawer_note}"
        )

        self.preview_canvas.set_content(
            slide_num=slide_num,
            title=title,
            thumbnail=bytes(thumb_bytes) if thumb_bytes else None,
            strokes=strokes,
            is_idle_gap=self._review_idle,
            subtitle=subtitle,
            total_slides=total,
        )

        total_label = str(total) if total > 0 else "?"
        self.scrubber_lbl.setText(
            "Gap" if self._review_idle else f"Slide {slide_num}/{total_label} · {mode_tag}"
        )
        self.prev_review_btn.setEnabled(slide_num > 1)
        upper = max(total, self._live_slide, 1)
        self.next_review_btn.setEnabled(slide_num < upper)

        title_prefix = f"{title} · " if title else ""
        self.slide_activity_lbl.setText(
            "Not presenting during this interval"
            if self._review_idle
            else (
                f"{title_prefix}Time {_fmt_mmss(sec)} · Visits: {visits} · "
                f"{len(strokes)} {draw_word}{drawer_note}"
            )
        )
        ann_slides = int(data.get("annotated_slides") or 0)
        self.annotated_badge.setText(f"{ann_slides} annotated")
        self.annotated_badge.apply_tone("info" if ann_slides > 0 else "neutral", self._tokens)

    @staticmethod
    def _fallback_segments_from_slides(slides: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Synthesize sequential timeline segments if an older daemon omits ``segments``."""
        segs: list[dict[str, Any]] = []
        cursor = 0.0
        for s in slides:
            dur = max(0.0, float(s.get("seconds") or s.get("total_seconds") or 0.0))
            if dur <= 0.0:
                continue
            segs.append(
                {
                    "slide": int(s.get("slide") or 1),
                    "title": str(s.get("title") or ""),
                    "start_s": round(cursor, 2),
                    "end_s": round(cursor + dur, 2),
                    "duration_s": round(dur, 2),
                    "kind": "slide",
                }
            )
            cursor += dur
        return segs

    def refresh(self, snapshot: dict[str, Any]) -> None:
        self._syncing = True
        self._last_snapshot = dict(snapshot)
        if self._loaded_replay is not None:
            self._syncing = False
            return
        try:
            pres = as_dict(snapshot.get("presentation"))
            win_info = as_dict(snapshot.get("window"))
            phase = str(
                pres.get("presentation_phase")
                or pres.get("phase")
                or ("presenting" if pres.get("in_slideshow") or pres.get("is_presenting") else "idle")
            )
            if phase == "presenting":
                self.phase_badge.setText("Presenting")
                self.phase_badge.apply_tone("ok", self._tokens)
            elif phase == "deck_open":
                self.phase_badge.setText("Deck Open")
                self.phase_badge.apply_tone("warn", self._tokens)
            else:
                self.phase_badge.setText("Idle")
                self.phase_badge.apply_tone("neutral", self._tokens)

            win_title = str(win_info.get("title") or pres.get("window_title") or "None detected")
            app_name = str(win_info.get("app_id") or pres.get("app_name") or "")
            self.window_lbl.setText(
                f"Active window: {win_title}" + (f" ({app_name})" if app_name else "")
            )

            slide = max(1, int(pres.get("current_slide") or 1))
            total = int(pres.get("total_slides") or 0)
            self._live_slide = slide
            if total > 0:
                self._total_slides = total
            if self._follow_live:
                self._review_slide = slide
                self._review_idle = False

            deck_obj = as_dict(pres.get("deck"))
            deck_name = str(deck_obj.get("title") or pres.get("deck_name") or "No deck loaded")
            self.deck_lbl.setText(f"{deck_name} · Live Slide {slide}/{total or '?'}")

            reh = as_dict(snapshot.get("rehearsal"))
            reh_running = bool(reh.get("running") and not reh.get("paused"))
            self.reh_start_btn.setText("Pause Rehearsal" if reh_running else "Start Rehearsal")

            diff_changed = pres.get("changed_slides") or []
            if diff_changed:
                self.diff_badge.setText(f"Reloaded: {len(diff_changed)} slide(s)")
                self.diff_badge.apply_tone("info", self._tokens)
            else:
                self.diff_badge.setText("No Deck Reload")

            reh = as_dict(snapshot.get("rehearsal"))
            reh_slides = [s for s in (reh.get("slides") or []) if isinstance(s, dict)]
            raw_segs = [s for s in (reh.get("segments") or []) if isinstance(s, dict)]
            segments = raw_segs if raw_segs else self._fallback_segments_from_slides(reh_slides)
            elapsed = float(reh.get("elapsed_s") or reh.get("elapsed_seconds") or 0.0)
            tl_total = float(reh.get("timeline_total_s") or 0.0)
            if segments:
                tl_total = max(tl_total, float(segments[-1].get("end_s") or 0.0))
            tl_total = max(tl_total, elapsed)
            self._timeline_total_s = tl_total

            target_m = reh.get("target_minutes")
            target_s = (
                float(target_m) * 60.0
                if isinstance(target_m, (int, float)) and math.isfinite(float(target_m)) and target_m > 0
                else None
            )
            if target_s is not None:
                if tl_total > target_s:
                    over_s = tl_total - target_s
                    self.pace_badge.setText(f"Overtime +{_fmt_mmss(over_s)}")
                    self.pace_badge.apply_tone("err", self._tokens)
                else:
                    pct = min(100, int((tl_total / target_s) * 100.0))
                    self.pace_badge.setText(f"Target {_fmt_mmss(target_s)} · {pct}%")
                    self.pace_badge.apply_tone("ok" if pct < 90 else "warn", self._tokens)
            else:
                self.pace_badge.setText("No Target")
                self.pace_badge.apply_tone("neutral", self._tokens)

            self.visited_badge.setText(f"{len(reh_slides)} visited")
            self.visited_badge.apply_tone("ok" if reh_slides else "neutral", self._tokens)

            if self._follow_live:
                self._playhead_s = tl_total
            else:
                self._playhead_s = min(self._playhead_s, tl_total)

            self.timeline_track.set_timeline_data(
                segments=segments,
                total_s=tl_total,
                target_s=target_s,
                playhead_s=self._playhead_s,
            )
            self.timecode_lbl.setText(f"{_fmt_mmss(self._playhead_s)} / {_fmt_mmss(tl_total)}")
            self._update_remaining_pill()
            self.play_btn.setEnabled(tl_total > 0.05)

            self._refresh_review_canvas(snapshot)
        finally:
            self._syncing = False


class LiveStagePage(QtWidgets.QWidget):
    """Dedicated Live Presentation Preview & Host Real-Time Drawing Moderation stage."""

    def __init__(
        self,
        backend_getter: Callable[[], CockpitBackend],
        motion: MotionConfig,
        tokens: ThemeTokens,
        task_runner: Any,
        notify: Callable[[str, str], None],
        on_state_mutated: Callable[[], None],
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_backend = backend_getter
        self._motion = motion
        self._tokens = tokens
        self._runner = task_runner
        self._notify = notify
        self._on_mutated = on_state_mutated
        self._layout_mode = "wide"
        self._live_slide = 1
        self._total_slides = 0
        self._last_snapshot: dict[str, Any] = {}
        self._last_mod_sig: tuple[Any, ...] = ()
        self._build_ui()

    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 4, 0, 6)
        outer.setSpacing(10)

        # Compact status & contextual mode strip
        hdr = QtWidgets.QHBoxLayout()
        hdr.setContentsMargins(2, 0, 2, 0)
        hdr.setSpacing(8)
        self.phase_badge = PillBadge("Idle", self._tokens, tone="neutral", parent=self)
        self.deck_lbl = ElidedLabel("No deck loaded", parent=self)
        self.deck_lbl.setObjectName("MutedLabel")
        self.mode_note_badge = PillBadge(
            "Presentation Multi-Client", self._tokens, tone="info", parent=self
        )
        self.clear_all_btn = QtWidgets.QPushButton("Clear All Drawings", self)
        self.clear_all_btn.setObjectName("DangerBtn")
        self.clear_all_btn.setMinimumHeight(30)
        self.clear_all_btn.setIcon(get_icon("eraser", color=self._tokens.err_text))
        self.clear_all_btn.setVisible(False)
        self.clear_all_btn.clicked.connect(self._panic_clear_drawings)

        hdr.addWidget(self.phase_badge)
        hdr.addWidget(self.deck_lbl, 1)
        hdr.addWidget(self.mode_note_badge)
        hdr.addWidget(self.clear_all_btn)
        outer.addLayout(hdr)

        # Main split: Locked-aspect Live Preview (left) + Live Drawing Moderation panel (right)
        self._body_lay = QtWidgets.QBoxLayout(QtWidgets.QBoxLayout.Direction.LeftToRight)
        self._body_lay.setContentsMargins(0, 0, 0, 0)
        self._body_lay.setSpacing(12)

        self._stage_card = QtWidgets.QFrame(self)
        self._stage_card.setObjectName("StagePlayerCard")
        sc_lay = QtWidgets.QVBoxLayout(self._stage_card)
        sc_lay.setContentsMargins(0, 0, 0, 0)
        sc_lay.setSpacing(0)
        self.preview_canvas = SlideInkPreviewCanvas(self._tokens, self._motion, self._stage_card)
        self.preview_canvas.set_player_mode("live")
        self.preview_canvas.set_overlay_right_reserve(16.0)
        self.preview_canvas.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
        sc_lay.addWidget(self.preview_canvas, 1)

        self.live_empty_card = EmptyStateWidget(
            "mode_presentation",
            "No presentation open",
            "Open PowerPoint, LibreOffice Impress, Keynote, or a PDF slideshow to view the live preview and moderate client drawings.",
            self._tokens,
            parent=self._stage_card,
        )
        self.live_empty_card.setVisible(False)
        sc_lay.addWidget(self.live_empty_card, 1)
        self._body_lay.addWidget(self._stage_card, 3)

        self.mod_panel = QtWidgets.QFrame(self)
        self.mod_panel.setObjectName("Card")
        self.mod_panel.setMinimumWidth(268)
        self.mod_panel.setMaximumWidth(340)
        mp_lay = QtWidgets.QVBoxLayout(self.mod_panel)
        mp_lay.setContentsMargins(14, 12, 14, 12)
        mp_lay.setSpacing(8)

        mp_hdr = QtWidgets.QHBoxLayout()
        mp_hdr.setSpacing(6)
        mp_title = QtWidgets.QLabel("Drawing Moderation", self.mod_panel)
        mp_title.setObjectName("CardTitle")
        self.mod_count_badge = PillBadge(
            "0 strokes", self._tokens, tone="neutral", parent=self.mod_panel
        )
        mp_hdr.addWidget(mp_title)
        mp_hdr.addStretch(1)
        mp_hdr.addWidget(self.mod_count_badge)
        mp_lay.addLayout(mp_hdr)

        self.mod_hint_lbl = QtWidgets.QLabel(
            "Works live on the host PC even while presenting on another monitor.",
            self.mod_panel,
        )
        self.mod_hint_lbl.setObjectName("MutedLabel")
        self.mod_hint_lbl.setWordWrap(True)
        mp_lay.addWidget(self.mod_hint_lbl)

        self._mod_scroll = QtWidgets.QScrollArea(self.mod_panel)
        self._mod_scroll.setWidgetResizable(True)
        self._mod_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._mod_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        mod_inner = QtWidgets.QWidget()
        self._mod_rows_lay = QtWidgets.QVBoxLayout(mod_inner)
        self._mod_rows_lay.setContentsMargins(0, 2, 0, 2)
        self._mod_rows_lay.setSpacing(8)
        self._mod_rows_lay.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        self._mod_scroll.setWidget(mod_inner)
        mp_lay.addWidget(self._mod_scroll, 1)

        self._body_lay.addWidget(self.mod_panel, 1)
        outer.addLayout(self._body_lay, 1)
        self._apply_chrome_style()

    def _apply_chrome_style(self) -> None:
        tk = self._tokens
        bw = tk.border_width
        self._stage_card.setStyleSheet(
            f"QFrame#StagePlayerCard {{"
            f" background: {tk.surface_well};"
            f" border: {bw}px solid {tk.border_strong};"
            f" border-radius: 13px;"
            f"}}"
        )

    def set_layout_mode(self, mode: str) -> None:
        self._layout_mode = mode
        if mode == "compact":
            self._body_lay.setDirection(QtWidgets.QBoxLayout.Direction.TopToBottom)
            self.mod_panel.setMaximumWidth(16777215)
            self.mod_panel.setMaximumHeight(230)
        else:
            self._body_lay.setDirection(QtWidgets.QBoxLayout.Direction.LeftToRight)
            self.mod_panel.setMaximumWidth(340)
            self.mod_panel.setMaximumHeight(16777215)

    def refresh_motion(self) -> None:
        self.preview_canvas.refresh_motion()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._apply_chrome_style()
        self.phase_badge.set_theme(tokens)
        self.mode_note_badge.set_theme(tokens)
        self.mod_count_badge.set_theme(tokens)
        self.clear_all_btn.setIcon(get_icon("eraser", color=tokens.err_text))
        self.preview_canvas.set_theme(tokens)
        self.live_empty_card.set_theme(tokens)
        self._last_mod_sig = ()

    def _panic_clear_drawings(self) -> None:
        self._runner.submit(
            lambda: self._get_backend().panic_clear_overlay(),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify("Cleared all live slide drawings.", "info"),
            ),
            on_error=lambda e: self._notify(f"Clear drawings failed: {e}", "err"),
        )

    def _delete_single_stroke(self, stroke_id: str, slide_key: str) -> None:
        self._runner.submit(
            lambda: self._get_backend().delete_stroke(stroke_id, slide_key=slide_key),
            on_done=lambda _r: (self._on_mutated(), self._notify("Deleted drawing stroke.", "info")),
            on_error=lambda e: self._notify(f"Delete stroke failed: {e}", "err"),
        )

    def _clear_author_drawings(self, ip: str) -> None:
        self._runner.submit(
            lambda: self._get_backend().clear_client_paints(ip),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(f"Cleared drawings from {ip}.", "info"),
            ),
            on_error=lambda e: self._notify(f"Clear failed: {e}", "err"),
        )

    def _toggle_author_paint_block(self, ip: str, block: bool) -> None:
        self._runner.submit(
            lambda: self._get_backend().set_client_paint_blocked(ip, block),
            on_done=lambda _r: (
                self._on_mutated(),
                self._notify(
                    f"{'Blocked' if block else 'Restored'} drawing for {ip}.",
                    "warn" if block else "ok",
                ),
            ),
            on_error=lambda e: self._notify(f"Drawing moderation failed: {e}", "err"),
        )

    def _refresh_moderation_rows(
        self, strokes: list[dict[str, Any]], snapshot: dict[str, Any], *, multi_pres: bool
    ) -> None:
        clients = [c for c in (snapshot.get("clients") or []) if isinstance(c, dict)]
        blocked_clients = [c for c in clients if c.get("paint_blocked")]
        by_author: dict[str, tuple[str, list[dict[str, Any]]]] = {}
        for s in strokes:
            ip = str(s.get("client_id") or "")
            name = str(s.get("client_name") or ip or "Client")
            if ip not in by_author:
                by_author[ip] = (name, [])
            by_author[ip][1].append(s)
        for c in blocked_clients:
            ip = str(c.get("ip") or "")
            if ip and ip not in by_author:
                by_author[ip] = (str(c.get("display_name") or ip), [])

        sig = (
            self._live_slide,
            tuple(
                (
                    ip,
                    nm,
                    tuple(str(s.get("id") or "") for s in sts),
                    any(str(c.get("ip") or "") == ip for c in blocked_clients),
                )
                for ip, (nm, sts) in sorted(by_author.items())
            ),
            len(strokes),
            multi_pres,
            self._tokens.name,
        )
        if sig == self._last_mod_sig:
            return
        self._last_mod_sig = sig

        while self._mod_rows_lay.count():
            item = self._mod_rows_lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        self.clear_all_btn.setVisible(bool(strokes))
        self.mod_count_badge.setText(f"{len(strokes)} stroke{'s' if len(strokes) != 1 else ''}")
        self.mod_count_badge.apply_tone("info" if strokes else "neutral", self._tokens)

        if not by_author:
            empty = QtWidgets.QLabel(
                "No live drawings on this slide yet. Client ink strokes appear here in real time."
                if multi_pres
                else "Switch to Presentation + Multi-Client on Home to enable audience drawing moderation.",
                self.mod_panel,
            )
            empty.setObjectName("MutedLabel")
            empty.setWordWrap(True)
            empty.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            empty.setContentsMargins(6, 18, 6, 18)
            self._mod_rows_lay.addWidget(empty)
            return

        blocked_ips = {str(c.get("ip") or "") for c in blocked_clients}
        slide_key = str(self._live_slide)
        for ip, (name, author_strokes) in sorted(by_author.items()):
            row_w = QtWidgets.QFrame(self.mod_panel)
            row_w.setObjectName("SubCard")
            rl = QtWidgets.QVBoxLayout(row_w)
            rl.setContentsMargins(10, 8, 10, 8)
            rl.setSpacing(6)

            top_line = QtWidgets.QHBoxLayout()
            top_line.setSpacing(6)
            swatch_col = (
                str(author_strokes[-1].get("color") or "#3b82f6")
                if author_strokes
                else self._tokens.warn
            )
            swatch = QtWidgets.QFrame(row_w)
            swatch.setFixedSize(10, 10)
            swatch.setStyleSheet(f"background: {swatch_col}; border-radius: 5px;")
            is_blk = ip in blocked_ips
            lbl = QtWidgets.QLabel(f"{name}  ·  {len(author_strokes)} stroke(s)", row_w)
            lbl.setObjectName("CardTitle")
            top_line.addWidget(swatch)
            top_line.addWidget(lbl, 1)
            if is_blk:
                top_line.addWidget(PillBadge("Blocked", self._tokens, tone="warn", parent=row_w))
            rl.addLayout(top_line)

            btn_flow = FlowContainer(h_spacing=6, v_spacing=6, parent=row_w)
            if author_strokes:
                last_sid = str(author_strokes[-1].get("id") or "")
                if last_sid:
                    undo_btn = QtWidgets.QPushButton("Undo", btn_flow)
                    undo_btn.setObjectName("ChipBtn")
                    undo_btn.setMinimumHeight(28)
                    undo_btn.setToolTip("Remove this client's latest stroke")
                    undo_btn.clicked.connect(
                        lambda _c=False, sid=last_sid, sk=slide_key: self._delete_single_stroke(sid, sk)
                    )
                    btn_flow.add_widget(undo_btn)
                clr_btn = QtWidgets.QPushButton("Clear", btn_flow)
                clr_btn.setObjectName("ChipBtn")
                clr_btn.setMinimumHeight(28)
                clr_btn.clicked.connect(lambda _c=False, target=ip: self._clear_author_drawings(target))
                btn_flow.add_widget(clr_btn)
            if ip:
                blk_btn = QtWidgets.QPushButton("Unblock" if is_blk else "Block", btn_flow)
                blk_btn.setObjectName("WarnBtn" if not is_blk else "ChipBtn")
                blk_btn.setMinimumHeight(28)
                blk_btn.clicked.connect(
                    lambda _c=False, target=ip, want=not is_blk: self._toggle_author_paint_block(
                        target, want
                    )
                )
                btn_flow.add_widget(blk_btn)
            rl.addWidget(btn_flow)
            self._mod_rows_lay.addWidget(row_w)

    def refresh(self, snapshot: dict[str, Any]) -> None:
        self._last_snapshot = dict(snapshot)
        pres = as_dict(snapshot.get("presentation"))
        phase = str(
            pres.get("presentation_phase")
            or pres.get("phase")
            or ("presenting" if pres.get("in_slideshow") or pres.get("is_presenting") else "idle")
        )
        if phase == "presenting":
            self.phase_badge.setText("Presenting")
            self.phase_badge.apply_tone("ok", self._tokens)
        elif phase == "deck_open":
            self.phase_badge.setText("Deck Open")
            self.phase_badge.apply_tone("warn", self._tokens)
        else:
            self.phase_badge.setText("Idle")
            self.phase_badge.apply_tone("neutral", self._tokens)

        mode = str(snapshot.get("mode") or "presentation").lower()
        lock_ip = bool(snapshot.get("lock_ip", True))
        multi_pres = mode == "presentation" and not lock_ip
        if multi_pres:
            self.mode_note_badge.setText("Live Moderation Active")
            self.mode_note_badge.apply_tone("ok", self._tokens)
        elif mode == "presentation":
            self.mode_note_badge.setText("Single-Client Preview")
            self.mode_note_badge.apply_tone("neutral", self._tokens)
        else:
            self.mode_note_badge.setText(f"{mode.title()} Mode")
            self.mode_note_badge.apply_tone("neutral", self._tokens)

        slide = max(1, int(pres.get("current_slide") or 1))
        total = int(pres.get("total_slides") or 0)
        self._live_slide = slide
        if total > 0:
            self._total_slides = total
        deck_obj = as_dict(pres.get("deck"))
        raw_deck_name = str(deck_obj.get("title") or pres.get("deck_name") or "").strip()
        in_live_slideshow = phase == "presenting" or bool(pres.get("in_slideshow"))
        if not in_live_slideshow:
            if phase == "deck_open":
                self.deck_lbl.setText(f"{raw_deck_name or 'Presentation'} · Deck Open (start slideshow)")
                self.live_empty_card.title_lbl.setText("Deck open — not presenting")
                self.live_empty_card.sub_lbl.setText(
                    "Start fullscreen slideshow (F5) in your presentation app to show the live preview and enable slide controls."
                )
            else:
                self.deck_lbl.setText("No presentation open")
                self.live_empty_card.title_lbl.setText("No presentation open")
                self.live_empty_card.sub_lbl.setText(
                    "Open PowerPoint, LibreOffice Impress, Keynote, or a PDF slideshow to view the live preview and moderate client drawings."
                )
            self.preview_canvas.setVisible(False)
            self.live_empty_card.setVisible(True)
            self._refresh_moderation_rows([], snapshot, multi_pres=multi_pres)
            return

        self.live_empty_card.setVisible(False)
        self.preview_canvas.setVisible(True)
        deck_name = raw_deck_name or "Active Presentation"
        self.deck_lbl.setText(f"{deck_name} · Slide {slide}/{total or '?'}")

        data = self._get_backend().slide_review_data(slide)
        strokes = list(data.get("strokes") or [])
        title = str(data.get("title") or "")
        thumb = data.get("thumbnail")
        thumb_bytes = bytes(thumb) if isinstance(thumb, (bytes, bytearray)) else None
        draw_word = "drawing" if len(strokes) == 1 else "drawings"
        self.preview_canvas.set_player_mode("live")
        self.preview_canvas.set_content(
            slide_num=slide,
            title=title,
            thumbnail=thumb_bytes,
            strokes=strokes,
            is_idle_gap=False,
            subtitle=f"Live Preview  ·  {len(strokes)} {draw_word}",
            total_slides=total,
        )
        self._refresh_moderation_rows(strokes, snapshot, multi_pres=multi_pres)
