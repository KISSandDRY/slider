"""High-speed pyqtgraph + numpy telemetry charts with clean axes (no x0.001 artifacts) & QPainter fallback."""

from __future__ import annotations

import importlib
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from .theme import ThemeTokens

_np: Any = None
_pg: Any = None
try:
    _np = importlib.import_module("numpy")
    _pg = importlib.import_module("pyqtgraph")
    HAS_PYQTGRAPH = True
except Exception:
    _np = None
    _pg = None
    HAS_PYQTGRAPH = False


class _FallbackSparkline(QtWidgets.QWidget):
    """Lightweight QPainter fallback chart when pyqtgraph/numpy are absent."""

    def __init__(self, title: str, tokens: ThemeTokens, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._title = title
        self._tokens = tokens
        self._series: list[float] = []
        self._labels: list[str] = []
        self._is_bar = False
        self.setMinimumHeight(140)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_values(
        self, values: list[float], *, labels: list[str] | None = None, bar: bool = False
    ) -> None:
        self._series = [float(v) for v in values]
        self._labels = list(labels or [])
        self._is_bar = bar
        self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QtGui.QColor(self._tokens.surface_well))
        p.setPen(QtGui.QColor(self._tokens.muted))
        p.drawText(10, 18, self._title)
        vals = self._series
        if not vals or max(vals) <= 0.0:
            p.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter, "Waiting for live samples…")
            p.end()
            return
        mx = max(max(vals), 1.0)
        w = max(20, self.width() - 24)
        h = max(20, self.height() - 40)
        ox, oy = 12.0, 26.0
        if self._is_bar:
            bw = w / max(1, len(vals))
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.setBrush(QtGui.QColor(self._tokens.accent))
            for i, v in enumerate(vals):
                bh = (v / mx) * h
                p.drawRoundedRect(
                    QtCore.QRectF(ox + i * bw + 3, oy + h - bh, max(4.0, bw - 6), bh), 3, 3
                )
        else:
            pen = QtGui.QPen(QtGui.QColor(self._tokens.accent), 2.0)
            p.setPen(pen)
            step = w / max(1, len(vals) - 1)
            pts = [QtCore.QPointF(ox + i * step, oy + h - (v / mx) * h) for i, v in enumerate(vals)]
            if len(pts) > 1:
                p.drawPolyline(QtGui.QPolygonF(pts))
        p.end()


def _style_pg_plot(
    plot_widget: Any,
    tokens: ThemeTokens,
    title: str,
    y_label: str,
    *,
    y_floor_max: float = 50.0,
) -> None:
    """Apply theme colors, disable SI auto-prefix (no x0.001), and set clean non-negative Y limits."""
    plot_widget.setBackground(tokens.surface_well)
    plot_widget.setTitle(title, color=tokens.text, size="10pt")
    plot_widget.setLabel("left", y_label, color=tokens.muted)
    plot_widget.showGrid(x=True, y=True, alpha=0.2)
    plot_widget.setMouseEnabled(x=False, y=False)
    plot_widget.setMenuEnabled(False)
    plot_widget.enableAutoRange(axis="y", enable=False)
    plot_widget.setYRange(0.0, y_floor_max, padding=0.05)
    for axis_name in ("left", "bottom"):
        ax = plot_widget.getAxis(axis_name)
        ax.enableAutoSIPrefix(False)
        ax.setPen(_pg.mkPen(color=tokens.chart_grid, width=1))
        ax.setTextPen(_pg.mkPen(color=tokens.muted))


def _make_idle_label(plot_widget: Any, text: str, tokens: ThemeTokens) -> Any:
    item = _pg.TextItem(text, color=tokens.muted, anchor=(0.5, 0.5))
    plot_widget.addItem(item)
    return item


