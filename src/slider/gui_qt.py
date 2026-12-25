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
import json
import logging
import os
from pathlib import Path
import sys
import threading
from typing import TYPE_CHECKING, Any
import webbrowser

from . import format_version
from .config import MODES, RemoteConfig
from .errors import format_user_error
from .qr import encode_qr_matrix
from .state import PROTOCOL_VERSION
from .updates import (
    UpdateCheckResult,
    check_github_releases,
    load_update_check_pref,
    save_update_check_pref,
)

if TYPE_CHECKING:
    from .server import SliderHTTPServer

logger = logging.getLogger(__name__)

_SLIDER_QT_QSS = """
QMainWindow, QWidget#rootShell {
    background-color: #0b0f17;
    color: #e6edf7;
    font-family: "Inter", "Segoe UI", "Noto Sans", sans-serif;
    font-size: 13px;
}
QWidget#headerBar {
    background-color: #111827;
    border-bottom: 1px solid #1f293b;
}
QLabel#brandTitle {
    font-size: 17px;
    font-weight: 700;
    color: #f8fafc;
}
QLabel#versionBadge {
    background-color: #1e293b;
    color: #93c5fd;
    border: 1px solid #334155;
    border-radius: 10px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#liveStatusPill {
    background-color: rgba(16, 185, 129, 0.16);
    color: #34d399;
    border: 1px solid rgba(16, 185, 129, 0.4);
    border-radius: 11px;
    padding: 3px 11px;
    font-size: 12px;
    font-weight: 600;
}
QLabel#healthBadgeOk {
    background-color: rgba(16, 185, 129, 0.14);
    color: #34d399;
    border: 1px solid rgba(16, 185, 129, 0.35);
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#healthBadgeWarn {
    background-color: rgba(245, 158, 11, 0.16);
    color: #fbbf24;
    border: 1px solid rgba(245, 158, 11, 0.4);
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}
QLabel#healthBadgeInfo {
    background-color: rgba(59, 130, 246, 0.14);
    color: #93c5fd;
    border: 1px solid rgba(59, 130, 246, 0.35);
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}
QWidget#cardPanel {
    background-color: #131a26;
    border: 1px solid #222d40;
    border-radius: 14px;
}
QWidget#qrCard {
    background-color: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 16px;
}
QLabel#qrCaption {
    color: #334155;
    font-size: 12px;
    font-weight: 600;
}
QLabel#sectionTitle {
    color: #94a3b8;
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.6px;
}
QLabel#mutedMeta {
    color: #94a3b8;
    font-size: 12px;
}
QLabel#pinBadge {
    background-color: #1b2434;
    border: 1px solid #2b3952;
    border-radius: 9px;
    padding: 6px 10px;
    color: #e2e8f0;
    font-weight: 600;
}
QLineEdit, QComboBox {
    background-color: #0e141f;
    border: 1px solid #28354b;
    border-radius: 9px;
    padding: 7px 10px;
    color: #f1f5f9;
    selection-background-color: #2563eb;
}
QLineEdit:focus, QComboBox:focus {
    border-color: #3b82f6;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QPushButton {
    background-color: #1c2536;
    border: 1px solid #2d3b53;
    border-radius: 9px;
    padding: 7px 13px;
    color: #e2e8f0;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #253249;
    border-color: #3d4f6e;
}
QPushButton:pressed {
    background-color: #161e2c;
}
QPushButton#primaryBtn {
    background-color: #2563eb;
    border-color: #3b82f6;
    color: #ffffff;
}
QPushButton#primaryBtn:hover {
    background-color: #1d4ed8;
}
QPushButton#warnBtn {
    background-color: rgba(245, 158, 11, 0.16);
    border-color: rgba(245, 158, 11, 0.45);
    color: #fbbf24;
}
QPushButton#warnBtn:hover {
    background-color: rgba(245, 158, 11, 0.25);
}
QPushButton#dangerBtn {
    background-color: rgba(239, 68, 68, 0.16);
    border-color: rgba(239, 68, 68, 0.45);
    color: #f87171;
}
QPushButton#dangerBtn:hover {
    background-color: rgba(239, 68, 68, 0.28);
}
QCheckBox {
    color: #cbd5e1;
    spacing: 8px;
}
QTabWidget::pane {
    border: none;
    background-color: #0b0f17;
    padding-top: 8px;
}
QTabBar::tab {
    background-color: transparent;
    color: #94a3b8;
    border: 1px solid transparent;
    border-radius: 9px;
    padding: 7px 16px;
    margin-right: 6px;
    font-weight: 600;
}
QTabBar::tab:hover {
    background-color: #151e2d;
    color: #e2e8f0;
}
QTabBar::tab:selected {
    background-color: #1e293b;
    border-color: #334155;
    color: #f8fafc;
}
QTableWidget {
    background-color: #111722;
    alternate-background-color: #151d2b;
    border: 1px solid #222d40;
    border-radius: 12px;
    gridline-color: #1d2738;
    color: #e2e8f0;
    selection-background-color: rgba(59, 130, 246, 0.28);
    selection-color: #ffffff;
}
QHeaderView::section {
    background-color: #161f2e;
    color: #94a3b8;
    border: none;
    border-bottom: 1px solid #243045;
    padding: 8px 10px;
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
}
QPlainTextEdit#logConsole {
    background-color: #0a0e15;
    border: 1px solid #202a3c;
    border-radius: 12px;
    padding: 10px;
    color: #cbd5e1;
    font-family: "JetBrains Mono", "Fira Code", "Consolas", monospace;
    font-size: 12px;
}
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #334155;
    border-radius: 4px;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
"""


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
        painter.setPen(qt_gui.QColor(0, 0, 0, 0))
        painter.setBrush(qt_gui.QColor("#1d4ed8"))
        painter.drawRoundedRect(margin, margin, side, side, radius, radius)
        painter.setBrush(qt_gui.QColor("#16a34a"))
        painter.drawRoundedRect(
            margin + side // 2, margin, side - side // 2, side, radius // 2, radius // 2
        )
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


def _show_gui_error(qt_widgets: Any, parent_win: Any, title: str, exc: BaseException) -> None:
    """Display a clean user-facing error notice instead of crashing silently in Qt."""
    logger.warning("%s: %s", title, exc)
    with contextlib.suppress(Exception):
        qt_widgets.QMessageBox.warning(parent_win, title, format_user_error(exc))


def _make_card(qt_widgets: Any, *, object_name: str = "cardPanel") -> tuple[Any, Any]:
    card = qt_widgets.QWidget()
    card.setObjectName(object_name)
    layout = qt_widgets.QVBoxLayout(card)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(10)
    return card, layout


