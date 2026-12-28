"""Main Qt 6 Desktop Cockpit window with top QMenuBar, responsive breakpoints, animations & tray."""

from __future__ import annotations

import contextlib
from functools import partial
import os
from pathlib import Path
import queue
import sys
import threading
from typing import Any
import webbrowser

from PySide6 import QtCore, QtGui, QtWidgets

from .. import format_version
from ..config import MODES, VALID_JOIN_POLICIES
from .animations import (
    AnimatedNavRail,
    AnimatedStackedWidget,
    BusySpinnerWidget,
    MotionConfig,
    PulseStatusDot,
    SmoothHoverFilter,
    SmoothScrollFilter,
    ToastManager,
    run_theme_crossfade,
)
from .bridge import CockpitBackend, DaemonBackend, InProcessBackend, as_dict, create_task_runner
from .dialogs import AboutDialog, HelpDialog, TlsCertDialog
from .i18n import is_rtl_language, set_gui_language, tr, tr_text, translate_qt_tree
from .icons import build_qt_tray_icon, get_icon, qt_text
from .page_clients import ClientsTrustPage
from .page_config import ConfigStudioPage
from .page_dev import DevWorkbenchPage
from .page_logs_telemetry import LogsTelemetryPage
from .page_reports import ReportsQaPage
from .page_room import RoomToolsPage
from .page_session import SessionHomePage
from .palette import CommandPaletteDialog, PaletteAction
from .theme import (
    DEFAULT_UI_FONT_SIZE,
    VALID_THEMES,
    GuiPreferences,
    ThemeTokens,
    apply_theme,
    load_gui_preferences,
    save_gui_preferences,
)
from .tray import QtTrayController
from .updater_dialog import UpdaterDialog
from .widgets import AnimatedMenuBar, DraggableTopBar, PillBadge, confirm_danger

NAV_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("home", "Home", "home"),
    ("room", "Stage", "room"),
    ("clients", "Clients", "clients"),
    ("config", "Settings", "config"),
    ("dev", "Dev", "dev"),
)


GITHUB_DOCS_URL = "https://github.com/KISSandDRY/slider/tree/main/docs"


def find_local_html_docs() -> Path | None:
    """Locate locally built Sphinx HTML documentation if available."""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "docs" / "_build" / "html" / "index.html")
    repo_root = Path(__file__).resolve().parents[3]
    candidates.append(repo_root / "docs" / "_build" / "html" / "index.html")
    candidates.append(Path.cwd() / "docs" / "_build" / "html" / "index.html")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _format_uptime(seconds: float) -> str:
    secs = max(0, int(seconds))
    hours, rem = divmod(secs, 3600)
    mins, s = divmod(rem, 60)
    if hours > 0:
        return f"Up {hours}h {mins:02d}m"
    if mins > 0:
        return f"Up {mins}m {s:02d}s"
    return f"Up {s}s"


def _theme_icon_and_tip(theme_name: str) -> tuple[str, str]:
    """Return distinct (icon_name, tooltip) for Dark Slate, Light, and High Contrast themes."""
    key = (theme_name or "dark").strip().lower()
    if key == "light":
        return "sun", "Theme: Light — click to switch"
    if key == "high_contrast":
        return "contrast", "Theme: High Contrast — click to switch"
    return "moon", "Theme: Dark Slate — click to switch"