class RttJitterChart(QtWidgets.QWidget):
    """Live RTT (ms) + EWMA Jitter (ms) dual-curve chart with clean ms axis."""

    def __init__(self, tokens: ThemeTokens, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.setMinimumHeight(185)
        if HAS_PYQTGRAPH:
            _pg.setConfigOptions(antialias=True)
            self._plot = _pg.PlotWidget(self)
            _style_pg_plot(self._plot, tokens, "RTT & EWMA Jitter", "ms", y_floor_max=50.0)
            self._plot.setXRange(0, 30, padding=0.02)
            self._rtt_curve = self._plot.plot(
                pen=_pg.mkPen(color=tokens.info, width=2.2),
                name="RTT ms",
            )
            self._jitter_curve = self._plot.plot(
                pen=_pg.mkPen(color=tokens.warn, width=1.8, style=QtCore.Qt.PenStyle.DashLine),
                name="Jitter ms",
            )
            self._idle_item = _make_idle_label(
                self._plot, "Waiting for client RTT / local latency probe…", tokens
            )
            self._idle_item.setPos(15, 25)
            lay.addWidget(self._plot)
            self._fallback: _FallbackSparkline | None = None
        else:
            self._plot = None
            self._idle_item = None
            self._fallback = _FallbackSparkline("RTT & EWMA Jitter (ms)", tokens, self)
            lay.addWidget(self._fallback)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        if self._plot is not None:
            _style_pg_plot(self._plot, tokens, "RTT & EWMA Jitter", "ms", y_floor_max=50.0)
            self._rtt_curve.setPen(_pg.mkPen(color=tokens.info, width=2.2))
            self._jitter_curve.setPen(
                _pg.mkPen(color=tokens.warn, width=1.8, style=QtCore.Qt.PenStyle.DashLine)
            )
            if self._idle_item is not None:
                self._idle_item.setColor(tokens.muted)
        elif self._fallback is not None:
            self._fallback.set_theme(tokens)

    def update_history(self, history: list[dict[str, Any]]) -> None:
        rtts = [max(0.0, float(p.get("rtt_ms") or 0.0)) for p in history]
        jitters = [max(0.0, float(p.get("jitter_ms") or 0.0)) for p in history]
        has_signal = any(v > 0.0 for v in rtts) or any(v > 0.0 for v in jitters)
        if self._plot is not None and _np is not None:
            if has_signal:
                x = _np.arange(len(rtts), dtype=float)
                self._rtt_curve.setData(x, _np.array(rtts, dtype=float))
                self._jitter_curve.setData(x, _np.array(jitters, dtype=float))
                y_max = max(25.0, max(max(rtts, default=0.0), max(jitters, default=0.0)) * 1.25)
                self._plot.setYRange(0.0, y_max, padding=0.04)
                self._plot.setXRange(0, max(10, len(rtts) - 1), padding=0.02)
                if self._idle_item is not None:
                    self._idle_item.setVisible(False)
            else:
                self._rtt_curve.setData([], [])
                self._jitter_curve.setData([], [])
                self._plot.setYRange(0.0, 50.0, padding=0.04)
                self._plot.setXRange(0, 30, padding=0.02)
                if self._idle_item is not None:
                    self._idle_item.setPos(15, 25)
                    self._idle_item.setVisible(True)
        elif self._fallback is not None:
            self._fallback.set_values(rtts)


class EncodeHistogramChart(QtWidgets.QWidget):
    """PSF2 encode/diff latency bucket histogram (<5ms, 5-15ms, 15-30ms, 30-60ms, >60ms)."""

    BUCKETS: tuple[tuple[str, str], ...] = (
        ("lt_5ms", "<5ms"),
        ("5_15ms", "5-15ms"),
        ("15_30ms", "15-30ms"),
        ("30_60ms", "30-60ms"),
        ("gt_60ms", ">60ms"),
    )

    def __init__(self, tokens: ThemeTokens, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.setMinimumHeight(185)
        if HAS_PYQTGRAPH:
            self._plot = _pg.PlotWidget(self)
            _style_pg_plot(
                self._plot, tokens, "PSF2 Encode Latency Histogram", "frames", y_floor_max=10.0
            )
            ticks = [(i, lbl) for i, (_k, lbl) in enumerate(self.BUCKETS)]
            self._plot.getAxis("bottom").setTicks([ticks])
            self._plot.setXRange(-0.6, 4.6, padding=0.0)
            self._brushes = [
                _pg.mkBrush("#22c55e"),
                _pg.mkBrush("#38bdf8"),
                _pg.mkBrush("#f59e0b"),
                _pg.mkBrush("#f97316"),
                _pg.mkBrush("#ef4444"),
            ]
            self._bars = _pg.BarGraphItem(
                x=list(range(5)), height=[0, 0, 0, 0, 0], width=0.58, brushes=self._brushes
            )
            self._plot.addItem(self._bars)
            self._idle_item = _make_idle_label(self._plot, "No preview frames encoded yet", tokens)
            self._idle_item.setPos(2.0, 5.0)
            lay.addWidget(self._plot)
            self._fallback: _FallbackSparkline | None = None
        else:
            self._plot = None
            self._idle_item = None
            self._fallback = _FallbackSparkline("PSF2 Encode Latency Histogram", tokens, self)
            lay.addWidget(self._fallback)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        if self._plot is not None:
            _style_pg_plot(
                self._plot, tokens, "PSF2 Encode Latency Histogram", "frames", y_floor_max=10.0
            )
            if self._idle_item is not None:
                self._idle_item.setColor(tokens.muted)
        elif self._fallback is not None:
            self._fallback.set_theme(tokens)

    def update_buckets(self, buckets: dict[str, Any]) -> None:
        heights = [max(0.0, float(buckets.get(key) or 0)) for key, _lbl in self.BUCKETS]
        peak = max(heights, default=0.0)
        if self._plot is not None:
            self._bars.setOpts(height=heights)
            self._plot.setYRange(0.0, max(10.0, peak * 1.25), padding=0.04)
            if self._idle_item is not None:
                self._idle_item.setVisible(peak <= 0.0)
        elif self._fallback is not None:
            self._fallback.set_values(heights, bar=True)


class FpsBandwidthChart(QtWidgets.QWidget):
    """Live Preview FPS and WS Backpressure/Dropped-Frames telemetry chart."""

    def __init__(self, tokens: ThemeTokens, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.setMinimumHeight(185)
        if HAS_PYQTGRAPH:
            self._plot = _pg.PlotWidget(self)
            _style_pg_plot(self._plot, tokens, "Preview FPS & Dropped Frames", "fps", y_floor_max=30.0)
            self._plot.setXRange(0, 30, padding=0.02)
            self._fps_curve = self._plot.plot(
                pen=_pg.mkPen(color=tokens.ok, width=2.2),
                name="FPS",
            )
            self._drop_curve = self._plot.plot(
                pen=_pg.mkPen(color=tokens.err, width=1.8),
                name="Dropped",
            )
            self._idle_item = _make_idle_label(
                self._plot, "Preview stream idle (0 active viewers)", tokens
            )
            self._idle_item.setPos(15, 15)
            lay.addWidget(self._plot)
            self._fallback: _FallbackSparkline | None = None
        else:
            self._plot = None
            self._idle_item = None
            self._fallback = _FallbackSparkline("Preview FPS & Dropped Frames", tokens, self)
            lay.addWidget(self._fallback)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        if self._plot is not None:
            _style_pg_plot(self._plot, tokens, "Preview FPS & Dropped Frames", "fps", y_floor_max=30.0)
            self._fps_curve.setPen(_pg.mkPen(color=tokens.ok, width=2.2))
            self._drop_curve.setPen(_pg.mkPen(color=tokens.err, width=1.8))
            if self._idle_item is not None:
                self._idle_item.setColor(tokens.muted)
        elif self._fallback is not None:
            self._fallback.set_theme(tokens)

    def update_history(self, history: list[dict[str, Any]]) -> None:
        fps = [max(0.0, float(p.get("fps") or 0.0)) for p in history]
        drops = [
            max(0.0, float(p.get("dropped") or p.get("backpressure") or p.get("dropped_frames") or 0.0))
            for p in history
        ]
        has_signal = any(v > 0.0 for v in fps) or any(v > 0.0 for v in drops)
        if self._plot is not None and _np is not None:
            if has_signal:
                x = _np.arange(len(fps), dtype=float)
                self._fps_curve.setData(x, _np.array(fps, dtype=float))
                self._drop_curve.setData(x, _np.array(drops, dtype=float))
                y_max = max(15.0, max(max(fps, default=0.0), max(drops, default=0.0)) * 1.25)
                self._plot.setYRange(0.0, y_max, padding=0.04)
                self._plot.setXRange(0, max(10, len(fps) - 1), padding=0.02)
                if self._idle_item is not None:
                    self._idle_item.setVisible(False)
            else:
                self._fps_curve.setData([], [])
                self._drop_curve.setData([], [])
                self._plot.setYRange(0.0, 30.0, padding=0.04)
                self._plot.setXRange(0, 30, padding=0.02)
                if self._idle_item is not None:
                    self._idle_item.setPos(15, 15)
                    self._idle_item.setVisible(True)
        elif self._fallback is not None:
            self._fallback.set_values(fps)


class RehearsalPacingChart(QtWidgets.QWidget):
    """Per-slide rehearsal duration bar chart with clean integer slide ticks."""

    def __init__(self, tokens: ThemeTokens, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.setMinimumHeight(165)
        if HAS_PYQTGRAPH:
            self._plot = _pg.PlotWidget(self)
            _style_pg_plot(self._plot, tokens, "Rehearsal Time per Slide", "sec", y_floor_max=60.0)
            self._plot.setXRange(0.4, 5.6, padding=0.0)
            self._plot.getAxis("bottom").setTicks([[(i, f"S{i}") for i in range(1, 6)]])
            self._bars = _pg.BarGraphItem(x=[], height=[], width=0.55, brush=_pg.mkBrush(tokens.accent))
            self._plot.addItem(self._bars)
            self._idle_item = _make_idle_label(
                self._plot, "Start rehearsal to record per-slide pacing", tokens
            )
            self._idle_item.setPos(3.0, 30.0)
            lay.addWidget(self._plot)
            self._fallback: _FallbackSparkline | None = None
        else:
            self._plot = None
            self._idle_item = None
            self._fallback = _FallbackSparkline("Rehearsal Time per Slide (sec)", tokens, self)
            lay.addWidget(self._fallback)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        if self._plot is not None:
            _style_pg_plot(self._plot, tokens, "Rehearsal Time per Slide", "sec", y_floor_max=60.0)
            self._bars.setOpts(brush=_pg.mkBrush(tokens.accent))
            if self._idle_item is not None:
                self._idle_item.setColor(tokens.muted)
        elif self._fallback is not None:
            self._fallback.set_theme(tokens)

    def update_slides(self, slides: list[dict[str, Any]]) -> None:
        xs = [int(s.get("slide") or (i + 1)) for i, s in enumerate(slides)]
        secs = [max(0.0, float(s.get("seconds") or s.get("total_seconds") or 0.0)) for s in slides]
        if self._plot is not None:
            if xs and max(secs, default=0.0) > 0.0:
                self._bars.setOpts(x=xs, height=secs)
                self._plot.getAxis("bottom").setTicks([[(n, f"S{n}") for n in xs]])
                self._plot.setXRange(min(xs) - 0.6, max(xs) + 0.6, padding=0.0)
                self._plot.setYRange(0.0, max(30.0, max(secs) * 1.25), padding=0.04)
                if self._idle_item is not None:
                    self._idle_item.setVisible(False)
            else:
                self._bars.setOpts(x=[], height=[])
                self._plot.getAxis("bottom").setTicks([[(i, f"S{i}") for i in range(1, 6)]])
                self._plot.setXRange(0.4, 5.6, padding=0.0)
                self._plot.setYRange(0.0, 60.0, padding=0.04)
                if self._idle_item is not None:
                    self._idle_item.setPos(3.0, 30.0)
                    self._idle_item.setVisible(True)
        elif self._fallback is not None:
            self._fallback.set_values(secs, bar=True)