def build_gui_health_badges(server: SliderHTTPServer) -> list[dict[str, str]]:
    """Build concise live health badge descriptors (backend, TLS, access) with tooltips."""
    backend_name = str(getattr(server.state.backend, "name", "unknown"))
    badges: list[dict[str, str]] = []

    if backend_name == "ydotool":
        sock_ready = any(
            Path(p).exists()
            for p in (
                os.environ.get("YDOTOOL_SOCKET", ""),
                f"/run/user/{os.getuid()}/.ydotool_socket" if hasattr(os, "getuid") else "",
                "/tmp/.ydotool_socket",
            )
            if p
        )
        badges.append(
            {
                "id": "backend",
                "label": "ydotoold: OK" if sock_ready else "ydotoold: Auto",
                "state": "ok" if sock_ready else "warn",
                "tooltip": (
                    "Linux Wayland/X11 input daemon (ydotoold) socket is active."
                    if sock_ready
                    else "ydotoold socket not detected yet; Slider auto-starts it on demand or check /dev/uinput permissions."
                ),
            }
        )
    else:
        badges.append(
            {
                "id": "backend",
                "label": f"Input: {backend_name}",
                "state": "ok" if backend_name != "mock" else "info",
                "tooltip": f"Active OS key/mouse input backend: {backend_name}.",
            }
        )

    if server.is_tls:
        fp = str(server.state.tls_sha256 or "")
        fp_hint = f" SHA-256: {fp[:23]}…" if fp else ""
        badges.append(
            {
                "id": "tls",
                "label": "HTTPS (TLS)",
                "state": "ok",
                "tooltip": f"Encrypted LAN connection active.{fp_hint}",
            }
        )
    else:
        badges.append(
            {
                "id": "tls",
                "label": "HTTP (LAN)",
                "state": "info",
                "tooltip": "Unencrypted LAN HTTP. Start with --tls for encrypted WebSockets and Admin sessions.",
            }
        )

    lock_ip = bool(server.state.config.lock_ip)
    port = int(server.server_address[1])
    badges.append(
        {
            "id": "access",
            "label": f"Port {port} · {'IP Lock' if lock_ip else 'Multi-Device'}",
            "state": "ok" if lock_ip else "warn",
            "tooltip": (
                f"Listening on TCP port {port}. First phone to connect claims exclusive access until unlocked."
                if lock_ip
                else f"Listening on TCP port {port}. Multi-device access enabled (use Join Policy or PIN to gate attendees)."
            ),
        }
    )
    return badges


def build_sanitized_debug_summary(server: SliderHTTPServer) -> str:
    """Return a copy-ready sanitized JSON diagnostics summary (zero tokens, passwords, or PINs)."""
    snap = server.state.get_admin_snapshot()
    page = server.state.log_buffer.snapshot_page(limit=25)
    recent_logs = [
        f"{e.get('ts', '')} [{e.get('level', 'INFO')}] {e.get('logger', '')}: {e.get('message', '')}"
        for e in (page.get("entries") or [])
    ]
    summary: dict[str, Any] = {
        "slider_version": format_version(),
        "protocol_version": PROTOCOL_VERSION,
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "mode": snap.get("mode"),
        "backend": snap.get("backend"),
        "tls_enabled": bool(server.is_tls),
        "lock_ip": bool(snap.get("lock_ip")),
        "join_policy": snap.get("join_policy"),
        "selected_monitor": snap.get("selected_monitor"),
        "online_clients": snap.get("online_client_count", 0),
        "ws_clients": snap.get("ws_clients", 0),
        "sse_subscribers": snap.get("sse_subscribers", 0),
        "telemetry": server.state.get_telemetry_snapshot(include_client_ips=False),
        "health_badges": build_gui_health_badges(server),
        "recent_logs": recent_logs,
    }
    return json.dumps(summary, indent=2, ensure_ascii=False)


def build_config_from_gui_options(
    *,
    mode: str = "presentation",
    port: int = 41458,
    random_port: bool = False,
    lock_ip: bool = True,
    join_policy: str = "allow",
    join_pin: str = "",
    admin_mode: str = "first",
    admin_password: str = "",
    enable_mdns: bool = True,
    ephemeral: bool = False,
    retention_minutes: float = 0.0,
    client_paint_enabled: bool = False,
) -> RemoteConfig:
    """Validate guided GUI launcher options and build a ready-to-run ``RemoteConfig``."""
    norm_mode = (mode or "presentation").strip().lower()
    if norm_mode not in MODES:
        raise ValueError(f"Unknown mode {mode!r}. Choose one of: {', '.join(MODES)}.")
    if not random_port and (not isinstance(port, int) or port < 1024 or port > 65535):
        raise ValueError("Port must be a number between 1024 and 65535 (or enable Random Port).")
    norm_policy = (join_policy or "allow").strip().lower()
    if norm_policy not in ("allow", "viewer", "muted", "reject"):
        raise ValueError("Join policy must be Allow, Viewer, Muted, or Reject.")
    clean_pin = (join_pin or "").strip()
    if clean_pin and (not clean_pin.isdigit() or not (4 <= len(clean_pin) <= 8)):
        raise ValueError("Join PIN must be 4 to 8 digits (or leave empty to disable).")
    norm_admin = (admin_mode or "first").strip().lower()
    if norm_admin not in ("first", "password"):
        raise ValueError("Admin mode must be 'first' or 'password'.")
    if norm_admin == "password" and len(admin_password.strip()) < 4:
        raise ValueError("Admin password must be at least 4 characters when Password mode is chosen.")
    if retention_minutes < 0:
        raise ValueError("Auto-purge retention minutes cannot be negative.")

    return RemoteConfig(
        mode=norm_mode,
        port=0 if random_port else int(port),
        random_port=bool(random_port),
        lock_ip=bool(lock_ip),
        join_policy=norm_policy,
        join_pin=clean_pin or None,
        admin_mode=norm_admin,
        admin_password=admin_password.strip() if norm_admin == "password" else None,
        enable_mdns=bool(enable_mdns),
        ephemeral=bool(ephemeral),
        retention_minutes=float(retention_minutes),
        client_paint_enabled=bool(client_paint_enabled),
    )


def run_qt_guided_setup(*, initial_mode: str = "presentation") -> dict[str, Any] | None:
    """Launch a beginner-friendly Qt pre-start configuration dialog; returns chosen options or None."""
    mods = _load_pyside6()
    if mods is None:
        return None
    _qt_core, qt_gui, qt_widgets = mods
    app = qt_widgets.QApplication.instance() or qt_widgets.QApplication(sys.argv[:1])
    app.setStyleSheet(_SLIDER_QT_QSS)
    app.setWindowIcon(build_qt_tray_icon(qt_gui))

    dlg = qt_widgets.QDialog()
    dlg.setWindowTitle("Slider — Quick Start")
    dlg.resize(500, 460)
    layout = qt_widgets.QVBoxLayout(dlg)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(12)

    title = qt_widgets.QLabel("Start a Slider Session")
    title.setObjectName("brandTitle")
    subtitle = qt_widgets.QLabel(
        "Pick a preset and click Start — sensible defaults work immediately on local Wi-Fi."
    )
    subtitle.setObjectName("mutedMeta")
    layout.addWidget(title)
    layout.addWidget(subtitle)

    card, form = _make_card(qt_widgets)
    mode_combo = qt_widgets.QComboBox()
    for m in MODES:
        mode_combo.addItem(m)
    mode_combo.setCurrentText(initial_mode if initial_mode in MODES else "presentation")
    mode_combo.setToolTip("Presentation: slides + notes + laser. Remote: full desktop touchpad.")

    policy_combo = qt_widgets.QComboBox()
    policy_combo.addItem("Allow (Presenter)", "allow")
    policy_combo.addItem("Viewer (Q&A & view only)", "viewer")
    policy_combo.addItem("Muted (View-only)", "muted")
    policy_combo.addItem("Reject extra devices", "reject")
    policy_combo.setToolTip("Controls what new phones can do when they scan the QR code.")

    pin_edit = qt_widgets.QLineEdit()
    pin_edit.setPlaceholderText("Optional 4-8 digit Join PIN (leave blank for QR-only)")
    pin_edit.setToolTip("Require guests to enter a short numeric PIN after scanning the QR code.")

    tls_cb = qt_widgets.QCheckBox("Enable HTTPS encryption (--tls)")
    tls_cb.setToolTip("Recommended on shared/conference Wi-Fi; generates a local self-signed cert.")
    lock_cb = qt_widgets.QCheckBox("Lock to first device (single-presenter safety)")
    lock_cb.setChecked(True)
    lock_cb.setToolTip("Uncheck to let co-presenters or audience Q&A participants connect.")
    ephemeral_cb = qt_widgets.QCheckBox("Public-PC zero-trace mode (ephemeral)")
    ephemeral_cb.setToolTip("Keeps all logs and data in RAM only; wipes everything on exit.")

    form.addWidget(qt_widgets.QLabel("Session Mode"))
    form.addWidget(mode_combo)
    form.addWidget(qt_widgets.QLabel("New Joiners Policy"))
    form.addWidget(policy_combo)
    form.addWidget(qt_widgets.QLabel("Optional Room PIN"))
    form.addWidget(pin_edit)
    form.addWidget(tls_cb)
    form.addWidget(lock_cb)
    form.addWidget(ephemeral_cb)
    layout.addWidget(card)

    err_lbl = qt_widgets.QLabel("")
    err_lbl.setStyleSheet("color: #f87171; font-weight: 600;")
    err_lbl.setVisible(False)
    layout.addWidget(err_lbl)

    btn_row = qt_widgets.QHBoxLayout()
    cancel_btn = qt_widgets.QPushButton("Cancel")
    start_btn = qt_widgets.QPushButton("Start Slider")
    start_btn.setObjectName("primaryBtn")
    btn_row.addStretch(1)
    btn_row.addWidget(cancel_btn)
    btn_row.addWidget(start_btn)
    layout.addLayout(btn_row)

    result_box: list[dict[str, Any] | None] = [None]

    def _on_start() -> None:
        try:
            cfg = build_config_from_gui_options(
                mode=mode_combo.currentText(),
                lock_ip=bool(lock_cb.isChecked()),
                join_policy=str(policy_combo.currentData() or "allow"),
                join_pin=pin_edit.text(),
                ephemeral=bool(ephemeral_cb.isChecked()),
            )
            result_box[0] = {"config": cfg, "tls": bool(tls_cb.isChecked())}
            dlg.accept()
        except ValueError as exc:
            err_lbl.setText(str(exc))
            err_lbl.setVisible(True)

    cancel_btn.clicked.connect(dlg.reject)
    start_btn.clicked.connect(_on_start)
    dlg.exec()
    return result_box[0]


