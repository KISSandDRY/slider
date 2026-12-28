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
    CardFrame,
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


class SlideInkPreviewCanvas(QtWidgets.QFrame):
    """Read-only 16:9 slide viewport compositing variable-pressure ink with subtle crossfade."""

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
        self._strokes: list[dict[str, Any]] = []
        self._slide_num = 1
        self._slide_title = ""
        self._is_idle_gap = False
        self.setObjectName("SubCard")
        self.setMinimumHeight(205)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding
        )

        self._fade_anim = QtCore.QPropertyAnimation(self, b"fadeProgress", self)
        self._fade_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

    def _get_fade(self) -> float:
        return self._fade_t

    def _set_fade(self, val: float) -> None:
        self._fade_t = max(0.0, min(1.0, float(val)))
        if self._fade_t >= 0.999:
            self._prev_pixmap = None
        self.update()

    fadeProgress = QtCore.Property(float, _get_fade, _set_fade)

    def refresh_motion(self) -> None:
        if self._motion.is_reduced:
            self._fade_anim.stop()
            self._fade_t = 1.0
            self._prev_pixmap = None
            self.update()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_content(
        self,
        *,
        slide_num: int,
        title: str,
        thumbnail: bytes | None,
        strokes: list[dict[str, Any]],
        is_idle_gap: bool = False,
    ) -> None:
        slide_changed = int(slide_num) != self._slide_num or bool(is_idle_gap) != self._is_idle_gap
        old_pix = self._pixmap
        self._slide_num = max(1, int(slide_num))
        self._slide_title = title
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
        pad = 12.0
        avail = QtCore.QRectF(
            pad, pad, max(40.0, self.width() - pad * 2), max(40.0, self.height() - pad * 2)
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

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)

        stage = self._compute_stage_rect()
        clip = QtGui.QPainterPath()
        clip.addRoundedRect(stage, 8.0, 8.0)
        painter.save()
        painter.setClipPath(clip)

        if self._is_idle_gap:
            bg = QtGui.QColor("#1e293b" if self._tokens.is_dark else "#e2e8f0")
            painter.fillRect(stage, bg)
            painter.setPen(QtGui.QColor(self._tokens.muted))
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
            bg = QtGui.QColor(self._tokens.surface_well)
            painter.fillRect(stage, bg)
            painter.setPen(QtGui.QColor(self._tokens.muted))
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

        bd = QtGui.QColor(self._tokens.border_strong)
        painter.setPen(QtGui.QPen(bd, 1.0))
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(stage, 8.0, 8.0)

        if self._strokes and not self._is_idle_gap:
            tag = f"{len(self._strokes)} stroke{'s' if len(self._strokes) != 1 else ''}"
            fm = QtGui.QFontMetrics(self.font())
            tw = fm.horizontalAdvance(tag) + 18
            pill = QtCore.QRectF(stage.right() - tw - 8, stage.top() + 8, float(tw), 22.0)
            pill_bg = QtGui.QColor(self._tokens.bg)
            pill_bg.setAlpha(205)
            painter.setPen(QtGui.QPen(QtGui.QColor(self._tokens.accent_border), 1.0))
            painter.setBrush(pill_bg)
            painter.drawRoundedRect(pill, 11.0, 11.0)
            painter.setPen(QtGui.QColor(self._tokens.accent_text))
            painter.drawText(pill, int(QtCore.Qt.AlignmentFlag.AlignCenter), tag)

        painter.end()


