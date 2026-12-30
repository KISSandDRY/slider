"""Dev Workbench — Live Telemetry, Unified Logs, Auto-Refreshing Host Diagnostics & Redacted State."""

from __future__ import annotations

from collections.abc import Callable
import json
import os
import platform
import threading
import time
from typing import Any

from PySide6 import QtGui, QtWidgets

from .._security import mask_token_in_text
from ..cli_doctor import collect_doctor_report
from . import detect_qt_capability
from .animations import AnimatedStackedWidget, MotionConfig
from .bridge import CockpitBackend, InProcessBackend, as_dict
from .icons import get_icon
from .theme import ThemeTokens
from .widgets import (
    CardFrame,
    PillBadge,
    SegmentedControl,
    SegmentedTabsAdapter,
    StyledComboBox,
    attach_search_icon,
    cap_field,
    configure_table_headers,
    update_search_icon_theme,
)


def _sample_host_cpu_ram() -> tuple[str, str]:
    """Read lightweight local CPU/RAM diagnostics without blocking or external dependencies."""
    ram_txt = "n/a"
    try:
        meminfo = {}
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2:
                    meminfo[parts[0].rstrip(":")] = int(parts[1])
        total_kb = meminfo.get("MemTotal", 0)
        avail_kb = meminfo.get("MemAvailable", meminfo.get("MemFree", 0))
        if total_kb > 0:
            used_kb = max(0, total_kb - avail_kb)
            used_gb = used_kb / (1024.0 * 1024.0)
            total_gb = total_kb / (1024.0 * 1024.0)
            pct = (used_kb * 100.0) / total_kb
            ram_txt = f"{used_gb:.1f} / {total_gb:.1f} GB ({pct:.0f}%)"
    except OSError:
        ram_txt = "n/a"

    load_txt = "n/a"
    try:
        l1, l5, _l15 = os.getloadavg()
        cpus = os.cpu_count() or 1
        load_txt = f"load {l1:.2f} / {l5:.2f} ({cpus} cores)"
    except (AttributeError, OSError):
        cpus = os.cpu_count() or 1
        load_txt = f"{cpus} CPU cores"
    return load_txt, ram_txt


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
        self._doctor_last_run = 0.0
        self._doctor_in_flight = False
        self._last_report: dict[str, Any] = {}
        self._embedded_logs_page: Any = None
        self._embedded_mod_focus_fn: Callable[[], bool] | None = None
        self.trace_chk: Any = None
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
            "Real-time telemetry, unified server & event logs, automatic host diagnostics, and redacted session state.",
            self,
        )
        sub.setObjectName("MutedLabel")
        title_col.addWidget(title)
        title_col.addWidget(sub)

        hdr.addLayout(title_col, 1)
        root.addLayout(hdr)

        self._tab_keys: list[str] = ["doctor", "state"]
        self._tab_labels: list[str] = [
            "Host Diagnostics",
            "Live Session State",
        ]
        self._seg_host = QtWidgets.QHBoxLayout()
        self._seg_host.setContentsMargins(0, 0, 0, 0)
        root.addLayout(self._seg_host)

        self._pages_stack = AnimatedStackedWidget(self._motion, self)
        self._pages_stack.addWidget(self._build_doctor_tab())
        self._pages_stack.addWidget(self._build_state_tab())
        root.addWidget(self._pages_stack, 1)

        self._rebuild_tab_bar(active_idx=0)
        root.addWidget(self._build_raw_json_drawer())

    def _rebuild_tab_bar(self, *, active_idx: int = 0) -> None:
        while self._seg_host.count():
            item = self._seg_host.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        items = list(zip(self._tab_keys, self._tab_labels, strict=True))
        self.dev_seg = SegmentedControl(items, self._motion, self._tokens, self, fit_content=True)
        self.dev_seg.selectionChanged.connect(self._on_dev_tab_selected)
        self._seg_host.addWidget(self.dev_seg, 0)
        self._seg_host.addStretch(1)
        self.tabs = SegmentedTabsAdapter(
            self.dev_seg, self._pages_stack, self._tab_keys, self._tab_labels
        )
        if 0 <= active_idx < len(self._tab_keys):
            self.dev_seg.set_current(self._tab_keys[active_idx], emit=False)
            self._pages_stack.setCurrentIndex(active_idx)

    def _on_dev_tab_selected(self, key: str) -> None:
        if key in self._tab_keys:
            self._pages_stack.setCurrentIndexAnimated(self._tab_keys.index(key))
            if key == "doctor":
                self._maybe_auto_refresh_doctor(force=False)
            elif key == "state":
                self.refresh_state_json()

    def attach_telemetry_and_logs(self, logs_page: Any) -> None:
        """Lift Live Telemetry Charts & unified Logs tabs cleanly into Dev Mode."""
        self._embedded_logs_page = logs_page
        self.trace_chk = getattr(logs_page, "trace_chk", None)
        logs_tabs = getattr(logs_page, "tabs", None)
        if logs_tabs is None or logs_tabs.count() < 2:
            return
        tel_w = logs_tabs.widget(0)
        logs_w = logs_tabs.widget(1)
        logs_tabs.removeTab(1)
        logs_tabs.removeTab(0)
        self._tab_keys = ["telemetry", "logs", *self._tab_keys]
        self._tab_labels = ["Live Telemetry", "Logs", *self._tab_labels]
        self._pages_stack.insertWidget(0, logs_w)
        self._pages_stack.insertWidget(0, tel_w)
        self._rebuild_tab_bar(active_idx=0)

    def attach_moderation_tab(
        self,
        mod_widget: QtWidgets.QWidget,
        *,
        on_focus_search: Callable[[], bool] | None = None,
    ) -> None:
        """Host the Moderation Log feed inside Dev Workbench right beside Logs."""
        self._embedded_mod_focus_fn = on_focus_search
        insert_at = self._tab_keys.index("logs") + 1 if "logs" in self._tab_keys else len(self._tab_keys)
        self._tab_keys.insert(insert_at, "moderation")
        self._tab_labels.insert(insert_at, "Moderation Log")
        self._pages_stack.insertWidget(insert_at, mod_widget)
        self._rebuild_tab_bar(active_idx=0)

    def _build_doctor_tab(self) -> QtWidgets.QWidget:
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        body = QtWidgets.QWidget()
        scroll.setWidget(body)
        lay = QtWidgets.QVBoxLayout(body)
        lay.setContentsMargins(0, 4, 0, 8)
        lay.setSpacing(12)

        auto_hdr = QtWidgets.QHBoxLayout()
        self.diag_status_lbl = QtWidgets.QLabel(
            "Automatically monitors host runtime, hardware load, input permissions, network, and security readiness.",
            body,
        )
        self.diag_status_lbl.setObjectName("MutedLabel")
        self.diag_updated_badge = PillBadge("Live Auto", self._tokens, tone="ok", parent=body)
        auto_hdr.addWidget(self.diag_status_lbl, 1)
        auto_hdr.addWidget(self.diag_updated_badge)
        lay.addLayout(auto_hdr)

        # Structured visual diagnostic health cards
        grid = QtWidgets.QGridLayout()
        grid.setSpacing(10)
        card_specs = [
            ("runtime", "OS, Kernel & Python"),
            ("resources", "Host CPU & Memory"),
            ("network", "LAN Network & mDNS"),
            ("backend", "Input Backend & Permissions"),
            ("display", "Window Tracker & Preview"),
            ("security", "Firewall & TLS Security"),
            ("overlay", "Screen Overlay & Audio"),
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
            detail = QtWidgets.QLabel("Collecting live host diagnostics…", card)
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
        self.state_filter.setPlaceholderText("Filter fields… (Ctrl+F)")
        self.state_filter.setMinimumWidth(220)
        cap_field(self.state_filter, 320)
        attach_search_icon(self.state_filter, self._tokens)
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
        self.raw_json_out.setProperty("noHoverAnim", True)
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

    def set_theme(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        update_search_icon_theme(self.state_filter, tokens)
        if hasattr(self, "dev_seg"):
            self.dev_seg.set_theme(tokens)
        if hasattr(self, "diag_updated_badge"):
            self.diag_updated_badge.set_theme(tokens)
        for badge in self._diag_badges.values():
            badge.set_theme(tokens)

    def on_activated(self) -> None:
        """Auto-populate Host Diagnostics and Redacted State when opening Dev Workbench."""
        self.refresh_state_json()
        self._maybe_auto_refresh_doctor(force=False)

    def _maybe_auto_refresh_doctor(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if self._doctor_in_flight:
            return
        if not force and self._doctor_last_run > 0 and (now - self._doctor_last_run) < 6.0:
            return
        self.refresh_doctor()

    def _copy_editor(self, editor: QtWidgets.QPlainTextEdit, msg: str) -> None:
        QtWidgets.QApplication.clipboard().setText(editor.toPlainText())
        self._notify(msg, "ok")

    def _set_diag_card(self, key: str, status: str, tone: str, detail: str) -> None:
        badge = self._diag_badges.get(key)
        lbl = self._diag_details.get(key)
        if badge is not None:
            badge.setText(status)
            badge.apply_tone(tone, self._tokens)
        if lbl is not None:
            lbl.setText(detail)

    def _populate_doctor_cards(self, report: dict[str, Any]) -> None:
        self._last_report = dict(report)
        snap = as_dict(self._get_backend().snapshot())

        py_raw = report.get("python")
        if isinstance(py_raw, dict):
            py_ver = str(py_raw.get("version") or platform.python_version())
        else:
            py_ver = str(py_raw or platform.python_version()).split()[0]
        os_raw = report.get("os")
        if isinstance(os_raw, dict):
            os_sys = str(os_raw.get("system") or platform.system())
            os_rel = str(os_raw.get("release") or platform.release())
            plat_str = f"{os_sys} {os_rel} ({platform.machine()})"
        else:
            plat_str = str(os_raw or report.get("platform") or platform.platform())
        uptime_s = int(snap.get("uptime_s") or 0)
        up_m, up_sec = divmod(uptime_s, 60)
        self._set_diag_card(
            "runtime",
            f"Py {py_ver}",
            "ok",
            f"{plat_str}\nPID {os.getpid()} · Session uptime {up_m}m {up_sec:02d}s",
        )

        load_txt, ram_txt = _sample_host_cpu_ram()
        threads = threading.active_count()
        self._set_diag_card(
            "resources",
            f"{threads} threads",
            "info",
            f"CPU: {load_txt}\nRAM: {ram_txt}",
        )

        lan_ip = str(report.get("lan_ip") or "127.0.0.1")
        mdns_live = as_dict(snap.get("mdns"))
        mdns_rep = as_dict(report.get("mdns"))
        mdns_active = bool(mdns_live.get("active"))
        mdns_name = str(mdns_live.get("hostname") or mdns_rep.get("default_hostname") or "slider.local")
        clients = [c for c in (snap.get("clients") or []) if isinstance(c, dict)]
        online_cnt = sum(1 for c in clients if c.get("online"))
        self._set_diag_card(
            "network",
            "LAN Ready" if lan_ip != "127.0.0.1" else "Loopback",
            "ok" if lan_ip != "127.0.0.1" else "warn",
            f"LAN IP: {lan_ip} · Clients: {online_cnt} online / {len(clients)} seen\n"
            f"mDNS: {'Active (' + mdns_name + ')' if mdns_active else 'Off (' + mdns_name + ')'}",
        )

        backend = str(snap.get("backend") or report.get("auto_backend") or "auto")
        linux_info = as_dict(report.get("linux"))
        if linux_info:
            uinput = "rw OK" if linux_info.get("uinput_rw") else "no rw"
            socks = linux_info.get("ydotoold_sockets") or []
            sock_str = f"{len(socks)} active" if socks else "auto-start"
            be_detail = f"Backend: {backend} · /dev/uinput: {uinput}\nydotoold socket: {sock_str} · Session: {linux_info.get('session_type') or 'unknown'}"
        else:
            be_detail = f"Active OS input backend: {backend}\nStatus: {'Ready' if not report.get('backend_error') else report.get('backend_error')}"
        self._set_diag_card("backend", backend, "accent", be_detail)

        win = as_dict(report.get("window_tracker"))
        prev = as_dict(report.get("preview"))
        win_src = str(win.get("source") or "n/a")
        win_app = str(win.get("app_id") or "")
        if "grim" in prev or "import" in prev:
            prev_tools = f"grim={'yes' if prev.get('grim') else 'no'}, import={'yes' if prev.get('import') else 'no'}"
        else:
            prev_tools = str(prev.get("backend") or "auto")
        mon = str(snap.get("selected_monitor") or snap.get("target_monitor") or "auto")
        self._set_diag_card(
            "display",
            win_src if win_src != "unavailable" else "Limited",
            "ok" if win_src not in ("unavailable", "n/a", "") else "warn",
            f"Tracker: {win_src}{(' (' + win_app + ')') if win_app else ''}\n"
            f"Capture: {prev_tools} · Monitor: {mon}",
        )

        fw = as_dict(report.get("firewall"))
        fw_tool = str(fw.get("manager") or fw.get("tool") or "none")
        tls = as_dict(report.get("tls"))
        tls_active = bool(snap.get("is_tls"))
        tls_ready = bool(tls.get("openssl") or tls.get("cryptography"))
        self._set_diag_card(
            "security",
            "HTTPS" if tls_active else ("TLS Ready" if tls_ready else "HTTP Only"),
            "ok" if tls_active else ("info" if tls_ready else "warn"),
            f"Firewall: {fw_tool}{(' (' + str(fw.get('state')) + ')') if fw.get('state') else ''}\n"
            f"OpenSSL: {'yes' if tls.get('openssl') else 'no'} · cryptography: {'yes' if tls.get('cryptography') else 'no'}",
        )

        ov = as_dict(report.get("overlay"))
        ov_ready = bool(ov.get("ready") or ov.get("available"))
        audio_live = as_dict(snap.get("audio"))
        audio_state = "Streaming" if audio_live.get("enabled") else "Off"
        self._set_diag_card(
            "overlay",
            str(ov.get("backend") or ("Ready" if ov_ready else "Fallback")),
            "ok" if ov_ready else "warn",
            f"{ov.get('detail') or ov.get('reason') or 'Native click-through screen overlay.'}\n"
            f"Host Audio Stream: {audio_state}",
        )

        cap = detect_qt_capability()
        self._set_diag_card(
            "gui",
            f"Qt {cap.qt_version or '6'}",
            "ok" if cap.can_launch else "warn",
            f"charts=QPainter · qtawesome={'yes' if cap.has_qtawesome else 'no'}\n"
            f"pillow={'yes' if cap.has_pillow else 'no'} · httpx={'yes' if cap.has_httpx else 'no'}",
        )
        self.diag_updated_badge.setText(f"Auto · {time.strftime('%H:%M:%S')}")

    def refresh_doctor(self) -> None:
        self._doctor_in_flight = True
        self._doctor_last_run = time.monotonic()
        self._last_doctor_json = "Running environment diagnostics…"
        if self.raw_json_toggle.isChecked():
            self._refresh_raw_drawer()

        def _done(report: Any) -> None:
            self._doctor_in_flight = False
            if isinstance(report, dict):
                self._populate_doctor_cards(report)
                self._last_doctor_json = json.dumps(report, indent=2, sort_keys=True)
                if self.raw_json_toggle.isChecked():
                    self._refresh_raw_drawer()

        def _err(e: Any) -> None:
            self._doctor_in_flight = False
            self._last_doctor_json = f"Doctor error: {e}"

        self._runner.submit(
            collect_doctor_report,
            on_done=_done,
            on_error=_err,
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

    def focus_search(self) -> bool:
        """Focus the active Dev sub-tab's search input on Ctrl+F."""
        cur = self.tabs.currentIndex()
        if 0 <= cur < len(self._tab_keys):
            key = self._tab_keys[cur]
            if key == "logs" and self._embedded_logs_page is not None:
                if hasattr(self._embedded_logs_page, "focus_search"):
                    return bool(self._embedded_logs_page.focus_search())
            elif key == "moderation" and self._embedded_mod_focus_fn is not None:
                return bool(self._embedded_mod_focus_fn())
            elif key == "state":
                self.state_filter.setFocus()
                self.state_filter.selectAll()
                return True
        return False

    def refresh_trace_tail(self) -> None:
        """Delegate trace refresh to the unified Logs view."""
        if self._embedded_logs_page is not None:
            self._embedded_logs_page.reload_logs(full=False)