def _build_header_bar(
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    get_origin: Callable[[], str],
    on_copy_url: Callable[[], None],
    on_copy_debug: Callable[[], None],
    on_quit: Callable[[], None],
) -> tuple[Any, Callable[[dict[str, Any]], None]]:
    """Build the top header bar with brand badge, live health badges, and quick actions."""
    bar = qt_widgets.QWidget()
    bar.setObjectName("headerBar")
    row = qt_widgets.QHBoxLayout(bar)
    row.setContentsMargins(18, 12, 18, 12)
    row.setSpacing(8)

    brand = qt_widgets.QLabel("Slider")
    brand.setObjectName("brandTitle")
    ver_badge = qt_widgets.QLabel(f"v{format_version()}")
    ver_badge.setObjectName("versionBadge")
    live_pill = qt_widgets.QLabel("● Ready")
    live_pill.setObjectName("liveStatusPill")

    badge_labels: dict[str, Any] = {}
    row.addWidget(brand)
    row.addWidget(ver_badge)
    row.addWidget(live_pill)
    for badge in build_gui_health_badges(server):
        lbl = qt_widgets.QLabel(badge["label"])
        state = badge["state"]
        lbl.setObjectName(
            "healthBadgeOk"
            if state == "ok"
            else ("healthBadgeWarn" if state == "warn" else "healthBadgeInfo")
        )
        lbl.setToolTip(badge["tooltip"])
        badge_labels[badge["id"]] = lbl
        row.addWidget(lbl)

    copy_btn = qt_widgets.QPushButton("Copy URL")
    debug_btn = qt_widgets.QPushButton("Copy Debug")
    debug_btn.setToolTip("Copy sanitized diagnostics JSON (no tokens or passwords) to clipboard.")
    admin_btn = qt_widgets.QPushButton("Web Admin")
    admin_btn.setObjectName("primaryBtn")
    stop_btn = qt_widgets.QPushButton("Stop")
    stop_btn.setObjectName("dangerBtn")
    stop_btn.setToolTip("Stop the Slider server and clean up overlays & temporary rules.")

    copy_btn.clicked.connect(on_copy_url)
    debug_btn.clicked.connect(on_copy_debug)
    admin_btn.clicked.connect(
        lambda: webbrowser.open(f"{get_origin()}/{server.state.config.token}/admin")
    )
    stop_btn.clicked.connect(on_quit)

    row.addStretch(1)
    row.addWidget(copy_btn)
    row.addWidget(debug_btn)
    row.addWidget(admin_btn)
    row.addWidget(stop_btn)

    def _refresh(snap: dict[str, Any]) -> None:
        online = sum(1 for c in snap.get("clients", []) if c.get("online") and c.get("role") != "host")
        mode_txt = str(snap.get("mode") or server.state.config.mode).capitalize()
        live_pill.setText(f"● {mode_txt} · {online} online")
        for badge in build_gui_health_badges(server):
            lbl = badge_labels.get(badge["id"])
            if lbl is not None:
                lbl.setText(badge["label"])
                lbl.setToolTip(badge["tooltip"])

    return bar, _refresh


def _build_updates_card(
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    parent_win: Any,
) -> tuple[Any, Callable[[], None]]:
    """Build the Diagnostics & Opt-in GitHub Releases card."""
    card, layout = _make_card(qt_widgets)
    heading = qt_widgets.QLabel("Diagnostics & Updates")
    heading.setObjectName("sectionTitle")
    layout.addWidget(heading)

    is_ephemeral = bool(server.state.config.ephemeral)
    opt_in_initial = load_update_check_pref(ephemeral=is_ephemeral)
    update_row = qt_widgets.QHBoxLayout()
    update_opt_in_cb = qt_widgets.QCheckBox("Check GitHub Releases (opt-in)")
    update_opt_in_cb.setChecked(opt_in_initial)
    check_updates_btn = qt_widgets.QPushButton("Check Now")
    diag_btn = qt_widgets.QPushButton("Export Diagnostics (.zip)")
    update_row.addWidget(update_opt_in_cb)
    update_row.addStretch(1)
    update_row.addWidget(check_updates_btn)
    update_row.addWidget(diag_btn)
    layout.addLayout(update_row)

    update_status_label = qt_widgets.QLabel(
        "Zero-trace ephemeral mode — no local files persisted"
        if is_ephemeral
        else "Automatic update checks are off (no outbound internet traffic)"
    )
    update_status_label.setObjectName("mutedMeta")
    layout.addWidget(update_status_label)

    pending_update: list[UpdateCheckResult | None] = [None]
    check_busy: list[bool] = [False]

    def _run_update_check() -> None:
        if check_busy[0]:
            return
        check_busy[0] = True
        update_status_label.setText("Checking GitHub Releases…")

        def _worker() -> None:
            pending_update[0] = check_github_releases()
            check_busy[0] = False

        threading.Thread(target=_worker, name="slider-update-check", daemon=True).start()

    def _on_opt_in_toggled(checked: bool) -> None:
        save_update_check_pref(bool(checked), ephemeral=is_ephemeral)
        if checked:
            _run_update_check()
        else:
            update_status_label.setText("Automatic update checks are off")

    def _export_diagnostics() -> None:
        try:
            from .cli_doctor import create_debug_bundle

            target, _ = qt_widgets.QFileDialog.getSaveFileName(
                parent_win,
                "Save Sanitized Diagnostics (.zip)",
                "slider-diagnostics.zip",
            )
            if target:
                create_debug_bundle(
                    target,
                    live_state=server.state,
                    host=server.state.config.host,
                    port=int(server.server_address[1]),
                )
        except Exception as exc:
            _show_gui_error(qt_widgets, parent_win, "Diagnostics Export Error", exc)

    diag_btn.clicked.connect(_export_diagnostics)
    update_opt_in_cb.toggled.connect(_on_opt_in_toggled)
    check_updates_btn.clicked.connect(_run_update_check)
    if opt_in_initial:
        _run_update_check()

    def _poll_update_label() -> None:
        upd = pending_update[0]
        if upd is None:
            return
        pending_update[0] = None
        if upd.error:
            update_status_label.setText(upd.error)
        elif upd.update_available:
            update_status_label.setText(
                f"Update available: v{upd.latest_version} (current v{upd.current_version})"
            )
        else:
            update_status_label.setText(f"Up to date (v{upd.current_version})")

    return card, _poll_update_label