class RehearsalTimelineTrack(QtWidgets.QWidget):
    """Video-player-style segmented timeline with pacing sparkline, overtime tint & hover tooltip."""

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

        self.setMinimumHeight(112)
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
        pad_x = 14.0
        w = max(40.0, float(self.width()) - pad_x * 2)
        return QtCore.QRectF(pad_x, 68.0, w, 18.0)

    def _spark_rect(self) -> QtCore.QRectF:
        tr = self._track_rect()
        return QtCore.QRectF(tr.left(), 28.0, tr.width(), 34.0)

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

    def _color_for_segment(self, seg: dict[str, Any], *, overtime: bool) -> QtGui.QColor:
        if overtime:
            return QtGui.QColor("#ef4444" if self._tokens.is_dark else "#dc2626")
        if str(seg.get("kind") or "slide") == "idle" or seg.get("slide") is None:
            return QtGui.QColor("#334155" if self._tokens.is_dark else "#94a3b8")
        slide_num = max(1, int(seg.get("slide") or 1))
        return QtGui.QColor(_SLIDE_PALETTE[(slide_num - 1) % len(_SLIDE_PALETTE)])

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

        accent = parse_qcolor(self._tokens.accent, QtGui)
        # Left of playhead = active vivid spline; right = dimmed spline
        for is_left, alpha_mul in ((True, 1.0), (False, 0.34)):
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
            c_top.setAlpha(round(56 * alpha_mul))
            c_bot = QtGui.QColor(accent)
            c_bot.setAlpha(4)
            grad.setColorAt(0.0, c_top)
            grad.setColorAt(1.0, c_bot)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawPath(area)

            line_col = QtGui.QColor(accent)
            line_col.setAlpha(round(220 * alpha_mul))
            pen = QtGui.QPen(line_col, 1.8)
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
            head = f"Slide {s_num}" + (f" · {s_title[:22]}" if s_title else "")
        tip = f"{head}  ·  {_fmt_mmss(hover_s)}  ({dur_txt})" + ("  ·  OVERTIME" if is_over else "")

        p.save()
        p.setOpacity(self._hover_alpha)
        # Subtle vertical hover hairline
        hair = parse_qcolor(self._tokens.text, QtGui)
        hair.setAlpha(110)
        p.setPen(QtGui.QPen(hair, 1.0, QtCore.Qt.PenStyle.DashLine))
        p.drawLine(QtCore.QPointF(hx, 26.0), QtCore.QPointF(hx, tr.bottom() + 2.0))

        tip_font = QtGui.QFont(self.font())
        tip_font.setPixelSize(11)
        tip_font.setWeight(QtGui.QFont.Weight.DemiBold)
        p.setFont(tip_font)
        fm = QtGui.QFontMetrics(tip_font)
        tw = fm.horizontalAdvance(tip) + 18.0
        th = 22.0
        tx = max(tr.left(), min(tr.right() - tw, hx - tw / 2.0))
        ty = 2.0
        pill = QtCore.QRectF(tx, ty, tw, th)
        bd_col = QtGui.QColor("#ef4444") if is_over else parse_qcolor(self._tokens.border_strong, QtGui)
        p.setPen(QtGui.QPen(bd_col, 1.0))
        p.setBrush(parse_qcolor(self._tokens.surface, QtGui))
        p.drawRoundedRect(pill, 6.0, 6.0)
        p.setPen(
            QtGui.QColor("#fca5a5" if self._tokens.is_dark else "#b91c1c")
            if is_over
            else parse_qcolor(self._tokens.text, QtGui)
        )
        p.drawText(pill, int(QtCore.Qt.AlignmentFlag.AlignCenter), tip)
        p.restore()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        tr = self._track_rect()
        spark = self._spark_rect()
        scale_s = self._scale_seconds()
        play_x = tr.left() + (min(self._playhead_s, scale_s) / scale_s) * tr.width()

        # Subtle background well behind sparkline + track
        well = QtCore.QRectF(tr.left() - 6.0, 24.0, tr.width() + 12.0, 68.0)
        well_bg = parse_qcolor(self._tokens.bg, QtGui)
        well_bg.setAlpha(155 if self._tokens.is_dark else 210)
        p.setPen(QtGui.QPen(parse_qcolor(self._tokens.border, QtGui), 1.0))
        p.setBrush(well_bg)
        p.drawRoundedRect(well, 10.0, 10.0)

        # Base empty track groove
        track_clip = QtGui.QPainterPath()
        track_clip.addRoundedRect(tr, 9.0, 9.0)
        groove = parse_qcolor(self._tokens.surface_well, QtGui)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(groove)
        p.drawPath(track_clip)

        if not self._segments or self._total_s <= 0.0:
            p.setPen(parse_qcolor(self._tokens.muted, QtGui))
            f = QtGui.QFont(self.font())
            f.setPixelSize(11)
            p.setFont(f)
            p.drawText(
                QtCore.QRectF(tr.left(), 30.0, tr.width(), 56.0),
                int(QtCore.Qt.AlignmentFlag.AlignCenter),
                "Start Rehearsal from Web Admin Console on your client device to record the interactive pacing timeline.",
            )
            p.end()
            return

        # 1. Integrated smooth pacing sparkline inside timeline well
        self._draw_pacing_sparkline(p, spark, scale_s, play_x)

        # 2. Multi-colored segmented track (watched left = vivid, unwatched right = dimmed)
        hovered_seg = (
            self.segment_at(self._x_to_seconds(self._hover_x)) if self._hover_x is not None else None
        )
        p.save()
        p.setClipPath(track_clip)
        for seg in self._segments:
            is_hov = hovered_seg is seg and self._hover_alpha > 0.05
            for s0, s1, is_over in self._split_overtime_slices(seg):
                x0 = tr.left() + (s0 / scale_s) * tr.width()
                x1 = tr.left() + (s1 / scale_s) * tr.width()
                if x1 - x0 < 0.8:
                    continue
                base_col = self._color_for_segment(seg, overtime=is_over)
                if is_hov:
                    base_col = base_col.lighter(115)
                # Split slice cleanly at playhead: left = 100% vivid, right = 34% dimmed
                if x1 <= play_x:
                    p.fillRect(QtCore.QRectF(x0, tr.top(), x1 - x0, tr.height()), base_col)
                elif x0 >= play_x:
                    dim = QtGui.QColor(base_col)
                    dim.setAlpha(88)
                    p.fillRect(QtCore.QRectF(x0, tr.top(), x1 - x0, tr.height()), dim)
                else:
                    p.fillRect(QtCore.QRectF(x0, tr.top(), play_x - x0, tr.height()), base_col)
                    dim = QtGui.QColor(base_col)
                    dim.setAlpha(88)
                    p.fillRect(QtCore.QRectF(play_x, tr.top(), x1 - play_x, tr.height()), dim)
            # Crisp 1px divider between segments
            seg_end_x = tr.left() + (float(seg.get("end_s") or 0.0) / scale_s) * tr.width()
            if tr.left() + 2 < seg_end_x < tr.right() - 2:
                div = parse_qcolor(self._tokens.bg, QtGui)
                div.setAlpha(185)
                p.setPen(QtGui.QPen(div, 1.2))
                p.drawLine(QtCore.QPointF(seg_end_x, tr.top()), QtCore.QPointF(seg_end_x, tr.bottom()))
        p.restore()

        # 3. Target duration vertical marker & subtle label
        if self._target_s is not None and self._target_s > 0.0:
            tx = tr.left() + min(1.0, self._target_s / scale_s) * tr.width()
            t_col = QtGui.QColor("#ef4444" if self._total_s > self._target_s else self._tokens.warn)
            p.setPen(QtGui.QPen(t_col, 1.5, QtCore.Qt.PenStyle.DashLine))
            p.drawLine(QtCore.QPointF(tx, 26.0), QtCore.QPointF(tx, tr.bottom() + 2.0))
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

        # 4. Playhead scrubber line + animated thumb
        ph_col = QtGui.QColor("#ffffff" if self._tokens.is_dark else "#0f172a")
        p.setPen(QtGui.QPen(ph_col, 2.0))
        p.drawLine(QtCore.QPointF(play_x, 26.0), QtCore.QPointF(play_x, tr.bottom() + 1.0))
        thumb_r = 6.0 + 2.5 * self._thumb_scale
        halo = parse_qcolor(self._tokens.accent, QtGui)
        halo.setAlpha(round(85 + 75 * self._thumb_scale))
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
        p.setPen(parse_qcolor(self._tokens.muted, QtGui))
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
    """Unified Video-Player-Style Stage Preview, Ink Review & Rehearsal Pacing Timeline."""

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
        root.setContentsMargins(0, 6, 0, 12)
        root.setSpacing(12)

        self._player_card = CardFrame(
            "Stage Preview & Pacing Timeline",
            "Inspect live slides, composited ink drawings, and scrub or replay your recorded pacing timeline.",
        )

        # Compact header strip: phase, deck diff, and 3 compact pacing/activity pills (no Q&A tile)
        meta_strip = QtWidgets.QHBoxLayout()
        meta_strip.setSpacing(8)
        self.phase_badge = PillBadge("Idle", self._tokens, tone="neutral", parent=self._player_card)
        self.diff_badge = PillBadge(
            "No Deck Reload", self._tokens, tone="neutral", parent=self._player_card
        )
        self.diff_badge.setVisible(False)
        self.visited_badge = PillBadge(
            "0 visited", self._tokens, tone="neutral", parent=self._player_card
        )
        self.annotated_badge = PillBadge(
            "0 annotated", self._tokens, tone="info", parent=self._player_card
        )
        self.pace_badge = PillBadge("No Target", self._tokens, tone="neutral", parent=self._player_card)
        meta_strip.addWidget(self.phase_badge)
        meta_strip.addWidget(self.diff_badge)
        meta_strip.addStretch(1)
        meta_strip.addWidget(self.visited_badge)
        meta_strip.addWidget(self.annotated_badge)
        meta_strip.addWidget(self.pace_badge)
        self._player_card.body_layout.addLayout(meta_strip)

        info_row = QtWidgets.QHBoxLayout()
        info_row.setSpacing(12)
        self.deck_lbl = ElidedLabel("Deck: auto-discovery active", parent=self._player_card)
        self.deck_lbl.setObjectName("MutedLabel")
        self.window_lbl = ElidedLabel("Active window: none detected", parent=self._player_card)
        self.window_lbl.setObjectName("MutedLabel")
        info_row.addWidget(self.deck_lbl, 1)
        info_row.addWidget(self.window_lbl, 1)
        self._player_card.body_layout.addLayout(info_row)

        # Large theater slide + ink preview viewport
        self.preview_canvas = SlideInkPreviewCanvas(self._tokens, self._motion, self._player_card)
        self._player_card.body_layout.addWidget(self.preview_canvas, 1)

        # Video-player segmented timeline with integrated smooth pacing sparkline
        self.timeline_track = RehearsalTimelineTrack(self._tokens, self._motion, self._player_card)
        self.timeline_track.scrubbed.connect(self._on_timeline_scrubbed)
        self._player_card.body_layout.addWidget(self.timeline_track)

        # Video-player transport bar (Play/Stop, speed, Prev/Next, timecode, target chip, Follow Live)
        transport = QtWidgets.QHBoxLayout()
        transport.setSpacing(8)

        self.play_btn = QtWidgets.QPushButton("Play", self._player_card)
        self.play_btn.setObjectName("PrimaryBtn")
        self.play_btn.setFixedHeight(32)
        self.play_btn.setIcon(get_icon("play", color=self._tokens.text_on_accent))
        self.play_btn.setToolTip("Play or stop timeline replay")
        self.play_btn.clicked.connect(self._toggle_playback)

        self.speed_btn = QtWidgets.QPushButton("1x", self._player_card)
        self.speed_btn.setObjectName("ChipBtn")
        self.speed_btn.setFixedHeight(32)
        self.speed_btn.setFixedWidth(44)
        self.speed_btn.setToolTip("Cycle timeline replay speed (1x / 2x / 4x)")
        self.speed_btn.clicked.connect(self._cycle_speed)

        self.prev_review_btn = QtWidgets.QPushButton("◀ Prev", self._player_card)
        self.prev_review_btn.setObjectName("ChipBtn")
        self.prev_review_btn.setFixedHeight(32)
        self.prev_review_btn.setToolTip("Inspect previous slide and its ink drawings (read-only)")
        self.prev_review_btn.clicked.connect(lambda: self._step_review_slide(-1))

        self.next_review_btn = QtWidgets.QPushButton("Next ▶", self._player_card)
        self.next_review_btn.setObjectName("ChipBtn")
        self.next_review_btn.setFixedHeight(32)
        self.next_review_btn.setToolTip("Inspect next slide and its ink drawings (read-only)")
        self.next_review_btn.clicked.connect(lambda: self._step_review_slide(1))

        self.timecode_lbl = QtWidgets.QLabel("00:00 / 00:00", self._player_card)
        self.timecode_lbl.setObjectName("MonoLabel")

        self.scrubber_lbl = QtWidgets.QLabel("Slide 1 / ?", self._player_card)
        self.scrubber_lbl.setObjectName("MutedLabel")

        self.follow_live_btn = TogglePillButton("Follow Live", self._player_card)
        self.follow_live_btn.setChecked(True)
        self.follow_live_btn.setFixedHeight(32)
        self.follow_live_btn.setToolTip("Keep playhead locked to the presenter's live slide")
        self.follow_live_btn.toggled.connect(self._on_follow_live_toggled)

        transport.addWidget(self.play_btn)
        transport.addWidget(self.speed_btn)
        transport.addWidget(self.prev_review_btn)
        transport.addWidget(self.next_review_btn)
        transport.addWidget(self.timecode_lbl)
        transport.addSpacing(6)
        transport.addWidget(self.scrubber_lbl, 1)
        transport.addWidget(self.follow_live_btn)
        self._player_card.body_layout.addLayout(transport)

        self.slide_activity_lbl = ElidedLabel(
            "Slide 1 · Time 00:00 · Visits: 0 · 0 stroke(s)", parent=self._player_card
        )
        self.slide_activity_lbl.setObjectName("MutedLabel")
        self._player_card.body_layout.addWidget(self.slide_activity_lbl)

        self.toggles_card = self._player_card
        root.addWidget(self._player_card, 1)

    def set_layout_mode(self, mode: str) -> None:
        self._layout_mode = mode

    def refresh_motion(self) -> None:
        self.preview_canvas.refresh_motion()
        self.timeline_track.refresh_motion()

    def _sync_play_btn(self) -> None:
        if self._playing:
            self.play_btn.setText("Stop")
            self.play_btn.setObjectName("WarnBtn")
            self.play_btn.setIcon(get_icon("stop", color=self._tokens.warn_text))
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
        # Snap playhead to first segment matching target slide if recorded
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
        for badge in (
            self.phase_badge,
            self.diff_badge,
            self.visited_badge,
            self.annotated_badge,
            self.pace_badge,
        ):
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

        self.preview_canvas.set_content(
            slide_num=slide_num,
            title=title,
            thumbnail=bytes(thumb_bytes) if thumb_bytes else None,
            strokes=strokes,
            is_idle_gap=self._review_idle,
        )

        total_label = str(total) if total > 0 else "?"
        mode_tag = "Live" if (self._follow_live and slide_num == self._live_slide) else "Review"
        self.scrubber_lbl.setText(
            "Not Presenting (Timeline Gap)"
            if self._review_idle
            else f"Slide {slide_num} / {total_label} ({mode_tag})"
        )
        self.prev_review_btn.setEnabled(slide_num > 1)
        upper = max(total, self._live_slide, 1)
        self.next_review_btn.setEnabled(slide_num < upper)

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
        title_prefix = f"{title} · " if title else ""
        self.slide_activity_lbl.setText(
            "Not presenting during this interval"
            if self._review_idle
            else (
                f"{title_prefix}Time {_fmt_mmss(sec)} · Visits: {visits} · "
                f"{len(strokes)} stroke(s){drawer_note}"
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
            self.deck_lbl.setText(f"Deck: {deck_name} · Live Slide {slide}/{total or '?'}")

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
