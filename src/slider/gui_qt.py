"""Optional PySide6 (Qt 6) Desktop Control GUI and native Qt System Tray for Slider.

All ``PySide6`` imports are lazy so Slider works cleanly without Qt installed.
Current ``pystray``/AppIndicator tray support in ``slider.tray`` remains intact.
"""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import importlib
import importlib.util
import logging
import os
from pathlib import Path
import sys
import threading
from typing import TYPE_CHECKING, Any
import webbrowser

from .config import MODES
from .qr import encode_qr_matrix

if TYPE_CHECKING:
    from .server import SliderHTTPServer

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class QtCapability:
    """Availability report for optional PySide6 (Qt 6) Desktop GUI & Qt tray."""

    has_display: bool
    has_pyside6: bool
    qt_version: str = ""

    @property
    def gui_ready(self) -> bool:
        return self.has_display and self.has_pyside6


def detect_qt_capability() -> QtCapability:
    """Probe whether a desktop display and ``PySide6`` are available without starting Qt."""
    has_display = sys.platform in ("win32", "darwin") or bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    )
    has_pyside6 = importlib.util.find_spec("PySide6") is not None
    qt_ver = ""
    if has_pyside6:
        with contextlib.suppress(Exception):
            pyside = importlib.import_module("PySide6")
            qt_ver = str(getattr(pyside, "__version__", ""))
    return QtCapability(has_display=has_display, has_pyside6=has_pyside6, qt_version=qt_ver)


def _load_pyside6() -> tuple[Any, Any, Any] | None:
    """Lazily import ``(QtCore, QtGui, QtWidgets)`` from PySide6."""
    try:
        qt_core = importlib.import_module("PySide6.QtCore")
        qt_gui = importlib.import_module("PySide6.QtGui")
        qt_widgets = importlib.import_module("PySide6.QtWidgets")
        return qt_core, qt_gui, qt_widgets
    except Exception:
        return None