def _resolve_qt_active_qr(
    snap: dict[str, Any],
    *,
    base_url: str,
    selected_qr_kind: str,
    override_qr_url: str,
) -> tuple[str, str]:
    raw_links = snap.get("role_links")
    role_links: dict[str, Any] = raw_links if isinstance(raw_links, dict) else {}
    if selected_qr_kind == "one_use" and override_qr_url:
        return override_qr_url, "1-Use QR Invite (valid 2 min)"
    if selected_qr_kind in ("presenter", "moderator", "viewer") and role_links.get(selected_qr_kind):
        return str(role_links[selected_qr_kind]), f"Scan for {selected_qr_kind.capitalize()} invite"
    return override_qr_url or base_url, "Scan with phone camera to connect"


def _build_session_qr_column(qt_core: Any, qt_widgets: Any) -> tuple[Any, dict[str, Any]]:
    """Build the left QR card column for the Session & QR tab."""
    left_col = qt_widgets.QVBoxLayout()
    left_col.setSpacing(10)
    qr_target_row = qt_widgets.QHBoxLayout()
    qr_target_row.addWidget(qt_widgets.QLabel("QR Link"))
    qr_role_combo = qt_widgets.QComboBox()
    for label, key in (
        ("Session (Default)", "session"),
        ("Co-Presenter Role", "presenter"),
        ("Moderator Role", "moderator"),
        ("Viewer (Q&A Only)", "viewer"),
        ("1-Use Invite (2m)", "one_use"),
    ):
        qr_role_combo.addItem(label, key)
    qr_target_row.addWidget(qr_role_combo, 1)
    left_col.addLayout(qr_target_row)

    qr_card, qr_layout = _make_card(qt_widgets, object_name="qrCard")
    qr_label = qt_widgets.QLabel("QR")
    qr_label.setAlignment(qt_core.Qt.AlignmentFlag.AlignCenter)
    qr_label.setMinimumSize(230, 230)
    qr_caption = qt_widgets.QLabel("Scan with phone camera to connect")
    qr_caption.setObjectName("qrCaption")
    qr_caption.setAlignment(qt_core.Qt.AlignmentFlag.AlignCenter)
    qr_layout.addWidget(qr_label)
    qr_layout.addWidget(qr_caption)
    left_col.addWidget(qr_card)

    url_edit = qt_widgets.QLineEdit()
    url_edit.setReadOnly(True)
    mdns_label = qt_widgets.QLabel("")
    mdns_label.setObjectName("mutedMeta")
    invite_btn = qt_widgets.QPushButton("Generate 1-Use QR Invite")
    invite_btn.setObjectName("primaryBtn")
    left_col.addWidget(url_edit)
    left_col.addWidget(mdns_label)
    left_col.addWidget(invite_btn)
    left_col.addStretch(1)
    return left_col, {
        "qr_role_combo": qr_role_combo,
        "qr_label": qr_label,
        "qr_caption": qr_caption,
        "url_edit": url_edit,
        "mdns_label": mdns_label,
        "invite_btn": invite_btn,
    }


def _sync_combo_data(combo: Any, value: str) -> None:
    idx = combo.findData(value)
    if idx >= 0 and combo.currentIndex() != idx:
        combo.blockSignals(True)
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)


def _build_session_security_card(
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    on_refresh: Callable[[], None],
) -> tuple[Any, dict[str, Any]]:
    """Build the Session & Security card with mode, join policy, monitor, and security buttons."""
    sec_card, sec_layout = _make_card(qt_widgets)
    sec_title = qt_widgets.QLabel("Session & Security")
    sec_title.setObjectName("sectionTitle")
    sec_layout.addWidget(sec_title)

    mode_row = qt_widgets.QHBoxLayout()
    mode_row.addWidget(qt_widgets.QLabel("Active Mode"))
    mode_combo = qt_widgets.QComboBox()
    for mode_name in MODES:
        mode_combo.addItem(mode_name)
    mode_combo.setCurrentText(server.state.config.mode)
    mode_combo.setToolTip("Switch remote controls live without restarting Slider.")
    mode_row.addWidget(mode_combo, 1)
    sec_layout.addLayout(mode_row)

    policy_row = qt_widgets.QHBoxLayout()
    policy_row.addWidget(qt_widgets.QLabel("New Joiners"))
    policy_combo = qt_widgets.QComboBox()
    for p_label, p_val in (
        ("Allow (Presenter)", "allow"),
        ("Viewer (Q&A Only)", "viewer"),
        ("Muted (View-only)", "muted"),
        ("Reject Extra", "reject"),
    ):
        policy_combo.addItem(p_label, p_val)
    policy_combo.setToolTip("Default permission level assigned to new devices that scan the QR code.")
    policy_row.addWidget(policy_combo, 1)

    monitor_combo = qt_widgets.QComboBox()
    monitor_combo.setToolTip("Choose which display monitor is shared in previews and screen overlays.")
    for mon in server.state.list_monitors():
        monitor_combo.addItem(str(mon.get("label") or mon.get("id")), str(mon.get("id") or "auto"))
    policy_row.addWidget(qt_widgets.QLabel("Display"))
    policy_row.addWidget(monitor_combo, 1)
    sec_layout.addLayout(policy_row)

    pin_label = qt_widgets.QLabel("Join PIN: Off")
    pin_label.setObjectName("pinBadge")
    status_label = qt_widgets.QLabel("Ready")
    status_label.setObjectName("mutedMeta")
    sec_layout.addWidget(pin_label)
    sec_layout.addWidget(status_label)

    btn_row = qt_widgets.QHBoxLayout()
    pin_btn = qt_widgets.QPushButton("Toggle Join PIN")
    rotate_btn = qt_widgets.QPushButton("Rotate Token (60s)")
    rotate_btn.setObjectName("warnBtn")
    kick_rotate_cb = qt_widgets.QCheckBox("Kick guests on rotate")
    panic_clear_btn = qt_widgets.QPushButton("Panic Clear Overlay")
    purge_btn = qt_widgets.QPushButton("Purge Session Data")
    purge_btn.setObjectName("dangerBtn")
    for b in (pin_btn, rotate_btn, panic_clear_btn, purge_btn):
        btn_row.addWidget(b)
    sec_layout.addLayout(btn_row)
    sec_layout.addWidget(kick_rotate_cb)

    def _on_mode_changed(m: str) -> None:
        if m != server.state.config.mode:
            server.state.set_mode(m)
            on_refresh()

    def _on_policy_changed(_idx: int) -> None:
        val = str(policy_combo.currentData() or "allow")
        if val != server.state.access.join_policy:
            with contextlib.suppress(ValueError):
                server.state.set_join_policy(val)
            on_refresh()

    def _on_monitor_changed(_idx: int) -> None:
        val = str(monitor_combo.currentData() or "auto")
        if val != server.state.selected_monitor:
            server.state.set_target_monitor(val)
            on_refresh()

    mode_combo.currentTextChanged.connect(_on_mode_changed)
    policy_combo.currentIndexChanged.connect(_on_policy_changed)
    monitor_combo.currentIndexChanged.connect(_on_monitor_changed)

    return sec_card, {
        "policy_combo": policy_combo,
        "monitor_combo": monitor_combo,
        "pin_label": pin_label,
        "status_label": status_label,
        "pin_btn": pin_btn,
        "rotate_btn": rotate_btn,
        "kick_rotate_cb": kick_rotate_cb,
        "panic_clear_btn": panic_clear_btn,
        "purge_btn": purge_btn,
    }


