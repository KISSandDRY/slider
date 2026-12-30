"""Logs & Live QPainter Smooth Telemetry page with local latency probe, clean axes & empty states."""

from __future__ import annotations

from collections.abc import Callable
import logging
from pathlib import Path
import time
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from .._search import normalize_search_mode
from .animations import MotionConfig
from .bridge import CockpitBackend, InProcessBackend, as_dict
from .charts import EncodeHistogramChart, FpsBandwidthChart, RttJitterChart
from .icons import get_icon
from .models import LogsListModel
from .theme import ThemeTokens, parse_qcolor
from .widgets import (
    EmptyStateWidget,
    MetricTile,
    SegmentedControl,
    StyledComboBox,
    ToggleSwitch,
    attach_search_icon,
    cap_field,
    configure_table_headers,
    confirm_danger,
    update_search_icon_theme,
)

LOG_SEARCH_MODES: tuple[tuple[str, str], ...] = (
    ("regular", "Regular"),
    ("fuzzy", "Fuzzy"),
)


class LogsTelemetryPage(QtWidgets.QWidget):
    """Combined Live Telemetry Dashboard (native QPainter smooth charts) and Spooled Log Viewer."""

    def __init__(
        self,
        backend_getter: Callable[[], CockpitBackend],
        tokens: ThemeTokens,
        task_runner: Any,
        notify: Callable[[str, str], None],
        parent: QtWidgets.QWidget | None = None,
        *,
        motion: MotionConfig | None = None,
    ) -> None:
        super().__init__(parent)
        self._get_backend = backend_getter
        self._tokens = tokens
        self._runner = task_runner
        self._notify = notify
        self._motion = motion or MotionConfig()
        self._last_log_seq = 0
        self._auto_scrolling_logs = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(12)

        hdr = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("Logs & Live Telemetry", self)
        title.setObjectName("PageTitle")
        hdr.addWidget(title, 1)
        root.addLayout(hdr)

        self.tabs = QtWidgets.QTabWidget(self)
        self.tabs.addTab(self._build_telemetry_tab(), "Live Telemetry Charts")
        self.tabs.addTab(self._build_logs_tab(), "Spooled Server Logs")
        root.addWidget(self.tabs, 1)

    def _build_telemetry_tab(self) -> QtWidgets.QWidget:
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        body = QtWidgets.QWidget()
        scroll.setWidget(body)
        lay = QtWidgets.QVBoxLayout(body)
        lay.setContentsMargins(0, 4, 0, 8)
        lay.setSpacing(12)

        top_bar = QtWidgets.QHBoxLayout()
        top_bar.setContentsMargins(0, 0, 0, 0)
        top_bar.addStretch(1)
        self.probe_btn = QtWidgets.QPushButton("Run Local Latency Probe", body)
        self.probe_btn.setObjectName("ChipBtn")
        self.probe_btn.setIcon(get_icon("pulse", color=self._tokens.info))
        self.probe_btn.clicked.connect(self._run_latency_probe)
        top_bar.addWidget(self.probe_btn)
        lay.addLayout(top_bar)

        kpi_row = QtWidgets.QHBoxLayout()
        kpi_row.setSpacing(10)
        self.kpi_rtt = MetricTile("Avg RTT / Jitter", "--")
        self.kpi_fps = MetricTile("Preview FPS", "0.0")
        self.kpi_bw = MetricTile("Bandwidth", "0 KB/s")
        self.kpi_bp = MetricTile("Backpressure / Drops", "0")
        self.kpi_rl = MetricTile("Rate Limits / Strokes", "0")
        for tile in (self.kpi_rtt, self.kpi_fps, self.kpi_bw, self.kpi_bp, self.kpi_rl):
            kpi_row.addWidget(tile, 1)
        lay.addLayout(kpi_row)

        charts_grid = QtWidgets.QGridLayout()
        charts_grid.setSpacing(12)
        self.rtt_chart = RttJitterChart(self._tokens, body, motion=self._motion)
        self.encode_chart = EncodeHistogramChart(self._tokens, body, motion=self._motion)
        self.fps_chart = FpsBandwidthChart(self._tokens, body, motion=self._motion)
        charts_grid.addWidget(self.rtt_chart, 0, 0)
        charts_grid.addWidget(self.encode_chart, 0, 1)
        charts_grid.addWidget(self.fps_chart, 1, 0, 1, 2)
        lay.addLayout(charts_grid)

        lbl = QtWidgets.QLabel("Per-Client RTT, EWMA Jitter & Transport", body)
        lbl.setObjectName("CardTitle")
        lay.addWidget(lbl)

        self.client_rtt_stack = QtWidgets.QStackedWidget(body)
        self.client_rtt_stack.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Expanding,
            QtWidgets.QSizePolicy.Policy.MinimumExpanding,
        )
        self.client_rtt_empty = EmptyStateWidget(
            "wifi",
            "No Client RTT Samples Yet",
            "Connect a phone/tablet or click 'Run Local Latency Probe' above to measure round-trip latency.",
            self._tokens,
            parent=self.client_rtt_stack,
        )
        self.client_rtt_stack.setMinimumHeight(
            max(168, self.client_rtt_empty.minimumSizeHint().height() + 12)
        )
        self.client_rtt_table = QtWidgets.QTableWidget(0, 5, self.client_rtt_stack)
        self.client_rtt_table.setHorizontalHeaderLabels(
            ["Client IP", "Transport", "Last RTT (ms)", "Avg RTT (ms)", "EWMA Jitter (ms)"]
        )
        configure_table_headers(
            self.client_rtt_table.horizontalHeader(),
            stretch_col=4,
            initial_widths={0: 140, 1: 95, 2: 115, 3: 115},
        )
        self.client_rtt_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.client_rtt_table.verticalHeader().setVisible(False)
        self.client_rtt_stack.addWidget(self.client_rtt_empty)
        self.client_rtt_stack.addWidget(self.client_rtt_table)
        lay.addWidget(self.client_rtt_stack)
        return scroll

    def _build_logs_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 8)
        lay.setSpacing(10)

        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(8)
        self.level_combo = StyledComboBox(min_width=96, max_width=128)
        self.level_combo.addItems(["ALL", "DEBUG", "INFO", "WARNING", "ERROR"])
        self.level_combo.currentTextChanged.connect(lambda _t: self.reload_logs(full=True))

        self.log_search = QtWidgets.QLineEdit()
        self.log_search.setPlaceholderText("Filter logs… (Ctrl+F)")
        self.log_search.setMinimumWidth(210)
        cap_field(self.log_search, 340)
        attach_search_icon(self.log_search, self._tokens)
        self.log_search.textChanged.connect(lambda _t: self.reload_logs(full=True))

        self.log_search_mode_seg = SegmentedControl(
            LOG_SEARCH_MODES,
            self._motion,
            self._tokens,
            w,
            compact=True,
        )
        self.log_search_mode_seg.setToolTip("Switch between exact substring and fuzzy log search")
        self.log_search_mode_seg.selectionChanged.connect(lambda _k: self.reload_logs(full=True))

        self.wrap_chk = ToggleSwitch("Wrap Lines", motion=self._motion)
        self.wrap_chk.toggled.connect(self._on_wrap_toggled)
        self.lock_chk = ToggleSwitch("Lock Latest", motion=self._motion)
        self.lock_chk.setChecked(True)
        self.trace_chk = ToggleSwitch("Trace SSE / WS", motion=self._motion)
        trace_logger = logging.getLogger("slider.trace")
        self.trace_chk.setChecked(trace_logger.level <= logging.INFO)
        self.trace_chk.setToolTip("Log live WebSocket and Server-Sent Events frames into Logs")
        self.trace_chk.toggled.connect(self._toggle_trace)

        clear_btn = QtWidgets.QPushButton("Clear Logs")
        clear_btn.setObjectName("DangerBtn")
        clear_btn.clicked.connect(self._clear_logs)
        export_btn = QtWidgets.QPushButton("Export .log")
        export_btn.setObjectName("ChipBtn")
        export_btn.setIcon(get_icon("export", color=self._tokens.text))
        export_btn.clicked.connect(self._export_logs)

        for item in (
            QtWidgets.QLabel("Level:"),
            self.level_combo,
            self.log_search,
            self.log_search_mode_seg,
        ):
            bar.addWidget(item)
        bar.addStretch(1)
        bar.addWidget(export_btn)
        bar.addWidget(clear_btn)
        lay.addLayout(bar)

        toggles_row = QtWidgets.QHBoxLayout()
        toggles_row.setSpacing(14)
        toggles_row.addWidget(self.wrap_chk)
        toggles_row.addWidget(self.lock_chk)
        toggles_row.addWidget(self.trace_chk)
        toggles_row.addStretch(1)
        lay.addLayout(toggles_row)

        self.logs_stack = QtWidgets.QStackedWidget(w)
        self.logs_empty = EmptyStateWidget(
            "logs",
            "No Matching Log Entries",
            "Server startup, client requests, mode changes, and warnings will stream here in real time.",
            self._tokens,
            parent=self.logs_stack,
        )
        self.logs_model = LogsListModel(parent=self)
        self._oldest_log_seq = 0
        self._has_older_logs = False
        self._loading_older = False
        self.logs_view = QtWidgets.QPlainTextEdit(self.logs_stack)
        self.logs_view.setProperty("noHoverAnim", True)
        self.logs_view.setReadOnly(True)
        self.logs_view.setMaximumBlockCount(2000)
        self.logs_view.setLineWrapMode(QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap)
        self.logs_view.setTextInteractionFlags(
            QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
            | QtCore.Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.logs_view.setFont(QtGui.QFont("JetBrains Mono, Cascadia Mono, Consolas, monospace", 10))
        self.logs_view.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.logs_view.customContextMenuRequested.connect(self._show_logs_context_menu)
        log_vbar = self.logs_view.verticalScrollBar()
        log_vbar.valueChanged.connect(self._on_logs_scroll_changed)
        log_vbar.sliderPressed.connect(self._on_logs_user_scroll_start)
        self.logs_stack.addWidget(self.logs_empty)
        self.logs_stack.addWidget(self.logs_view)
        lay.addWidget(self.logs_stack, 1)
        return w

    def _copy_all_visible_logs(self) -> None:
        QtWidgets.QApplication.clipboard().setText(self.logs_view.toPlainText())
        self._notify("Copied visible logs to clipboard.", "ok")

    def _show_logs_context_menu(self, pos: QtCore.QPoint) -> None:
        menu = self.logs_view.createStandardContextMenu(pos)
        menu.addSeparator()
        copy_all = menu.addAction("Copy All Visible Logs")
        copy_all.triggered.connect(self._copy_all_visible_logs)
        menu.exec(self.logs_view.mapToGlobal(pos))

    def _format_log_entry_line(self, entry: dict[str, Any]) -> tuple[str, str]:
        ts = str(entry.get("time") or entry.get("ts") or "")
        lvl = str(entry.get("level") or "INFO").upper()
        logger_name = str(entry.get("logger") or entry.get("name") or "")
        msg = str(entry.get("message") or entry.get("text") or "")
        if ts and logger_name:
            line = f"{ts} [{lvl:<7}] {logger_name}: {msg}"
        elif ts:
            line = f"{ts} [{lvl:<7}] {msg}"
        else:
            line = f"[{lvl:<7}] {msg}"
        return line, lvl

    def _level_text_format(self, level: str) -> QtGui.QTextCharFormat:
        fmt = QtGui.QTextCharFormat()
        lvl = (level or "INFO").upper()
        if lvl in ("ERROR", "CRITICAL"):
            fmt.setForeground(parse_qcolor(self._tokens.err_text, QtGui))
        elif lvl == "WARNING":
            fmt.setForeground(parse_qcolor(self._tokens.warn_text, QtGui))
        elif lvl == "DEBUG":
            fmt.setForeground(parse_qcolor(self._tokens.muted, QtGui))
        else:
            fmt.setForeground(parse_qcolor(self._tokens.text, QtGui))
        return fmt

    def _insert_colored_log_entry(self, cursor: QtGui.QTextCursor, entry: dict[str, Any]) -> None:
        ts = str(entry.get("time") or entry.get("ts") or "")
        lvl = str(entry.get("level") or "INFO").upper()
        logger_name = str(entry.get("logger") or entry.get("name") or "")
        msg = str(entry.get("message") or entry.get("text") or "")

        ts_fmt = QtGui.QTextCharFormat()
        ts_fmt.setForeground(parse_qcolor(self._tokens.muted, QtGui))

        lvl_fmt = QtGui.QTextCharFormat()
        lvl_fmt.setFontWeight(QtGui.QFont.Weight.DemiBold)
        if lvl in ("ERROR", "CRITICAL"):
            lvl_fmt.setForeground(parse_qcolor(self._tokens.err_text, QtGui))
        elif lvl == "WARNING":
            lvl_fmt.setForeground(parse_qcolor(self._tokens.warn_text, QtGui))
        elif lvl == "DEBUG":
            lvl_fmt.setForeground(parse_qcolor(self._tokens.muted, QtGui))
        else:
            lvl_fmt.setForeground(parse_qcolor(self._tokens.info_text, QtGui))

        mod_fmt = QtGui.QTextCharFormat()
        mod_fmt.setForeground(parse_qcolor(self._tokens.accent_text, QtGui))

        msg_fmt = QtGui.QTextCharFormat()
        if lvl in ("ERROR", "CRITICAL"):
            msg_fmt.setForeground(parse_qcolor(self._tokens.err_text, QtGui))
        elif lvl == "DEBUG":
            msg_fmt.setForeground(parse_qcolor(self._tokens.muted, QtGui))
        else:
            msg_fmt.setForeground(parse_qcolor(self._tokens.text, QtGui))

        if ts:
            cursor.insertText(f"{ts} ", ts_fmt)
        cursor.insertText(f"[{lvl:<7}] ", lvl_fmt)
        if logger_name:
            cursor.insertText(f"{logger_name}: ", mod_fmt)
        cursor.insertText(msg, msg_fmt)

    def _append_entries_to_editor(self, entries: list[dict[str, Any]], *, replace: bool) -> None:
        vbar = self.logs_view.verticalScrollBar()
        prev_val = vbar.value()
        had_selection = self.logs_view.textCursor().hasSelection()
        self._auto_scrolling_logs = True
        try:
            if replace:
                self.logs_view.clear()
            cursor = self.logs_view.textCursor()
            cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
            has_existing = bool(self.logs_view.document().characterCount() > 1)
            for idx, entry in enumerate(entries):
                if has_existing or idx > 0:
                    cursor.insertBlock()
                self._insert_colored_log_entry(cursor, entry)
            if self.lock_chk.isChecked() and not had_selection:
                vbar.setValue(vbar.maximum())
            elif not replace:
                vbar.setValue(prev_val)
        finally:
            self._auto_scrolling_logs = False

    def _on_logs_user_scroll_start(self) -> None:
        if self.lock_chk.isChecked():
            self.lock_chk.setChecked(False)

    def _on_logs_scroll_changed(self, value: int) -> None:
        if self._auto_scrolling_logs:
            return
        vbar = self.logs_view.verticalScrollBar()
        if vbar.maximum() > 0 and value < (vbar.maximum() - 4) and self.lock_chk.isChecked():
            self.lock_chk.setChecked(False)
        if value <= 24 and self._has_older_logs and not self._loading_older and self._oldest_log_seq > 1:
            self._load_older_logs()

    def _load_older_logs(self) -> None:
        if self._loading_older or not self._has_older_logs or self._oldest_log_seq <= 1:
            return
        self._loading_older = True
        level = self.level_combo.currentText()
        query = self.log_search.text().strip()
        fuzzy = self.log_search_mode_seg.current_key() == "fuzzy"
        before_seq = self._oldest_log_seq

        def _work() -> dict[str, Any]:
            return self._get_backend().get_logs(
                since=0, before=before_seq, level=level, query=query, fuzzy=fuzzy, limit=250
            )

        def _done(page: Any) -> None:
            self._loading_older = False
            if not isinstance(page, dict):
                return
            older = [e for e in (page.get("entries") or []) if isinstance(e, dict)]
            self._has_older_logs = bool(page.get("has_older", False))
            if not older:
                return
            new_oldest = int(page.get("oldest_seq") or 0)
            if new_oldest > 0:
                self._oldest_log_seq = new_oldest
            elif older and older[0].get("seq"):
                self._oldest_log_seq = int(older[0]["seq"])
            vbar = self.logs_view.verticalScrollBar()
            old_max = vbar.maximum()
            old_val = vbar.value()
            merged = older + list(self.logs_model._entries)
            self.logs_model.replace_entries(merged)
            self._auto_scrolling_logs = True
            try:
                self.logs_view.clear()
                cur = self.logs_view.textCursor()
                for idx, entry in enumerate(merged):
                    if idx > 0:
                        cur.insertBlock()
                    self._insert_colored_log_entry(cur, entry)
                delta = max(0, vbar.maximum() - old_max)
                vbar.setValue(old_val + delta)
            finally:
                self._auto_scrolling_logs = False

        def _err(_msg: str) -> None:
            self._loading_older = False

        self._runner.submit(_work, on_done=_done, on_error=_err)

    def _scroll_logs_to_bottom(self) -> None:
        self._auto_scrolling_logs = True
        try:
            vbar = self.logs_view.verticalScrollBar()
            vbar.setValue(vbar.maximum())
        finally:
            self._auto_scrolling_logs = False

    def set_default_search_mode(self, mode: str) -> None:
        norm = normalize_search_mode(mode)
        if self.log_search_mode_seg.current_key() != norm:
            self.log_search_mode_seg.set_current(norm, emit=False)
            self.reload_logs(full=True)

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        update_search_icon_theme(self.log_search, tokens)
        self.log_search_mode_seg.set_theme(tokens)
        self.rtt_chart.set_theme(tokens)
        self.encode_chart.set_theme(tokens)
        self.fps_chart.set_theme(tokens)
        self.client_rtt_empty.set_theme(tokens)
        self.logs_empty.set_theme(tokens)
        self.probe_btn.setIcon(get_icon("pulse", color=tokens.info))
        if self.logs_model.rowCount() > 0:
            self._append_entries_to_editor(list(self.logs_model._entries), replace=True)

    def _run_latency_probe(self) -> None:
        def _work() -> float:
            t0 = time.perf_counter()
            backend = self._get_backend()
            backend.snapshot()
            rtt_ms = max(0.2, round((time.perf_counter() - t0) * 1000.0, 2))
            if isinstance(backend, InProcessBackend):
                backend.state.telemetry.record_rtt(rtt_ms, transport="ws", client_ip="127.0.0.1")
            return rtt_ms

        def _done(rtt_ms: Any) -> None:
            self.refresh_telemetry(self._get_backend().snapshot())
            self._notify(f"Local loopback latency probe: {rtt_ms:.2f} ms", "ok")

        self._runner.submit(_work, on_done=_done, on_error=lambda e: self._notify(e, "err"))

    def refresh_telemetry(self, snapshot: dict[str, Any]) -> None:
        tel = as_dict(snapshot.get("telemetry"))
        rtt_obj = as_dict(tel.get("rtt_ms"))
        enc_obj = as_dict(tel.get("encode_ms"))
        avg_rtt = float(rtt_obj.get("avg") or rtt_obj.get("last") or 0.0)
        jitter = float(rtt_obj.get("jitter") or 0.0)
        fps = float(enc_obj.get("fps") or 0.0)
        kbps = float(enc_obj.get("kbps") or 0.0)
        bp = int(tel.get("backpressure_events") or 0)
        dropped_f = int(tel.get("dropped_frames") or tel.get("client_dropped_frames") or 0)
        rl_obj = as_dict(tel.get("rate_limits"))
        ds_obj = as_dict(tel.get("dropped_strokes"))
        rl_total = int(rl_obj.get("total") or 0)
        ds_total = int(ds_obj.get("total") or 0)

        self.kpi_rtt.set_value(f"{avg_rtt:.1f}ms" if avg_rtt > 0 else "--", f"Jitter {jitter:.1f}ms")
        self.kpi_fps.set_value(
            f"{fps:.1f}", f"{enc_obj.get('keyframes', 0)} KF / {enc_obj.get('deltas', 0)} Δ"
        )
        self.kpi_bw.set_value(f"{kbps:.1f} KB/s" if kbps > 0 else "0 KB/s", "PSF2 stream")
        self.kpi_bp.set_value(f"{bp}", f"{dropped_f} dropped frames")
        self.kpi_rl.set_value(f"{rl_total}", f"{ds_total} dropped strokes")

        history = [h for h in (tel.get("history") or []) if isinstance(h, dict)]
        self.rtt_chart.update_history(history)
        buckets = as_dict(enc_obj.get("buckets"))
        self.encode_chart.update_buckets(dict(buckets))
        self.fps_chart.update_history(history)

        per_client = tel.get("per_client_rtt") or tel.get("clients") or {}
        if isinstance(per_client, dict) and per_client:
            rows = list(per_client.items())
            self.client_rtt_table.setRowCount(len(rows))
            for r, (ip, stats) in enumerate(rows):
                if not isinstance(stats, dict):
                    continue
                vals = [
                    str(ip),
                    str(stats.get("transport") or "ws"),
                    f"{float(stats.get('last_ms') or 0.0):.1f}",
                    f"{float(stats.get('avg_ms') or 0.0):.1f}",
                    f"{float(stats.get('jitter_ms') or 0.0):.1f}",
                ]
                for col, text in enumerate(vals):
                    self.client_rtt_table.setItem(r, col, QtWidgets.QTableWidgetItem(text))
            self.client_rtt_stack.setCurrentWidget(self.client_rtt_table)
        else:
            self.client_rtt_stack.setCurrentWidget(self.client_rtt_empty)

    def reload_logs(self, *, full: bool = False) -> None:
        level = self.level_combo.currentText()
        query = self.log_search.text().strip()
        fuzzy = self.log_search_mode_seg.current_key() == "fuzzy"
        since = 0 if full else self._last_log_seq
        page = self._get_backend().get_logs(
            since=since, level=level, query=query, fuzzy=fuzzy, limit=400
        )
        entries = [e for e in (page.get("entries") or []) if isinstance(e, dict)]
        latest_seq = int(page.get("latest_seq") or self._last_log_seq)
        if full:
            self.logs_model.replace_entries(entries)
            self._append_entries_to_editor(entries, replace=True)
            self._last_log_seq = latest_seq
            self._oldest_log_seq = int(
                page.get("oldest_seq") or (entries[0].get("seq", 0) if entries else 0)
            )
            self._has_older_logs = bool(page.get("has_older", False))
        elif entries:
            self.logs_model.append_entries(entries)
            self._append_entries_to_editor(entries, replace=False)
            self._last_log_seq = latest_seq
            if self._oldest_log_seq == 0:
                self._oldest_log_seq = int(page.get("oldest_seq") or entries[0].get("seq", 0) or 0)
            if since == 0:
                self._has_older_logs = bool(page.get("has_older", False))
        has_rows = self.logs_model.rowCount() > 0
        self.logs_stack.setCurrentWidget(self.logs_view if has_rows else self.logs_empty)
        if self.lock_chk.isChecked() and has_rows and not self.logs_view.textCursor().hasSelection():
            self._scroll_logs_to_bottom()

    def _toggle_trace(self, enabled: bool) -> None:
        logging.getLogger("slider.trace").setLevel(logging.INFO if enabled else logging.WARNING)
        self._notify(f"SSE / WebSocket event tracing {'enabled' if enabled else 'disabled'}.", "info")

    def _on_wrap_toggled(self, wrap: bool) -> None:
        self.logs_view.setLineWrapMode(
            QtWidgets.QPlainTextEdit.LineWrapMode.WidgetWidth
            if wrap
            else QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap
        )
        self.logs_view.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            if wrap
            else QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        if self.lock_chk.isChecked():
            self._scroll_logs_to_bottom()

    def _clear_logs(self) -> None:
        if not confirm_danger(
            self,
            "Clear Buffered Logs?",
            "Clears all in-memory and spooled session logs.",
            confirm_label="Clear Logs",
        ):
            return
        cleared = self._get_backend().clear_logs()
        self.logs_model.clear()
        self.logs_view.clear()
        self._last_log_seq = 0
        self._oldest_log_seq = 0
        self._has_older_logs = False
        self.logs_stack.setCurrentWidget(self.logs_empty)
        self._notify(f"Cleared {cleared} log entries.", "info")

    def _export_logs(self) -> None:
        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export Server Logs", "slider-session.log", "Log Files (*.log *.txt)"
        )
        if not dest:
            return
        lines = []
        for idx in range(self.logs_model.rowCount()):
            txt = self.logs_model.data(self.logs_model.index(idx, 0))
            if txt:
                lines.append(str(txt))
        target = Path(dest)
        try:
            target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except OSError as exc:
            self._notify(f"Could not export logs: {exc}", "err")
            return
        self._notify(f"Exported {len(lines)} log line(s) to {target}.", "ok")
