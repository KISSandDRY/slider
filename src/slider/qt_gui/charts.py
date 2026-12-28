"""Native 60fps QPainter smooth cubic-spline & animated bar telemetry charts (zero extra deps)."""

from __future__ import annotations

from dataclasses import dataclass
import math
import time
from typing import Any, cast

from PySide6 import QtCore, QtGui, QtWidgets

from .animations import MotionConfig
from .theme import ThemeTokens, parse_qcolor


@dataclass(slots=True)
class _SeriesSpec:
    label: str
    color_attr: str
    unit: str = ""
    dashed: bool = False
    fill: bool = False


def compute_monotone_cubic_points(
    coords: list[tuple[float, float]],
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]:
    """Return Fritsch-Carlson monotone cubic Bezier segments ``(c1, c2, end)`` for *coords*."""
    n = len(coords)
    if n < 2:
        return []
    if n == 2:
        (x0, y0), (x1, y1) = coords
        step2 = (x1 - x0) / 3.0
        return [((x0 + step2, y0), (x1 - step2, y1), (x1, y1))]

    dxs = [max(1e-4, coords[i + 1][0] - coords[i][0]) for i in range(n - 1)]
    slope = [(coords[i + 1][1] - coords[i][1]) / dxs[i] for i in range(n - 1)]
    tangents = [0.0] * n
    tangents[0] = slope[0]
    tangents[-1] = slope[-1]
    for i in range(1, n - 1):
        if slope[i - 1] * slope[i] <= 0.0:
            tangents[i] = 0.0
        else:
            tangents[i] = 0.5 * (slope[i - 1] + slope[i])

    for i in range(n - 1):
        if abs(slope[i]) < 1e-6:
            tangents[i] = 0.0
            tangents[i + 1] = 0.0
        else:
            a = tangents[i] / slope[i]
            b = tangents[i + 1] / slope[i]
            mag = math.hypot(a, b)
            if mag > 3.0:
                tau = 3.0 / mag
                tangents[i] = tau * a * slope[i]
                tangents[i + 1] = tau * b * slope[i]

    segs: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    for i in range(n - 1):
        step = dxs[i] / 3.0
        x0, y0 = coords[i]
        x1, y1 = coords[i + 1]
        c1 = (x0 + step, y0 + tangents[i] * step)
        c2 = (x1 - step, y1 - tangents[i + 1] * step)
        segs.append((c1, c2, (x1, y1)))
    return segs


def _nice_ceiling(peak: float, min_floor: float) -> float:
    raw = max(min_floor, peak * 1.15)
    if raw <= 10.0:
        return float(math.ceil(raw))
    if raw <= 50.0:
        return float(math.ceil(raw / 5.0) * 5)
    if raw <= 200.0:
        return float(math.ceil(raw / 20.0) * 20)
    return float(math.ceil(raw / 50.0) * 50)


