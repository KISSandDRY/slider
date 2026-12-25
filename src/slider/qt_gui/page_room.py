"""Room & Stage Tools page — active deck/window state, rehearsal pacing, overlay & room guardrails."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from .animations import AnimatedProgressBar, MotionConfig, pulse_card_feedback
from .bridge import CockpitBackend, as_dict
from .charts import RehearsalPacingChart
from .icons import get_icon
from .theme import ThemeTokens
from .widgets import (
    CardFrame,
    ElidedLabel,
    EmptyStateWidget,
    PillBadge,
    StyledDoubleSpinBox,
    cap_field,
)


class RoomToolsPage(QtWidgets.QWidget):
    """Host room monitor: active deck/window, guarded black screen, rehearsal pacing & room flags."""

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
        self._last_thumb_slide = -1
        self._layout_mode = "wide"
        self._rehearsal_running = False
        self._rehearsal_paused = False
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
            "Active Presentation & Deck",
            "Live slideshow vs editor detection, slide preview, and guarded Black Screen.",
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

        self.thumb_stack = QtWidgets.QStackedWidget(card)
        self.thumb_stack.setMinimumHeight(172)
        self.thumb_stack.setMaximumHeight(228)
        self.thumb_empty = EmptyStateWidget(
            "room",
            "No Slide Thumbnail Yet",
            "Open a .pptx, .odp, or .pdf presentation — or load a deck in Settings & Config — to preview slides here.",
            self._tokens,
            parent=self.thumb_stack,
        )
        self.thumb_lbl = QtWidgets.QLabel("", self.thumb_stack)
        self.thumb_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.thumb_lbl.setObjectName("SubCard")
        self.thumb_stack.addWidget(self.thumb_empty)
        self.thumb_stack.addWidget(self.thumb_lbl)
        card.body_layout.addWidget(self.thumb_stack)

        ov_row = QtWidgets.QHBoxLayout()
        ov_row.setSpacing(8)
        self.overlay_badge = PillBadge("Overlay: Ready", self._tokens, tone="ok", parent=card)
        self.overlay_hint = ElidedLabel("Native click-through laser & paint active.", parent=card)
        self.overlay_hint.setObjectName("MutedLabel")
        self.black_btn = QtWidgets.QPushButton("Black Screen", card)
        self.black_btn.setObjectName("ChipBtn")
        self.black_btn.setMinimumHeight(34)
        self.black_btn.setCheckable(True)
        self.black_btn.clicked.connect(self._toggle_black)
        self.panic_btn = QtWidgets.QPushButton("Panic Clear Overlay", card)
        self.panic_btn.setObjectName("WarnBtn")
        self.panic_btn.setMinimumHeight(34)
        self.panic_btn.setIcon(get_icon("eraser", color=self._tokens.warn_text))
        self.panic_btn.clicked.connect(self._panic_clear)
        ov_row.addWidget(self.overlay_badge)
        ov_row.addWidget(self.overlay_hint, 1)
        ov_row.addWidget(self.black_btn)
        ov_row.addWidget(self.panic_btn)
        card.body_layout.addLayout(ov_row)
        self.toggles_card = card
        return card

    def _build_rehearsal_card(self) -> QtWidgets.QWidget:
        card = CardFrame(
            "Rehearsal Pacing & Timer", "Track time per slide against your target duration."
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

        self.pacing_chart = RehearsalPacingChart(self._tokens, card)
        card.body_layout.addWidget(self.pacing_chart)
        return card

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
        self.overlay_badge.set_theme(tokens)
        self.thumb_empty.set_theme(tokens)
        self.pacing_chart.set_theme(tokens)
        self.panic_btn.setIcon(get_icon("eraser", color=tokens.warn_text))
        self._sync_rehearsal_toggle_btn()

    def refresh(self, snapshot: dict[str, Any]) -> None:
        self._syncing = True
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
            slide = int(pres.get("current_slide") or 1)
            total = pres.get("total_slides")
            deck_obj = as_dict(pres.get("deck"))
            deck_name = str(deck_obj.get("title") or pres.get("deck_name") or "No deck loaded")
            self.deck_lbl.setText(f"Deck: {deck_name} · Slide {slide}/{total or '?'}")

            diff_changed = pres.get("changed_slides") or []
            if diff_changed:
                self.diff_badge.setText(f"Reloaded: {len(diff_changed)} slide(s) changed")
                self.diff_badge.apply_tone("info", self._tokens)
                self.diff_badge.setVisible(True)
            else:
                self.diff_badge.setVisible(False)

            in_show = bool(
                pres.get("in_slideshow") or pres.get("is_presenting") or pres.get("is_in_slideshow")
            )
            self.black_btn.setEnabled(in_show)
            self.black_btn.setChecked(bool(pres.get("is_blacked")))
            self.black_btn.setToolTip(
                "Toggle black screen during active slideshow"
                if in_show
                else "Black screen is guarded when not in fullscreen slideshow mode"
            )

            if slide != self._last_thumb_slide:
                self._last_thumb_slide = slide
                thumb = self._get_backend().current_slide_thumbnail()
                if thumb:
                    pix = QtGui.QPixmap()
                    if pix.loadFromData(thumb):
                        scaled = pix.scaled(
                            320,
                            185,
                            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
                            QtCore.Qt.TransformationMode.SmoothTransformation,
                        )
                        self.thumb_lbl.setPixmap(scaled)
                        self.thumb_stack.setCurrentWidget(self.thumb_lbl)
                    else:
                        self.thumb_stack.setCurrentWidget(self.thumb_empty)
                else:
                    self.thumb_stack.setCurrentWidget(self.thumb_empty)

            reh = snapshot.get("rehearsal") or {}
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
            else:
                self.pacing_bar.setValueAnimated(0)
            self.pacing_chart.update_slides(list(reh.get("slides") or []))

            ov = snapshot.get("overlay") or {}
            ov_ok = bool(ov.get("available", True))
            if ov_ok:
                self.overlay_badge.setText(f"Overlay: {ov.get('backend') or 'Active'}")
                self.overlay_badge.apply_tone("ok", self._tokens)
                self.overlay_hint.setText("Native click-through laser & paint active.")
            else:
                self.overlay_badge.setText("Overlay Unavailable")
                self.overlay_badge.apply_tone("warn", self._tokens)
                self.overlay_hint.setText(
                    "Fallback to browser ink active (compositor rejected native overlay)."
                )
        finally:
            self._syncing = False

    def _toggle_black(self, checked: bool) -> None:
        if self._syncing:
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify("Black screen ON." if checked else "Black screen OFF.", "info")

        self._runner.submit(
            lambda: self._get_backend().set_black_screen(checked),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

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

    def _panic_clear(self) -> None:
        def _done(c: Any) -> None:
            pulse_card_feedback(self.toggles_card, self._motion)
            self._on_mutated()
            self._notify(f"Cleared overlay & {c} stroke(s).", "warn")

        self._runner.submit(
            lambda: self._get_backend().panic_clear_overlay(),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _on_flag_toggled(self, key: str, checked: bool) -> None:
        if self._syncing:
            return
        fn = (
            (lambda: self._get_backend().set_qa_enabled(checked))
            if key == "qa"
            else (lambda: self._get_backend().set_feature_flag(key, checked))
        )

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Updated {key}: {'ON' if checked else 'OFF'}.", "info")

        self._runner.submit(fn, on_done=_done, on_error=lambda e: self._notify(e, "err"))
