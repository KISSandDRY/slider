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
    ElidedLabel,
    PillBadge,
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
    """Theater 16:9 slide viewport with ink compositing, YouTube-style top-left title & click-to-play."""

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
        self._pulse_playing = False
        self._strokes: list[dict[str, Any]] = []
        self._slide_num = 1
        self._total_slides = 0
        self._slide_title = ""
        self._subtitle = ""
        self._is_idle_gap = False
        self.setMinimumHeight(230)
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
            self._fade_t = 1.0
            self._pulse_t = 0.0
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
        pad_top = 60.0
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

    def _draw_top_left_title_overlay(
        self, painter: QtGui.QPainter, bounds: QtCore.QRectF, stroke_reserve: float
    ) -> None:
        """Render YouTube-style top-left slide title & pacing subtitle over a soft top scrim."""
        if self._is_idle_gap:
            heading = "Not Presenting"
            sub = "Slideshow paused or inactive at this point"
        else:
            tot_part = f"/{self._total_slides}" if self._total_slides > 0 else ""
            slide_tag = f"Slide {self._slide_num}{tot_part}"
            heading = f"{slide_tag}  ·  {self._slide_title}" if self._slide_title else slide_tag
            sub = self._subtitle

        scrim_h = 68.0 if sub else 46.0
        scrim_rect = QtCore.QRectF(bounds.left(), bounds.top(), bounds.width(), scrim_h)
        grad = QtGui.QLinearGradient(0.0, scrim_rect.top(), 0.0, scrim_rect.bottom())
        top_alpha = round(185 + 38 * self._hover_t)
        mid_alpha = round(98 + 28 * self._hover_t)
        grad.setColorAt(0.0, QtGui.QColor(8, 10, 15, top_alpha))
        grad.setColorAt(0.62, QtGui.QColor(8, 10, 15, mid_alpha))
        grad.setColorAt(1.0, QtGui.QColor(8, 10, 15, 0))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(grad)
        painter.drawRect(scrim_rect)

        max_text_w = max(80.0, bounds.width() - 28.0 - stroke_reserve)
        title_font = QtGui.QFont(self.font())
        title_font.setPixelSize(16)
        title_font.setWeight(QtGui.QFont.Weight.DemiBold)
        fm_title = QtGui.QFontMetrics(title_font)
        elided_title = fm_title.elidedText(
            heading, QtCore.Qt.TextElideMode.ElideRight, round(max_text_w)
        )
        painter.setFont(title_font)
        painter.setPen(QtGui.QColor(248, 250, 252, round(240 + 15 * self._hover_t)))
        painter.drawText(
            QtCore.QRectF(bounds.left() + 14.0, bounds.top() + 9.0, max_text_w, 24.0),
            int(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter),
            elided_title,
        )

        if sub:
            sub_font = QtGui.QFont(self.font())
            sub_font.setPixelSize(13)
            fm_sub = QtGui.QFontMetrics(sub_font)
            elided_sub = fm_sub.elidedText(sub, QtCore.Qt.TextElideMode.ElideRight, round(max_text_w))
            painter.setFont(sub_font)
            painter.setPen(QtGui.QColor(203, 213, 225, round(205 + 40 * self._hover_t)))
            painter.drawText(
                QtCore.QRectF(bounds.left() + 14.0, bounds.top() + 34.0, max_text_w, 19.0),
                int(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter),
                elided_sub,
            )

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)

        full_rect = QtCore.QRectF(self.rect())
        # Cinema dark letterbox backdrop seamlessly blended into the Theater Player Frame
        cinema_bg = QtGui.QColor("#07090d" if self._tokens.is_dark else "#0f172a")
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
            painter.fillRect(stage, QtGui.QColor("#1e293b"))
            painter.setPen(QtGui.QColor("#94a3b8"))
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
            painter.fillRect(stage, QtGui.QColor("#111622"))
            painter.setPen(QtGui.QColor("#94a3b8"))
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

        painter.restore()

        stroke_reserve = 0.0
        drawing_tag = f"{len(self._strokes)} drawing{'s' if len(self._strokes) != 1 else ''}"
        if self._strokes and not self._is_idle_gap:
            pill_font = QtGui.QFont(self.font())
            pill_font.setPixelSize(12)
            pill_font.setWeight(QtGui.QFont.Weight.DemiBold)
            fm = QtGui.QFontMetrics(pill_font)
            tw = float(fm.horizontalAdvance(drawing_tag) + 20)
            stroke_reserve = tw + 16.0

        # YouTube-style top-left slide title + metadata scrim across full cinema viewport top
        self._draw_top_left_title_overlay(painter, full_rect, stroke_reserve)

        if self._strokes and not self._is_idle_gap:
            pill_font = QtGui.QFont(self.font())
            pill_font.setPixelSize(12)
            pill_font.setWeight(QtGui.QFont.Weight.DemiBold)
            painter.setFont(pill_font)
            fm = QtGui.QFontMetrics(pill_font)
            tw = float(fm.horizontalAdvance(drawing_tag) + 20)
            pill = QtCore.QRectF(full_rect.right() - tw - 12.0, full_rect.top() + 12.0, tw, 24.0)
            painter.setPen(QtGui.QPen(parse_qcolor(self._tokens.accent_border, QtGui), 1.0))
            painter.setBrush(QtGui.QColor(15, 23, 42, 210))
            painter.drawRoundedRect(pill, 12.0, 12.0)
            painter.setPen(parse_qcolor(self._tokens.accent_text, QtGui))
            painter.drawText(pill, int(QtCore.Qt.AlignmentFlag.AlignCenter), drawing_tag)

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
    """Video-player timeline with pacing sparkline, slide+red overtime hatch & chapter hover lift."""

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
        self._dragging = False
        self._hover_x: float | None = None
        self._hover_alpha = 0.0
        self._thumb_scale = 0.0

        self.setMinimumHeight(98)
        self.setMouseTracking(True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)

        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverAlpha", self)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._thumb_anim = QtCore.QPropertyAnimation(self, b"thumbScale", self)
        self._thumb_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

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

    def refresh_motion(self) -> None:
        if self._motion.is_reduced:
            self._hover_anim.stop()
            self._thumb_anim.stop()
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
        self._playhead_s = max(0.0, min(self._total_s, float(playhead_s)))
        self.update()

    def set_playhead(self, seconds: float) -> None:
        clamped = max(0.0, min(self._total_s, float(seconds)))
        if abs(clamped - self._playhead_s) > 1e-4:
            self._playhead_s = clamped
            self.update()

    def _scale_seconds(self) -> float:
        base = self._total_s
        if self._target_s is not None:
            base = max(base, self._target_s)
        return max(1.0, base)

    def _track_rect(self) -> QtCore.QRectF:
        pad_x = 12.0
        w = max(40.0, float(self.width()) - pad_x * 2)
        return QtCore.QRectF(pad_x, 58.0, w, 16.0)

    def _spark_rect(self) -> QtCore.QRectF:
        tr = self._track_rect()
        return QtCore.QRectF(tr.left(), 24.0, tr.width(), 30.0)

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
        if not self._dragging:
            self._animate_hover_state(False)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and self._total_s > 0.0:
            self._dragging = True
            self._hover_x = float(event.position().x())
            t_sec = self._x_to_seconds(self._hover_x)
            self._playhead_s = t_sec
            self.scrubbed.emit(t_sec)
            self.update()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        self._hover_x = float(event.position().x())
        if self._dragging and self._total_s > 0.0:
            t_sec = self._x_to_seconds(self._hover_x)
            self._playhead_s = t_sec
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
        hair = QtGui.QColor(248, 250, 252, 115)
        p.setPen(QtGui.QPen(hair, 1.0, QtCore.Qt.PenStyle.DashLine))
        p.drawLine(QtCore.QPointF(hx, 23.0), QtCore.QPointF(hx, tr.bottom() + 2.0))

        tip_font = QtGui.QFont(self.font())
        tip_font.setPixelSize(11)
        tip_font.setWeight(QtGui.QFont.Weight.DemiBold)
        p.setFont(tip_font)
        fm = QtGui.QFontMetrics(tip_font)
        tw = fm.horizontalAdvance(tip) + 18.0
        th = 21.0
        tx = max(tr.left(), min(tr.right() - tw, hx - tw / 2.0))
        ty = 1.0
        pill = QtCore.QRectF(tx, ty, tw, th)
        bd_col = QtGui.QColor("#ef4444") if is_over else parse_qcolor(self._tokens.border_strong, QtGui)
        p.setPen(QtGui.QPen(bd_col, 1.0))
        p.setBrush(QtGui.QColor("#111622"))
        p.drawRoundedRect(pill, 6.0, 6.0)
        p.setPen(QtGui.QColor("#fca5a5" if is_over else "#f1f5f9"))
        p.drawText(pill, int(QtCore.Qt.AlignmentFlag.AlignCenter), tip)
        p.restore()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        tr = self._track_rect()
        spark = self._spark_rect()
        scale_s = self._scale_seconds()
        play_x = tr.left() + (min(self._playhead_s, scale_s) / scale_s) * tr.width()

        # Subtle dark groove inside integrated player dock
        track_clip = QtGui.QPainterPath()
        track_clip.addRoundedRect(tr, 8.0, 8.0)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor("#161b26"))
        p.drawPath(track_clip)

        if not self._segments or self._total_s <= 0.0:
            p.setPen(QtGui.QColor("#94a3b8"))
            f = QtGui.QFont(self.font())
            f.setPixelSize(11)
            p.setFont(f)
            p.drawText(
                QtCore.QRectF(tr.left(), 26.0, tr.width(), 52.0),
                int(QtCore.Qt.AlignmentFlag.AlignCenter),
                "Start Rehearsal from Web Admin Console on your client device to record the interactive pacing timeline.",
            )
            p.end()
            return

        # 1. Integrated pacing sparkline
        self._draw_pacing_sparkline(p, spark, scale_s, play_x)

        # 2. Multi-colored segmented track (watched left = vivid, unwatched right = dimmed)
        #    Overtime preserves slide color AND layers crisp diagonal red hatch + top red rail.
        hovered_seg = (
            self.segment_at(self._x_to_seconds(self._hover_x)) if self._hover_x is not None else None
        )
        lift_px = 2.5 * self._hover_alpha
        for seg in self._segments:
            is_hov = hovered_seg is seg and self._hover_alpha > 0.05
            seg_rect_top = tr.top() - (lift_px if is_hov else 0.0)
            seg_rect_h = tr.height() + (lift_px if is_hov else 0.0)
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
            # Crisp 1.5px chapter divider between segments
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
            t_col = QtGui.QColor("#f87171" if self._total_s > self._target_s else "#fbbf24")
            p.setPen(QtGui.QPen(t_col, 1.5, QtCore.Qt.PenStyle.DashLine))
            p.drawLine(QtCore.QPointF(tx, 23.0), QtCore.QPointF(tx, tr.bottom() + 2.0))
            tf = QtGui.QFont(self.font())
            tf.setPixelSize(10)
            tf.setWeight(QtGui.QFont.Weight.DemiBold)
            p.setFont(tf)
            t_lbl = f"Target {_fmt_mmss(self._target_s)}"
            fm = QtGui.QFontMetrics(tf)
            tw = fm.horizontalAdvance(t_lbl) + 8.0
            lx = max(tr.left(), min(tr.right() - tw, tx - tw / 2.0))
            p.setPen(t_col)
            p.drawText(
                QtCore.QRectF(lx, tr.bottom() + 2.0, tw, 15.0),
                int(QtCore.Qt.AlignmentFlag.AlignCenter),
                t_lbl,
            )

        # 4. Playhead scrubber line + animated YouTube-style thumb
        ph_col = QtGui.QColor("#ffffff")
        p.setPen(QtGui.QPen(ph_col, 2.0))
        p.drawLine(QtCore.QPointF(play_x, 24.0), QtCore.QPointF(play_x, tr.bottom() + 1.0))
        thumb_r = 5.5 + 2.8 * self._thumb_scale
        halo = parse_qcolor(self._tokens.accent_hover, QtGui)
        halo.setAlpha(round(80 + 95 * self._thumb_scale))
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(halo)
        p.drawEllipse(QtCore.QPointF(play_x, tr.center().y()), thumb_r + 3.0, thumb_r + 3.0)
        p.setBrush(ph_col)
        p.setPen(QtGui.QPen(parse_qcolor(self._tokens.accent, QtGui), 2.0))
        p.drawEllipse(QtCore.QPointF(play_x, tr.center().y()), thumb_r, thumb_r)

        # 5. Ruler start/end ticks
        rf = QtGui.QFont(self.font())
        rf.setPixelSize(10)
        p.setFont(rf)
        p.setPen(QtGui.QColor("#94a3b8"))
        p.drawText(
            QtCore.QRectF(tr.left(), tr.bottom() + 2.0, 60.0, 15.0),
            int(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter),
            "00:00",
        )
        p.drawText(
            QtCore.QRectF(tr.right() - 70.0, tr.bottom() + 2.0, 70.0, 15.0),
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

        self._play_timer = QtCore.QTimer(self)
        self._play_timer.setInterval(33)
        self._play_timer.timeout.connect(self._on_playback_tick)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)
        self._build_ui()

    def _build_ui(self) -> None:
        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        body = QtWidgets.QWidget()
        scroll.setWidget(body)
        root = QtWidgets.QVBoxLayout(body)
        root.setContentsMargins(0, 4, 0, 10)
        root.setSpacing(10)

        # 1. Separate Animated Collapsible Live Host Monitor (auto-opens during Presenting)
        self.live_monitor = _AnimatedLiveMonitorBar(self._tokens, self._motion, body)
        self.phase_badge = self.live_monitor.phase_badge
        self.diff_badge = self.live_monitor.diff_badge
        self.deck_lbl = self.live_monitor.deck_lbl
        self.window_lbl = self.live_monitor.window_lbl
        root.addWidget(self.live_monitor)

        # 2. Integrated Cinema Video-Player Container (Preview + Timeline + Transport Dock)
        self._player_card = QtWidgets.QFrame(body)
        self._player_card.setObjectName("StagePlayerCard")
        self._apply_player_chrome_style()
        p_lay = QtWidgets.QVBoxLayout(self._player_card)
        p_lay.setContentsMargins(0, 0, 0, 0)
        p_lay.setSpacing(0)

        self.preview_canvas = SlideInkPreviewCanvas(self._tokens, self._motion, self._player_card)
        self.preview_canvas.clicked.connect(self._toggle_playback)
        p_lay.addWidget(self.preview_canvas, 1)

        # Integrated dark player control dock fused right beneath the preview canvas
        self._player_dock = QtWidgets.QFrame(self._player_card)
        self._player_dock.setObjectName("StagePlayerDock")
        dock_lay = QtWidgets.QVBoxLayout(self._player_dock)
        dock_lay.setContentsMargins(10, 4, 10, 10)
        dock_lay.setSpacing(6)

        self.timeline_track = RehearsalTimelineTrack(self._tokens, self._motion, self._player_dock)
        self.timeline_track.scrubbed.connect(self._on_timeline_scrubbed)
        dock_lay.addWidget(self.timeline_track)

        # Integrated transport row: Play/Pause, Prev/Next, Speed, Timecode, Slide, Summary Pills, Follow Live
        transport = QtWidgets.QHBoxLayout()
        transport.setContentsMargins(6, 0, 6, 0)
        transport.setSpacing(6)

        self.play_btn = QtWidgets.QPushButton("Play", self._player_dock)
        self.play_btn.setObjectName("PrimaryBtn")
        self.play_btn.setFixedHeight(32)
        self.play_btn.setIcon(get_icon("play", color=self._tokens.text_on_accent))
        self.play_btn.setToolTip("Play or pause timeline replay (Space)")
        self.play_btn.clicked.connect(self._toggle_playback)

        self.prev_review_btn = QtWidgets.QPushButton("", self._player_dock)
        self.prev_review_btn.setObjectName("ChipBtn")
        self.prev_review_btn.setFixedSize(34, 32)
        self.prev_review_btn.setIcon(get_icon("prev", color="#e2e8f0"))
        self.prev_review_btn.setToolTip("Previous slide (Left Arrow)")
        self.prev_review_btn.clicked.connect(lambda: self._step_review_slide(-1))

        self.next_review_btn = QtWidgets.QPushButton("", self._player_dock)
        self.next_review_btn.setObjectName("ChipBtn")
        self.next_review_btn.setFixedSize(34, 32)
        self.next_review_btn.setIcon(get_icon("next", color="#e2e8f0"))
        self.next_review_btn.setToolTip("Next slide (Right Arrow)")
        self.next_review_btn.clicked.connect(lambda: self._step_review_slide(1))

        self.speed_btn = QtWidgets.QPushButton("1x", self._player_dock)
        self.speed_btn.setObjectName("ChipBtn")
        self.speed_btn.setFixedHeight(32)
        self.speed_btn.setFixedWidth(44)
        self.speed_btn.setToolTip("Cycle replay speed (1x / 2x / 4x)")
        self.speed_btn.clicked.connect(self._cycle_speed)

        self.timecode_lbl = QtWidgets.QLabel("00:00 / 00:00", self._player_dock)
        self.timecode_lbl.setObjectName("MonoLabel")
        self.timecode_lbl.setStyleSheet("color: #e2e8f0;")

        self.scrubber_lbl = QtWidgets.QLabel("Slide 1 / ?", self._player_dock)
        self.scrubber_lbl.setVisible(False)

        self.visited_badge = PillBadge(
            "0 visited", self._tokens, tone="neutral", parent=self._player_dock
        )
        self.annotated_badge = PillBadge(
            "0 annotated", self._tokens, tone="info", parent=self._player_dock
        )
        self.pace_badge = PillBadge("No Target", self._tokens, tone="neutral", parent=self._player_dock)

        self.follow_live_btn = TogglePillButton("Follow Live", self._player_dock)
        self.follow_live_btn.setChecked(True)
        self.follow_live_btn.setFixedHeight(32)
        self.follow_live_btn.setToolTip("Keep playhead synced to the presenter's live slide")
        self.follow_live_btn.toggled.connect(self._on_follow_live_toggled)

        transport.addWidget(self.play_btn)
        transport.addWidget(self.prev_review_btn)
        transport.addWidget(self.next_review_btn)
        transport.addWidget(self.speed_btn)
        transport.addSpacing(4)
        transport.addWidget(self.timecode_lbl)
        transport.addStretch(1)
        transport.addWidget(self.visited_badge)
        transport.addWidget(self.annotated_badge)
        transport.addWidget(self.pace_badge)
        transport.addSpacing(4)
        transport.addWidget(self.follow_live_btn)
        dock_lay.addLayout(transport)

        p_lay.addWidget(self._player_dock)

        # Kept hidden as semantic data holder (displayed live inside preview's top-left YouTube overlay)
        self.slide_activity_lbl = ElidedLabel(
            "Slide 1 · Time 00:00 · Visits: 0 · 0 stroke(s)", parent=self._player_card
        )
        self.slide_activity_lbl.setVisible(False)

        self.toggles_card = self._player_card
        root.addWidget(self._player_card, 1)

    def _apply_player_chrome_style(self) -> None:
        tk = self._tokens
        bw = tk.border_width
        self._player_card.setStyleSheet(
            f"QFrame#StagePlayerCard {{"
            f" background: {'#07090d' if tk.is_dark else '#0f172a'};"
            f" border: {bw}px solid {tk.border_strong};"
            f" border-radius: 13px;"
            f"}}"
            f"QFrame#StagePlayerDock {{"
            f" background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 rgba(12,16,24,230), stop:1 #0b0e15);"
            f" border-top: 1px solid rgba(255,255,255,0.08);"
            f" border-bottom-left-radius: 12px;"
            f" border-bottom-right-radius: 12px;"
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
        self.visited_badge.setVisible(not compact)
        self.annotated_badge.setVisible(not compact)

    def refresh_motion(self) -> None:
        self.live_monitor.refresh_motion()
        self.preview_canvas.refresh_motion()
        self.timeline_track.refresh_motion()

    def _sync_play_btn(self) -> None:
        if self._playing:
            self.play_btn.setText("Pause")
            self.play_btn.setObjectName("WarnBtn")
            self.play_btn.setIcon(get_icon("pause", color=self._tokens.warn_text))
        else:
            self.play_btn.setText("Play")
            self.play_btn.setObjectName("PrimaryBtn")
            self.play_btn.setIcon(get_icon("play", color=self._tokens.text_on_accent))
        self.play_btn.style().unpolish(self.play_btn)
        self.play_btn.style().polish(self.play_btn)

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
                self.timeline_track.set_playhead(self._playhead_s)
                break
        self.timecode_lbl.setText(f"{_fmt_mmss(self._playhead_s)} / {_fmt_mmss(self._timeline_total_s)}")
        self._refresh_review_canvas(self._last_snapshot)

    def _on_follow_live_toggled(self, checked: bool) -> None:
        self._follow_live = bool(checked)
        if self._follow_live:
            self._set_playing(False)
            self._review_slide = self._live_slide
            self._review_idle = False
            self._playhead_s = self._timeline_total_s
            self.timeline_track.set_playhead(self._playhead_s)
            self.timecode_lbl.setText(
                f"{_fmt_mmss(self._playhead_s)} / {_fmt_mmss(self._timeline_total_s)}"
            )
        self._refresh_review_canvas(self._last_snapshot)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.live_monitor.set_theme(tokens)
        self._apply_player_chrome_style()
        for badge in (self.visited_badge, self.annotated_badge, self.pace_badge):
            badge.set_theme(tokens)
        self.preview_canvas.set_theme(tokens)
        self.timeline_track.set_theme(tokens)
        self._sync_play_btn()

    def _refresh_review_canvas(self, snapshot: dict[str, Any]) -> None:
        data = self._get_backend().slide_review_data(self._review_slide)
        slide_num = int(data.get("slide") or self._review_slide)
        total = int(data.get("total_slides") or self._total_slides or 0)
        strokes = list(data.get("strokes") or [])
        title = str(data.get("title") or "")
        thumb = data.get("thumbnail")
        thumb_bytes = thumb if isinstance(thumb, (bytes, bytearray)) else None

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
        mode_tag = "Live" if (self._follow_live and slide_num == self._live_slide) else "Review"
        draw_word = "drawing" if len(strokes) == 1 else "drawings"
        subtitle = (
            "Not presenting during this interval"
            if self._review_idle
            else f"{mode_tag}  ·  Time {_fmt_mmss(sec)}  ·  Visits: {visits}  ·  {len(strokes)} {draw_word}{drawer_note}"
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
            win_text = f"Active window: {win_title}" + (f" ({app_name})" if app_name else "")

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
            deck_text = f"Deck: {deck_name} · Live Slide {slide}/{total or '?'}"
            self.live_monitor.sync_live_phase(phase, deck_text, win_text)

            diff_changed = pres.get("changed_slides") or []
            if diff_changed:
                self.diff_badge.setText(f"Reloaded: {len(diff_changed)} slide(s)")
                self.diff_badge.apply_tone("info", self._tokens)
                self.diff_badge.setVisible(True)
            else:
                self.diff_badge.setVisible(False)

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
            self.play_btn.setEnabled(tl_total > 0.05)

            self._refresh_review_canvas(snapshot)
        finally:
            self._syncing = False