class SliderMainWindow(QtWidgets.QMainWindow):
    """Host-side PySide6 (Qt 6) Desktop Control Cockpit with tiling-WM responsiveness."""

    _bus_wakeup = QtCore.Signal()

    def __init__(
        self,
        backend: CockpitBackend,
        *,
        app: QtWidgets.QApplication,
        owned_server: bool = True,
    ) -> None:
        super().__init__()
        self._app = app
        self._backend: CockpitBackend = backend
        self._in_process_backend: CockpitBackend = backend
        self._owned_server = bool(owned_server)
        self._prefs = load_gui_preferences(ephemeral=backend.is_ephemeral)
        set_gui_language(self._prefs.language)
        self._applied_theme = self._prefs.theme
        self._applied_font_size = self._prefs.ui_font_size
        self._applied_language = self._prefs.language
        self._tokens: ThemeTokens = apply_theme(
            app, self._prefs.theme, QtGui, font_size=self._prefs.ui_font_size
        )
        self._motion = MotionConfig(reduce_motion=self._prefs.reduce_motion)
        app.setProperty("slider_reduce_motion", bool(self._prefs.reduce_motion))
        self._runner = create_task_runner()
        self._force_quit = False
        self._palette_dlg: CommandPaletteDialog | None = None
        self._backend_offline = False
        self._was_standby = False
        self._local_standby_op = False
        self._dirty_theme_pages: set[str] = set()
        self._last_snapshot: dict[str, Any] = {}
        self._last_urls: dict[str, Any] = {}
        self._manual_rail_collapse: bool | None = None
        self._layout_mode = "wide"
        self._bus_sub: Any = None
        self._bus_stop = threading.Event()
        self._pages: dict[str, QtWidgets.QWidget] = {}
        self._page_indices: dict[str, int] = {}

        self.setWindowTitle(f"Slider {format_version()}")
        self.setWindowIcon(build_qt_tray_icon(64))
        self.resize(1180, 760)
        self.setMinimumSize(580, 480)
        self._menu_bar = AnimatedMenuBar(self)
        self._menu_bar.set_theme(self._tokens)
        self.setMenuBar(self._menu_bar)
        self._apply_layout_direction()

        self._toast = ToastManager(self, self._motion, self._tokens)
        self._hover_filter = SmoothHoverFilter(self._motion, self._tokens, self)
        self._scroll_filter = SmoothScrollFilter(
            self._motion, enabled=self._prefs.smooth_scrolling, parent=self
        )
        self._app.installEventFilter(self._hover_filter)
        self._app.installEventFilter(self._scroll_filter)
        self._build_ui()
        self._build_status_bar()
        self._build_menu_bar()
        self._setup_shortcuts()
        self._setup_tray()
        self._subscribe_event_bus()

        self._bus_wakeup.connect(self._schedule_coalesced_refresh)
        self._coalesce_timer = QtCore.QTimer(self)
        self._coalesce_timer.setSingleShot(True)
        self._coalesce_timer.setInterval(110)
        self._coalesce_timer.timeout.connect(self.refresh_now)

        self._poll_timer = QtCore.QTimer(self)
        self._poll_timer.setInterval(self._prefs.telemetry_interval_ms)
        self._poll_timer.timeout.connect(self._on_periodic_tick)
        self._poll_timer.start()

        self._apply_responsive_layout(self.width())
        if self._prefs.language != "en":
            translate_qt_tree(self, lang=self._prefs.language)
        self.refresh_now()
        if self._prefs.check_updates_opt_in:
            QtCore.QTimer.singleShot(1500, self._background_update_check)

    def _apply_layout_direction(self) -> None:
        direction = (
            QtCore.Qt.LayoutDirection.RightToLeft
            if is_rtl_language(self._prefs.language)
            else QtCore.Qt.LayoutDirection.LeftToRight
        )
        self.setLayoutDirection(direction)
        self._app.setLayoutDirection(direction)

    def _build_menu_bar(self) -> None:
        mb = self.menuBar()
        mb.clear()

        m_session = mb.addMenu(qt_text(tr("menu_session", "Session")))
        if self._owned_server:
            self._act_standby = m_session.addAction(
                qt_text(tr("act_stop_standby", "Stop Server (Standby)")),
                self.toggle_server_standby,
            )
        m_session.addAction(
            qt_text(tr("act_attach_daemon", "Attach to Running Server")),
            self._attach_running_daemon,
        )
        if not self._owned_server:
            m_session.addAction(
                qt_text(tr("act_detach_gui", "Detach GUI (Keep Server Running)")),
                self.detach_and_close,
            )
            m_session.addAction(
                qt_text(tr("act_stop_server", "Stop Server")),
                self.stop_attached_daemon,
            )
        m_session.addAction(
            qt_text(tr("act_rotate_token", "Rotate Session Token…")),
            self.page_home._rotate_token,
        )
        m_session.addAction(
            qt_text(tr("act_reset_admin", "Reset Admin Claim…")),
            self.page_home._reset_admin_claim,
        )
        m_session.addAction(
            qt_text(tr("act_toggle_room_access", "Toggle Single / Multi-Client")),
            self.page_home._release_ip_lock,
        )
        m_session.addSeparator()
        if self._owned_server:
            is_standby = bool(getattr(self._backend, "is_standby", False))
            self._act_quit = m_session.addAction(
                qt_text(tr("act_quit", "Quit") if is_standby else tr("act_stop_quit", "Stop & Quit")),
                self.request_stop_and_quit,
            )
        else:
            m_session.addAction(
                qt_text(tr("act_detach_quit", "Detach & Quit")),
                self.detach_and_close,
            )
            self._act_quit = m_session.addAction(
                qt_text(tr("act_stop_daemon_quit", "Stop Daemon & Quit")),
                self.request_stop_and_quit,
            )

        m_view = mb.addMenu(qt_text(tr("menu_view", "View")))
        self._view_dev_action: QtGui.QAction | None = None
        for key, label, _ic in NAV_ITEMS:
            loc_lbl = tr(f"nav_{key}", label)
            act = m_view.addAction(qt_text(loc_lbl), partial(self.navigate_to, key))
            if key == "dev":
                self._view_dev_action = act
        m_view.addSeparator()
        m_view.addAction(
            qt_text(tr("act_toggle_sidebar", "Toggle Sidebar (Ctrl+B)")), self.toggle_sidebar
        )
        m_theme = m_view.addMenu(qt_text(tr("act_theme", "Appearance Theme")))
        for t_key, t_lbl in (
            ("dark", "Dark Slate"),
            ("light", "Light"),
            ("high_contrast", "High Contrast"),
        ):
            m_theme.addAction(qt_text(t_lbl), partial(self._set_theme_direct, t_key))
        m_font = m_view.addMenu(qt_text(tr("act_font_size", "UI Font Size")))
        m_font.addAction(qt_text("Increase Font Size (Ctrl++)"), partial(self._adjust_font_size, 1))
        m_font.addAction(qt_text("Decrease Font Size (Ctrl+-)"), partial(self._adjust_font_size, -1))
        m_font.addAction(
            qt_text(f"Reset Font Size ({DEFAULT_UI_FONT_SIZE}px · Ctrl+0)"),
            self._reset_font_size,
        )

        m_tools = mb.addMenu(qt_text(tr("menu_tools", "Tools")))
        m_tools.addAction(
            qt_text(tr("act_command_palette", "Command Palette (Ctrl+K)")),
            self.open_command_palette,
        )
        m_tools.addAction(qt_text(tr("act_settings", "Settings")), self.open_settings)
        m_tools.addSeparator()
        m_tools.addAction(
            qt_text(tr("act_panic_clear", "Panic Clear Screen Overlay")),
            self.page_home._panic_clear,
        )
        m_tools.addAction(
            qt_text(tr("act_purge_session", "Purge Session Data…")),
            self.page_home._purge_session,
        )

        self._diag_menu = mb.addMenu(qt_text(tr("menu_diagnostics", "Diagnostics")))
        self._diag_menu.addAction(
            qt_text(tr("act_open_diag", "Open Host Diagnostics Workbench")),
            self._open_dev_diagnostics,
        )
        self._diag_menu.addAction(
            qt_text(tr("act_copy_debug", "Copy Sanitized Debug JSON")),
            self.page_home._copy_debug,
        )
        self._diag_menu.addAction(
            qt_text(tr("act_export_diag", "Export Diagnostics Bundle (.zip)…")),
            self.page_home._export_debug_bundle,
        )

        m_about = mb.addMenu(qt_text(tr("menu_about", "About")))
        m_about.addAction(qt_text(tr("act_about_slider", "About Slider")), self.open_about)
        m_about.addSeparator()
        m_about.addAction(qt_text(tr("act_local_docs", "Local HTML Docs")), self.open_local_docs)
        m_about.addAction(qt_text(tr("act_github_docs", "GitHub Documentation")), self.open_github_docs)
        m_about.addSeparator()
        m_about.addAction(qt_text(tr("act_check_updates", "Check for Updates…")), self.open_updater)

        self._sync_dev_mode_visibility(self._prefs.dev_mode)

    def _sync_dev_mode_visibility(self, enabled: bool) -> None:
        if hasattr(self, "nav_rail"):
            self.nav_rail.set_item_visible("dev", bool(enabled))
        if hasattr(self, "_diag_menu"):
            self._diag_menu.menuAction().setVisible(bool(enabled))
        if getattr(self, "_view_dev_action", None) is not None:
            assert self._view_dev_action is not None
            self._view_dev_action.setVisible(bool(enabled))

    def _build_ui(self) -> None:
        central = QtWidgets.QWidget(self)
        self.setCentralWidget(central)
        outer = QtWidgets.QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_top_bar())

        body = QtWidgets.QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.nav_rail = AnimatedNavRail(self._motion, self._tokens, central)
        for key, label, icon_name in NAV_ITEMS:
            self.nav_rail.add_item(
                key, tr(f"nav_{key}", label), get_icon(icon_name, color=self._tokens.text)
            )
        self.nav_rail.set_item_visible("dev", self._prefs.dev_mode)
        self.nav_rail.pageSelected.connect(self.navigate_to)
        body.addWidget(self.nav_rail)

        self.stack = AnimatedStackedWidget(self._motion, central, axis="vertical")
        self._build_pages()
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)

        self.nav_rail.select("home", emit=False)
        self.stack.setCurrentIndex(self._page_indices["home"])

    def _build_top_bar(self) -> QtWidgets.QFrame:
        bar = DraggableTopBar(self)
        bar.setObjectName("TopBar")
        bar.setFixedHeight(52)
        row = QtWidgets.QHBoxLayout(bar)
        row.setContentsMargins(12, 8, 14, 8)
        row.setSpacing(8)

        self.sidebar_btn = QtWidgets.QPushButton("", bar)
        self.sidebar_btn.setObjectName("GhostBtn")
        self.sidebar_btn.setFixedSize(38, 38)
        self.sidebar_btn.setIconSize(QtCore.QSize(22, 22))
        self.sidebar_btn.setToolTip(tr("act_toggle_sidebar", "Toggle Sidebar (Ctrl+B)"))
        self.sidebar_btn.setIcon(get_icon("sidebar", color=self._tokens.text))
        self.sidebar_btn.clicked.connect(self.toggle_sidebar)

        self.status_dot = PulseStatusDot(self._motion, bar)
        self.status_dot.setToolTip("Server Online")
        brand = QtWidgets.QLabel("Slider", bar)
        brand.setStyleSheet("font-size: 16px; font-weight: 800;")
        self.hdr_ver = PillBadge(
            f"v{format_version().split()[0]}", self._tokens, tone="accent", parent=bar
        )
        self.hdr_mode = PillBadge("Presentation", self._tokens, tone="neutral", parent=bar)
        self.hdr_status = PillBadge("", self._tokens, tone="warn", parent=bar)
        self.hdr_status.setVisible(False)
        self.hdr_access = PillBadge("Single-Client", self._tokens, tone="neutral", parent=bar)

        self.tls_lock_btn = QtWidgets.QPushButton("", bar)
        self.tls_lock_btn.setObjectName("GhostBtn")
        self.tls_lock_btn.setFixedSize(36, 36)
        self.tls_lock_btn.setIcon(get_icon("lock", color=self._tokens.ok))
        self.tls_lock_btn.setIconSize(QtCore.QSize(20, 20))
        self.tls_lock_btn.setToolTip(
            "TLS encrypted (HTTPS/WSS) — click to inspect certificate & encryption details"
        )
        self.tls_lock_btn.setVisible(False)
        self.tls_lock_btn.clicked.connect(self.open_tls_cert_dialog)

        self.busy_spinner = BusySpinnerWidget(self._tokens, size=18, parent=bar)

        row.addWidget(self.sidebar_btn)
        row.addWidget(self.status_dot)
        row.addWidget(brand)
        row.addWidget(self.hdr_ver)
        row.addWidget(self.hdr_mode)
        row.addWidget(self.hdr_status)
        row.addWidget(self.hdr_access)
        row.addWidget(self.busy_spinner)
        row.addStretch(1)

        self.palette_btn = QtWidgets.QPushButton(
            tr("btn_command_palette", "Command Palette  Ctrl+K"), bar
        )
        self.palette_btn.setObjectName("ChipBtn")
        self.palette_btn.setIconSize(QtCore.QSize(17, 17))
        self.palette_btn.setIcon(get_icon("command", color=self._tokens.muted))
        self.palette_btn.clicked.connect(self.open_command_palette)

        self.theme_btn = QtWidgets.QPushButton("", bar)
        self.theme_btn.setObjectName("GhostBtn")
        self.theme_btn.setFixedSize(38, 38)
        self.theme_btn.setIconSize(QtCore.QSize(22, 22))
        t_ic, t_tip = _theme_icon_and_tip(self._prefs.theme)
        self.theme_btn.setToolTip(t_tip)
        self.theme_btn.setIcon(get_icon(t_ic, color=self._tokens.text))
        self.theme_btn.clicked.connect(self._cycle_theme)

        self.settings_btn = QtWidgets.QPushButton("", bar)
        self.settings_btn.setObjectName("GhostBtn")
        self.settings_btn.setFixedSize(38, 38)
        self.settings_btn.setIconSize(QtCore.QSize(22, 22))
        self.settings_btn.setToolTip(tr("act_settings", "Settings"))
        self.settings_btn.setIcon(get_icon("settings", color=self._tokens.text))
        self.settings_btn.clicked.connect(self.open_settings)

        self.detach_btn = QtWidgets.QPushButton(tr("btn_detach", "Detach"), bar)
        self.detach_btn.setObjectName("ChipBtn")
        self.detach_btn.setIconSize(QtCore.QSize(16, 16))
        self.detach_btn.setIcon(get_icon("close", color=self._tokens.text))
        self.detach_btn.setVisible(not self._owned_server)
        self.detach_btn.clicked.connect(self.detach_and_close)

        self.reconnect_btn = QtWidgets.QPushButton(tr("btn_reconnect", "Reconnect"), bar)
        self.reconnect_btn.setObjectName("PrimaryBtn")
        self.reconnect_btn.setVisible(False)
        self.reconnect_btn.clicked.connect(self._try_reconnect_daemon)

        self.stop_btn = QtWidgets.QPushButton(tr("act_stop_server", "Stop Server"), bar)
        self.stop_btn.setObjectName("DangerBtn")
        self.stop_btn.setIconSize(QtCore.QSize(17, 17))
        self.stop_btn.setIcon(get_icon("stop", color=self._tokens.err_text))
        self.stop_btn.clicked.connect(self._on_stop_button_clicked)

        for w in (
            self.palette_btn,
            self.theme_btn,
            self.settings_btn,
            self.detach_btn,
            self.reconnect_btn,
            self.stop_btn,
            self.tls_lock_btn,
        ):
            row.addWidget(w)
        return bar

    def _build_status_bar(self) -> None:
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)

        self.sb_deck = QtWidgets.QLabel("No active window", sb)
        self.sb_deck.setObjectName("StatusBarStrong")
        sb.addWidget(self.sb_deck, 1)

        self._sb_sep0 = QtWidgets.QLabel("·", sb)
        self._sb_sep0.setObjectName("StatusBarSep")
        self.sb_health = QtWidgets.QLabel("CPU -- · RAM --", sb)
        self.sb_health.setObjectName("StatusBarItem")

        self._sb_sep1 = QtWidgets.QLabel("·", sb)
        self._sb_sep1.setObjectName("StatusBarSep")
        self.sb_backend = QtWidgets.QLabel("backend", sb)
        self.sb_backend.setObjectName("StatusBarItem")

        self._sb_sep2 = QtWidgets.QLabel("·", sb)
        self._sb_sep2.setObjectName("StatusBarSep")
        self.sb_uptime = QtWidgets.QLabel("Up 0s", sb)
        self.sb_uptime.setObjectName("StatusBarItem")

        self._sb_sep3 = QtWidgets.QLabel("·", sb)
        self._sb_sep3.setObjectName("StatusBarSep")
        self.sb_endpoint = QtWidgets.QLabel("127.0.0.1", sb)
        self.sb_endpoint.setObjectName("StatusBarItem")

        for w in (
            self._sb_sep0,
            self.sb_health,
            self._sb_sep1,
            self.sb_backend,
            self._sb_sep2,
            self.sb_uptime,
            self._sb_sep3,
            self.sb_endpoint,
        ):
            sb.addPermanentWidget(w)

    def _update_status_bar(
        self,
        snap: dict[str, Any],
        urls: dict[str, Any],
        *,
        is_standby: bool,
    ) -> None:
        from urllib.parse import urlsplit

        win = as_dict(snap.get("window"))
        app_lbl = str(win.get("app_id") or win.get("app") or "").strip()
        win_title = str(win.get("title") or "").strip()
        if is_standby:
            self.sb_deck.setText("Standby — server paused")
        elif app_lbl or win_title:
            combo = (
                f"{app_lbl}: {win_title}"
                if (app_lbl and win_title and app_lbl.lower() not in win_title.lower())
                else (win_title or app_lbl)
            )
            self.sb_deck.setText(combo[:64] + ("…" if len(combo) > 64 else ""))
            self.sb_deck.setToolTip(combo)
        else:
            self.sb_deck.setText("Host ready")

        health = as_dict(snap.get("host_health"))
        cpu = health.get("cpu_pct")
        ram_used = health.get("ram_used_gb")
        ram_tot = health.get("ram_total_gb")
        ram_pct = health.get("ram_pct")
        h_parts: list[str] = []
        if isinstance(cpu, (int, float)):
            h_parts.append(f"CPU {cpu:.0f}%")
        if isinstance(ram_used, (int, float)) and isinstance(ram_tot, (int, float)):
            h_parts.append(f"RAM {ram_used:.1f}/{ram_tot:.0f} GB")
        elif isinstance(ram_pct, (int, float)):
            h_parts.append(f"RAM {ram_pct:.0f}%")
        self.sb_health.setText(" · ".join(h_parts) if h_parts else "Host OK")
        self.sb_health.setVisible(bool(h_parts))
        self._sb_sep0.setVisible(bool(h_parts))

        backend_name = str(snap.get("backend") or "auto")
        self.sb_backend.setText(f"Input: {backend_name}")

        uptime_s = snap.get("uptime_s")
        self.sb_uptime.setText("Paused" if is_standby else _format_uptime(float(uptime_s or 0.0)))

        mdns_url = str(urls.get("mdns") or "").strip()
        remote_url = str(urls.get("remote") or "").strip()
        chosen = mdns_url or remote_url
        host_hint = urlsplit(chosen).netloc if chosen else "offline"
        self.sb_endpoint.setText("Stopped" if is_standby else host_hint)
        self.sb_endpoint.setToolTip(chosen)

    def _build_pages(self) -> None:
        self.page_home = SessionHomePage(
            lambda: self._backend,
            self._motion,
            self._tokens,
            self._runner,
            self.show_toast,
            self.refresh_now,
            self.open_updater,
            self._attach_running_daemon,
            self.stack,
            on_open_settings=self.open_settings,
            on_toggle_standby=self.toggle_server_standby,
            on_inspect_tls=self.open_tls_cert_dialog,
        )
        self.page_room = RoomToolsPage(
            lambda: self._backend,
            self._motion,
            self._tokens,
            self._runner,
            self.show_toast,
            self.refresh_now,
            self.stack,
        )
        self.page_clients = ClientsTrustPage(
            lambda: self._backend,
            self._motion,
            self._tokens,
            self._runner,
            self.show_toast,
            self.refresh_now,
            self.stack,
        )
        self.page_reports = ReportsQaPage(
            lambda: self._backend,
            self._tokens,
            self._runner,
            self.show_toast,
            self.refresh_now,
            self.stack,
            motion=self._motion,
        )
        # Unify Stage & Reports cleanly (Active Stage & Pacing as Tab 0 of Stage, Q&A & Reports)
        self.page_reports.attach_stage_tab(self.page_room)

        self.page_logs = LogsTelemetryPage(
            lambda: self._backend,
            self._tokens,
            self._runner,
            self.show_toast,
            self.stack,
            motion=self._motion,
        )
        self.page_config = ConfigStudioPage(
            lambda: self._backend,
            self._tokens,
            self.show_toast,
            self.refresh_now,
            prefs_getter=lambda: self._prefs,
            on_apply_prefs=self._apply_preferences,
            on_copy_debug=self.page_home._copy_debug,
            on_export_bundle=self.page_home._export_debug_bundle,
            on_purge_traces=self.page_home._purge_local_traces,
            motion=self._motion,
            parent=self.stack,
        )
        self.page_dev = DevWorkbenchPage(
            lambda: self._backend,
            self._tokens,
            self._runner,
            self.show_toast,
            self.refresh_now,
            self.stack,
            motion=self._motion,
        )
        # Embed Live Telemetry & Spooled Logs cleanly inside Dev Mode
        self.page_dev.attach_telemetry_and_logs(self.page_logs)
        self.page_logs.hide()
        self.page_clients.set_default_search_mode(self._prefs.default_search_mode)
        self.page_logs.set_default_search_mode(self._prefs.default_search_mode)
        self.page_reports.set_default_search_mode(self._prefs.default_search_mode)

        mapping = [
            ("home", self.page_home),
            ("room", self.page_reports),
            ("clients", self.page_clients),
            ("config", self.page_config),
            ("dev", self.page_dev),
        ]
        for key, page in mapping:
            idx = self.stack.addWidget(page)
            self._pages[key] = page
            self._page_indices[key] = idx

    def _setup_shortcuts(self) -> None:
        pal_sc = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+K"), self)
        pal_sc.activated.connect(self.open_command_palette)
        find_sc = QtGui.QShortcut(QtGui.QKeySequence(QtGui.QKeySequence.StandardKey.Find), self)
        find_sc.activated.connect(self.focus_active_search)
        side_sc = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+B"), self)
        side_sc.activated.connect(self.toggle_sidebar)
        for idx, (key, _lbl, _ic) in enumerate(NAV_ITEMS, start=1):
            sc = QtGui.QShortcut(QtGui.QKeySequence(f"Ctrl+{idx}"), self)
            sc.activated.connect(partial(self.navigate_to, key))
        for seq in ("Ctrl++", "Ctrl+="):
            sc_inc = QtGui.QShortcut(QtGui.QKeySequence(seq), self)
            sc_inc.activated.connect(partial(self._adjust_font_size, 1))
        sc_dec = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+-"), self)
        sc_dec.activated.connect(partial(self._adjust_font_size, -1))
        sc_rst = QtGui.QShortcut(QtGui.QKeySequence("Ctrl+0"), self)
        sc_rst.activated.connect(self._reset_font_size)

    def focus_active_search(self) -> bool:
        """Focus the active page's search bar on Ctrl+F (Clients, Q&A, Moderation, Settings, Dev)."""
        cur_idx = self.stack.currentIndex()
        if cur_idx == self._page_indices.get("clients"):
            self.page_clients.focus_search()
            return True
        if cur_idx == self._page_indices.get("room"):
            return self.page_reports.focus_search()
        if cur_idx == self._page_indices.get("config"):
            self.page_config.focus_search()
            return True
        if cur_idx == self._page_indices.get("dev"):
            if hasattr(self.page_logs, "log_search") and self.page_logs.log_search.isVisible():
                self.page_logs.log_search.setFocus()
                self.page_logs.log_search.selectAll()
                return True
            if hasattr(self.page_dev, "state_filter") and self.page_dev.state_filter.isVisible():
                self.page_dev.state_filter.setFocus()
                self.page_dev.state_filter.selectAll()
                return True
        return False

    def _setup_tray(self) -> None:
        self._tray = QtTrayController(
            self,
            on_toggle_window=self._toggle_visibility,
            on_copy_remote=self.page_home._copy_active_url,
            on_copy_admin=self._copy_admin_url,
            on_switch_mode=self._switch_mode_quick,
            on_panic_clear=self.page_home._panic_clear,
            on_quit=self.request_stop_and_quit,
        )

    def _subscribe_event_bus(self) -> None:
        if not isinstance(self._backend, InProcessBackend):
            return
        bus = getattr(self._backend.state, "event_bus", None)
        if bus is None or not hasattr(bus, "subscribe"):
            return
        self._bus_stop.clear()
        sub = bus.subscribe(maxsize=8)
        self._bus_sub = sub

        def _pump() -> None:
            while not self._bus_stop.is_set():
                try:
                    msg = sub.get(timeout=0.6)
                except queue.Empty:
                    continue
                if msg is None:
                    break
                with contextlib.suppress(RuntimeError):
                    self._bus_wakeup.emit()

        threading.Thread(target=_pump, name="slider-qt-bus", daemon=True).start()

    def _unsubscribe_event_bus(self) -> None:
        self._bus_stop.set()
        sub = self._bus_sub
        self._bus_sub = None
        if sub is not None:
            with contextlib.suppress(Exception):
                sub.push(None)
                sub.close()

    def _schedule_coalesced_refresh(self) -> None:
        if not self._coalesce_timer.isActive():
            self._coalesce_timer.start()

    def _on_periodic_tick(self) -> None:
        if self.isVisible() or self._tray.available:
            self.refresh_now()

    def _on_stop_button_clicked(self) -> None:
        if self._owned_server:
            self.toggle_server_standby()
        else:
            self.stop_attached_daemon()

    def stop_attached_daemon(self) -> None:
        """Stop the attached background Slider daemon cleanly from the GUI."""
        if self._owned_server:
            self.toggle_server_standby()
            return
        if not confirm_danger(
            self,
            "Stop Background Server?",
            "Disconnects all clients and stops the running Slider background daemon cleanly.",
            confirm_label="Stop Server",
        ):
            return
        self.stop_btn.setEnabled(False)
        self.busy_spinner.start()

        def _done(_r: Any) -> None:
            self.busy_spinner.stop()
            self.stop_btn.setEnabled(True)
            self._backend_offline = True
            self._poll_timer.stop()
            self.status_dot.set_state("offline")
            self.hdr_status.setText("Disconnected")
            self.hdr_status.apply_tone("err", self._tokens)
            self.hdr_status.setVisible(True)
            self.reconnect_btn.setVisible(True)
            self.stop_btn.setVisible(False)
            self.show_toast("Background Slider server stopped.", "info")

        def _err(e: str) -> None:
            self.busy_spinner.stop()
            self.stop_btn.setEnabled(True)
            self.show_toast(f"Stop daemon failed: {e}", "err")

        self._runner.submit(self._backend.stop_server, on_done=_done, on_error=_err)

    def _try_reconnect_daemon(self) -> None:
        daemon = DaemonBackend.try_detect(exclude_pid=os.getpid())
        if daemon is not None:
            self._backend = daemon
            self._owned_server = False
            self._backend_offline = False
            self.reconnect_btn.setVisible(False)
            self.stop_btn.setVisible(True)
            self.detach_btn.setVisible(True)
            self._build_menu_bar()
            self._poll_timer.start()
            self.refresh_now()
            self.show_toast(f"Reconnected to Slider server (PID {daemon.session.pid}).", "ok")
            return
        self.show_toast("No running Slider server detected on this host.", "warn")

    def open_tls_cert_dialog(self) -> None:
        cert = as_dict(self._last_snapshot.get("tls_cert"))
        if not cert and not self._last_snapshot.get("tls_sha256"):
            self.show_toast("TLS is currently disabled (HTTP session).", "info")
            return
        if not cert:
            cert = {"sha256": str(self._last_snapshot.get("tls_sha256") or "")}
        remote = str(self._last_urls.get("remote") or "").rstrip("/")
        ca_url = f"{remote}/api/tls/ca.crt" if remote and cert.get("is_local_ca") else ""
        dlg = TlsCertDialog(
            cert,
            self._tokens,
            self._motion,
            ca_download_url=ca_url,
            parent=self,
        )
        translate_qt_tree(dlg, lang=self._prefs.language)
        dlg.exec()

    def _sync_standby_button(self) -> None:
        short = self._layout_mode in ("compact", "tiled")
        self.detach_btn.setVisible(not self._owned_server)
        if not self._owned_server:
            self.stop_btn.setVisible(not self._backend_offline)
            self.stop_btn.setText(tr_text("Stop") if short else tr("act_stop_server", "Stop Server"))
            self.stop_btn.setObjectName("DangerBtn")
            self.stop_btn.setIcon(get_icon("stop", color=self._tokens.err_text))
            self.stop_btn.style().unpolish(self.stop_btn)
            self.stop_btn.style().polish(self.stop_btn)
            return
        standby = bool(getattr(self._backend, "is_standby", False))
        self.stop_btn.setVisible(True)
        if standby:
            self.stop_btn.setText(tr_text("Start") if short else tr("act_start_server", "Start Server"))
            self.stop_btn.setObjectName("PrimaryBtn")
            self.stop_btn.setIcon(get_icon("play", color=self._tokens.text_on_accent))
        else:
            self.stop_btn.setText(tr_text("Stop") if short else tr("act_stop_server", "Stop Server"))
            self.stop_btn.setObjectName("DangerBtn")
            self.stop_btn.setIcon(get_icon("stop", color=self._tokens.err_text))
        self.stop_btn.style().unpolish(self.stop_btn)
        self.stop_btn.style().polish(self.stop_btn)
        if hasattr(self, "_act_standby"):
            self._act_standby.setText(
                qt_text(
                    tr("act_start_server", "Start Server")
                    if standby
                    else tr("act_stop_standby", "Stop Server (Standby)")
                )
            )
        if hasattr(self, "_act_quit"):
            self._act_quit.setText(
                qt_text(tr("act_quit", "Quit") if standby else tr("act_stop_quit", "Stop & Quit"))
            )

    def toggle_server_standby(self) -> None:
        """Stop the LAN listener cleanly into Standby (keeping GUI open) or resume immediately."""
        if not self._owned_server:
            self.stop_attached_daemon()
            return
        standby = bool(getattr(self._backend, "is_standby", False))
        if not standby:
            if not confirm_danger(
                self,
                "Stop Server (Standby)?",
                "Closes LAN ports, mDNS, overlay, and input backend while keeping Slider open for reports and instant restart.",
                confirm_label="Stop Server",
            ):
                return
            self._local_standby_op = True
            self.stop_btn.setEnabled(False)
            self.busy_spinner.start()

            def _done_stop(_r: Any) -> None:
                self._local_standby_op = False
                self._was_standby = True
                self.busy_spinner.stop()
                self.stop_btn.setEnabled(True)
                self._sync_standby_button()
                self.refresh_now()
                self.show_toast("Server stopped (Standby). Click Start Server to resume.", "info")

            def _err_stop(e: str) -> None:
                self._local_standby_op = False
                self.busy_spinner.stop()
                self.stop_btn.setEnabled(True)
                self.show_toast(f"Standby stop failed: {e}", "err")

            self._runner.submit(self._backend.stop_standby, on_done=_done_stop, on_error=_err_stop)
        else:
            self._local_standby_op = True
            self.stop_btn.setEnabled(False)
            self.busy_spinner.start()

            def _done_start(_r: Any) -> None:
                self._local_standby_op = False
                self._was_standby = False
                self.busy_spinner.stop()
                self.stop_btn.setEnabled(True)
                self._sync_standby_button()
                self.refresh_now()
                self.show_toast("Server started and listening on LAN.", "ok")

            def _err_start(e: str) -> None:
                self._local_standby_op = False
                self.busy_spinner.stop()
                self.stop_btn.setEnabled(True)
                self.show_toast(f"Start server failed: {e}", "err")

            self._runner.submit(
                self._backend.start_from_standby, on_done=_done_start, on_error=_err_start
            )

    def refresh_now(self) -> None:
        try:
            snap = self._backend.snapshot()
            urls = self._backend.invite_urls()
        except Exception as exc:
            was_offline = self._backend_offline
            self._backend_offline = True
            self.status_dot.set_state("offline")
            self.status_dot.setToolTip("Server Disconnected")
            self.hdr_status.setText("Disconnected")
            self.hdr_status.apply_tone("err", self._tokens)
            self.hdr_status.setVisible(True)
            self.tls_lock_btn.setVisible(False)
            if not self._owned_server:
                self.reconnect_btn.setVisible(True)
                self.stop_btn.setVisible(False)
                self._poll_timer.stop()
            if not was_offline:
                self.show_toast(f"Server disconnected: {exc}", "err")
            return

        if self._backend_offline:
            self._backend_offline = False
            self.reconnect_btn.setVisible(False)
            self.stop_btn.setVisible(True)
            self._poll_timer.start()
        self._last_snapshot = snap
        self._last_urls = urls
        is_tls = bool(snap.get("is_tls") or snap.get("tls_sha256") or snap.get("tls_cert"))
        self.tls_lock_btn.setVisible(is_tls and not bool(getattr(self._backend, "is_standby", False)))

        is_standby = bool(getattr(self._backend, "is_standby", False))
        if is_standby and not self._was_standby and not self._local_standby_op:
            self._was_standby = True
            self.show_toast("Server stopped externally (Standby). Click Start Server to resume.", "warn")
        elif not is_standby and self._was_standby:
            self._was_standby = False
        mode = str(snap.get("mode") or "presentation")
        self.hdr_mode.setText(tr_text(mode.title()))
        if is_standby:
            self.status_dot.set_state("standby")
            self.status_dot.setToolTip("Server in Standby")
            self.hdr_status.setText("Standby")
            self.hdr_status.apply_tone("warn", self._tokens)
            self.hdr_status.setVisible(True)
        elif self._backend.is_daemon:
            self.status_dot.set_state("attached")
            pid = getattr(getattr(self._backend, "session", None), "pid", None)
            self.status_dot.setToolTip(
                f"Attached to daemon (PID {pid})" if pid else "Attached to daemon"
            )
            self.hdr_status.setText(f"Attached · PID {pid}" if pid else "Attached")
            self.hdr_status.apply_tone("info", self._tokens)
            self.hdr_status.setVisible(True)
        else:
            self.status_dot.set_state("online")
            self.status_dot.setToolTip("Server Online")
            self.hdr_status.setVisible(False)
        self._sync_standby_button()

        clients = snap.get("clients") or []
        online = 0 if is_standby else sum(1 for c in clients if isinstance(c, dict) and c.get("online"))
        sec = as_dict(snap.get("security"))
        pin_info = as_dict(sec.get("pin"))
        pin_on = bool(pin_info.get("enabled", sec.get("pin_enabled", False)))
        pin_val = str(pin_info.get("pin") or sec.get("join_pin") or "")
        lock_ip = bool(snap.get("lock_ip", True))
        if pin_on and pin_val:
            self.hdr_access.setText(f"PIN: {pin_val}")
            self.hdr_access.apply_tone("info", self._tokens)
        elif lock_ip:
            self.hdr_access.setText(tr_text("Single-Client"))
            self.hdr_access.apply_tone("neutral", self._tokens)
        else:
            pol = str(snap.get("join_policy") or "allow").title()
            self.hdr_access.setText(f"Multi · {pol}")
            self.hdr_access.apply_tone("neutral", self._tokens)
        self._update_status_bar(snap, urls, is_standby=is_standby)
        self._tray.update_status(
            client_count=online,
            mode=mode,
            is_online=not is_standby,
        )

        self.page_home.refresh(snap, urls)
        cur_idx = self.stack.currentIndex()
        if cur_idx == self._page_indices["room"]:
            self.page_room.refresh(snap)
            self.page_reports.refresh(snap)
        elif cur_idx == self._page_indices["clients"]:
            self.page_clients.refresh(snap)
        elif cur_idx == self._page_indices["dev"]:
            self.page_logs.refresh_telemetry(snap)
            self.page_logs.reload_logs(full=False)

    def navigate_to(self, key: str) -> None:
        if key == "reports":
            key = "room"
            self.page_reports.tabs.setCurrentIndex(1)
        elif key == "logs":
            key = "dev"
            if self.page_dev.tabs.count() >= 2:
                self.page_dev.tabs.setCurrentIndex(1)
        if key == "dev" and not self._prefs.dev_mode:
            self._prefs.dev_mode = True
            self.nav_rail.set_item_visible("dev", True)
            self.page_config.sync_preferences_from_app()
        idx = self._page_indices.get(key)
        if idx is None:
            return
        self._flush_dirty_theme_for_page(key)
        self.nav_rail.select(key, emit=False)
        self.stack.setCurrentIndexAnimated(idx)
        if key == "config":
            self.page_config.load_from_backend()
        elif key == "dev":
            self.page_dev.on_activated()
        self.refresh_now()
        if self._prefs.language != "en":
            translate_qt_tree(self._pages[key], lang=self._prefs.language)

    def show_toast(self, message: str, kind: str = "info", title: str | None = None) -> None:
        self._toast.show_toast(message, kind=kind, title=title)

    def toggle_sidebar(self) -> None:
        want = not self.nav_rail.is_collapsed
        self._manual_rail_collapse = want
        self.nav_rail.set_collapsed(want)

    def _apply_responsive_layout(self, width: int) -> None:
        if width < 980:
            mode = "compact"
        elif width < 1260:
            mode = "tiled"
        else:
            mode = "wide"
        self._layout_mode = mode

        short_stop = "Stop" if self._owned_server else "Detach"
        full_stop = "Stop Server" if self._owned_server else "Detach GUI"

        # Rail auto-collapse for narrow/half-tile WM widths unless user explicitly toggled
        if mode == "compact":
            self.nav_rail.set_collapsed(True)
            self.hdr_ver.setVisible(False)
            self.hdr_mode.setVisible(False)
            self.hdr_access.setVisible(False)
            self.palette_btn.setText("")
            self.palette_btn.setToolTip("Command Palette (Ctrl+K)")
            self.stop_btn.setText(short_stop)
            self._sb_sep3.setVisible(False)
            self.sb_endpoint.setVisible(False)
        elif mode == "tiled":
            self.nav_rail.set_expanded_width(184)
            if self._manual_rail_collapse is None:
                self.nav_rail.set_collapsed(False)
            self.hdr_ver.setVisible(True)
            self.hdr_mode.setVisible(True)
            self.hdr_access.setVisible(True)
            self.palette_btn.setText("Ctrl+K")
            self.palette_btn.setToolTip("Command Palette (Ctrl+K)")
            self.stop_btn.setText(short_stop)
            self._sb_sep3.setVisible(True)
            self.sb_endpoint.setVisible(True)
        else:
            self.nav_rail.set_expanded_width(196)
            if self._manual_rail_collapse is None:
                self.nav_rail.set_collapsed(False)
            self.hdr_ver.setVisible(True)
            self.hdr_mode.setVisible(True)
            self.hdr_access.setVisible(True)
            self.palette_btn.setText("Command Palette  Ctrl+K")
            self.stop_btn.setText(full_stop)
            self._sb_sep3.setVisible(True)
            self.sb_endpoint.setVisible(True)

        for page in (self.page_home, self.page_room, self.page_clients, self.page_config):
            if hasattr(page, "set_layout_mode"):
                page.set_layout_mode(mode)
        self._sync_standby_button()

    def open_settings(self) -> None:
        """Navigate directly to the integrated Settings tab with visible scroll-to-top animation."""
        already_on_config = self.stack.currentIndex() == self._page_indices.get("config")
        self.navigate_to("config")
        if already_on_config:
            self.page_config.show_appearance_tab()
        else:
            delay = self._motion.duration(185)
            if delay > 0:
                QtCore.QTimer.singleShot(delay, self.page_config.show_appearance_tab)
            else:
                self.page_config.show_appearance_tab()

    def _open_dev_diagnostics(self) -> None:
        self.navigate_to("dev")

    def open_updater(self) -> None:
        dlg = UpdaterDialog(
            self._motion,
            self._runner,
            include_prerelease=self._prefs.include_prerelease,
            parent=self,
        )
        translate_qt_tree(dlg, lang=self._prefs.language)
        dlg.exec()

    def open_about(self) -> None:
        dlg = AboutDialog(
            self._tokens,
            self._motion,
            on_check_updates=self.open_updater,
            parent=self,
        )
        translate_qt_tree(dlg, lang=self._prefs.language)
        dlg.exec()

    def open_github_docs(self) -> None:
        webbrowser.open(GITHUB_DOCS_URL)
        self.show_toast("Opened GitHub documentation in browser.", "info")

    def open_local_docs(self) -> None:
        local_idx = find_local_html_docs()
        if local_idx is not None:
            webbrowser.open(local_idx.as_uri())
            self.show_toast("Opened local Sphinx HTML documentation.", "ok")
            return
        webbrowser.open(GITHUB_DOCS_URL)
        self.show_toast(
            "Local HTML docs not built (sphinx-build docs docs/_build/html) — opened GitHub Docs.",
            "info",
        )

    def open_help(self) -> None:
        dlg = HelpDialog(
            self._tokens,
            self._motion,
            on_open_github_docs=self.open_github_docs,
            on_open_local_docs=self.open_local_docs,
            parent=self,
        )
        translate_qt_tree(dlg, lang=self._prefs.language)
        dlg.exec()

    def open_command_palette(self) -> None:
        if self._palette_dlg is not None and self._palette_dlg.isVisible():
            self._palette_dlg.reject()
            return
        actions: list[PaletteAction] = [
            PaletteAction(f"Go to {label}", "Navigate", f"Ctrl+{i}", partial(self.navigate_to, key))
            for i, (key, label, _ic) in enumerate(NAV_ITEMS, start=1)
        ]
        actions.extend(
            PaletteAction(f"Switch mode to {m}", "Mode", "", partial(self._switch_mode_quick, m))
            for m in sorted(MODES)
        )
        actions.extend(
            PaletteAction(f"Set join policy to {p}", "Security", "", partial(self._set_policy_quick, p))
            for p in sorted(VALID_JOIN_POLICIES)
        )
        actions.extend(
            [
                PaletteAction("Toggle Sidebar", "Navigate", "Ctrl+B", self.toggle_sidebar),
                PaletteAction("Start / Stop Server (Standby)", "Server", "", self.toggle_server_standby),
                PaletteAction("Reset Admin Claim", "Security", "", self.page_home._reset_admin_claim),
                PaletteAction("Panic Clear Screen Overlay", "Room", "", self.page_home._panic_clear),
                PaletteAction("Toggle Join PIN", "Security", "", self.page_home._toggle_pin),
                PaletteAction("Rotate Session Token", "Security", "", self.page_home._rotate_token),
                PaletteAction(
                    "Copy Sanitized Debug JSON", "Diagnostics", "", self.page_home._copy_debug
                ),
                PaletteAction(
                    "Export Diagnostics Bundle (.zip)",
                    "Diagnostics",
                    "",
                    self.page_home._export_debug_bundle,
                ),
                PaletteAction("Check GitHub Releases Updates", "Updates", "", self.open_updater),
                PaletteAction(
                    "Attach to Running Daemon (-d)", "Daemon", "", self._attach_running_daemon
                ),
                PaletteAction("Cycle Appearance Theme", "Appearance", "", self._cycle_theme),
                PaletteAction(
                    "Increase UI Font Size",
                    "Appearance",
                    "Ctrl++",
                    partial(self._adjust_font_size, 1),
                ),
                PaletteAction(
                    "Decrease UI Font Size",
                    "Appearance",
                    "Ctrl+-",
                    partial(self._adjust_font_size, -1),
                ),
                PaletteAction(
                    f"Reset UI Font Size ({DEFAULT_UI_FONT_SIZE}px)",
                    "Appearance",
                    "Ctrl+0",
                    self._reset_font_size,
                ),
                PaletteAction("Open Integrated Settings", "Settings", "", self.open_settings),
                PaletteAction("Host Guide & Shortcuts", "Settings", "", self.open_help),
                PaletteAction("About Slider", "Settings", "", self.open_about),
                PaletteAction("Stop Server & Quit", "Server", "", self.request_stop_and_quit),
            ]
        )
        dlg = CommandPaletteDialog(
            actions,
            motion=self._motion,
            icon_color=self._tokens.muted,
            parent=self,
        )
        self._palette_dlg = dlg
        try:
            dlg.exec()
        finally:
            if self._palette_dlg is dlg:
                self._palette_dlg = None

    def _set_policy_quick(self, policy: str) -> None:
        def _done(_r: object) -> None:
            self.refresh_now()
            self.show_toast(f"Policy: {policy}", "ok")

        self._runner.submit(
            lambda: self._backend.set_join_policy(policy),
            on_done=_done,
            on_error=lambda e: self.show_toast(e, "err"),
        )

    def retranslate_ui(self) -> None:
        """Apply live language & RTL updates across menus, sidebar, header, pages, and tray."""
        self._applied_language = self._prefs.language
        set_gui_language(self._prefs.language)
        self._apply_layout_direction()
        for key, label, _ic in NAV_ITEMS:
            self.nav_rail.update_item_label(key, tr(f"nav_{key}", label))
        self.sidebar_btn.setToolTip(tr("act_toggle_sidebar", "Toggle Sidebar (Ctrl+B)"))
        self.settings_btn.setToolTip(tr("act_settings", "Settings"))
        self.detach_btn.setText(tr("btn_detach", "Detach"))
        self.reconnect_btn.setText(tr("btn_reconnect", "Reconnect"))
        self._build_menu_bar()
        self._tray.retranslate_ui()
        translate_qt_tree(self, lang=self._prefs.language)
        self._apply_responsive_layout(self.width())

    def _apply_preferences(self, prefs: GuiPreferences) -> None:
        prev_theme = self._applied_theme
        prev_font = self._applied_font_size
        prev_lang = self._applied_language
        self._prefs = prefs
        save_gui_preferences(prefs, ephemeral=self._backend.is_ephemeral)
        self._motion.reduce_motion = prefs.reduce_motion
        self._scroll_filter.set_enabled(prefs.smooth_scrolling)
        self._scroll_filter.refresh_motion()
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.setProperty("slider_reduce_motion", bool(prefs.reduce_motion))
        if prefs.reduce_motion:
            self._hover_filter.cancel_all()
        self.status_dot.refresh_motion()
        if hasattr(self.page_logs, "rtt_chart"):
            self.page_logs.rtt_chart.canvas.refresh_motion()
            self.page_logs.fps_chart.canvas.refresh_motion()
        if hasattr(self.page_room, "refresh_motion"):
            self.page_room.refresh_motion()
        self._poll_timer.setInterval(prefs.telemetry_interval_ms)
        self._sync_dev_mode_visibility(prefs.dev_mode)
        if not prefs.dev_mode and self.stack.currentIndex() == self._page_indices["dev"]:
            self.navigate_to("home")
        if prefs.theme != prev_theme or prefs.ui_font_size != prev_font:
            self._apply_theme_tokens(prefs.theme, animate=(prefs.theme != prev_theme))
        if prefs.language != prev_lang:
            self.retranslate_ui()
        if hasattr(self.page_clients, "set_default_search_mode"):
            self.page_clients.set_default_search_mode(prefs.default_search_mode)
        if hasattr(self.page_logs, "set_default_search_mode"):
            self.page_logs.set_default_search_mode(prefs.default_search_mode)
        if hasattr(self.page_reports, "set_default_search_mode"):
            self.page_reports.set_default_search_mode(prefs.default_search_mode)
        self.page_config.sync_preferences_from_app()

    def _set_theme_direct(self, theme_name: str) -> None:
        if theme_name == self._prefs.theme:
            return
        self._prefs.theme = theme_name
        save_gui_preferences(self._prefs, ephemeral=self._backend.is_ephemeral)
        self._apply_theme_tokens(theme_name, animate=True)
        self.page_config.sync_preferences_from_app()
        self.show_toast(f"Theme: {theme_name.replace('_', ' ').title()}", "info")

    def _toggle_reduce_motion(self) -> None:
        self._prefs.reduce_motion = not self._prefs.reduce_motion
        self._apply_preferences(self._prefs)

    def _cycle_theme(self) -> None:
        cur = self._prefs.theme if self._prefs.theme in VALID_THEMES else "dark"
        nxt = VALID_THEMES[(VALID_THEMES.index(cur) + 1) % len(VALID_THEMES)]
        self._set_theme_direct(nxt)

    def _adjust_font_size(self, delta: int) -> None:
        new_size = max(11, min(18, int(self._prefs.ui_font_size) + delta))
        if new_size == self._prefs.ui_font_size:
            return
        self._prefs.ui_font_size = new_size
        save_gui_preferences(self._prefs, ephemeral=self._backend.is_ephemeral)
        self._apply_theme_tokens(self._prefs.theme, animate=False)
        self.page_config.sync_preferences_from_app()
        self.show_toast(f"UI font size: {new_size}px", "info")

    def _reset_font_size(self) -> None:
        if self._prefs.ui_font_size == DEFAULT_UI_FONT_SIZE:
            return
        self._prefs.ui_font_size = DEFAULT_UI_FONT_SIZE
        save_gui_preferences(self._prefs, ephemeral=self._backend.is_ephemeral)
        self._apply_theme_tokens(self._prefs.theme, animate=False)
        self.page_config.sync_preferences_from_app()
        self.show_toast(f"UI font size reset to {DEFAULT_UI_FONT_SIZE}px.", "info")

    def _page_theme_map(self) -> dict[str, Any]:
        return {
            "home": self.page_home,
            "room": self.page_room,
            "clients": self.page_clients,
            "config": self.page_config,
            "dev": self.page_dev,
        }

    def _flush_dirty_theme_for_page(self, key: str) -> None:
        if key not in self._dirty_theme_pages:
            return
        self._dirty_theme_pages.discard(key)
        page = self._page_theme_map().get(key)
        if page is not None and hasattr(page, "set_theme"):
            page.set_theme(self._tokens)
        if key == "room":
            self.page_reports.set_theme(self._tokens)
        elif key == "dev":
            self.page_logs.set_theme(self._tokens)

    def _flush_remaining_dirty_themes(self) -> None:
        if not self._dirty_theme_pages:
            return
        nxt = next(iter(self._dirty_theme_pages))
        self._flush_dirty_theme_for_page(nxt)
        if self._dirty_theme_pages:
            QtCore.QTimer.singleShot(20, self._flush_remaining_dirty_themes)

    def _apply_theme_tokens(self, theme_name: str, *, animate: bool = False) -> None:
        self._applied_theme = theme_name
        self._applied_font_size = self._prefs.ui_font_size
        old_pix = (
            self.grab()
            if (animate and not self._motion.reduce_motion and self.isVisible())
            else QtGui.QPixmap()
        )
        # Keep icon cache warm (keyed by (name, color)) and batch repaints for instant theme switches
        self.setUpdatesEnabled(False)
        try:
            self._tokens = apply_theme(self._app, theme_name, QtGui, font_size=self._prefs.ui_font_size)
            self._menu_bar.set_theme(self._tokens)
            self.nav_rail.set_theme(self._tokens)
            for key, _lbl, ic in NAV_ITEMS:
                self.nav_rail.update_item_icon(key, get_icon(ic, color=self._tokens.text))
            self.sidebar_btn.setIcon(get_icon("sidebar", color=self._tokens.text))
            self.palette_btn.setIcon(get_icon("command", color=self._tokens.muted))
            t_ic, t_tip = _theme_icon_and_tip(theme_name)
            self.theme_btn.setToolTip(t_tip)
            self.theme_btn.setIcon(get_icon(t_ic, color=self._tokens.text))
            self.settings_btn.setIcon(get_icon("settings", color=self._tokens.text))
            self.detach_btn.setIcon(get_icon("close", color=self._tokens.text))
            self.tls_lock_btn.setIcon(get_icon("lock", color=self._tokens.ok))
            self.busy_spinner.set_theme(self._tokens)
            self._sync_standby_button()
            self.hdr_ver.set_theme(self._tokens)
            self.hdr_mode.set_theme(self._tokens)
            self.hdr_status.set_theme(self._tokens)
            self.hdr_access.set_theme(self._tokens)

            self._hover_filter.set_theme(self._tokens)
            self._toast.set_theme(self._tokens)

            # Re-theme the active visible page synchronously; defer hidden pages to keep switches snappy
            cur_idx = self.stack.currentIndex()
            active_key = next((k for k, idx in self._page_indices.items() if idx == cur_idx), "home")
            self._dirty_theme_pages = set(self._page_theme_map().keys())
            self._flush_dirty_theme_for_page(active_key)
        finally:
            self.setUpdatesEnabled(True)
        if not old_pix.isNull():
            run_theme_crossfade(self, old_pix, self._motion)
        if self._dirty_theme_pages:
            QtCore.QTimer.singleShot(45, self._flush_remaining_dirty_themes)

    def _attach_running_daemon(self) -> None:
        daemon = DaemonBackend.try_detect(exclude_pid=os.getpid())
        if daemon is None:
            if isinstance(self._backend, InProcessBackend):
                self.show_toast(
                    "Already running in-process — no separate detached daemon found.", "info"
                )
            else:
                self.show_toast("No other active Slider server found on this host.", "warn")
            return
        self._unsubscribe_event_bus()
        self._backend = daemon
        self._owned_server = False
        self._backend_offline = False
        self.reconnect_btn.setVisible(False)
        self._build_menu_bar()
        self._sync_standby_button()
        self._poll_timer.start()
        self.refresh_now()
        self.show_toast(f"Attached to running server (PID {daemon.session.pid}).", "ok")

    def detach_and_close(self) -> None:
        """Close the attached GUI while leaving the external CLI/daemon server running."""
        self._force_quit = True
        self._poll_timer.stop()
        self._unsubscribe_event_bus()
        self._app.removeEventFilter(self._hover_filter)
        self._app.removeEventFilter(self._scroll_filter)
        self._tray.hide()
        self.close()
        self._app.quit()

    def _copy_admin_url(self) -> None:
        urls = self._backend.invite_urls()
        admin_url = str(urls.get("admin") or "")
        if admin_url:
            QtWidgets.QApplication.clipboard().setText(admin_url)
            self.show_toast("Copied Admin URL.", "ok")

    def _switch_mode_quick(self, mode: str) -> None:
        def _done(_r: object) -> None:
            self.refresh_now()
            self.show_toast(f"Switched mode to {mode}.", "ok")

        self._runner.submit(
            lambda: self._backend.set_mode(mode),
            on_done=_done,
            on_error=lambda e: self.show_toast(e, "err"),
        )

    def _background_update_check(self) -> None:
        from .. import __version__
        from ..updates import check_github_releases

        self._runner.submit(
            lambda: check_github_releases(
                current_version=__version__,
                include_prerelease=self._prefs.include_prerelease,
            ),
            on_done=lambda res: (
                self.show_toast(
                    f"Slider v{res.latest_version} is available! Open Update → Check Releases.",
                    "info",
                )
                if getattr(res, "update_available", False)
                else None
            ),
        )

    def _toggle_visibility(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.showNormal()
            self.raise_()
            self.activateWindow()
            self.status_dot.setVisible(True)
            self.status_dot.refresh_motion()
            self.status_dot.update()
            QtCore.QTimer.singleShot(0, self.refresh_now)

    def shutdown_from_signal(self) -> None:
        """Immediate clean teardown triggered by SIGINT/SIGTERM (Ctrl+C in terminal)."""
        self._force_quit = True
        self._poll_timer.stop()
        self._coalesce_timer.stop()
        with contextlib.suppress(Exception):
            self.status_dot._anim.stop()
        self._unsubscribe_event_bus()
        self._app.removeEventFilter(self._hover_filter)
        self._app.removeEventFilter(self._scroll_filter)
        self._tray.hide()
        if self._owned_server:
            with contextlib.suppress(Exception):
                self._backend.stop_server()
        self.close()
        self._app.quit()

    def request_stop_and_quit(self) -> None:
        is_standby = bool(getattr(self._backend, "is_standby", False))
        if is_standby:
            if not confirm_danger(
                self,
                "Quit Slider?",
                "The Slider server is already stopped in Standby. Close Slider?",
                confirm_label="Quit",
            ):
                return
        elif not confirm_danger(
            self,
            "Stop Slider Server?",
            "Disconnects all phones and tablets and cleans up temporary firewall rules, overlays, and mDNS.",
            confirm_label="Stop & Quit",
        ):
            return
        self._force_quit = True
        self._poll_timer.stop()
        self._unsubscribe_event_bus()
        self._app.removeEventFilter(self._hover_filter)
        self._app.removeEventFilter(self._scroll_filter)
        self._tray.hide()
        if not is_standby:
            with contextlib.suppress(Exception):
                self._backend.stop_server()
        self.close()
        self._app.quit()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._apply_responsive_layout(event.size().width())
        self._toast.on_host_resized()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if not self._owned_server:
            self._poll_timer.stop()
            self._unsubscribe_event_bus()
            self._app.removeEventFilter(self._hover_filter)
            self._app.removeEventFilter(self._scroll_filter)
            self._tray.hide()
            event.accept()
            return
        if not self._force_quit and self._prefs.close_to_tray and self._tray.available:
            event.ignore()
            self.hide()
            if not self._prefs.tray_hint_shown:
                self._prefs.tray_hint_shown = True
                save_gui_preferences(self._prefs, ephemeral=self._backend.is_ephemeral)
                self._tray.notify(
                    "Slider is still running",
                    "Use the system tray icon to reopen or stop Slider.",
                )
            return
        self._poll_timer.stop()
        self._unsubscribe_event_bus()
        self._app.removeEventFilter(self._hover_filter)
        self._app.removeEventFilter(self._scroll_filter)
        self._tray.hide()
        if not self._force_quit:
            with contextlib.suppress(Exception):
                self._backend.stop_server()
        event.accept()