def _build_session_tab(
    qt_core: Any,
    qt_gui: Any,
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    parent_win: Any,
    get_origin: Callable[[], str],
    on_refresh: Callable[[], None],
) -> tuple[Any, Callable[[dict[str, Any]], None], Callable[[], str]]:
    """Build Tab 1: Modern 2-column QR Card + Session, Security & Updates Cards."""
    tab = qt_widgets.QWidget()
    root_row = qt_widgets.QHBoxLayout(tab)
    root_row.setContentsMargins(16, 12, 16, 16)
    root_row.setSpacing(16)

    left_col, qr_refs = _build_session_qr_column(qt_core, qt_widgets)
    qr_role_combo = qr_refs["qr_role_combo"]
    qr_label = qr_refs["qr_label"]
    qr_caption = qr_refs["qr_caption"]
    url_edit = qr_refs["url_edit"]
    mdns_label = qr_refs["mdns_label"]
    invite_btn = qr_refs["invite_btn"]
    root_row.addLayout(left_col, 0)

    right_col = qt_widgets.QVBoxLayout()
    right_col.setSpacing(12)

    sec_card, sec_refs = _build_session_security_card(qt_widgets, server=server, on_refresh=on_refresh)
    policy_combo = sec_refs["policy_combo"]
    monitor_combo = sec_refs["monitor_combo"]
    pin_label = sec_refs["pin_label"]
    status_label = sec_refs["status_label"]
    kick_rotate_cb = sec_refs["kick_rotate_cb"]
    right_col.addWidget(sec_card)

    updates_card, poll_update_label = _build_updates_card(
        qt_widgets, server=server, parent_win=parent_win
    )
    right_col.addWidget(updates_card)
    right_col.addStretch(1)
    root_row.addLayout(right_col, 1)

    override_qr_url: list[str] = [""]
    last_qr_url: list[str] = [""]

    def _run_guarded(title: str, action: Callable[[], Any]) -> None:
        try:
            action()
            on_refresh()
        except Exception as exc:
            _show_gui_error(qt_widgets, parent_win, title, exc)

    def _toggle_pin() -> None:
        server.state.set_join_pin(enabled=not server.state.join_security.pin_required)

    def _rotate_token() -> None:
        override_qr_url[0] = ""
        kick_now = bool(kick_rotate_cb.isChecked())
        server.state.rotate_session_token(grace_seconds=0.0 if kick_now else 60.0, kick_guests=kick_now)

    def _mint_invite() -> None:
        inv = server.state.create_short_lived_invite(ttl_seconds=120.0, max_uses=1)
        override_qr_url[0] = f"{get_origin()}/invite/{inv.token}"
        with contextlib.suppress(Exception):
            qr_role_combo.setCurrentIndex(4)

    def _on_qr_role_changed(_idx: int) -> None:
        role_key = str(qr_role_combo.currentData() or "session")
        if role_key == "one_use" and not override_qr_url[0]:
            _run_guarded("Invite Error", _mint_invite)
            return
        if role_key != "one_use":
            override_qr_url[0] = ""
        on_refresh()

    qr_role_combo.currentIndexChanged.connect(_on_qr_role_changed)
    sec_refs["pin_btn"].clicked.connect(lambda: _run_guarded("Join PIN Error", _toggle_pin))
    sec_refs["rotate_btn"].clicked.connect(lambda: _run_guarded("Token Rotation Error", _rotate_token))
    invite_btn.clicked.connect(lambda: _run_guarded("Invite Error", _mint_invite))
    sec_refs["panic_clear_btn"].clicked.connect(
        lambda: _run_guarded("Overlay Clear Error", server.state.panic_clear_overlay)
    )
    sec_refs["purge_btn"].clicked.connect(
        lambda: _run_guarded(
            "Purge Error", lambda: server.state.retention.purge_now(reason="gui_manual")
        )
    )

    def _refresh(snap: dict[str, Any]) -> None:
        _sync_combo_data(policy_combo, str(snap.get("join_policy") or "allow"))
        _sync_combo_data(monitor_combo, str(snap.get("selected_monitor") or "auto"))
        base_url = server.state.invite_url or f"{get_origin()}/{server.state.config.token}/"
        active_url, caption = _resolve_qt_active_qr(
            snap,
            base_url=base_url,
            selected_qr_kind=str(qr_role_combo.currentData() or "session"),
            override_qr_url=override_qr_url[0],
        )
        qr_caption.setText(caption)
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
        pin_label.setText(
            f"Join PIN: {pin_info.get('pin', '')} (Active)"
            if pin_info.get("enabled")
            else "Join PIN: Off"
        )
        rot = sec.get("token_rotation") or {}
        grace_txt = f" · Grace: {rot['grace_remaining_s']}s" if rot.get("grace_active") else ""
        online = sum(1 for c in snap.get("clients", []) if c.get("online") and c.get("role") != "host")
        status_label.setText(
            f"Online: {online} · WebSocket: {snap.get('ws_clients', 0)} · SSE: {snap.get('sse_subscribers', 0)}{grace_txt}"
        )
        poll_update_label()

    return tab, _refresh, lambda: url_edit.text()