def render_qr_matrix_to_pixmap(
    matrix: list[list[bool]],
    qt_gui: Any,
    *,
    size_px: int = 240,
    quiet_modules: int = 2,
) -> Any:
    """Render a boolean QR matrix onto a crisp high-contrast Qt ``QPixmap``."""
    count = len(matrix)
    if count <= 0:
        return qt_gui.QPixmap()
    total_mods = count + quiet_modules * 2
    cell = max(2, size_px // total_mods)
    canvas_px = total_mods * cell
    pixmap = qt_gui.QPixmap(canvas_px, canvas_px)
    pixmap.fill(qt_gui.QColor("#ffffff"))
    painter = qt_gui.QPainter(pixmap)
    try:
        black = qt_gui.QColor("#0f172a")
        for r_idx, row in enumerate(matrix):
            for c_idx, dark in enumerate(row):
                if dark:
                    painter.fillRect(
                        (c_idx + quiet_modules) * cell,
                        (r_idx + quiet_modules) * cell,
                        cell,
                        cell,
                        black,
                    )
    finally:
        painter.end()
    return pixmap


def build_qt_tray_icon(qt_gui: Any, *, size_px: int = 64) -> Any:
    """Draw Slider's split navy/emerald badge with white chevrons into a Qt ``QIcon``."""
    pixmap = qt_gui.QPixmap(size_px, size_px)
    pixmap.fill(qt_gui.QColor(0, 0, 0, 0))
    painter = qt_gui.QPainter(pixmap)
    try:
        painter.setRenderHint(qt_gui.QPainter.RenderHint.Antialiasing, True)
        margin = max(2, size_px // 16)
        side = size_px - margin * 2
        radius = max(4, side // 5)
        # Left navy half + right emerald half inside rounded badge
        painter.setPen(qt_gui.QColor(0, 0, 0, 0))
        painter.setBrush(qt_gui.QColor("#1d4ed8"))
        painter.drawRoundedRect(margin, margin, side, side, radius, radius)
        painter.setBrush(qt_gui.QColor("#16a34a"))
        painter.drawRoundedRect(
            margin + side // 2, margin, side - side // 2, side, radius // 2, radius // 2
        )
        # Crisp white prev/next chevrons
        pen = qt_gui.QPen(qt_gui.QColor("#ffffff"))
        pen.setWidth(max(2, size_px // 14))
        painter.setPen(pen)
        cy = size_px // 2
        lx = margin + side // 4
        rx = margin + (side * 3) // 4
        step = max(3, side // 10)
        painter.drawLine(lx + step // 2, cy - step, lx - step // 2, cy)
        painter.drawLine(lx - step // 2, cy, lx + step // 2, cy + step)
        painter.drawLine(rx - step // 2, cy - step, rx + step // 2, cy)
        painter.drawLine(rx + step // 2, cy, rx - step // 2, cy + step)
    finally:
        painter.end()
    return qt_gui.QIcon(pixmap)


def _format_live_origin(server: SliderHTTPServer, remote_url: str) -> str:
    token = server.state.config.token
    if remote_url and f"/{token}" in remote_url:
        return remote_url.split(f"/{token}", 1)[0].rstrip("/")
    scheme = "https" if server.is_tls else "http"
    host = str(server.server_address[0])
    port = int(server.server_address[1])
    return f"{scheme}://{host}:{port}"


def _build_session_tab(
    qt_core: Any,
    qt_gui: Any,
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    get_origin: Callable[[], str],
    on_refresh: Callable[[], None],
) -> tuple[Any, Callable[[dict[str, Any]], None]]:
    """Build Tab 1: Live QR, URLs, Mode Switch, Join PIN, Token Rotation & 1-Use QR."""
    tab = qt_widgets.QWidget()
    layout = qt_widgets.QVBoxLayout(tab)

    top_row = qt_widgets.QHBoxLayout()
    qr_label = qt_widgets.QLabel("QR")
    qr_label.setAlignment(qt_core.Qt.AlignmentFlag.AlignCenter)
    qr_label.setMinimumSize(230, 230)
    top_row.addWidget(qr_label)

    info_col = qt_widgets.QVBoxLayout()
    url_edit = qt_widgets.QLineEdit()
    url_edit.setReadOnly(True)
    mdns_label = qt_widgets.QLabel("")
    pin_label = qt_widgets.QLabel("Join PIN: Off")
    status_label = qt_widgets.QLabel("Ready")

    mode_combo = qt_widgets.QComboBox()
    for mode_name in MODES:
        mode_combo.addItem(mode_name)
    mode_combo.setCurrentText(server.state.config.mode)

    def _on_mode_changed(m: str) -> None:
        if m != server.state.config.mode:
            server.state.set_mode(m)
            on_refresh()

    mode_combo.currentTextChanged.connect(_on_mode_changed)

    btn_row1 = qt_widgets.QHBoxLayout()
    copy_btn = qt_widgets.QPushButton("Copy URL")
    open_admin_btn = qt_widgets.QPushButton("Open Admin")
    btn_row1.addWidget(copy_btn)
    btn_row1.addWidget(open_admin_btn)

    btn_row2 = qt_widgets.QHBoxLayout()
    pin_btn = qt_widgets.QPushButton("Toggle Join PIN")
    rotate_btn = qt_widgets.QPushButton("Rotate Token (60s)")
    invite_btn = qt_widgets.QPushButton("1-Use QR Invite")
    btn_row2.addWidget(pin_btn)
    btn_row2.addWidget(rotate_btn)
    btn_row2.addWidget(invite_btn)

    info_col.addWidget(qt_widgets.QLabel("Remote URL:"))
    info_col.addWidget(url_edit)
    info_col.addWidget(mdns_label)
    info_col.addWidget(qt_widgets.QLabel("Mode:"))
    info_col.addWidget(mode_combo)
    info_col.addWidget(pin_label)
    info_col.addWidget(status_label)
    info_col.addLayout(btn_row1)
    info_col.addLayout(btn_row2)
    info_col.addStretch(1)
    top_row.addLayout(info_col, 1)
    layout.addLayout(top_row)

    override_qr_url: list[str] = [""]
    last_qr_url: list[str] = [""]

    def _copy_current() -> None:
        cb = qt_widgets.QApplication.clipboard()
        if cb is not None:
            cb.setText(url_edit.text())

    def _open_admin() -> None:
        webbrowser.open(f"{get_origin()}/{server.state.config.token}/admin")

    def _toggle_pin() -> None:
        currently_on = server.state.join_security.pin_required
        server.state.set_join_pin(enabled=not currently_on)
        on_refresh()

    def _rotate_token() -> None:
        override_qr_url[0] = ""
        server.state.rotate_session_token(grace_seconds=60.0)
        on_refresh()

    def _mint_invite() -> None:
        inv = server.state.create_short_lived_invite(ttl_seconds=120.0, max_uses=1)
        override_qr_url[0] = f"{get_origin()}/invite/{inv.token}"
        on_refresh()

    copy_btn.clicked.connect(_copy_current)
    open_admin_btn.clicked.connect(_open_admin)
    pin_btn.clicked.connect(_toggle_pin)
    rotate_btn.clicked.connect(_rotate_token)
    invite_btn.clicked.connect(_mint_invite)

    def _refresh(snap: dict[str, Any]) -> None:
        active_url = (
            override_qr_url[0]
            or server.state.invite_url
            or (f"{get_origin()}/{server.state.config.token}/")
        )
        if url_edit.text() != active_url:
            url_edit.setText(active_url)
        if active_url != last_qr_url[0]:
            last_qr_url[0] = active_url
            with contextlib.suppress(ValueError):
                mat = encode_qr_matrix(active_url)
                qr_label.setPixmap(render_qr_matrix_to_pixmap(mat, qt_gui, size_px=220))
        mdns_url = str(snap.get("mdns_url") or "")
        mdns_label.setText(f"mDNS: {mdns_url}" if mdns_url else "mDNS: disabled")
        sec = snap.get("security") or {}
        pin_info = sec.get("pin") or {}
        if pin_info.get("enabled"):
            pin_label.setText(f"Join PIN: {pin_info.get('pin', '')} (Active)")
        else:
            pin_label.setText("Join PIN: Off")
        rot = sec.get("token_rotation") or {}
        grace_txt = f" | Grace: {rot['grace_remaining_s']}s" if rot.get("grace_active") else ""
        online = sum(1 for c in snap.get("clients", []) if c.get("online") and c.get("role") != "host")
        status_label.setText(
            f"Online: {online} | WS: {snap.get('ws_clients', 0)} | SSE: {snap.get('sse_subscribers', 0)}{grace_txt}"
        )

    return tab, _refresh


def _build_clients_tab(
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    on_refresh: Callable[[], None],
) -> tuple[Any, Callable[[dict[str, Any]], None]]:
    """Build Tab 2: Live Clients table with Mute All, Mute 2m, Kick, Ban, and Role controls."""
    tab = qt_widgets.QWidget()
    layout = qt_widgets.QVBoxLayout(tab)
    toolbar = qt_widgets.QHBoxLayout()
    mute_all_btn = qt_widgets.QPushButton("Mute All")
    mute_sel_btn = qt_widgets.QPushButton("Mute 2m")
    kick_btn = qt_widgets.QPushButton("Kick")
    ban_btn = qt_widgets.QPushButton("Ban")
    for b in (mute_all_btn, mute_sel_btn, kick_btn, ban_btn):
        toolbar.addWidget(b)
    toolbar.addStretch(1)
    layout.addLayout(toolbar)

    table = qt_widgets.QTableWidget(0, 5)
    table.setHorizontalHeaderLabels(["Name", "Role", "IP", "Status", "Strokes"])
    table.setSelectionBehavior(qt_widgets.QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(qt_widgets.QAbstractItemView.EditTrigger.NoEditTriggers)
    layout.addWidget(table, 1)

    def _selected_ip() -> str:
        row = table.currentRow()
        if row < 0:
            return ""
        item = table.item(row, 2)
        return item.text().strip() if item is not None else ""

    def _safe_call(fn: Callable[[], None]) -> None:
        with contextlib.suppress(ValueError):
            fn()
        on_refresh()

    mute_all_btn.clicked.connect(
        lambda: _safe_call(
            lambda: server.state.set_all_clients_muted(not server.state.access.clients_muted)
        )
    )
    mute_sel_btn.clicked.connect(
        lambda: _safe_call(
            lambda: (
                server.state.set_client_muted(_selected_ip(), True, duration_s=120)
                if _selected_ip()
                else None
            )
        )
    )
    kick_btn.clicked.connect(
        lambda: _safe_call(lambda: server.state.kick_client(_selected_ip()) if _selected_ip() else None)
    )
    ban_btn.clicked.connect(
        lambda: _safe_call(
            lambda: server.state.set_client_banned(_selected_ip(), True) if _selected_ip() else None
        )
    )

    def _refresh(snap: dict[str, Any]) -> None:
        mute_all_btn.setText("Unmute All" if snap.get("clients_muted") else "Mute All")
        clients = list(snap.get("clients") or [])
        table.setRowCount(len(clients))
        for idx, c in enumerate(clients):
            status = "Banned" if c.get("banned") else ("Online" if c.get("online") else "Offline")
            if c.get("muted"):
                status += " (Muted)"
            vals = [
                str(c.get("display_name") or c.get("ip") or ""),
                str(c.get("role") or ""),
                str(c.get("ip") or ""),
                status,
                str(c.get("paint_strokes") or 0),
            ]
            for col, val in enumerate(vals):
                table.setItem(idx, col, qt_widgets.QTableWidgetItem(val))

    return tab, _refresh


def _build_reports_and_logs_tabs(
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    parent_win: Any,
) -> tuple[Any, Any, Callable[[dict[str, Any]], None]]:
    """Build Tab 3 (Q&A & Report Export) and Tab 4 (Live Logs)."""
    qa_tab = qt_widgets.QWidget()
    qa_layout = qt_widgets.QVBoxLayout(qa_tab)

    export_bar = qt_widgets.QHBoxLayout()
    redact_cb = qt_widgets.QCheckBox("Redact IP / MAC")
    redact_cb.setChecked(True)
    export_md_btn = qt_widgets.QPushButton("Export Markdown")
    export_json_btn = qt_widgets.QPushButton("Export JSON")
    export_csv_btn = qt_widgets.QPushButton("Export CSV")
    export_bar.addWidget(redact_cb)
    export_bar.addWidget(export_md_btn)
    export_bar.addWidget(export_json_btn)
    export_bar.addWidget(export_csv_btn)
    export_bar.addStretch(1)
    qa_layout.addLayout(export_bar)

    qa_table = qt_widgets.QTableWidget(0, 4)
    qa_table.setHorizontalHeaderLabels(["Votes", "Status", "Author", "Question"])
    qa_table.setEditTriggers(qt_widgets.QAbstractItemView.EditTrigger.NoEditTriggers)
    qa_layout.addWidget(qa_table, 1)

    def _export_report(fmt: str) -> None:
        raw, _mime, ext = server.state.export_session_report(
            fmt=fmt, scope="combined", redact_pii=bool(redact_cb.isChecked())
        )
        target, _ = qt_widgets.QFileDialog.getSaveFileName(
            parent_win, f"Save Slider Report (.{ext})", f"slider-report.{ext}"
        )
        if target:
            Path(target).write_bytes(raw)

    export_md_btn.clicked.connect(lambda: _export_report("md"))
    export_json_btn.clicked.connect(lambda: _export_report("json"))
    export_csv_btn.clicked.connect(lambda: _export_report("csv"))

    logs_tab = qt_widgets.QWidget()
    logs_layout = qt_widgets.QVBoxLayout(logs_tab)
    log_view = qt_widgets.QPlainTextEdit()
    log_view.setReadOnly(True)
    logs_layout.addWidget(log_view, 1)
    last_log_seq: list[int] = [0]

    def _refresh(snap: dict[str, Any]) -> None:
        items = list((snap.get("qa") or {}).get("items") or [])
        qa_table.setRowCount(len(items))
        for idx, it in enumerate(items):
            vals = [
                str(it.get("upvotes") or 0),
                str(it.get("status") or ""),
                str(it.get("author") or ""),
                str(it.get("text") or ""),
            ]
            for col, val in enumerate(vals):
                qa_table.setItem(idx, col, qt_widgets.QTableWidgetItem(val))
        page = server.state.log_buffer.snapshot_page(since=last_log_seq[0], limit=200)
        entries = list(page.get("entries") or [])
        if entries:
            last_log_seq[0] = int(page.get("latest_seq", last_log_seq[0]))
            lines = [
                f"{e.get('ts', '')} [{e.get('level', 'INFO')}] {e.get('message', '')}" for e in entries
            ]
            log_view.appendPlainText("\n".join(lines))

    return qa_tab, logs_tab, _refresh


def run_server_with_qt_gui(
    server: SliderHTTPServer,
    *,
    remote_url: str,
    start_minimized: bool = False,
) -> bool:
    """Run Slider HTTP server with the PySide6 Desktop Control Window and Qt System Tray."""
    mods = _load_pyside6()
    if mods is None:
        logger.warning("PySide6 is not installed. Install GUI support with `pip install 'slider[gui]'`.")
        return False
    qt_core, qt_gui, qt_widgets = mods
    app = qt_widgets.QApplication.instance() or qt_widgets.QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    icon = build_qt_tray_icon(qt_gui)
    app.setWindowIcon(icon)

    quitting = threading.Event()
    origin = _format_live_origin(server, remote_url)

    def _get_origin() -> str:
        return origin

    base_window_cls: Any = qt_widgets.QMainWindow

    class _SliderWindow(base_window_cls):
        def closeEvent(self, event: Any) -> None:
            if quitting.is_set() or not qt_widgets.QSystemTrayIcon.isSystemTrayAvailable():
                quitting.set()
                event.accept()
                app.quit()
                return
            event.ignore()
            self.hide()

    win = _SliderWindow()
    win.setWindowTitle("Slider — Desktop Control")
    win.resize(760, 520)

    tabs = qt_widgets.QTabWidget()
    win.setCentralWidget(tabs)

    refreshers: list[Callable[[dict[str, Any]], None]] = []

    def _refresh_all() -> None:
        if quitting.is_set() or server.state.is_stopping():
            quitting.set()
            app.quit()
            return
        snap = server.state.get_admin_snapshot()
        for fn in refreshers:
            with contextlib.suppress(Exception):
                fn(snap)
        if tray_icon is not None:
            online = sum(
                1 for c in snap.get("clients", []) if c.get("online") and c.get("role") != "host"
            )
            tray_icon.setToolTip(f"Slider ({snap.get('mode', '')}) — {online} client(s) online")

    session_tab, ref_session = _build_session_tab(
        qt_core, qt_gui, qt_widgets, server=server, get_origin=_get_origin, on_refresh=_refresh_all
    )
    clients_tab, ref_clients = _build_clients_tab(qt_widgets, server=server, on_refresh=_refresh_all)
    qa_tab, logs_tab, ref_qa_logs = _build_reports_and_logs_tabs(
        qt_widgets, server=server, parent_win=win
    )
    refreshers.extend([ref_session, ref_clients, ref_qa_logs])
    tabs.addTab(session_tab, "Session & QR")
    tabs.addTab(clients_tab, "Clients")
    tabs.addTab(qa_tab, "Q&A & Reports")
    tabs.addTab(logs_tab, "Logs")

    def _toggle_window() -> None:
        if win.isVisible():
            win.hide()
        else:
            win.show()
            win.raise_()
            win.activateWindow()

    def _request_quit() -> None:
        quitting.set()
        server.state.request_shutdown()
        app.quit()

    tray_icon: Any = None
    if qt_widgets.QSystemTrayIcon.isSystemTrayAvailable():
        tray_icon = qt_widgets.QSystemTrayIcon(icon, app)
        menu = qt_widgets.QMenu()
        menu.addAction("Show / Hide Control Window", _toggle_window)
        menu.addAction(
            "Copy Remote URL",
            lambda: qt_widgets.QApplication.clipboard().setText(
                f"{origin}/{server.state.config.token}/"
            ),
        )
        menu.addAction(
            "Open Admin Console",
            lambda: webbrowser.open(f"{origin}/{server.state.config.token}/admin"),
        )
        menu.addSeparator()

        def _tray_rotate() -> None:
            server.state.rotate_session_token(grace_seconds=60.0)
            _refresh_all()

        def _tray_toggle_pin() -> None:
            server.state.set_join_pin(enabled=not server.state.join_security.pin_required)
            _refresh_all()

        menu.addAction("Rotate Token (60s grace)", _tray_rotate)
        menu.addAction("Toggle Join PIN", _tray_toggle_pin)
        menu.addSeparator()
        menu.addAction("Quit Slider", _request_quit)
        tray_icon.setContextMenu(menu)
        tray_icon.activated.connect(
            lambda reason: (
                _toggle_window()
                if reason == qt_widgets.QSystemTrayIcon.ActivationReason.Trigger
                else None
            )
        )
        tray_icon.show()

    timer = qt_core.QTimer()
    timer.setInterval(1000)
    timer.timeout.connect(_refresh_all)
    timer.start()

    server_thread = threading.Thread(target=server.serve_forever, name="slider-http", daemon=True)
    server_thread.start()

    _refresh_all()
    if not start_minimized:
        win.show()
    try:
        app.exec()
    finally:
        timer.stop()
        if tray_icon is not None:
            tray_icon.hide()
        server.state.request_shutdown()
        server.shutdown()
        server_thread.join(timeout=2.0)
    return True
