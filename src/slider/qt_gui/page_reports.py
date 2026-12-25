"""Q&A Moderation, Rehearsal Analytics, Moderation Audit & Scoped Report Exporter page."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6 import QtCore, QtWidgets

from .animations import AnimatedStackedWidget, MotionConfig
from .bridge import CockpitBackend
from .charts import RehearsalPacingChart
from .icons import get_icon, qt_text
from .theme import ThemeTokens
from .widgets import (
    AnimatedCheckBox,
    CardFrame,
    EmptyStateWidget,
    SegmentedControl,
    StyledComboBox,
    configure_table_headers,
)


class _StageTabsAdapter:
    """QTabWidget-compatible adapter over our animated SegmentedControl + AnimatedStackedWidget."""

    def __init__(
        self,
        seg: SegmentedControl,
        stack: AnimatedStackedWidget,
        keys: list[str],
        labels: list[str],
    ) -> None:
        self._seg = seg
        self._stack = stack
        self._keys = keys
        self._labels = labels

    def count(self) -> int:
        return self._stack.count()

    def tabText(self, index: int) -> str:
        if 0 <= index < len(self._labels):
            return self._labels[index]
        return ""

    def currentIndex(self) -> int:
        return self._stack.currentIndex()

    def setCurrentIndex(self, index: int) -> None:
        if 0 <= index < len(self._keys):
            self._seg.set_current(self._keys[index], emit=False)
            self._stack.setCurrentIndexAnimated(index)


class ReportsQaPage(QtWidgets.QWidget):
    """Unified Q&A moderation queue, rehearsal breakdown, audit log & MD/JSON/CSV report exporter."""

    def __init__(
        self,
        backend_getter: Callable[[], CockpitBackend],
        tokens: ThemeTokens,
        task_runner: Any,
        notify: Callable[[str, str], None],
        on_state_mutated: Callable[[], None],
        parent: QtWidgets.QWidget | None = None,
        *,
        motion: MotionConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_backend = backend_getter
        self._tokens = tokens
        self._runner = task_runner
        self._notify = notify
        self._on_mutated = on_state_mutated
        self._motion = motion or MotionConfig()
        self._build_ui()

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(12)

        title = QtWidgets.QLabel("Stage", self)
        title.setObjectName("PageTitle")
        root.addWidget(title)

        self._tab_keys: list[str] = ["qa", "rehearsal", "moderation", "reports"]
        self._tab_labels: list[str] = [
            qt_text("Live Q&A"),
            "Analytics",
            "Moderation",
            "Reports",
        ]
        self._seg_host = QtWidgets.QHBoxLayout()
        self._seg_host.setContentsMargins(0, 0, 0, 0)
        root.addLayout(self._seg_host)

        self._pages_stack = AnimatedStackedWidget(self._motion, self)
        self._pages_stack.addWidget(self._build_qa_tab())
        self._pages_stack.addWidget(self._build_rehearsal_tab())
        self._pages_stack.addWidget(self._build_moderation_tab())
        self._pages_stack.addWidget(self._build_exporter_tab())
        root.addWidget(self._pages_stack, 1)

        self._rebuild_tab_bar(active_idx=0)

    def _rebuild_tab_bar(self, *, active_idx: int = 0) -> None:
        old = getattr(self, "stage_seg", None)
        if old is not None:
            self._seg_host.removeWidget(old)
            old.hide()
            old.setParent(None)
            old.deleteLater()
        items = list(zip(self._tab_keys, self._tab_labels, strict=True))
        self.stage_seg = SegmentedControl(items, self._motion, self._tokens, self)
        self.stage_seg.selectionChanged.connect(self._on_stage_tab_selected)
        self._seg_host.addWidget(self.stage_seg, 1)
        self.tabs = _StageTabsAdapter(
            self.stage_seg, self._pages_stack, self._tab_keys, self._tab_labels
        )
        if 0 <= active_idx < len(self._tab_keys):
            self.stage_seg.set_current(self._tab_keys[active_idx], emit=False)
            self._pages_stack.setCurrentIndex(active_idx)

    def _on_stage_tab_selected(self, key: str) -> None:
        if key in self._tab_keys:
            self._pages_stack.setCurrentIndexAnimated(self._tab_keys.index(key))

    def attach_stage_tab(self, stage_widget: QtWidgets.QWidget) -> None:
        """Embed Active Stage & Pacing as the leading tab so Stage & Reports are unified."""
        self._tab_keys.insert(0, "stage")
        self._tab_labels.insert(0, qt_text("Stage & Pacing"))
        self._pages_stack.insertWidget(0, stage_widget)
        self._rebuild_tab_bar(active_idx=0)

    def _build_qa_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setSpacing(10)

        top = QtWidgets.QHBoxLayout()
        top.setSpacing(6)
        self.qa_summary = QtWidgets.QLabel("Q&A Disabled · 0 questions")
        self.qa_summary.setObjectName("MutedLabel")
        top.addWidget(self.qa_summary, 1)
        for label, act in (
            ("Approve", "approve"),
            ("Decline", "decline"),
            ("Pin", "pin"),
            ("Mark Answered", "answer"),
            ("Dismiss", "dismiss"),
        ):
            btn = QtWidgets.QPushButton(label)
            btn.setObjectName("ChipBtn")
            btn.clicked.connect(lambda _c=False, a=act: self._moderate_selected_qa(a))
            top.addWidget(btn)
        lay.addLayout(top)

        self.qa_stack = QtWidgets.QStackedWidget(w)
        self.qa_empty = EmptyStateWidget(
            "help",
            "No Audience Questions Yet",
            "Enable Live Audience Q&A to let audience phones (even muted viewers) submit and upvote questions.",
            self._tokens,
            action_label="Enable Live Q&A",
            on_action=self._enable_qa_quick,
            parent=self.qa_stack,
        )
        self.qa_table = QtWidgets.QTableWidget(0, 6, self.qa_stack)
        self.qa_table.setHorizontalHeaderLabels(
            ["Status", "Votes", "Author", "Tag", "Slide", "Question"]
        )
        configure_table_headers(
            self.qa_table.horizontalHeader(),
            stretch_col=5,
            initial_widths={0: 95, 1: 68, 2: 120, 3: 90, 4: 68},
        )
        self.qa_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.qa_table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.qa_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.qa_table.verticalHeader().setVisible(False)
        self.qa_stack.addWidget(self.qa_empty)
        self.qa_stack.addWidget(self.qa_table)
        lay.addWidget(self.qa_stack, 1)
        return w

    def _build_rehearsal_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setSpacing(10)

        self.reh_chart = RehearsalPacingChart(self._tokens, w)
        lay.addWidget(self.reh_chart)

        self.reh_stack = QtWidgets.QStackedWidget(w)
        self.reh_empty = EmptyStateWidget(
            "play",
            "No Rehearsal Timing Recorded",
            "Start a rehearsal session to record time spent per slide and spot pacing bottlenecks.",
            self._tokens,
            action_label="Start Rehearsal",
            on_action=self._start_rehearsal_quick,
            parent=self.reh_stack,
        )
        self.reh_table = QtWidgets.QTableWidget(0, 4, self.reh_stack)
        self.reh_table.setHorizontalHeaderLabels(["Slide", "Visits", "Total (s)", "Status"])
        configure_table_headers(
            self.reh_table.horizontalHeader(),
            stretch_col=3,
            initial_widths={0: 110, 1: 80, 2: 105},
        )
        self.reh_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.reh_table.verticalHeader().setVisible(False)
        self.reh_stack.addWidget(self.reh_empty)
        self.reh_stack.addWidget(self.reh_table)
        lay.addWidget(self.reh_stack, 1)
        return w

    def _build_moderation_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        self.mod_stack = QtWidgets.QStackedWidget(w)
        self.mod_empty = EmptyStateWidget(
            "shield",
            "No Moderation Events Recorded",
            "Client mutes, bans, role changes, paint wipes, and Q&A triage actions are audited here automatically.",
            self._tokens,
            parent=self.mod_stack,
        )
        self.mod_table = QtWidgets.QTableWidget(0, 4, self.mod_stack)
        self.mod_table.setHorizontalHeaderLabels(["Time", "Action", "Target", "Details"])
        configure_table_headers(
            self.mod_table.horizontalHeader(),
            stretch_col=3,
            initial_widths={0: 110, 1: 120, 2: 140},
        )
        self.mod_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.mod_table.verticalHeader().setVisible(False)
        self.mod_stack.addWidget(self.mod_empty)
        self.mod_stack.addWidget(self.mod_table)
        lay.addWidget(self.mod_stack, 1)
        return w

    def _build_exporter_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 8)
        lay.setSpacing(10)

        card = CardFrame(
            "Scoped Session Report Exporter",
            "Generate schema-versioned Markdown, JSON, or CSV reports with IP/MAC PII redaction (0600 file permissions).",
        )
        ctrl = QtWidgets.QHBoxLayout()
        ctrl.setSpacing(10)
        self.scope_combo = StyledComboBox(min_width=120, max_width=160)
        self.scope_combo.addItems(["combined", "qa", "rehearsal", "moderation"])
        self.fmt_combo = StyledComboBox(min_width=84, max_width=110)
        self.fmt_combo.addItems(["md", "json", "csv"])
        self.redact_chk = AnimatedCheckBox(
            qt_text("Redact IPs & MACs (recommended)"), motion=self._motion
        )
        self.redact_chk.setChecked(True)
        save_btn = QtWidgets.QPushButton("Export File…")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.setMinimumHeight(34)
        save_btn.setIcon(get_icon("export", color=self._tokens.text_on_accent))
        save_btn.clicked.connect(self._save_report)
        for item in (
            QtWidgets.QLabel("Scope:"),
            self.scope_combo,
            QtWidgets.QLabel("Format:"),
            self.fmt_combo,
            self.redact_chk,
        ):
            ctrl.addWidget(item)
        ctrl.addStretch(1)
        ctrl.addWidget(save_btn)
        card.body_layout.addLayout(ctrl)

        prev_hdr = QtWidgets.QHBoxLayout()
        prev_hdr.setSpacing(8)
        prev_lbl = QtWidgets.QLabel("REPORT PREVIEW", card)
        prev_lbl.setObjectName("SectionEyebrow")
        preview_btn = QtWidgets.QPushButton("Generate Preview", card)
        preview_btn.setObjectName("ChipBtn")
        preview_btn.setMinimumHeight(34)
        preview_btn.clicked.connect(self._preview_report)
        self._copy_report_btn = QtWidgets.QPushButton("Copy", card)
        self._copy_report_btn.setObjectName("ChipBtn")
        self._copy_report_btn.setMinimumHeight(34)
        self._copy_report_btn.setIcon(get_icon("copy", color=self._tokens.text))
        self._copy_report_btn.clicked.connect(self._copy_report)
        prev_hdr.addWidget(prev_lbl)
        prev_hdr.addStretch(1)
        prev_hdr.addWidget(preview_btn)
        prev_hdr.addWidget(self._copy_report_btn)
        card.body_layout.addLayout(prev_hdr)

        self.report_preview = QtWidgets.QPlainTextEdit()
        self.report_preview.setReadOnly(True)
        self.report_preview.setPlaceholderText(
            "Click 'Generate Preview' to inspect your scoped Markdown, JSON, or CSV report before exporting…"
        )
        card.body_layout.addWidget(self.report_preview, 1)
        lay.addWidget(card, 1)
        return w

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        if hasattr(self, "stage_seg"):
            self.stage_seg.set_theme(tokens)
        if hasattr(self, "_copy_report_btn"):
            self._copy_report_btn.setIcon(get_icon("copy", color=tokens.text))
        self.reh_chart.set_theme(tokens)
        self.qa_empty.set_theme(tokens)
        self.reh_empty.set_theme(tokens)
        self.mod_empty.set_theme(tokens)

    def _enable_qa_quick(self) -> None:
        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify("Live Audience Q&A enabled.", "ok")

        self._runner.submit(
            lambda: self._get_backend().set_qa_enabled(True),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _start_rehearsal_quick(self) -> None:
        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify("Rehearsal timer started.", "ok")

        self._runner.submit(
            lambda: self._get_backend().control_rehearsal("start"),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def refresh(self, snapshot: dict[str, Any]) -> None:
        qa = snapshot.get("qa") or {}
        questions = (
            list(qa.get("items") or []) + list(qa.get("questions") or []) + list(qa.get("pending") or [])
        )
        seen_ids: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for q in questions:
            if not isinstance(q, dict):
                continue
            qid = str(q.get("id") or "")
            if qid and qid not in seen_ids:
                seen_ids.add(qid)
                deduped.append(q)
        qa_on = bool(qa.get("enabled"))
        self.qa_summary.setText(f"Q&A {'Enabled' if qa_on else 'Disabled'} · {len(deduped)} question(s)")
        if self.qa_empty.action_btn is not None:
            self.qa_empty.action_btn.setVisible(not qa_on)
        self.qa_stack.setCurrentWidget(self.qa_table if deduped else self.qa_empty)
        self.qa_table.setRowCount(len(deduped))
        for r, q in enumerate(deduped):
            qid = str(q.get("id") or "")
            status = str(q.get("status") or ("pinned" if q.get("pinned") else "approved"))
            vals = [
                status,
                str(q.get("upvotes", q.get("votes", 0))),
                str(q.get("author") or "Anonymous"),
                ", ".join(q.get("tags") or []) or str(q.get("tag") or "-"),
                str(q.get("slide_num") or q.get("slide") or "-"),
                str(q.get("text") or ""),
            ]
            for col, text in enumerate(vals):
                item = QtWidgets.QTableWidgetItem(text)
                if col == 0:
                    item.setData(QtCore.Qt.ItemDataRole.UserRole, qid)
                self.qa_table.setItem(r, col, item)

        reh = snapshot.get("rehearsal") or {}
        slides = [s for s in (reh.get("slides") or []) if isinstance(s, dict)]
        self.reh_chart.update_slides(slides)
        self.reh_stack.setCurrentWidget(self.reh_table if slides else self.reh_empty)
        self.reh_table.setRowCount(len(slides))
        for r, s in enumerate(slides):
            vals = [
                f"Slide {s.get('slide', r + 1)}",
                str(s.get("visits", 1)),
                f"{float(s.get('seconds') or s.get('total_seconds') or 0.0):.1f}s",
                "Overtime" if s.get("overtime") else "On pace",
            ]
            for col, text in enumerate(vals):
                self.reh_table.setItem(r, col, QtWidgets.QTableWidgetItem(text))

        events = [e for e in (snapshot.get("moderation_events") or []) if isinstance(e, dict)]
        self.mod_stack.setCurrentWidget(self.mod_table if events else self.mod_empty)
        self.mod_table.setRowCount(len(events))
        for r, ev in enumerate(events):
            vals = [
                str(ev.get("time") or ev.get("timestamp") or ""),
                str(ev.get("action") or ""),
                str(ev.get("target") or ""),
                str(ev.get("detail") or ev.get("reason") or ""),
            ]
            for col, text in enumerate(vals):
                self.mod_table.setItem(r, col, QtWidgets.QTableWidgetItem(text))

    def _moderate_selected_qa(self, action: str) -> None:
        row = self.qa_table.currentRow()
        if row < 0:
            self._notify("Select a question first.", "warn")
            return
        item = self.qa_table.item(row, 0)
        qid = str(item.data(QtCore.Qt.ItemDataRole.UserRole) or "") if item else ""
        if not qid:
            return

        def _done(_r: Any) -> None:
            self._on_mutated()
            self._notify(f"Q&A {action} applied.", "ok")

        self._runner.submit(
            lambda: self._get_backend().moderate_qa(qid, action),
            on_done=_done,
            on_error=lambda e: self._notify(e, "err"),
        )

    def _preview_report(self) -> None:
        scope = self.scope_combo.currentText()
        fmt = self.fmt_combo.currentText()
        redact = self.redact_chk.isChecked()
        self._runner.submit(
            lambda: self._get_backend().export_report(scope=scope, fmt=fmt, redact=redact),
            on_done=lambda res: self.report_preview.setPlainText(res[0]),
            on_error=lambda e: self._notify(f"Report error: {e}", "err"),
        )

    def _copy_report(self) -> None:
        text = self.report_preview.toPlainText()
        if not text:
            self._preview_report()
            return
        QtWidgets.QApplication.clipboard().setText(text)
        self._notify("Copied report to clipboard.", "ok")

    def _save_report(self) -> None:
        scope = self.scope_combo.currentText()
        fmt = self.fmt_combo.currentText()
        redact = self.redact_chk.isChecked()
        ext_map = {"md": "Markdown (*.md)", "json": "JSON (*.json)", "csv": "CSV (*.csv)"}
        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Export Scoped Session Report",
            f"slider-{scope}-report.{fmt}",
            ext_map.get(fmt, "All Files (*)"),
        )
        if not dest:
            return

        def _done(res: Any) -> None:
            self.report_preview.setPlainText(res[0])
            self._notify(f"Saved report to {res[1]}", "ok")

        self._runner.submit(
            lambda: self._get_backend().export_report(
                scope=scope, fmt=fmt, redact=redact, dest=Path(dest)
            ),
            on_done=_done,
            on_error=lambda e: self._notify(f"Export failed: {e}", "err"),
        )
