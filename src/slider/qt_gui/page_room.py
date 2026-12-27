"""Stage & Rehearsal Review page — Live Preview with composited ink strokes & rehearsal pacing."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from .animations import AnimatedProgressBar, MotionConfig
from .bridge import CockpitBackend, as_dict
from .charts import RehearsalPacingChart
from .icons import get_icon
from .theme import ThemeTokens
from .widgets import (
    CardFrame,
    ElidedLabel,
    MetricTile,
    PillBadge,
    StyledDoubleSpinBox,
    TogglePillButton,
    cap_field,
)


class SlideInkPreviewCanvas(QtWidgets.QFrame):
    """Read-only slide preview canvas that composites per-slide ink strokes over the thumbnail."""

    def __init__(self, tokens: ThemeTokens, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens = tokens
        self._pixmap: QtGui.QPixmap | None = None
        self._strokes: list[dict[str, Any]] = []
        self._slide_num = 1
        self._slide_title = ""
        self.setObjectName("SubCard")
        self.setMinimumHeight(210)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Expanding
        )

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
    ) -> None:
        self._slide_num = max(1, int(slide_num))
        self._slide_title = title
        self._strokes = list(strokes)
        if thumbnail:
            pix = QtGui.QPixmap()
            self._pixmap = pix if pix.loadFromData(thumbnail) else None
        else:
            self._pixmap = None
        self.update()

    def _compute_stage_rect(self) -> QtCore.QRectF:
        pad = 10.0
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

        if self._pixmap is not None and not self._pixmap.isNull():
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

        # Composite pen & highlighter strokes drawn on this slide (with variable pressure)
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
                self._draw_stroke_segments(painter, pts, stage, col, base_w, stage.left(), stage.top())

        painter.restore()

        # Crisp border around slide frame
        bd = QtGui.QColor(self._tokens.border_strong)
        painter.setPen(QtGui.QPen(bd, 1.0))
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(stage, 8.0, 8.0)

        # Subtle top-right stroke badge if strokes are present
        if self._strokes:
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


class RoomToolsPage(QtWidgets.QWidget):
    """Post-presentation & rehearsal review: Live Slide Preview + composited ink + pacing analytics."""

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
        self._rehearsal_running = False
        self._rehearsal_paused = False
        self._follow_live = True
        self._review_slide = 1
        self._live_slide = 1
        self._total_slides = 1
        self._last_snapshot: dict[str, Any] = {}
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
        root.setContentsMargins(0, 8, 0, 12)
        root.setSpacing(14)

        self._top_grid = QtWidgets.QGridLayout()
        self._top_grid.setSpacing(14)
        self._stage_card = self._build_stage_card()
        self._rehearsal_card = self._build_rehearsal_card()
        self._top_grid.addWidget(self._stage_card, 0, 0)
        self._top_grid.addWidget(self._rehearsal_card, 0, 1)
        self._top_grid.setColumnStretch(0, 6)
        self._top_grid.setColumnStretch(1, 5)
        root.addLayout(self._top_grid)
        root.addStretch(1)

    def set_layout_mode(self, mode: str) -> None:
        if mode == self._layout_mode:
            return
        self._layout_mode = mode
        self._top_grid.removeWidget(self._stage_card)
        self._top_grid.removeWidget(self._rehearsal_card)
        if mode == "compact":
            self._top_grid.addWidget(self._stage_card, 0, 0)
            self._top_grid.addWidget(self._rehearsal_card, 1, 0)
            self._top_grid.setColumnStretch(0, 1)
            self._top_grid.setColumnStretch(1, 0)
        else:
            self._top_grid.addWidget(self._stage_card, 0, 0)
            self._top_grid.addWidget(self._rehearsal_card, 0, 1)
            self._top_grid.setColumnStretch(0, 6)
            self._top_grid.setColumnStretch(1, 5)

    def _build_stage_card(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Live Preview & Slide Ink Review",
            "Read-only review of live slides, drawn annotations, timing, and audience activity per slide.",
        )
        status_row = QtWidgets.QHBoxLayout()
        self.phase_badge = PillBadge("Idle", self._tokens, tone="neutral", parent=card)
        self.diff_badge = PillBadge("No Deck Reload", self._tokens, tone="neutral", parent=card)
        self.diff_badge.setVisible(False)
        status_row.addWidget(self.phase_badge)
        status_row.addWidget(self.diff_badge)
        status_row.addStretch(1)
        card.body_layout.addLayout(status_row)

        self.window_lbl = ElidedLabel("Active window: none detected", parent=card)
        self.deck_lbl = ElidedLabel("Deck: auto-discovery active", parent=card)
        self.deck_lbl.setObjectName("MutedLabel")
        card.body_layout.addWidget(self.window_lbl)
        card.body_layout.addWidget(self.deck_lbl)

        self.preview_canvas = SlideInkPreviewCanvas(self._tokens, card)
        card.body_layout.addWidget(self.preview_canvas, 1)

        # Read-only slide review scrubber (never sends OS keys)
        scrub = QtWidgets.QHBoxLayout()
        scrub.setSpacing(8)
        self.prev_review_btn = QtWidgets.QPushButton("◀ Prev", card)
        self.prev_review_btn.setObjectName("ChipBtn")
        self.prev_review_btn.setFixedHeight(32)
        self.prev_review_btn.setToolTip("Inspect previous slide and its ink drawings (read-only)")
        self.prev_review_btn.clicked.connect(lambda: self._step_review_slide(-1))

        self.scrubber_lbl = QtWidgets.QLabel("Slide 1 / ?", card)
        self.scrubber_lbl.setObjectName("MonoLabel")
        self.scrubber_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)

        self.next_review_btn = QtWidgets.QPushButton("Next ▶", card)
        self.next_review_btn.setObjectName("ChipBtn")
        self.next_review_btn.setFixedHeight(32)
        self.next_review_btn.setToolTip("Inspect next slide and its ink drawings (read-only)")
        self.next_review_btn.clicked.connect(lambda: self._step_review_slide(1))

        self.follow_live_btn = TogglePillButton("Follow Live", card)
        self.follow_live_btn.setChecked(True)
        self.follow_live_btn.setFixedHeight(32)
        self.follow_live_btn.setToolTip("Automatically follow the presenter's current live slide")
        self.follow_live_btn.toggled.connect(self._on_follow_live_toggled)

        scrub.addWidget(self.prev_review_btn)
        scrub.addWidget(self.scrubber_lbl, 1)
        scrub.addWidget(self.next_review_btn)
        scrub.addWidget(self.follow_live_btn)
        card.body_layout.addLayout(scrub)

        self.slide_activity_lbl = ElidedLabel("Slide 1 · Time: 00:00 · 0 strokes · 0 Q&A", parent=card)
        self.slide_activity_lbl.setObjectName("MutedLabel")
        card.body_layout.addWidget(self.slide_activity_lbl)

        self.toggles_card = card
        return card

    def _build_rehearsal_card(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Rehearsal Pacing & Activity Summary",
            "Track per-slide pacing, overtime warnings, and session drawing/Q&A activity.",
        )
        self.rehearsal_status = QtWidgets.QLabel("Rehearsal Stopped · 00:00", card)
        self.rehearsal_status.setObjectName("MonoLabel")
        card.body_layout.addWidget(self.rehearsal_status)

        self.pacing_bar = AnimatedProgressBar(self._motion, card)
        self.pacing_bar.setRange(0, 100)
        self.pacing_bar.setValue(0)
        card.body_layout.addWidget(self.pacing_bar)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        self.target_spin = StyledDoubleSpinBox()
        self.target_spin.setRange(0.5, 360.0)
        self.target_spin.setValue(15.0)
        self.target_spin.setSuffix(" min")
        self.target_spin.setMinimumHeight(34)
        cap_field(self.target_spin, 114)
        self.rehearsal_toggle_btn = QtWidgets.QPushButton("Start", card)
        self.rehearsal_toggle_btn.setObjectName("PrimaryBtn")
        self.rehearsal_toggle_btn.setMinimumHeight(34)
        self.rehearsal_toggle_btn.setIcon(get_icon("play", color=self._tokens.text_on_accent))
        self.rehearsal_toggle_btn.clicked.connect(self._toggle_rehearsal_run)
        self.rehearsal_reset_btn = QtWidgets.QPushButton("Reset", card)
        self.rehearsal_reset_btn.setObjectName("ChipBtn")
        self.rehearsal_reset_btn.setMinimumHeight(34)
        self.rehearsal_reset_btn.clicked.connect(lambda: self._rehearsal_cmd("reset"))
        for w in (self.target_spin, self.rehearsal_toggle_btn, self.rehearsal_reset_btn):
            row.addWidget(w)
        row.addStretch(1)
        card.body_layout.addLayout(row)

        kpi_grid = QtWidgets.QGridLayout()
        kpi_grid.setSpacing(8)
        self.kpi_visited = MetricTile("Slides Visited", "0", card)
        self.kpi_strokes = MetricTile("Annotated Slides", "0", card)
        self.kpi_overtime = MetricTile("Pace Status", "On Track", card)
        self.kpi_qa = MetricTile("Q&A Questions", "0", card)
        kpi_grid.addWidget(self.kpi_visited, 0, 0)
        kpi_grid.addWidget(self.kpi_strokes, 0, 1)
        kpi_grid.addWidget(self.kpi_overtime, 1, 0)
        kpi_grid.addWidget(self.kpi_qa, 1, 1)
        card.body_layout.addLayout(kpi_grid)

        self.pacing_chart = RehearsalPacingChart(self._tokens, card)
        card.body_layout.addWidget(self.pacing_chart)
        return card

    def _step_review_slide(self, delta: int) -> None:
        max_slide = max(1, self._total_slides, self._live_slide)
        target = max(1, min(max_slide, self._review_slide + delta))
        self._review_slide = target
        if self._follow_live:
            self._follow_live = False
            self.follow_live_btn.blockSignals(True)
            self.follow_live_btn.setChecked(False)
            self.follow_live_btn.blockSignals(False)
        self._refresh_review_canvas(self._last_snapshot)

    def _on_follow_live_toggled(self, checked: bool) -> None:
        self._follow_live = bool(checked)
        if self._follow_live:
            self._review_slide = self._live_slide
        self._refresh_review_canvas(self._last_snapshot)

    def _sync_rehearsal_toggle_btn(self) -> None:
        if self._rehearsal_running:
            self.rehearsal_toggle_btn.setText("Pause")
            self.rehearsal_toggle_btn.setObjectName("WarnBtn")
            self.rehearsal_toggle_btn.setIcon(get_icon("pause", color=self._tokens.warn_text))
        elif self._rehearsal_paused:
            self.rehearsal_toggle_btn.setText("Resume")
            self.rehearsal_toggle_btn.setObjectName("PrimaryBtn")
            self.rehearsal_toggle_btn.setIcon(get_icon("play", color=self._tokens.text_on_accent))
        else:
            self.rehearsal_toggle_btn.setText("Start")
            self.rehearsal_toggle_btn.setObjectName("PrimaryBtn")
            self.rehearsal_toggle_btn.setIcon(get_icon("play", color=self._tokens.text_on_accent))
        self.rehearsal_toggle_btn.style().unpolish(self.rehearsal_toggle_btn)
        self.rehearsal_toggle_btn.style().polish(self.rehearsal_toggle_btn)

    def _toggle_rehearsal_run(self) -> None:
        self._rehearsal_cmd("pause" if self._rehearsal_running else "start")

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.phase_badge.set_theme(tokens)
        self.diff_badge.set_theme(tokens)
        self.preview_canvas.set_theme(tokens)
        self.pacing_chart.set_theme(tokens)
        self._sync_rehearsal_toggle_btn()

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
        )

        total_label = str(total) if total > 0 else "?"
        mode_tag = "Live" if (self._follow_live and slide_num == self._live_slide) else "Review"
        self.scrubber_lbl.setText(f"Slide {slide_num} / {total_label} ({mode_tag})")
        self.prev_review_btn.setEnabled(slide_num > 1)
        upper = max(total, self._live_slide, 1)
        self.next_review_btn.setEnabled(slide_num < upper)

        # Per-slide rehearsal time, visits, drawers & Q&A count
        reh = as_dict(snapshot.get("rehearsal"))
        slides_stats = [s for s in (reh.get("slides") or []) if isinstance(s, dict)]
        stat = next((s for s in slides_stats if int(s.get("slide") or 0) == slide_num), None)
        sec = float(stat.get("seconds") or 0.0) if stat else 0.0
        visits = int(stat.get("visits") or 0) if stat else 0
        sm, ss = divmod(int(sec), 60)

        drawers = sorted(
            {
                str(s.get("client_name") or s.get("client_id") or "").strip()
                for s in strokes
                if s.get("client_name") or s.get("client_id")
            }
        )
        drawer_note = f" ({', '.join(drawers[:2])})" if drawers else ""

        qa = as_dict(snapshot.get("qa"))
        qa_items = [q for q in (qa.get("questions") or []) if isinstance(q, dict)]
        slide_qa = sum(1 for q in qa_items if int(q.get("slide") or 0) == slide_num)

        title_prefix = f"{title} · " if title else ""
        self.slide_activity_lbl.setText(
            f"{title_prefix}Time {sm:02d}:{ss:02d} · Visits: {visits} · "
            f"{len(strokes)} stroke(s){drawer_note} · {slide_qa} Q&A"
        )
        self.kpi_strokes.set_value(
            str(int(data.get("annotated_slides") or 0)),
            f"{len(strokes)} on slide {slide_num}",
        )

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
                self.phase_badge.setText("Presenting (Slideshow)")
                self.phase_badge.apply_tone("ok", self._tokens)
            elif phase == "deck_open":
                self.phase_badge.setText("Deck Open (Editor)")
                self.phase_badge.apply_tone("warn", self._tokens)
            else:
                self.phase_badge.setText("No Slideshow Active")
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

            deck_obj = as_dict(pres.get("deck"))
            deck_name = str(deck_obj.get("title") or pres.get("deck_name") or "No deck loaded")
            self.deck_lbl.setText(f"Deck: {deck_name} · Live Slide {slide}/{total or '?'}")

            diff_changed = pres.get("changed_slides") or []
            if diff_changed:
                self.diff_badge.setText(f"Reloaded: {len(diff_changed)} slide(s) changed")
                self.diff_badge.apply_tone("info", self._tokens)
                self.diff_badge.setVisible(True)
            else:
                self.diff_badge.setVisible(False)

            reh = as_dict(snapshot.get("rehearsal"))
            elapsed = float(reh.get("elapsed_s") or reh.get("elapsed_seconds") or 0.0)
            target_m = reh.get("target_minutes")
            mins, secs = divmod(int(elapsed), 60)
            running = bool((reh.get("running") or reh.get("active")) and not reh.get("paused"))
            paused = bool(reh.get("paused"))
            self._rehearsal_running = running
            self._rehearsal_paused = paused
            self._sync_rehearsal_toggle_btn()
            state_txt = "Running" if running else ("Paused" if paused else "Stopped")
            self.rehearsal_status.setText(
                f"Rehearsal {state_txt} · {mins:02d}:{secs:02d}"
                + (f" / {target_m:.1f}m target" if isinstance(target_m, (int, float)) else "")
            )
            if isinstance(target_m, (int, float)) and target_m > 0:
                pct = min(100, int((elapsed / (target_m * 60.0)) * 100.0))
                self.pacing_bar.setValueAnimated(pct)
                over = elapsed > (target_m * 60.0)
                self.kpi_overtime.set_value("Overtime" if over else f"{pct}%", f"Target {target_m:.0f}m")
            else:
                self.pacing_bar.setValueAnimated(0)
                self.kpi_overtime.set_value("No Target", "Set target above")

            reh_slides = [s for s in (reh.get("slides") or []) if isinstance(s, dict)]
            self.kpi_visited.set_value(str(len(reh_slides)), f"Live slide {slide}")
            self.pacing_chart.update_slides(reh_slides)

            qa = as_dict(snapshot.get("qa"))
            qa_items = [q for q in (qa.get("questions") or []) if isinstance(q, dict)]
            pending = sum(1 for q in qa_items if str(q.get("status") or "") == "pending")
            self.kpi_qa.set_value(str(len(qa_items)), f"{pending} pending" if pending else "all triaged")

            self._refresh_review_canvas(snapshot)
        finally:
            self._syncing = False

    def _rehearsal_cmd(self, action: str) -> None:
        target = self.target_spin.value()

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Rehearsal: {action}.", "ok")

        self._runner.submit(
            lambda: self._get_backend().control_rehearsal(
                action, target_minutes=target, has_target=(action == "start")
            ),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )
