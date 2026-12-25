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

from . import format_version
from .config import MODES
from .errors import format_user_error
from .qr import encode_qr_matrix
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


def _build_header_bar(
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    get_origin: Callable[[], str],
    on_copy_url: Callable[[], None],
) -> tuple[Any, Callable[[dict[str, Any]], None]]:
    """Build the sleek top header bar with brand badge, live status pill, and quick actions."""
    bar = qt_widgets.QWidget()
    bar.setObjectName("headerBar")
    row = qt_widgets.QHBoxLayout(bar)
    row.setContentsMargins(18, 12, 18, 12)
    row.setSpacing(10)

    brand = qt_widgets.QLabel("Slider")
    brand.setObjectName("brandTitle")
    ver_badge = qt_widgets.QLabel(f"v{format_version()}")
    ver_badge.setObjectName("versionBadge")
    live_pill = qt_widgets.QLabel("● Ready")
    live_pill.setObjectName("liveStatusPill")

    copy_btn = qt_widgets.QPushButton("Copy URL")
    admin_btn = qt_widgets.QPushButton("Open Admin")
    admin_btn.setObjectName("primaryBtn")

    copy_btn.clicked.connect(on_copy_url)
    admin_btn.clicked.connect(
        lambda: webbrowser.open(f"{get_origin()}/{server.state.config.token}/admin")
    )

    row.addWidget(brand)
    row.addWidget(ver_badge)
    row.addSpacing(6)
    row.addWidget(live_pill)
    row.addStretch(1)
    row.addWidget(copy_btn)
    row.addWidget(admin_btn)

    def _refresh(snap: dict[str, Any]) -> None:
        online = sum(1 for c in snap.get("clients", []) if c.get("online") and c.get("role") != "host")
        mode_txt = str(snap.get("mode") or server.state.config.mode).capitalize()
        live_pill.setText(f"● {mode_txt} · {online} online")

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

    # Left column: High-contrast framed QR card + role QR switcher + direct invite link
    left_col = qt_widgets.QVBoxLayout()
    left_col.setSpacing(10)
    qr_target_row = qt_widgets.QHBoxLayout()
    qr_target_row.addWidget(qt_widgets.QLabel("QR Link"))
    qr_role_combo = qt_widgets.QComboBox()
    qr_role_combo.addItem("Session (Default)", "session")
    qr_role_combo.addItem("Co-Presenter Role", "presenter")
    qr_role_combo.addItem("Moderator Role", "moderator")
    qr_role_combo.addItem("Viewer (Q&A Only)", "viewer")
    qr_role_combo.addItem("1-Use Invite (2m)", "one_use")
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
    root_row.addLayout(left_col, 0)

    # Right column: Session Mode + Security & Retention + Diagnostics & Updates
    right_col = qt_widgets.QVBoxLayout()
    right_col.setSpacing(12)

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
    mode_row.addWidget(mode_combo, 1)
    sec_layout.addLayout(mode_row)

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
    btn_row.addWidget(pin_btn)
    btn_row.addWidget(rotate_btn)
    btn_row.addWidget(panic_clear_btn)
    btn_row.addWidget(purge_btn)
    sec_layout.addLayout(btn_row)
    sec_layout.addWidget(kick_rotate_cb)
    right_col.addWidget(sec_card)

    updates_card, poll_update_label = _build_updates_card(
        qt_widgets, server=server, parent_win=parent_win
    )
    right_col.addWidget(updates_card)
    right_col.addStretch(1)
    root_row.addLayout(right_col, 1)

    override_qr_url: list[str] = [""]
    last_qr_url: list[str] = [""]

    def _on_mode_changed(m: str) -> None:
        if m != server.state.config.mode:
            server.state.set_mode(m)
            on_refresh()

    mode_combo.currentTextChanged.connect(_on_mode_changed)

    def _run_guarded(title: str, action: Callable[[], None]) -> None:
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

    def _purge_session() -> None:
        server.state.retention.purge_now(reason="gui_manual")

    def _panic_clear_overlay() -> None:
        server.state.panic_clear_overlay()

    pin_btn.clicked.connect(lambda: _run_guarded("Join PIN Error", _toggle_pin))
    rotate_btn.clicked.connect(lambda: _run_guarded("Token Rotation Error", _rotate_token))
    invite_btn.clicked.connect(lambda: _run_guarded("Invite Error", _mint_invite))
    panic_clear_btn.clicked.connect(lambda: _run_guarded("Overlay Clear Error", _panic_clear_overlay))
    purge_btn.clicked.connect(lambda: _run_guarded("Purge Error", _purge_session))

    def _refresh(snap: dict[str, Any]) -> None:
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


def _build_clients_tab(
    qt_widgets: Any,
    *,
    server: SliderHTTPServer,
    on_refresh: Callable[[], None],
) -> tuple[Any, Callable[[dict[str, Any]], None]]:
    """Build Tab 2: Live Clients table with Mute All, Mute 2m, Kick, and Ban controls."""
    tab = qt_widgets.QWidget()
    layout = qt_widgets.QVBoxLayout(tab)
    layout.setContentsMargins(16, 12, 16, 16)
    layout.setSpacing(12)

    toolbar = qt_widgets.QHBoxLayout()
    mute_all_btn = qt_widgets.QPushButton("Mute All")
    mute_all_btn.setObjectName("warnBtn")
    mute_sel_btn = qt_widgets.QPushButton("Mute 2m")
    kick_btn = qt_widgets.QPushButton("Kick")
    ban_btn = qt_widgets.QPushButton("Ban")
    ban_btn.setObjectName("dangerBtn")
    for b in (mute_all_btn, mute_sel_btn, kick_btn, ban_btn):
        toolbar.addWidget(b)
    toolbar.addStretch(1)
    layout.addLayout(toolbar)

    table = qt_widgets.QTableWidget(0, 5)
    table.setHorizontalHeaderLabels(["Name", "Role", "IP", "Status", "Strokes"])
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
    qa_layout.setContentsMargins(16, 12, 16, 16)
    qa_layout.setSpacing(12)

    export_bar = qt_widgets.QHBoxLayout()
    redact_cb = qt_widgets.QCheckBox("Redact IP / MAC")
    redact_cb.setChecked(True)
    export_md_btn = qt_widgets.QPushButton("Export Markdown")
    export_md_btn.setObjectName("primaryBtn")
    export_json_btn = qt_widgets.QPushButton("Export JSON")
    export_csv_btn = qt_widgets.QPushButton("Export CSV")
    export_bar.addWidget(redact_cb)
    export_bar.addStretch(1)
    export_bar.addWidget(export_md_btn)
    export_bar.addWidget(export_json_btn)
    export_bar.addWidget(export_csv_btn)
    qa_layout.addLayout(export_bar)

    qa_table = qt_widgets.QTableWidget(0, 4)
    qa_table.setHorizontalHeaderLabels(["Votes", "Status", "Author", "Question"])
    qa_table.setAlternatingRowColors(True)
    qa_table.setShowGrid(False)
    qa_table.setEditTriggers(qt_widgets.QAbstractItemView.EditTrigger.NoEditTriggers)
    with contextlib.suppress(Exception):
        qa_table.verticalHeader().setVisible(False)
        qa_table.horizontalHeader().setStretchLastSection(True)
    qa_layout.addWidget(qa_table, 1)

    def _export_report(fmt: str) -> None:
        try:
            raw, _mime, ext = server.state.export_session_report(
                fmt=fmt, scope="combined", redact_pii=bool(redact_cb.isChecked())
            )
            target, _ = qt_widgets.QFileDialog.getSaveFileName(
                parent_win, f"Save Slider Report (.{ext})", f"slider-report.{ext}"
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
    log_view = qt_widgets.QPlainTextEdit()
    log_view.setObjectName("logConsole")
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

    menu.addAction("Rotate Token (60s grace)", _tray_rotate)
    menu.addAction("Toggle Join PIN", _tray_toggle_pin)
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

    header_bar, ref_header = _build_header_bar(
        qt_widgets, server=server, get_origin=_get_origin, on_copy_url=_copy_active_url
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

    clients_tab, ref_clients = _build_clients_tab(qt_widgets, server=server, on_refresh=_refresh_all)
    qa_tab, logs_tab, ref_qa_logs = _build_reports_and_logs_tabs(
        qt_widgets, server=server, parent_win=win
    )
    refreshers.extend([ref_header, ref_session, ref_clients, ref_qa_logs])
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
