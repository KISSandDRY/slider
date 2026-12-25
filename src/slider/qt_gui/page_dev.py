"""Dev Workbench — Live Telemetry, Spooled Logs, Host Diagnostics, Redacted State & Event Trace."""

from __future__ import annotations

from collections.abc import Callable
import json
import logging
from pathlib import Path
from typing import Any

from PySide6 import QtGui, QtWidgets

from .._security import mask_token_in_text
from ..cli_doctor import collect_doctor_report, create_debug_bundle
from . import detect_qt_capability
from .animations import MotionConfig
from .bridge import CockpitBackend, InProcessBackend, as_dict
from .icons import get_icon
from .theme import ThemeTokens
from .widgets import (
    AnimatedCheckBox,
    CardFrame,
    PillBadge,
    StyledComboBox,
    cap_field,
    configure_table_headers,
)


class DevWorkbenchPage(QtWidgets.QWidget):
    """Host engineering workbench opening directly on structured live Host Diagnostics."""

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
        self._last_state_json = ""
        self._last_doctor_json = ""
        self._diag_badges: dict[str, PillBadge] = {}
        self._diag_details: dict[str, QtWidgets.QLabel] = {}
        self._doctor_loaded = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(12)

        hdr = QtWidgets.QHBoxLayout()
        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(2)
        title = QtWidgets.QLabel("Dev Workbench", self)
        title.setObjectName("PageTitle")
        sub = QtWidgets.QLabel(
            "Real-time telemetry, spooled logs, host environment checks, redacted state, and event trace.",
            self,
        )
        sub.setObjectName("MutedLabel")
        title_col.addWidget(title)
        title_col.addWidget(sub)

        self.trace_chk = AnimatedCheckBox("Trace SSE / WS Events", motion=self._motion)
        trace_logger = logging.getLogger("slider.trace")
        self.trace_chk.setChecked(trace_logger.level <= logging.INFO)
        self.trace_chk.toggled.connect(self._toggle_trace)

        hdr.addLayout(title_col, 1)
        hdr.addWidget(self.trace_chk)
        root.addLayout(hdr)

        self.tabs = QtWidgets.QTabWidget(self)
        self.tabs.addTab(self._build_doctor_tab(), "Host Diagnostics")
        self.tabs.addTab(self._build_state_tab(), "Live Session State")
        self.tabs.addTab(self._build_trace_tab(), "Event Trace")
        root.addWidget(self.tabs, 1)

        root.addWidget(self._build_raw_json_drawer())

    def attach_telemetry_and_logs(self, logs_page: Any) -> None:
        """Lift Live Telemetry Charts & Spooled Logs tabs cleanly into Dev Mode."""
        self._embedded_logs_page = logs_page
        logs_tabs = getattr(logs_page, "tabs", None)
        if logs_tabs is None or logs_tabs.count() < 2:
            return
        tel_w = logs_tabs.widget(0)
        logs_w = logs_tabs.widget(1)
        logs_tabs.removeTab(1)
        logs_tabs.removeTab(0)
        self.tabs.insertTab(0, tel_w, "Live Telemetry")
        self.tabs.insertTab(1, logs_w, "Spooled Logs")
        self.tabs.setCurrentIndex(0)

    def _build_doctor_tab(self) -> QtWidgets.QWidget:
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        body = QtWidgets.QWidget()
        scroll.setWidget(body)
        lay = QtWidgets.QVBoxLayout(body)
        lay.setContentsMargins(0, 4, 0, 8)
        lay.setSpacing(12)

        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(8)
        run_btn = QtWidgets.QPushButton("Refresh Diagnostics")
        run_btn.setObjectName("PrimaryBtn")
        run_btn.setIcon(get_icon("refresh", color=self._tokens.text_on_accent))
        run_btn.clicked.connect(self.refresh_doctor)
        bundle_btn = QtWidgets.QPushButton("Export Debug Bundle .zip")
        bundle_btn.setObjectName("ChipBtn")
        bundle_btn.setIcon(get_icon("export", color=self._tokens.text))
        bundle_btn.clicked.connect(self._export_bundle)
        bar.addWidget(run_btn)
        bar.addWidget(bundle_btn)
        bar.addStretch(1)
        lay.addLayout(bar)

        # Structured visual diagnostic health cards
        grid = QtWidgets.QGridLayout()
        grid.setSpacing(10)
        card_specs = [
            ("runtime", "OS & Python"),
            ("network", "LAN IP & mDNS"),
            ("backend", "Input Backend"),
            ("display", "Window & Preview"),
            ("firewall", "Firewall"),
            ("tls", "TLS / HTTPS"),
            ("overlay", "Screen Overlay"),
            ("gui", "Qt 6 & Charts Stack"),
        ]
        for idx, (key, title) in enumerate(card_specs):
            card = CardFrame(subcard=True)
            row = QtWidgets.QHBoxLayout()
            lbl = QtWidgets.QLabel(title, card)
            lbl.setObjectName("CardTitle")
            badge = PillBadge("Checking…", self._tokens, tone="neutral", parent=card)
            row.addWidget(lbl, 1)
            row.addWidget(badge)
            detail = QtWidgets.QLabel("Running check…", card)
            detail.setObjectName("MutedLabel")
            detail.setWordWrap(True)
            card.body_layout.addLayout(row)
            card.body_layout.addWidget(detail)
            self._diag_badges[key] = badge
            self._diag_details[key] = detail
            grid.addWidget(card, idx // 2, idx % 2)
        lay.addLayout(grid)
        lay.addStretch(1)
        return scroll

    def _build_state_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(0, 4, 0, 8)
        lay.setSpacing(10)
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(8)
        self.state_filter = QtWidgets.QLineEdit()
        self.state_filter.setPlaceholderText("Filter session fields (e.g. mode, mdns, telemetry, qa)…")
        self.state_filter.setClearButtonEnabled(True)
        cap_field(self.state_filter, 360)
        self.state_filter.textChanged.connect(self._apply_state_filter)

        refresh_btn = QtWidgets.QPushButton("Refresh Snapshot")
        refresh_btn.setObjectName("ChipBtn")
        refresh_btn.clicked.connect(self.refresh_state_json)
        bar.addWidget(self.state_filter)
        bar.addWidget(refresh_btn)
        bar.addStretch(1)
        lay.addLayout(bar)

        self.state_tree = QtWidgets.QTreeWidget(w)
        self.state_tree.setColumnCount(2)
        self.state_tree.setHeaderLabels(["Field / Subsystem", "Parsed Value (Redacted)"])
        configure_table_headers(
            self.state_tree.header(),
            stretch_col=1,
            initial_widths={0: 260},
        )
        self.state_tree.setAlternatingRowColors(True)
        lay.addWidget(self.state_tree, 1)
        return w

    def _build_raw_json_drawer(self) -> QtWidgets.QFrame:
        """Collapsed-by-default bottom Raw JSON inspector drawer for Dev Mode debugging."""
        box = QtWidgets.QFrame(self)
        box.setObjectName("SubCard")
        lay = QtWidgets.QVBoxLayout(box)
        lay.setContentsMargins(10, 6, 10, 8)
        lay.setSpacing(8)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(8)
        self.raw_json_toggle = QtWidgets.QPushButton("▸ Raw JSON Inspector (Dev)", box)
        self.raw_json_toggle.setObjectName("GhostBtn")
        self.raw_json_toggle.setCheckable(True)
        self.raw_json_toggle.setChecked(False)
        self.raw_json_toggle.toggled.connect(self._toggle_raw_json_drawer)

        self.raw_source_combo = StyledComboBox(box, min_width=185, max_width=240)
        self.raw_source_combo.addItem("Live Session State (Redacted)", "state")
        self.raw_source_combo.addItem("Host Diagnostics Report", "doctor")
        self.raw_source_combo.currentIndexChanged.connect(lambda _i: self._refresh_raw_drawer())
        self.raw_source_combo.setVisible(False)

        self.raw_json_out = QtWidgets.QPlainTextEdit(box)
        self.raw_json_out.setReadOnly(True)
        self.raw_json_out.setMaximumHeight(200)
        self.raw_json_out.setFont(QtGui.QFont("JetBrains Mono, Cascadia Mono, Consolas, monospace", 10))
        self.raw_json_out.setVisible(False)

        self.raw_copy_btn = QtWidgets.QPushButton("Copy Raw JSON", box)
        self.raw_copy_btn.setObjectName("ChipBtn")
        self.raw_copy_btn.setIcon(get_icon("copy", color=self._tokens.text))
        self.raw_copy_btn.clicked.connect(
            lambda: self._copy_editor(self.raw_json_out, "Copied redacted raw JSON.")
        )
        self.raw_copy_btn.setVisible(False)

        hdr.addWidget(self.raw_json_toggle)
        hdr.addStretch(1)
        hdr.addWidget(self.raw_source_combo)
        hdr.addWidget(self.raw_copy_btn)
        lay.addLayout(hdr)
        lay.addWidget(self.raw_json_out)

        # Backwards-compatible aliases used by existing tests
        self.state_out = self.raw_json_out
        self.doctor_out = self.raw_json_out
        return box

    def _toggle_raw_json_drawer(self, checked: bool) -> None:
        self.raw_json_toggle.setText(
            "▾ Raw JSON Inspector (Dev)" if checked else "▸ Raw JSON Inspector (Dev)"
        )
        self.raw_source_combo.setVisible(checked)
        self.raw_copy_btn.setVisible(checked)
        self.raw_json_out.setVisible(checked)
        if checked:
            self._refresh_raw_drawer()

    def _refresh_raw_drawer(self) -> None:
        src = str(self.raw_source_combo.currentData() or "state")
        text = self._last_doctor_json if src == "doctor" else self._last_state_json
        self.raw_json_out.setPlainText(text or "(no data loaded yet)")

    def _build_trace_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setSpacing(10)
        bar = QtWidgets.QHBoxLayout()
        bar.setSpacing(8)
        hint = QtWidgets.QLabel(
            "Shows recent server & event trace entries (enable Trace SSE / WS Events above to capture every frame)."
        )
        hint.setObjectName("MutedLabel")
        refresh_btn = QtWidgets.QPushButton("Refresh Tail")
        refresh_btn.setObjectName("ChipBtn")
        refresh_btn.clicked.connect(self.refresh_trace_tail)
        bar.addWidget(hint, 1)
        bar.addWidget(refresh_btn)
        lay.addLayout(bar)

        self.trace_out = QtWidgets.QPlainTextEdit()
        self.trace_out.setReadOnly(True)
        self.trace_out.setFont(QtGui.QFont("JetBrains Mono, Cascadia Mono, Consolas, monospace", 10))
        lay.addWidget(self.trace_out, 1)
        return w

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        for badge in self._diag_badges.values():
            badge.set_theme(tokens)

    def on_activated(self) -> None:
        """Auto-populate Host Diagnostics, Redacted State, and Trace Tail when opening Dev Workbench."""
        self.refresh_state_json()
        self.refresh_trace_tail()
        if not self._doctor_loaded:
            self._doctor_loaded = True
            self.refresh_doctor()

    def _copy_editor(self, editor: QtWidgets.QPlainTextEdit, msg: str) -> None:
        QtWidgets.QApplication.clipboard().setText(editor.toPlainText())
        self._notify(msg, "ok")

    def _toggle_trace(self, enabled: bool) -> None:
        logging.getLogger("slider.trace").setLevel(logging.INFO if enabled else logging.WARNING)
        self._notify(f"Event tracing {'enabled' if enabled else 'disabled'}.", "info")

    def _export_bundle(self) -> None:
        dest, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export Sanitized Debug Bundle", "slider-debug-bundle.zip", "ZIP Archive (*.zip)"
        )
        if not dest:
            return
        backend = self._get_backend()
        state = backend.state if isinstance(backend, InProcessBackend) else None
        self._runner.submit(
            lambda: create_debug_bundle(Path(dest), live_state=state),
            on_done=lambda p: self._notify(f"Exported debug bundle to {p}", "ok"),
            on_error=lambda e: self._notify(f"Export failed: {e}", "err"),
        )

    def _set_diag_card(self, key: str, status: str, tone: str, detail: str) -> None:
        badge = self._diag_badges.get(key)
        lbl = self._diag_details.get(key)
        if badge is not None:
            badge.setText(status)
            badge.apply_tone(tone, self._tokens)
        if lbl is not None:
            lbl.setText(detail)

    def _populate_doctor_cards(self, report: dict[str, Any]) -> None:
        py_ver = str(report.get("python") or "").split()[0]
        plat = str(report.get("os") or report.get("platform") or "")
        self._set_diag_card("runtime", "OK", "ok", f"Python {py_ver} · {plat}")

        lan_ip = str(report.get("lan_ip") or "127.0.0.1")
        mdns = as_dict(report.get("mdns"))
        mdns_name = str(mdns.get("hostname") or "slider.local")
        self._set_diag_card(
            "network",
            "LAN Ready" if lan_ip != "127.0.0.1" else "Loopback",
            "ok" if lan_ip != "127.0.0.1" else "warn",
            f"IP: {lan_ip} · mDNS: {mdns_name}",
        )

        backend = str(report.get("auto_backend") or report.get("backend") or "auto")
        self._set_diag_card("backend", backend, "accent", f"Auto-detected OS input backend: {backend}")

        win = as_dict(report.get("window_tracker"))
        prev = as_dict(report.get("preview"))
        self._set_diag_card(
            "display",
            "Active" if win.get("available") else "Limited",
            "ok" if win.get("available") else "warn",
            f"Window: {win.get('source') or 'n/a'} · Preview tools: {prev.get('backend') or 'auto'}",
        )

        fw = as_dict(report.get("firewall"))
        fw_tool = str(fw.get("tool") or fw.get("name") or "none")
        self._set_diag_card(
            "firewall",
            fw_tool,
            "info" if fw_tool != "none" else "neutral",
            str(
                fw.get("status") or fw.get("summary") or "Session-scoped temporary firewall rules only."
            ),
        )

        tls = as_dict(report.get("tls"))
        tls_ok = bool(tls.get("openssl") or tls.get("cryptography") or tls.get("available"))
        self._set_diag_card(
            "tls",
            "Ready" if tls_ok else "Unavailable",
            "ok" if tls_ok else "warn",
            f"OpenSSL: {tls.get('openssl') or 'none'} · cryptography: {bool(tls.get('cryptography'))}",
        )

        ov = as_dict(report.get("overlay"))
        ov_ok = bool(ov.get("available"))
        self._set_diag_card(
            "overlay",
            str(ov.get("backend") or ("Ready" if ov_ok else "Fallback")),
            "ok" if ov_ok else "warn",
            str(ov.get("reason") or "Native click-through screen overlay ready."),
        )

        cap = detect_qt_capability()
        self._set_diag_card(
            "gui",
            f"Qt {cap.qt_version or '6'}",
            "ok" if cap.can_launch else "warn",
            f"pyqtgraph={cap.has_pyqtgraph} · qtawesome={cap.has_qtawesome} · httpx={cap.has_httpx}",
        )

    def refresh_doctor(self) -> None:
        self._last_doctor_json = "Running environment diagnostics…"
        if self.raw_json_toggle.isChecked():
            self._refresh_raw_drawer()

        def _done(report: Any) -> None:
            if isinstance(report, dict):
                self._populate_doctor_cards(report)
                self._last_doctor_json = json.dumps(report, indent=2, sort_keys=True)
                if self.raw_json_toggle.isChecked():
                    self._refresh_raw_drawer()

        self._runner.submit(
            collect_doctor_report,
            on_done=_done,
            on_error=lambda e: setattr(self, "_last_doctor_json", f"Doctor error: {e}"),
        )

    def _populate_state_tree(self, snap: dict[str, Any], query: str = "") -> None:
        self.state_tree.clear()
        q = query.strip().lower()
        sections: list[tuple[str, list[tuple[str, Any]]]] = [
            (
                "Session & Network",
                [
                    ("Mode", snap.get("mode")),
                    ("Backend", snap.get("backend")),
                    ("Join Policy", snap.get("join_policy")),
                    ("TLS Enabled", bool(snap.get("is_tls"))),
                    (
                        "Target Monitor",
                        snap.get("selected_monitor") or snap.get("target_monitor") or "auto",
                    ),
                    ("Connected Clients", len(snap.get("clients") or [])),
                    ("mDNS Active", bool(as_dict(snap.get("mdns")).get("active"))),
                    ("mDNS Hostname", as_dict(snap.get("mdns")).get("hostname") or "n/a"),
                ],
            ),
            (
                "Security & Access",
                [
                    ("IP Lock Enabled", bool(snap.get("lock_ip"))),
                    (
                        "Join PIN Enabled",
                        bool(as_dict(as_dict(snap.get("security")).get("pin")).get("enabled")),
                    ),
                    ("Client Paint Allowed", bool(snap.get("client_paint_enabled"))),
                    ("Clipboard Sync Enabled", bool(snap.get("clipboard_enabled"))),
                    (
                        "Trusted Devices",
                        len(snap.get("trusted_devices") or snap.get("trusted_macs") or []),
                    ),
                ],
            ),
            (
                "Presentation & Room",
                [
                    ("Phase", as_dict(snap.get("presentation")).get("phase") or "idle"),
                    ("Current Slide", as_dict(snap.get("presentation")).get("current_slide") or 1),
                    ("Total Slides", as_dict(snap.get("presentation")).get("total_slides") or "?"),
                    ("Black Screen", bool(as_dict(snap.get("presentation")).get("is_blacked"))),
                    ("Q&A Enabled", bool(as_dict(snap.get("qa")).get("enabled"))),
                    ("Rehearsal Active", bool(as_dict(snap.get("rehearsal")).get("active"))),
                ],
            ),
            (
                "Telemetry & Performance",
                [
                    (
                        "Avg RTT (ms)",
                        as_dict(as_dict(snap.get("telemetry")).get("rtt_ms")).get("avg", 0),
                    ),
                    (
                        "Jitter (ms)",
                        as_dict(as_dict(snap.get("telemetry")).get("rtt_ms")).get("jitter", 0),
                    ),
                    (
                        "Preview FPS",
                        as_dict(as_dict(snap.get("telemetry")).get("encode_ms")).get("fps", 0),
                    ),
                    (
                        "Bandwidth (KB/s)",
                        as_dict(as_dict(snap.get("telemetry")).get("encode_ms")).get("kbps", 0),
                    ),
                    (
                        "Backpressure Events",
                        as_dict(snap.get("telemetry")).get("backpressure_events", 0),
                    ),
                    (
                        "Rate Limits Hit",
                        as_dict(as_dict(snap.get("telemetry")).get("rate_limits")).get("total", 0),
                    ),
                ],
            ),
        ]
        for group_name, fields in sections:
            matched_rows = [
                (k, str(v))
                for k, v in fields
                if not q or q in group_name.lower() or q in k.lower() or q in str(v).lower()
            ]
            if not matched_rows:
                continue
            parent_item = QtWidgets.QTreeWidgetItem([group_name, f"{len(matched_rows)} field(s)"])
            for k, val_s in matched_rows:
                parent_item.addChild(QtWidgets.QTreeWidgetItem([k, val_s]))
            self.state_tree.addTopLevelItem(parent_item)
            parent_item.setExpanded(True)

    def refresh_state_json(self) -> None:
        snap = dict(self._get_backend().snapshot())
        snap.pop("token", None)
        if snap.get("invite_url"):
            snap["invite_url"] = "<redacted-url>"
        if snap.get("mdns_url"):
            snap["mdns_url"] = "<redacted-mdns-url>"
        if isinstance(snap.get("role_links"), dict):
            snap["role_links"] = {k: "<redacted-role-link>" for k in snap["role_links"]}
        sec = snap.get("security")
        if isinstance(sec, dict):
            sec = dict(sec)
            if isinstance(sec.get("pin"), dict):
                pin_copy = dict(sec["pin"])
                if pin_copy.get("pin"):
                    pin_copy["pin"] = "****"
                sec["pin"] = pin_copy
            if sec.get("join_pin"):
                sec["join_pin"] = "****"
            if isinstance(sec.get("invites"), list):
                sec["invites"] = [
                    {"id": i.get("id", ""), "role": i.get("role", "")}
                    for i in sec["invites"]
                    if isinstance(i, dict)
                ]
            snap["security"] = sec
        self._last_redacted_snap = snap
        rendered = json.dumps(snap, indent=2, sort_keys=True, default=str)
        backend = self._get_backend()
        if isinstance(backend, InProcessBackend):
            tok = str(getattr(backend.state.config, "token", "") or "")
            if tok:
                rendered = mask_token_in_text(rendered, tok)
        self._last_state_json = rendered
        self._populate_state_tree(snap, self.state_filter.text())
        self._refresh_raw_drawer()

    def _apply_state_filter(self, query: str) -> None:
        snap = getattr(self, "_last_redacted_snap", None)
        if isinstance(snap, dict):
            self._populate_state_tree(snap, query)

    def refresh_trace_tail(self) -> None:
        page = self._get_backend().get_logs(since=0, level="ALL", limit=120)
        entries = [e for e in (page.get("entries") or []) if isinstance(e, dict)]
        lines = [
            f"{e.get('time', '')} [{e.get('level', 'INFO')!s:<7}] "
            f"{e.get('logger', 'slider')!s:<20} {e.get('message', '')}"
            for e in entries[-80:]
        ]
        self.trace_out.setPlainText(
            "\n".join(lines) if lines else "No trace or server log events buffered yet."
        )