def _build_tools_tab(
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    on_refresh: Callable[[], None],
) -> tuple[Any, Callable[[dict[str, Any]], None]]:
    """Build Tab 2: Room & Presenter Tools with plain-English tooltips on every setting."""
    tab = qt_widgets.QWidget()
    layout = qt_widgets.QVBoxLayout(tab)
    layout.setContentsMargins(16, 12, 16, 16)
    layout.setSpacing(12)

    room_card, room_box = _make_card(qt_widgets)
    room_title = qt_widgets.QLabel("Presentation & Audience Tools")
    room_title.setObjectName("sectionTitle")
    room_box.addWidget(room_title)

    rehearsal_cb = qt_widgets.QCheckBox("Rehearsal Pacing — track time spent on each slide")
    handoff_cb = qt_widgets.QCheckBox(
        "Stage Handoff Queue — let one co-presenter hold slide control at a time"
    )
    qa_cb = qt_widgets.QCheckBox("Live Audience Q&A — let attendees submit and upvote questions")
    qa_mod_cb = qt_widgets.QCheckBox("Q&A Pre-Approval — require moderator approval before display")
    reactions_cb = qt_widgets.QCheckBox(
        "Audience Reactions — decaying audience pulse counters (off by default)"
    )
    paint_cb = qt_widgets.QCheckBox("Allow Client Slide Drawing — off by default to prevent sabotage")
    for cb, tip in (
        (rehearsal_cb, "Records per-slide durations and pacing warnings for post-talk reports."),
        (
            handoff_cb,
            "Off by default so all co-presenters can freely present. When on, only the active speaker (or Admin) controls slides; never transfers Admin rights.",
        ),
        (qa_cb, "Enables the live Q&A inbox on connected phones and viewers."),
        (qa_mod_cb, "Holds incoming audience questions in a pending queue until approved."),
        (reactions_cb, "Shows lightweight ephemeral reaction counters without chat clutter."),
        (paint_cb, "When unchecked, only the Admin can draw ink strokes on slides."),
    ):
        cb.setToolTip(tip)
        room_box.addWidget(cb)
    layout.addWidget(room_card)

    host_card, host_box = _make_card(qt_widgets)
    host_title = qt_widgets.QLabel("Host, Network & Privacy Guardrails")
    host_title.setObjectName("sectionTitle")
    host_box.addWidget(host_title)

    audio_stream_cb = qt_widgets.QCheckBox(
        "Remote Host Audio Stream — stream desktop sound to Remote mode clients"
    )
    clip_cb = qt_widgets.QCheckBox("Host Clipboard Sync (Admin only) — copy/paste text from phone")
    mdns_cb = qt_widgets.QCheckBox("mDNS (.local) Discovery — advertise slider.local on LAN")
    mod_del_cb = qt_widgets.QCheckBox("Allow Moderators to Mute / Kick / Ban clients")
    audio_cb = qt_widgets.QCheckBox("Mute Host Desktop Audio while presenting")
    dnd_cb = qt_widgets.QCheckBox("Enable Host Do-Not-Disturb notifications suppression")
    for cb, tip in (
        (
            audio_stream_cb,
            "Streams low-latency 24kHz PCM desktop audio to clients in Remote mode (requires parec or ffmpeg).",
        ),
        (clip_cb, "Off by default. Lets only the Admin read or write the host OS clipboard."),
        (mdns_cb, "Disable on enterprise/locked-down Wi-Fi where multicast is blocked."),
        (mod_del_cb, "Grants moderators client moderation actions alongside Q&A triage."),
        (audio_cb, "Temporarily mutes host system audio; automatically restored on exit."),
        (dnd_cb, "Suppresses desktop notification popups during screen sharing."),
    ):
        cb.setToolTip(tip)
        host_box.addWidget(cb)
    layout.addWidget(host_card)
    layout.addStretch(1)

    syncing = [False]

    def _wire(cb: Any, handler: Callable[[bool], Any]) -> None:
        def _on_toggle(checked: bool) -> None:
            if syncing[0]:
                return
            with contextlib.suppress(Exception):
                handler(bool(checked))
            on_refresh()

        cb.toggled.connect(_on_toggle)

    _wire(rehearsal_cb, lambda on: server.state.control_rehearsal("start" if on else "disable"))
    _wire(handoff_cb, lambda on: server.state.set_stage_handoff_enabled(on))
    _wire(qa_cb, lambda on: server.state.set_qa_enabled(on))
    _wire(qa_mod_cb, lambda on: server.state.set_qa_moderation(on))
    _wire(reactions_cb, lambda on: server.state.set_reactions_enabled(on))
    _wire(paint_cb, lambda on: server.state.set_client_paint_enabled(on))
    _wire(audio_stream_cb, lambda on: server.state.set_remote_audio_enabled(on))
    _wire(clip_cb, lambda on: server.state.set_clipboard_enabled(on))
    _wire(mdns_cb, lambda on: server.state.toggle_mdns(on))
    _wire(mod_del_cb, lambda on: server.state.set_moderator_delegation(on))
    _wire(audio_cb, lambda on: server.state.set_privacy_guardrails(mute_audio=on))
    _wire(dnd_cb, lambda on: server.state.set_privacy_guardrails(dnd=on))

    def _refresh(snap: dict[str, Any]) -> None:
        syncing[0] = True
        try:
            rehearsal_cb.setChecked(bool((snap.get("rehearsal") or {}).get("enabled")))
            handoff_cb.setChecked(bool(snap.get("stage_handoff_enabled")))
            qa_cb.setChecked(bool((snap.get("qa") or {}).get("enabled")))
            qa_mod_cb.setChecked(bool((snap.get("qa") or {}).get("moderation_required")))
            reactions_cb.setChecked(bool(snap.get("reactions_enabled")))
            paint_cb.setChecked(bool(snap.get("client_paint_enabled")))
            audio_info = snap.get("remote_audio") or {}
            audio_stream_cb.setEnabled(bool(audio_info.get("available")))
            audio_stream_cb.setChecked(bool(audio_info.get("enabled")))
            clip_cb.setChecked(bool(snap.get("clipboard_enabled")))
            mdns_cb.setChecked(bool((snap.get("mdns") or {}).get("active")))
            mod_del_cb.setChecked(snap.get("moderator_can_moderate_clients") is not False)
            pg = snap.get("privacy_guard") or {}
            audio_cb.setChecked(bool(pg.get("audio_muted")))
            dnd_cb.setChecked(bool(pg.get("dnd_active")))
        finally:
            syncing[0] = False

    return tab, _refresh