class _SmoothSplineCanvas(QtWidgets.QWidget):
    """Anti-aliased 60fps QPainter cubic-spline chart with continuous smooth left-scroll streaming."""

    _VISIBLE_SLOTS = 30
    _PREFIX_PAD = 8

    def __init__(
        self,
        series: tuple[_SeriesSpec, ...],
        tokens: ThemeTokens,
        *,
        y_unit: str = "",
        min_max_y: float = 10.0,
        motion: MotionConfig | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._series = series
        self._tokens = tokens
        self._y_unit = y_unit
        self._min_max_y = min_max_y
        self._motion = motion or MotionConfig()
        self._visible_data: list[list[float]] = [[] for _ in series]
        self._render_data: list[list[float]] = [[] for _ in series]
        self._raw_last: list[list[float]] = [[] for _ in series]
        self._last_ts: int | None = None
        self._last_shift_mono: float = 0.0
        self._last_tick_mono: float = 0.0
        self._scroll_offset: float = 0.0
        self._scroll_rate: float = 1.0
        self._total_samples_seen: int = 0
        self._target_max_y: float = min_max_y
        self._display_max_y: float = min_max_y
        self._reveal_t = 0.0
        self._has_revealed = False
        self._hover_x: float | None = None

        self.setMinimumHeight(148)
        self.setMouseTracking(True)

        self._reveal_anim = QtCore.QPropertyAnimation(self, b"revealProgress", self)
        self._reveal_anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

        self._scroll_timer = QtCore.QTimer(self)
        self._scroll_timer.setInterval(16)
        self._scroll_timer.timeout.connect(self._on_scroll_tick)

    def _get_reveal(self) -> float:
        return self._reveal_t

    def _set_reveal(self, val: float) -> None:
        self._reveal_t = max(0.0, min(1.0, float(val)))
        self.update()

    revealProgress = QtCore.Property(float, _get_reveal, _set_reveal)

    def refresh_motion(self) -> None:
        """Immediately halt continuous stream animation when Reduce UI animations is enabled."""
        if self._motion.is_reduced:
            self._scroll_timer.stop()
            self._reveal_anim.stop()
            self._scroll_offset = 0.0
            self._reveal_t = 1.0 if self._has_revealed else self._reveal_t
            self._display_max_y = self._target_max_y
            self.update()

    def _on_scroll_tick(self) -> None:
        if self._motion.is_reduced or not self.isVisible():
            self._scroll_timer.stop()
            self._scroll_offset = 0.0
            self._display_max_y = self._target_max_y
            self.update()
            return
        now = time.monotonic()
        dt = max(0.004, min(0.05, now - self._last_tick_mono)) if self._last_tick_mono > 0.0 else 0.016
        self._last_tick_mono = now
        # Constant-velocity glide in [0, 1.05] matching Web Admin, with gentle catchup for backlogs
        catchup = 1.0 + max(0.0, self._scroll_offset - 1.05) * 0.65
        step = self._scroll_rate * catchup * dt
        self._scroll_offset = max(0.0, self._scroll_offset - step)
        if abs(self._target_max_y - self._display_max_y) > 0.05:
            self._display_max_y += (self._target_max_y - self._display_max_y) * min(1.0, dt * 6.5)
        else:
            self._display_max_y = self._target_max_y
        if self._scroll_offset <= 0.001 and abs(self._target_max_y - self._display_max_y) <= 0.05:
            self._scroll_offset = 0.0
            self._display_max_y = self._target_max_y
            self._scroll_timer.stop()
        self.update()

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def trigger_entrance(self) -> None:
        if not any(self._render_data):
            return
        dur = self._motion.duration(420)
        self._reveal_anim.stop()
        if dur <= 0:
            self._reveal_t = 1.0
            self.update()
            return
        self._reveal_t = 0.0
        self._reveal_anim.setDuration(dur)
        self._reveal_anim.setStartValue(0.0)
        self._reveal_anim.setEndValue(1.0)
        self._reveal_anim.start()

    @staticmethod
    def _infer_shift(prev_seq: list[float], cur_seq: list[float]) -> int:
        if not prev_seq or not cur_seq:
            return 0
        if len(cur_seq) > len(prev_seq):
            diff = len(cur_seq) - len(prev_seq)
            if cur_seq[: len(prev_seq)] == prev_seq:
                return min(6, diff)
        if len(cur_seq) == len(prev_seq) and len(cur_seq) >= 2:
            for k in range(1, min(6, len(cur_seq))):
                if prev_seq[k:] == cur_seq[:-k]:
                    return k
        return 0

    def _detect_sample_shift(
        self, cleaned: list[list[float]], timestamps: list[int] | None
    ) -> tuple[int, float | None]:
        if timestamps:
            valid_ts = [int(t) for t in timestamps if int(t) > 0]
            if valid_ts:
                latest_ts = valid_ts[-1]
                prev_ts = self._last_ts
                self._last_ts = latest_ts
                if prev_ts is not None and latest_ts > prev_ts:
                    newer = sum(1 for t in valid_ts if t > prev_ts)
                    shift = max(1, min(6, newer))
                    per_sample_s = (latest_ts - prev_ts) / 1000.0 / float(shift)
                    return shift, max(0.35, min(3.0, per_sample_s))
                return 0, None
        if cleaned and self._raw_last:
            return self._infer_shift(self._raw_last[0], cleaned[0]), None
        return 0, None

    def set_series_data(
        self,
        values_by_series: list[list[float]],
        *,
        timestamps: list[int] | None = None,
    ) -> None:
        cleaned = [
            [max(0.0, float(v)) for v in seq if math.isfinite(float(v))] for seq in values_by_series
        ]
        if cleaned == self._raw_last and not (
            timestamps and self._last_ts is not None and timestamps[-1] > self._last_ts
        ):
            return

        shift, sample_dt_s = self._detect_sample_shift(cleaned, timestamps)
        prev_render = [list(seq) for seq in self._render_data]
        prev_vis_len = max((len(seq) for seq in self._visible_data), default=0)
        self._raw_last = [list(seq) for seq in cleaned]

        slots = self._VISIBLE_SLOTS
        pad = self._PREFIX_PAD
        next_visible: list[list[float]] = []
        next_render: list[list[float]] = []
        for idx, seq in enumerate(cleaned):
            vis = seq[-slots:] if len(seq) > slots else list(seq)
            next_visible.append(vis)
            if len(seq) > slots:
                # Always keep a generous left-side history cushion so scroll_offset > 1 never opens a left gap
                next_render.append(seq[-(slots + pad) :])
            elif shift > 0 and idx < len(prev_render) and len(prev_render[idx]) >= slots:
                overlap = max(0, len(vis) - shift)
                prefix_end = max(0, len(prev_render[idx]) - overlap)
                prefix = prev_render[idx][max(0, prefix_end - pad) : prefix_end]
                next_render.append(prefix + vis)
            elif shift == 0 and idx < len(prev_render) and len(prev_render[idx]) > len(vis):
                prefix_len = min(pad, len(prev_render[idx]) - len(vis))
                next_render.append(prev_render[idx][:prefix_len] + vis)
            else:
                next_render.append(list(vis))

        self._visible_data = next_visible
        self._render_data = next_render

        all_vals = [v for seq in next_visible for v in seq]
        next_max_y = _nice_ceiling(max(all_vals) if all_vals else 0.0, self._min_max_y)
        self._target_max_y = next_max_y

        has_data = any(len(seq) > 0 for seq in next_render)
        cur_vis_len = max((len(seq) for seq in next_visible), default=0)
        now_mono = time.monotonic()
        if has_data and not self._has_revealed:
            self._has_revealed = True
            self._total_samples_seen = max((len(seq) for seq in next_render), default=0)
            self._last_shift_mono = now_mono
            self._scroll_offset = 0.0
            self._display_max_y = next_max_y
            self.trigger_entrance()
            return

        if shift > 0 and has_data and not self._motion.is_reduced:
            self._total_samples_seen += shift
            if sample_dt_s is not None:
                inst_rate = max(0.4, min(2.5, 1.0 / sample_dt_s))
                self._scroll_rate = (self._scroll_rate * 0.70) + (inst_rate * 0.30)
            elif self._last_shift_mono > 0.0:
                dt_s = max(0.45, min(3.0, now_mono - self._last_shift_mono))
                inst_rate = max(0.4, min(2.5, float(shift) / dt_s))
                self._scroll_rate = (self._scroll_rate * 0.65) + (inst_rate * 0.35)
            self._last_shift_mono = now_mono
            self._scroll_offset = min(float(pad - 1), self._scroll_offset + float(shift))
            self._last_tick_mono = now_mono
            if not self._scroll_timer.isActive():
                self._scroll_timer.start()
            self.update()
            return

        # Keep any in-flight glide alive across non-shift refreshes unless data shrank/reset
        if (
            shift == 0
            and has_data
            and cur_vis_len >= prev_vis_len
            and self._scroll_offset > 0.001
            and not self._motion.is_reduced
        ):
            if not self._scroll_timer.isActive():
                self._last_tick_mono = now_mono
                self._scroll_timer.start()
            self.update()
            return

        self._scroll_timer.stop()
        self._scroll_offset = 0.0
        self._display_max_y = next_max_y
        if not has_data or cur_vis_len < prev_vis_len:
            self._total_samples_seen = max((len(seq) for seq in next_render), default=0)
        self.update()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._scroll_timer.stop()
        super().hideEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        self._hover_x = float(event.position().x())
        self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hover_x = None
        self.update()
        super().leaveEvent(event)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        if any(self._render_data) and self._reveal_t < 0.99:
            self.trigger_entrance()

    def _color_for(self, attr: str) -> QtGui.QColor:
        raw = str(getattr(self._tokens, attr, self._tokens.accent))
        return cast(QtGui.QColor, parse_qcolor(raw, QtGui))

    def _build_path(
        self,
        coords: list[tuple[float, float]],
        segs: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]],
    ) -> QtGui.QPainterPath:
        path = QtGui.QPainterPath()
        if not coords:
            return path
        path.moveTo(coords[0][0], coords[0][1])
        for c1, c2, end in segs:
            path.cubicTo(c1[0], c1[1], c2[0], c2[1], end[0], end[1])
        return path

    @staticmethod
    def _y_at_edge(
        coords: list[tuple[float, float]],
        segs: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]],
        edge_x: float,
    ) -> tuple[float, float]:
        """Return exact ``(x, y)`` where the monotone cubic spline crosses *edge_x*."""
        if not coords:
            return edge_x, 0.0
        if len(coords) == 1 or coords[-1][0] <= edge_x:
            return coords[-1]
        for i in range(len(coords) - 2, -1, -1):
            x0, y0 = coords[i]
            x1, y1 = coords[i + 1]
            if x0 <= edge_x <= x1 and (x1 - x0) > 1e-4:
                if i < len(segs):
                    (c1x, c1y), (c2x, c2y), _end = segs[i]
                    lo, hi = 0.0, 1.0
                    for _ in range(14):
                        mid = 0.5 * (lo + hi)
                        mt = 1.0 - mid
                        bx = (
                            mt * mt * mt * x0
                            + 3.0 * mt * mt * mid * c1x
                            + 3.0 * mt * mid * mid * c2x
                            + mid * mid * mid * x1
                        )
                        if bx < edge_x:
                            lo = mid
                        else:
                            hi = mid
                    t = 0.5 * (lo + hi)
                    mt = 1.0 - t
                    by = (
                        mt * mt * mt * y0
                        + 3.0 * mt * mt * t * c1y
                        + 3.0 * mt * t * t * c2y
                        + t * t * t * y1
                    )
                    return edge_x, by
                t = (edge_x - x0) / (x1 - x0)
                return edge_x, y0 + (y1 - y0) * t
        return coords[-1]

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        if w < 40 or h < 40:
            p.end()
            return

        pad_l = 44.0
        pad_r = 12.0
        pad_t = 12.0
        pad_b = 20.0
        plot_w = max(20.0, w - pad_l - pad_r)
        plot_h = max(20.0, h - pad_t - pad_b)
        plot_rect = QtCore.QRectF(pad_l, pad_t, plot_w, plot_h)

        # Subtle rounded plot well
        bg_col = parse_qcolor(self._tokens.bg, QtGui)
        bg_col.setAlpha(150 if self._tokens.is_dark else 210)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(bg_col)
        p.drawRoundedRect(plot_rect.adjusted(-4, -4, 4, 4), 8.0, 8.0)

        max_y = max(self._min_max_y, self._display_max_y)

        # Gridlines & Y-axis ticks (0%, 50%, 100%)
        grid_col = parse_qcolor(self._tokens.border, QtGui)
        grid_col.setAlpha(155)
        grid_pen = QtGui.QPen(grid_col, 1.0, QtCore.Qt.PenStyle.DashLine)
        muted_col = parse_qcolor(self._tokens.muted, QtGui)
        tick_font = QtGui.QFont(self.font())
        tick_font.setPixelSize(11)
        p.setFont(tick_font)
        for frac in (0.0, 0.5, 1.0):
            gy = pad_t + plot_h * (1.0 - frac)
            p.setPen(grid_pen)
            p.drawLine(QtCore.QPointF(pad_l, gy), QtCore.QPointF(pad_l + plot_w, gy))
            val = max_y * frac
            lbl = f"{round(val)}{self._y_unit}" if self._y_unit else f"{round(val)}"
            p.setPen(muted_col)
            p.drawText(
                QtCore.QRectF(0.0, gy - 9.0, pad_l - 6.0, 18.0),
                QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter,
                lbl,
            )

        max_vis = max((len(seq) for seq in self._visible_data), default=0)
        if max_vis == 0:
            p.setPen(muted_col)
            p.drawText(plot_rect, QtCore.Qt.AlignmentFlag.AlignCenter, "Waiting for live samples…")
            p.end()
            return

        step_x = plot_w / float(max(1, self._VISIBLE_SLOTS - 1))
        right_edge = pad_l + plot_w
        reveal_w = max(2.0, plot_w * max(0.02, self._reveal_t))

        p.save()
        p.setClipRect(QtCore.QRectF(pad_l, pad_t - 6.0, reveal_w, plot_h + 12.0))

        series_coords: list[list[tuple[float, float]]] = []
        primary_dots: list[tuple[QtGui.QColor, float, float]] = []
        for idx, spec in enumerate(self._series):
            seq = self._render_data[idx] if idx < len(self._render_data) else []
            if not seq:
                series_coords.append([])
                continue
            n = len(seq)
            coords: list[tuple[float, float]] = []
            for i, val in enumerate(seq):
                slot_from_right = float(n - 1 - i)
                x = right_edge - (slot_from_right - self._scroll_offset) * step_x
                clamped = max(0.0, min(max_y, val))
                y = pad_t + plot_h - (clamped / max_y) * plot_h
                coords.append((x, y))
            series_coords.append(coords)

            col = self._color_for(spec.color_attr)
            segs = compute_monotone_cubic_points(coords)
            line_path = self._build_path(coords, segs)
            if spec.fill and len(coords) >= 2:
                area_path = QtGui.QPainterPath(line_path)
                area_path.lineTo(coords[-1][0], pad_t + plot_h)
                area_path.lineTo(coords[0][0], pad_t + plot_h)
                area_path.closeSubpath()
                grad = QtGui.QLinearGradient(0.0, pad_t, 0.0, pad_t + plot_h)
                top_c = QtGui.QColor(col)
                top_c.setAlpha(74 if self._tokens.is_dark else 58)
                bot_c = QtGui.QColor(col)
                bot_c.setAlpha(4)
                grad.setColorAt(0.0, top_c)
                grad.setColorAt(1.0, bot_c)
                p.setPen(QtCore.Qt.PenStyle.NoPen)
                p.setBrush(grad)
                p.drawPath(area_path)

            pen_w = 1.7 if spec.dashed else 2.2
            pen = QtGui.QPen(col, pen_w)
            if spec.dashed:
                pen.setDashPattern([5.0, 4.0])
                idx0 = max(0, self._total_samples_seen - n)
                pen.setDashOffset((idx0 * step_x / pen_w) % 9.0)
            pen.setCapStyle(QtCore.Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(QtCore.Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.drawPath(line_path)

            if not spec.dashed and coords:
                dx_edge, dy_edge = self._y_at_edge(coords, segs, right_edge)
                primary_dots.append((col, dx_edge, dy_edge))

        p.restore()

        # Draw crisp live endpoint glow dot outside clip so halo never clips at right edge
        if self._reveal_t >= 0.96:
            for col, lx, ly in primary_dots:
                halo = QtGui.QColor(col)
                halo.setAlpha(70)
                p.setPen(QtCore.Qt.PenStyle.NoPen)
                p.setBrush(halo)
                p.drawEllipse(QtCore.QPointF(lx, ly), 6.0, 6.0)
                p.setBrush(col)
                p.drawEllipse(QtCore.QPointF(lx, ly), 3.3, 3.3)

        # Interactive hover hairline + crisp value pill
        hover_x = self._hover_x
        if hover_x is not None and pad_l <= hover_x <= right_edge and series_coords and series_coords[0]:
            best_i = min(
                range(len(series_coords[0])),
                key=lambda i: abs(series_coords[0][i][0] - hover_x),
            )
            hx = max(pad_l, min(right_edge, series_coords[0][best_i][0]))
            hair = parse_qcolor(self._tokens.accent_border, QtGui)
            hair.setAlpha(170)
            p.setPen(QtGui.QPen(hair, 1.0, QtCore.Qt.PenStyle.DashLine))
            p.drawLine(QtCore.QPointF(hx, pad_t), QtCore.QPointF(hx, pad_t + plot_h))

            parts: list[str] = []
            for idx, spec in enumerate(self._series):
                seq = self._render_data[idx] if idx < len(self._render_data) else []
                coords = series_coords[idx] if idx < len(series_coords) else []
                if best_i < len(seq):
                    parts.append(f"{spec.label}: {seq[best_i]:.1f}{spec.unit}")
                    if best_i < len(coords) and pad_l <= coords[best_i][0] <= right_edge:
                        px, py = coords[best_i]
                        p.setPen(QtGui.QPen(parse_qcolor(self._tokens.surface, QtGui), 1.6))
                        p.setBrush(self._color_for(spec.color_attr))
                        p.drawEllipse(QtCore.QPointF(px, py), 4.0, 4.0)
            if parts:
                tip_txt = "  ·  ".join(parts)
                tip_font = QtGui.QFont(self.font())
                tip_font.setPixelSize(11)
                tip_font.setWeight(QtGui.QFont.Weight.DemiBold)
                p.setFont(tip_font)
                fm = QtGui.QFontMetrics(tip_font)
                tw = fm.horizontalAdvance(tip_txt) + 16
                th = 22
                tx = max(pad_l + 4, min(right_edge - tw - 4, hx - tw / 2.0))
                ty = pad_t + 4
                pill_rect = QtCore.QRectF(tx, ty, tw, th)
                p.setPen(QtGui.QPen(parse_qcolor(self._tokens.border, QtGui), 1.0))
                p.setBrush(parse_qcolor(self._tokens.surface, QtGui))
                p.drawRoundedRect(pill_rect, 6.0, 6.0)
                p.setPen(parse_qcolor(self._tokens.text, QtGui))
                p.drawText(pill_rect, QtCore.Qt.AlignmentFlag.AlignCenter, tip_txt)

        # Subtle X-axis sample window label
        p.setPen(muted_col)
        p.setFont(tick_font)
        p.drawText(
            QtCore.QRectF(pad_l, h - pad_b + 2, plot_w, 16.0),
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter,
            f"Live · {max_vis}s window",
        )
        p.end()


class _ChartCardBase(QtWidgets.QFrame):
    """Consistent styled telemetry chart card with title, live readout badge, and legend."""

    def __init__(
        self,
        title: str,
        series: tuple[_SeriesSpec, ...],
        tokens: ThemeTokens,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._tokens = tokens
        self._series = series

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(8)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(8)
        self._title_lbl = QtWidgets.QLabel(title, self)
        self._title_lbl.setObjectName("CardTitle")
        self._readout_lbl = QtWidgets.QLabel("—", self)
        self._readout_lbl.setObjectName("MutedLabel")
        self._readout_lbl.setStyleSheet("font-weight: 700;")
        hdr.addWidget(self._title_lbl, 1)
        hdr.addWidget(self._readout_lbl)
        lay.addLayout(hdr)
        self._body_lay = lay

        self._legend_row = QtWidgets.QHBoxLayout()
        self._legend_row.setSpacing(14)
        self._legend_dots: list[tuple[QtWidgets.QFrame, str]] = []
        for spec in series:
            dot = QtWidgets.QFrame(self)
            dot.setFixedSize(12, 3)
            self._legend_dots.append((dot, spec.color_attr))
            lbl = QtWidgets.QLabel(spec.label, self)
            lbl.setObjectName("MutedLabel")
            lbl.setStyleSheet("font-size: 11px;")
            item = QtWidgets.QHBoxLayout()
            item.setSpacing(5)
            item.addWidget(dot)
            item.addWidget(lbl)
            self._legend_row.addLayout(item)
        self._legend_row.addStretch(1)

    def _apply_legend_colors(self, tokens: ThemeTokens) -> None:
        for dot, attr in self._legend_dots:
            col = str(getattr(tokens, attr, tokens.accent))
            dot.setStyleSheet(f"background: {col}; border-radius: 1px; border: none;")


class RttJitterChart(_ChartCardBase):
    """Live RTT (ms) & EWMA Jitter (ms) smooth cubic-spline chart."""

    def __init__(
        self,
        tokens: ThemeTokens,
        parent: QtWidgets.QWidget | None = None,
        *,
        motion: MotionConfig | None = None,
    ) -> None:
        specs = (
            _SeriesSpec("RTT", "accent", " ms", dashed=False, fill=True),
            _SeriesSpec("Jitter", "warn", " ms", dashed=True, fill=False),
        )
        super().__init__("RTT & Jitter (ms)", specs, tokens, parent)
        self.canvas = _SmoothSplineCanvas(
            specs, tokens, y_unit="ms", min_max_y=12.0, motion=motion, parent=self
        )
        self._body_lay.addWidget(self.canvas, 1)
        self._body_lay.addLayout(self._legend_row)
        self._apply_legend_colors(tokens)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._apply_legend_colors(tokens)
        self.canvas.set_theme(tokens)

    def update_history(self, history: list[dict[str, Any]]) -> None:
        rtts = [float(h.get("rtt_ms") or 0.0) for h in history]
        jitters = [float(h.get("jitter_ms") or 0.0) for h in history]
        ts = [int(h.get("ts") or 0) for h in history]
        if rtts:
            self._readout_lbl.setText(f"{rtts[-1]:.1f} ms  ·  ±{jitters[-1]:.1f} ms")
        else:
            self._readout_lbl.setText("—")
        self.canvas.set_series_data([rtts, jitters], timestamps=ts)


class FpsBandwidthChart(_ChartCardBase):
    """Live Preview FPS & Bandwidth (KB/s) smooth cubic-spline chart."""

    def __init__(
        self,
        tokens: ThemeTokens,
        parent: QtWidgets.QWidget | None = None,
        *,
        motion: MotionConfig | None = None,
    ) -> None:
        specs = (
            _SeriesSpec("FPS", "ok", " fps", dashed=False, fill=True),
            _SeriesSpec("BW (KB/s ÷ 10)", "info", "", dashed=True, fill=False),
        )
        super().__init__("Preview FPS & Bandwidth", specs, tokens, parent)
        self.canvas = _SmoothSplineCanvas(
            specs, tokens, y_unit="", min_max_y=15.0, motion=motion, parent=self
        )
        self._body_lay.addWidget(self.canvas, 1)
        self._body_lay.addLayout(self._legend_row)
        self._apply_legend_colors(tokens)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self._apply_legend_colors(tokens)
        self.canvas.set_theme(tokens)

    def update_history(self, history: list[dict[str, Any]]) -> None:
        fps_vals = [float(h.get("fps") or 0.0) for h in history]
        kbps_raw = [float(h.get("kbps") or 0.0) for h in history]
        kbps_scaled = [v / 10.0 for v in kbps_raw]
        ts = [int(h.get("ts") or 0) for h in history]
        if fps_vals:
            self._readout_lbl.setText(f"{fps_vals[-1]:.1f} FPS  ·  {kbps_raw[-1]:.0f} KB/s")
        else:
            self._readout_lbl.setText("—")
        self.canvas.set_series_data([fps_vals, kbps_scaled], timestamps=ts)


class _SmoothBarCanvas(QtWidgets.QWidget):
    """Animated rounded-bar QPainter histogram with smooth height morphing and hover state."""

    _BUCKET_LABELS: tuple[tuple[str, str], ...] = (
        ("lt_5ms", "<5ms"),
        ("5_15ms", "5-15ms"),
        ("15_30ms", "15-30ms"),
        ("30_60ms", "30-60ms"),
        ("gt_60ms", ">60ms"),
    )

    def __init__(
        self,
        tokens: ThemeTokens,
        *,
        motion: MotionConfig | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._motion = motion or MotionConfig()
        self._prev_counts = [0.0] * len(self._BUCKET_LABELS)
        self._target_counts = [0.0] * len(self._BUCKET_LABELS)
        self._morph_t = 1.0
        self._hover_idx = -1
        self.setMinimumHeight(148)
        self.setMouseTracking(True)

        self._anim = QtCore.QPropertyAnimation(self, b"barMorph", self)
        self._anim.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)

    def _get_morph(self) -> float:
        return self._morph_t

    def _set_morph(self, val: float) -> None:
        self._morph_t = max(0.0, min(1.0, float(val)))
        self.update()

    barMorph = QtCore.Property(float, _get_morph, _set_morph)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def _current_counts(self) -> list[float]:
        t = self._morph_t
        return [p + (tgt - p) * t for p, tgt in zip(self._prev_counts, self._target_counts, strict=True)]

    def set_buckets(self, buckets: dict[str, int]) -> None:
        nxt = [float(max(0, int(buckets.get(k, 0)))) for k, _lbl in self._BUCKET_LABELS]
        if nxt == self._target_counts:
            return
        self._prev_counts = self._current_counts()
        self._target_counts = nxt
        dur = self._motion.duration(260)
        self._anim.stop()
        if dur <= 0:
            self._morph_t = 1.0
            self.update()
            return
        self._morph_t = 0.0
        self._anim.setDuration(dur)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        n = len(self._BUCKET_LABELS)
        plot_w = max(1.0, float(self.width()) - 24.0)
        rel = (float(event.position().x()) - 12.0) / plot_w
        idx = int(rel * n) if 0.0 <= rel < 1.0 else -1
        if idx != self._hover_idx:
            self._hover_idx = idx
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        if w < 40 or h < 40:
            p.end()
            return

        pad_x = 12.0
        pad_t = 22.0
        pad_b = 24.0
        plot_w = max(20.0, w - pad_x * 2.0)
        plot_h = max(20.0, h - pad_t - pad_b)

        bg_col = parse_qcolor(self._tokens.bg, QtGui)
        bg_col.setAlpha(150 if self._tokens.is_dark else 210)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(bg_col)
        p.drawRoundedRect(QtCore.QRectF(pad_x - 4, pad_t - 10, plot_w + 8, plot_h + 14), 8.0, 8.0)

        counts = self._current_counts()
        peak = max(counts, default=0.0)
        scale_max = max(1.0, peak)
        n = len(self._BUCKET_LABELS)
        slot_w = plot_w / float(n)
        bar_w = min(46.0, max(16.0, slot_w * 0.54))

        lbl_font = QtGui.QFont(self.font())
        lbl_font.setPixelSize(11)
        cnt_font = QtGui.QFont(self.font())
        cnt_font.setPixelSize(11)
        cnt_font.setWeight(QtGui.QFont.Weight.DemiBold)

        for idx, (_key, label) in enumerate(self._BUCKET_LABELS):
            val = counts[idx]
            cx = pad_x + slot_w * (idx + 0.5)
            bx = cx - bar_w / 2.0
            frac = (val / scale_max) if peak > 0 else 0.0
            bh = max(4.0, frac * plot_h) if val > 0.05 else 3.0
            by = pad_t + plot_h - bh

            if idx == 4 and val > 0:
                base_col = parse_qcolor(self._tokens.err, QtGui)
            elif idx == 3 and val > 0:
                base_col = parse_qcolor(self._tokens.warn, QtGui)
            else:
                base_col = parse_qcolor(self._tokens.accent, QtGui)

            if idx == self._hover_idx:
                base_col = base_col.lighter(118)
            if val <= 0.05:
                base_col = parse_qcolor(self._tokens.border, QtGui)
                base_col.setAlpha(170)

            grad = QtGui.QLinearGradient(bx, by, bx, pad_t + plot_h)
            grad.setColorAt(0.0, base_col)
            bot = QtGui.QColor(base_col)
            bot.setAlpha(165 if val > 0.05 else 110)
            grad.setColorAt(1.0, bot)

            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawRoundedRect(QtCore.QRectF(bx, by, bar_w, bh), 5.0, 5.0)

            # Count above bar
            p.setFont(cnt_font)
            p.setPen(parse_qcolor(self._tokens.text if val > 0.05 else self._tokens.muted, QtGui))
            p.drawText(
                QtCore.QRectF(cx - slot_w / 2.0, by - 18.0, slot_w, 16.0),
                QtCore.Qt.AlignmentFlag.AlignCenter,
                str(round(self._target_counts[idx])),
            )

            # Bucket label below bar
            p.setFont(lbl_font)
            p.setPen(parse_qcolor(self._tokens.muted, QtGui))
            p.drawText(
                QtCore.QRectF(cx - slot_w / 2.0, pad_t + plot_h + 5.0, slot_w, 18.0),
                QtCore.Qt.AlignmentFlag.AlignCenter,
                label,
            )

        p.end()


class EncodeHistogramChart(_ChartCardBase):
    """PSF2 frame encode-latency bucket histogram rendered with native animated QPainter bars."""

    def __init__(
        self,
        tokens: ThemeTokens,
        parent: QtWidgets.QWidget | None = None,
        *,
        motion: MotionConfig | None = None,
    ) -> None:
        super().__init__("PSF2 Encode Latency Distribution", (), tokens, parent)
        self.canvas = _SmoothBarCanvas(tokens, motion=motion, parent=self)
        self._body_lay.addWidget(self.canvas, 1)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.canvas.set_theme(tokens)

    def update_buckets(self, buckets: dict[str, int]) -> None:
        total = sum(max(0, int(v)) for v in buckets.values())
        self._readout_lbl.setText(f"{total} frames" if total > 0 else "0 frames")
        self.canvas.set_buckets(buckets)


class _RehearsalBarCanvas(QtWidgets.QWidget):
    """Smooth animated QPainter per-slide duration bars for Rehearsal Pacing."""

    def __init__(
        self,
        tokens: ThemeTokens,
        *,
        motion: MotionConfig | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._motion = motion or MotionConfig()
        self._labels: list[str] = []
        self._values: list[float] = []
        self.setMinimumHeight(140)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_slides(self, slides: list[dict[str, Any]]) -> None:
        self._labels = [f"S{s.get('slide', i + 1)}" for i, s in enumerate(slides[:24])]
        self._values = [max(0.0, float(s.get("seconds") or 0.0)) for s in slides[:24]]
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        w, h = float(self.width()), float(self.height())
        if w < 40 or h < 40:
            p.end()
            return
        pad_x, pad_t, pad_b = 12.0, 20.0, 22.0
        plot_w = max(20.0, w - pad_x * 2.0)
        plot_h = max(20.0, h - pad_t - pad_b)
        bg_col = cast(QtGui.QColor, parse_qcolor(self._tokens.bg, QtGui))
        bg_col.setAlpha(150 if self._tokens.is_dark else 210)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(bg_col)
        p.drawRoundedRect(QtCore.QRectF(pad_x - 4, pad_t - 8, plot_w + 8, plot_h + 12), 8.0, 8.0)

        if not self._values:
            p.setPen(cast(QtGui.QColor, parse_qcolor(self._tokens.muted, QtGui)))
            p.drawText(
                QtCore.QRectF(pad_x, pad_t, plot_w, plot_h),
                QtCore.Qt.AlignmentFlag.AlignCenter,
                "Start rehearsal to record per-slide pacing…",
            )
            p.end()
            return

        peak = max(self._values) or 1.0
        n = len(self._values)
        slot_w = plot_w / float(n)
        bar_w = min(38.0, max(8.0, slot_w * 0.6))
        font = QtGui.QFont(self.font())
        font.setPixelSize(10)
        p.setFont(font)
        base_col = cast(QtGui.QColor, parse_qcolor(self._tokens.accent, QtGui))
        muted_col = cast(QtGui.QColor, parse_qcolor(self._tokens.muted, QtGui))
        text_col = cast(QtGui.QColor, parse_qcolor(self._tokens.text, QtGui))

        for i, val in enumerate(self._values):
            cx = pad_x + slot_w * (i + 0.5)
            bx = cx - bar_w / 2.0
            bh = max(4.0, (val / peak) * plot_h) if val > 0.05 else 3.0
            by = pad_t + plot_h - bh
            grad = QtGui.QLinearGradient(bx, by, bx, pad_t + plot_h)
            grad.setColorAt(0.0, base_col)
            bot = QtGui.QColor(base_col)
            bot.setAlpha(160)
            grad.setColorAt(1.0, bot)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawRoundedRect(QtCore.QRectF(bx, by, bar_w, bh), 4.0, 4.0)
            p.setPen(text_col)
            p.drawText(
                QtCore.QRectF(cx - slot_w / 2.0, by - 16.0, slot_w, 15.0),
                QtCore.Qt.AlignmentFlag.AlignCenter,
                f"{val:.0f}s",
            )
            p.setPen(muted_col)
            p.drawText(
                QtCore.QRectF(cx - slot_w / 2.0, pad_t + plot_h + 4.0, slot_w, 16.0),
                QtCore.Qt.AlignmentFlag.AlignCenter,
                self._labels[i],
            )
        p.end()


class RehearsalPacingChart(_ChartCardBase):
    """Per-slide rehearsal duration bar chart rendered with native smooth QPainter bars."""

    def __init__(
        self,
        tokens: ThemeTokens,
        parent: QtWidgets.QWidget | None = None,
        *,
        motion: MotionConfig | None = None,
    ) -> None:
        super().__init__("Per-Slide Rehearsal Pacing", (), tokens, parent)
        self.canvas = _RehearsalBarCanvas(tokens, motion=motion, parent=self)
        self._body_lay.addWidget(self.canvas, 1)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.canvas.set_theme(tokens)

    def update_slides(self, slides: list[dict[str, Any]]) -> None:
        total_s = sum(max(0.0, float(s.get("seconds") or 0.0)) for s in slides)
        self._readout_lbl.setText(f"{len(slides)} slides · {total_s:.0f}s" if slides else "—")
        self.canvas.set_slides(slides)