def _build_clients_tab(
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    on_refresh: Callable[[], None],
) -> tuple[Any, Callable[[dict[str, Any]], None]]:
    """Build Tab 3: Live Clients table with Role, Clear Paints, Mute, Kick, and Ban controls."""
    tab = qt_widgets.QWidget()
    layout = qt_widgets.QVBoxLayout(tab)
    layout.setContentsMargins(16, 12, 16, 16)
    layout.setSpacing(12)

    toolbar = qt_widgets.QHBoxLayout()
    mute_all_btn = qt_widgets.QPushButton("Mute All")
    mute_all_btn.setObjectName("warnBtn")
    role_pres_btn = qt_widgets.QPushButton("Presenter")
    role_mod_btn = qt_widgets.QPushButton("Moderator")
    role_view_btn = qt_widgets.QPushButton("Viewer")
    clear_ink_btn = qt_widgets.QPushButton("Clear Paints")
    mute_sel_btn = qt_widgets.QPushButton("Mute 2m")
    kick_btn = qt_widgets.QPushButton("Kick")
    ban_btn = qt_widgets.QPushButton("Ban")
    ban_btn.setObjectName("dangerBtn")
    for b in (
        mute_all_btn,
        role_pres_btn,
        role_mod_btn,
        role_view_btn,
        clear_ink_btn,
        mute_sel_btn,
        kick_btn,
        ban_btn,
    ):
        toolbar.addWidget(b)
    toolbar.addStretch(1)
    layout.addLayout(toolbar)

    table = qt_widgets.QTableWidget(0, 6)
    table.setHorizontalHeaderLabels(["Name", "Role", "IP", "Vendor / MAC", "Status", "Strokes"])
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setSelectionBehavior(qt_widgets.QAbstractItemView.SelectionBehavior.SelectRows)
    table.setEditTriggers(qt_widgets.QAbstractItemView.EditTrigger.NoEditTriggers)
    with contextlib.suppress(Exception):
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setStretchLastSection(True)
    layout.addWidget(table, 1)

    def _selected_ip() -> str:
        row = table.currentRow()
        if row < 0:
            return ""
        item = table.item(row, 2)
        return item.text().strip() if item is not None else ""

    def _safe_call(fn: Callable[[], Any]) -> None:
        with contextlib.suppress(ValueError):
            fn()
        on_refresh()

    mute_all_btn.clicked.connect(
        lambda: _safe_call(
            lambda: server.state.set_all_clients_muted(not server.state.access.clients_muted)
        )
    )
    role_pres_btn.clicked.connect(
        lambda: _safe_call(
            lambda: server.state.set_client_role(_selected_ip(), "presenter") if _selected_ip() else None
        )
    )
    role_mod_btn.clicked.connect(
        lambda: _safe_call(
            lambda: server.state.set_client_role(_selected_ip(), "moderator") if _selected_ip() else None
        )
    )
    role_view_btn.clicked.connect(
        lambda: _safe_call(
            lambda: server.state.set_client_role(_selected_ip(), "viewer") if _selected_ip() else None
        )
    )
    clear_ink_btn.clicked.connect(
        lambda: _safe_call(
            lambda: server.state.clear_client_annotations(_selected_ip()) if _selected_ip() else None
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
            vendor = str(c.get("vendor") or "")
            mac = str(c.get("mac") or "")
            net_id = f"{vendor} ({mac})" if (vendor and mac) else (vendor or mac or "—")
            vals = [
                str(c.get("display_name") or c.get("ip") or ""),
                str(c.get("role") or ""),
                str(c.get("ip") or ""),
                net_id,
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
    on_refresh: Callable[[], None],
) -> tuple[Any, Any, Callable[[dict[str, Any]], None]]:
    """Build Tab 4 (Q&A & Dynamic Report Export) and Tab 5 (Searchable/Wrappable Live Logs)."""
    qa_tab = qt_widgets.QWidget()
    qa_layout = qt_widgets.QVBoxLayout(qa_tab)
    qa_layout.setContentsMargins(16, 12, 16, 16)
    qa_layout.setSpacing(12)

    mod_bar = qt_widgets.QHBoxLayout()
    approve_btn = qt_widgets.QPushButton("Approve Selected")
    approve_btn.setObjectName("primaryBtn")
    decline_btn = qt_widgets.QPushButton("Decline Selected")
    decline_btn.setObjectName("dangerBtn")
    mod_bar.addWidget(approve_btn)
    mod_bar.addWidget(decline_btn)
    mod_bar.addStretch(1)
    qa_layout.addLayout(mod_bar)

    export_wrap = qt_widgets.QWidget()
    export_bar = qt_widgets.QHBoxLayout(export_wrap)
    export_bar.setContentsMargins(0, 0, 0, 0)
    scope_combo = qt_widgets.QComboBox()
    for label, sc in (
        ("Combined Report", "combined"),
        ("Q&A Only", "qa"),
        ("Rehearsal Pacing", "rehearsal"),
        ("Moderation Log", "moderation"),
    ):
        scope_combo.addItem(label, sc)
    redact_cb = qt_widgets.QCheckBox("Redact IP / MAC")
    redact_cb.setChecked(True)
    export_md_btn = qt_widgets.QPushButton("Export Markdown")
    export_md_btn.setObjectName("primaryBtn")
    export_json_btn = qt_widgets.QPushButton("Export JSON")
    export_csv_btn = qt_widgets.QPushButton("Export CSV")
    export_bar.addWidget(scope_combo)
    export_bar.addWidget(redact_cb)
    export_bar.addStretch(1)
    export_bar.addWidget(export_md_btn)
    export_bar.addWidget(export_json_btn)
    export_bar.addWidget(export_csv_btn)
    export_wrap.setVisible(False)
    qa_layout.addWidget(export_wrap)

    qa_table = qt_widgets.QTableWidget(0, 4)
    qa_table.setHorizontalHeaderLabels(["Votes", "Status", "Author", "Question"])
    qa_table.setAlternatingRowColors(True)
    qa_table.setShowGrid(False)
    qa_table.setSelectionBehavior(qt_widgets.QAbstractItemView.SelectionBehavior.SelectRows)
    qa_table.setEditTriggers(qt_widgets.QAbstractItemView.EditTrigger.NoEditTriggers)
    with contextlib.suppress(Exception):
        qa_table.verticalHeader().setVisible(False)
        qa_table.horizontalHeader().setStretchLastSection(True)
    qa_layout.addWidget(qa_table, 1)

    cached_qa_ids: list[str] = []

    def _moderate_selected(action: str) -> None:
        row = qa_table.currentRow()
        if 0 <= row < len(cached_qa_ids):
            with contextlib.suppress(Exception):
                server.state.moderate_qa_question(cached_qa_ids[row], action=action, is_admin=True)
            on_refresh()

    approve_btn.clicked.connect(lambda: _moderate_selected("approve"))
    decline_btn.clicked.connect(lambda: _moderate_selected("decline"))

    def _export_report(fmt: str) -> None:
        try:
            scope_val = str(scope_combo.currentData() or "combined")
            raw, _mime, ext = server.state.export_session_report(
                fmt=fmt, scope=scope_val, redact_pii=bool(redact_cb.isChecked())
            )
            target, _ = qt_widgets.QFileDialog.getSaveFileName(
                parent_win, f"Save Slider Report (.{ext})", f"slider-report-{scope_val}.{ext}"
            )
            if target:
                Path(target).write_bytes(raw)
        except Exception as exc:
            _show_gui_error(qt_widgets, parent_win, "Report Export Error", exc)

    export_md_btn.clicked.connect(lambda: _export_report("md"))
    export_json_btn.clicked.connect(lambda: _export_report("json"))
    export_csv_btn.clicked.connect(lambda: _export_report("csv"))

    logs_tab = qt_widgets.QWidget()
    logs_layout = qt_widgets.QVBoxLayout(logs_tab)
    logs_layout.setContentsMargins(16, 12, 16, 16)
    logs_layout.setSpacing(10)

    log_bar = qt_widgets.QHBoxLayout()
    log_search = qt_widgets.QLineEdit()
    log_search.setPlaceholderText("Filter logs…")
    log_wrap_cb = qt_widgets.QCheckBox("Wrap Lines")
    log_wrap_cb.setChecked(True)
    log_bar.addWidget(log_search, 1)
    log_bar.addWidget(log_wrap_cb)
    logs_layout.addLayout(log_bar)

    log_view = qt_widgets.QPlainTextEdit()
    log_view.setObjectName("logConsole")
    log_view.setReadOnly(True)
    logs_layout.addWidget(log_view, 1)
    last_log_seq: list[int] = [0]
    last_query: list[str] = [""]

    def _on_wrap_toggled(checked: bool) -> None:
        mode = (
            qt_widgets.QPlainTextEdit.LineWrapMode.WidgetWidth
            if checked
            else qt_widgets.QPlainTextEdit.LineWrapMode.NoWrap
        )
        log_view.setLineWrapMode(mode)

    log_wrap_cb.toggled.connect(_on_wrap_toggled)

    def _refresh(snap: dict[str, Any]) -> None:
        qa_snap = snap.get("qa") or {}
        items = list(qa_snap.get("items") or [])
        cached_qa_ids[:] = [str(it.get("id") or "") for it in items]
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

        reh = snap.get("rehearsal") or {}
        has_reports = (
            len(items) > 0
            or int(reh.get("visited_slides") or 0) > 0
            or bool(reh.get("slides"))
            or int(snap.get("moderation_count") or 0) > 0
        )
        export_wrap.setVisible(has_reports)

        q_txt = log_search.text().strip()
        if q_txt != last_query[0]:
            last_query[0] = q_txt
            last_log_seq[0] = 0
            log_view.clear()
        page = server.state.log_buffer.snapshot_page(since=last_log_seq[0], query=q_txt, limit=200)
        entries = list(page.get("entries") or [])
        if entries:
            last_log_seq[0] = int(page.get("latest_seq", last_log_seq[0]))
            lines = [
                f"{e.get('ts', '')} [{e.get('level', 'INFO')}] {e.get('message', '')}" for e in entries
            ]
            log_view.appendPlainText("\n".join(lines))

    return qa_tab, logs_tab, _refresh


def _build_dev_tab(
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    on_copy_debug: Callable[[], None],
) -> tuple[Any, Callable[[dict[str, Any]], None]]:
    """Build Tab 6: Dev Mode telemetry, protocol diagnostics, and sanitized raw state JSON."""
    tab = qt_widgets.QWidget()
    layout = qt_widgets.QVBoxLayout(tab)
    layout.setContentsMargins(16, 12, 16, 16)
    layout.setSpacing(10)

    bar = qt_widgets.QHBoxLayout()
    summary_lbl = qt_widgets.QLabel(f"Protocol v{PROTOCOL_VERSION} · Waiting for telemetry…")
    summary_lbl.setObjectName("mutedMeta")
    copy_btn = qt_widgets.QPushButton("Copy Debug Bundle")
    copy_btn.setObjectName("primaryBtn")
    copy_btn.clicked.connect(on_copy_debug)
    bar.addWidget(summary_lbl, 1)
    bar.addWidget(copy_btn)
    layout.addLayout(bar)

    raw_view = qt_widgets.QPlainTextEdit()
    raw_view.setObjectName("logConsole")
    raw_view.setReadOnly(True)
    layout.addWidget(raw_view, 1)

    def _refresh(snap: dict[str, Any]) -> None:
        tel = snap.get("telemetry") or {}
        rtt_info = tel.get("rtt_ms") or {}
        enc_info = tel.get("encode_ms") or {}
        rl_info = tel.get("rate_limits") or {}
        rtt_p50 = rtt_info.get("p50")
        jitter = rtt_info.get("jitter", 0)
        enc_p50 = enc_info.get("p50")
        fps_val = enc_info.get("fps", 0.0)
        rtt_txt = f"{rtt_p50}ms (±{jitter}ms)" if rtt_p50 is not None else "—"
        enc_txt = f"{enc_p50}ms ({fps_val:.1f} FPS)" if enc_p50 is not None else "—"
        summary_lbl.setText(
            f"Protocol v{PROTOCOL_VERSION} · Backend: {snap.get('backend', '?')} · "
            f"RTT: {rtt_txt} · Encode: {enc_txt} · Dropped: {tel.get('dropped_frames', 0)} · "
            f"Queue: {tel.get('queue_depth', 0)} · Rate Limits: {rl_info.get('total', 0)}"
        )
        raw_view.setPlainText(build_sanitized_debug_summary(server))

    return tab, _refresh


def _create_qt_tray_icon(
    qt_widgets: Any,
    *,
    icon: Any,
    app: Any,
    server: SliderHTTPServer,
    origin: str,
    on_toggle_window: Callable[[], None],
    on_copy_url: Callable[[], None],
    on_refresh: Callable[[], None],
    on_quit: Callable[[], None],
) -> Any:
    if not qt_widgets.QSystemTrayIcon.isSystemTrayAvailable():
        return None
    tray_icon = qt_widgets.QSystemTrayIcon(icon, app)
    menu = qt_widgets.QMenu()
    menu.addAction("Show / Hide Control Window", on_toggle_window)
    menu.addAction("Copy Remote URL", on_copy_url)
    menu.addAction(
        "Open Admin Console",
        lambda: webbrowser.open(f"{origin}/{server.state.config.token}/admin"),
    )
    menu.addSeparator()

    def _tray_rotate() -> None:
        server.state.rotate_session_token(grace_seconds=60.0)
        on_refresh()

    def _tray_toggle_pin() -> None:
        server.state.set_join_pin(enabled=not server.state.join_security.pin_required)
        on_refresh()

    def _tray_panic_clear() -> None:
        server.state.panic_clear_overlay()
        on_refresh()

    menu.addAction("Rotate Token (60s grace)", _tray_rotate)
    menu.addAction("Toggle Join PIN", _tray_toggle_pin)
    menu.addAction("Panic Clear Overlay", _tray_panic_clear)
    menu.addSeparator()
    menu.addAction("Quit Slider", on_quit)
    tray_icon.setContextMenu(menu)
    tray_icon.activated.connect(
        lambda reason: (
            on_toggle_window() if reason == qt_widgets.QSystemTrayIcon.ActivationReason.Trigger else None
        )
    )
    tray_icon.show()
    return tray_icon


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
    app.setStyleSheet(_SLIDER_QT_QSS)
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
    win.resize(860, 580)

    root_shell = qt_widgets.QWidget()
    root_shell.setObjectName("rootShell")
    shell_layout = qt_widgets.QVBoxLayout(root_shell)
    shell_layout.setContentsMargins(0, 0, 0, 0)
    shell_layout.setSpacing(0)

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

    session_tab, ref_session, get_active_url = _build_session_tab(
        qt_core,
        qt_gui,
        qt_widgets,
        server=server,
        parent_win=win,
        get_origin=_get_origin,
        on_refresh=_refresh_all,
    )

    def _copy_active_url() -> None:
        cb = qt_widgets.QApplication.clipboard()
        if cb is not None:
            cb.setText(get_active_url() or f"{origin}/{server.state.config.token}/")

    def _copy_debug_bundle() -> None:
        cb = qt_widgets.QApplication.clipboard()
        if cb is not None:
            cb.setText(build_sanitized_debug_summary(server))

    def _request_quit() -> None:
        quitting.set()
        server.state.request_shutdown()
        app.quit()

    header_bar, ref_header = _build_header_bar(
        qt_widgets,
        server=server,
        get_origin=_get_origin,
        on_copy_url=_copy_active_url,
        on_copy_debug=_copy_debug_bundle,
        on_quit=_request_quit,
    )
    shell_layout.addWidget(header_bar)

    tabs = qt_widgets.QTabWidget()
    tabs.setDocumentMode(True)
    tab_wrap = qt_widgets.QWidget()
    tab_wrap_layout = qt_widgets.QVBoxLayout(tab_wrap)
    tab_wrap_layout.setContentsMargins(12, 10, 12, 8)
    tab_wrap_layout.addWidget(tabs)
    shell_layout.addWidget(tab_wrap, 1)
    win.setCentralWidget(root_shell)

    tools_tab, ref_tools = _build_tools_tab(qt_widgets, server=server, on_refresh=_refresh_all)
    clients_tab, ref_clients = _build_clients_tab(qt_widgets, server=server, on_refresh=_refresh_all)
    qa_tab, logs_tab, ref_qa_logs = _build_reports_and_logs_tabs(
        qt_widgets, server=server, parent_win=win, on_refresh=_refresh_all
    )
    dev_tab, ref_dev = _build_dev_tab(qt_widgets, server=server, on_copy_debug=_copy_debug_bundle)
    refreshers.extend([ref_header, ref_session, ref_tools, ref_clients, ref_qa_logs, ref_dev])
    tabs.addTab(session_tab, "Session & QR")
    tabs.addTab(tools_tab, "Room & Tools")
    tabs.addTab(clients_tab, "Clients")
    tabs.addTab(qa_tab, "Q&A & Reports")
    tabs.addTab(logs_tab, "Logs")
    tabs.addTab(dev_tab, "Dev Mode")

    def _toggle_window() -> None:
        if win.isVisible():
            win.hide()
        else:
            win.show()
            win.raise_()
            win.activateWindow()

    tray_icon = _create_qt_tray_icon(
        qt_widgets,
        icon=icon,
        app=app,
        server=server,
        origin=origin,
        on_toggle_window=_toggle_window,
        on_copy_url=_copy_active_url,
        on_refresh=_refresh_all,
        on_quit=_request_quit,
    )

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
