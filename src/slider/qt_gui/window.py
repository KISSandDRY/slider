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
    AutoHideScrollBarFilter,
    BusySpinnerWidget,
    MotionConfig,
    PulseStatusDot,
    SmoothHoverFilter,
    SmoothScrollFilter,
    ToastManager,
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
from .page_room import LiveStagePage, RoomToolsPage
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
from .widgets import (
    AnimatedMenuBar,
    DraggableTopBar,
    HeaderPowerButton,
    PillBadge,
    confirm_danger,
)

NAV_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("home", "Setup", "home"),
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
    """Return distinct (icon_name, tooltip) for System, Dark, Light, and High Contrast themes."""
    key = (theme_name or "system").strip().lower()
    if key == "system":
        return "monitor", "Theme: System (Auto) — click to switch"
    if key == "light":
        return "sun", "Theme: Light — click to switch"
    if key == "high_contrast":
        return "contrast", "Theme: High Contrast — click to switch"
    return "moon", "Theme: Dark — click to switch"


class _FramelessResizeFilter(QtCore.QObject):
    """Edge/corner hit-test filter calling ``QWindow.startSystemResize`` when frameless."""

    _EDGE = 6
    _CORNER = 10

    def __init__(self, win: QtWidgets.QMainWindow) -> None:
        super().__init__(win)
        self._win = win
        self._enabled = False

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not self._enabled:
            self._win.unsetCursor()

    def _edges_at(self, pos: QtCore.QPoint) -> QtCore.Qt.Edge:
        if self._win.isMaximized() or self._win.isFullScreen():
            return QtCore.Qt.Edge(0)
        w = self._win.width()
        h = self._win.height()
        x, y = pos.x(), pos.y()
        edges = QtCore.Qt.Edge(0)
        near_l = x <= self._EDGE
        near_r = x >= w - self._EDGE
        near_t = y <= self._EDGE
        near_b = y >= h - self._EDGE
        if (x <= self._CORNER and y <= self._CORNER) or near_l:
            edges |= QtCore.Qt.Edge.LeftEdge
        if (x >= w - self._CORNER and y <= self._CORNER) or near_r:
            edges |= QtCore.Qt.Edge.RightEdge
        if (
            (x <= self._CORNER and y <= self._CORNER)
            or (x >= w - self._CORNER and y <= self._CORNER)
            or near_t
        ):
            edges |= QtCore.Qt.Edge.TopEdge
        if (
            (x <= self._CORNER and y >= h - self._CORNER)
            or (x >= w - self._CORNER and y >= h - self._CORNER)
            or near_b
        ):
            edges |= QtCore.Qt.Edge.BottomEdge
        return edges

    @staticmethod
    def _cursor_for(edges: QtCore.Qt.Edge) -> QtCore.Qt.CursorShape | None:
        left = bool(edges & QtCore.Qt.Edge.LeftEdge)
        right = bool(edges & QtCore.Qt.Edge.RightEdge)
        top = bool(edges & QtCore.Qt.Edge.TopEdge)
        bottom = bool(edges & QtCore.Qt.Edge.BottomEdge)
        if (left and top) or (right and bottom):
            return QtCore.Qt.CursorShape.SizeFDiagCursor
        if (right and top) or (left and bottom):
            return QtCore.Qt.CursorShape.SizeBDiagCursor
        if left or right:
            return QtCore.Qt.CursorShape.SizeHorCursor
        if top or bottom:
            return QtCore.Qt.CursorShape.SizeVerCursor
        return None

    def eventFilter(self, watched: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if not self._enabled:
            return False
        et = event.type()
        if et not in (QtCore.QEvent.Type.MouseMove, QtCore.QEvent.Type.MouseButtonPress):
            return False
        if not isinstance(watched, QtWidgets.QWidget) or watched.window() is not self._win:
            return False
        if et == QtCore.QEvent.Type.MouseMove and isinstance(event, QtGui.QMouseEvent):
            if event.buttons() == QtCore.Qt.MouseButton.NoButton:
                pos = self._win.mapFromGlobal(event.globalPosition().toPoint())
                cur = self._cursor_for(self._edges_at(pos))
                if cur is not None:
                    self._win.setCursor(cur)
                else:
                    self._win.unsetCursor()
        elif (
            et == QtCore.QEvent.Type.MouseButtonPress
            and isinstance(event, QtGui.QMouseEvent)
            and event.button() == QtCore.Qt.MouseButton.LeftButton
        ):
            pos = self._win.mapFromGlobal(event.globalPosition().toPoint())
            edges = self._edges_at(pos)
            if edges:
                wh = self._win.windowHandle()
                if wh is not None:
                    wh.startSystemResize(edges)
                    return True
        return False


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
        self._applied_native_titlebar = self._prefs.use_native_titlebar
        self._tokens: ThemeTokens = apply_theme(
            app, self._prefs.theme, QtGui, font_size=self._prefs.ui_font_size
        )
        self._motion = MotionConfig(reduce_motion=self._prefs.reduce_motion)
        app.setProperty("slider_reduce_motion", bool(self._prefs.reduce_motion))
        self._runner = create_task_runner()
        self._refresh_in_flight = False
        self._refresh_pending = False
        self._force_quit = False
        self._palette_dlg: CommandPaletteDialog | None = None
        self._backend_offline = False
        self._was_standby = bool(getattr(backend, "is_standby", False))
        self._local_standby_op = False
        self._dirty_theme_pages: set[str] = set()
        self._last_snapshot: dict[str, Any] = {}
        self._last_urls: dict[str, Any] = {}
        self._seen_qa_ids: set[str] | None = None
        self._notified_firewall_sig: str = ""
        self._manual_rail_collapse: bool | None = None
        self._layout_mode = "wide"
        self._bus_sub: Any = None
        self._bus_stop = threading.Event()
        self._pages: dict[str, QtWidgets.QWidget] = {}
        self._page_indices: dict[str, int] = {}

        self.setWindowTitle(f"Slider {format_version()}")
        self.setWindowIcon(build_qt_tray_icon(64, status="none"))
        self.resize(1180, 760)
        self.setMinimumSize(580, 480)
        self._menu_bar = AnimatedMenuBar(self)
        self._menu_bar.set_theme(self._tokens)
        self.setMenuBar(self._menu_bar)
        self._resize_filter = _FramelessResizeFilter(self)
        self._build_window_controls()
        self._apply_titlebar_mode(self._prefs.use_native_titlebar, initial=True)
        self._apply_layout_direction()

        self._toast = ToastManager(self, self._motion, self._tokens)
        self._hover_filter = SmoothHoverFilter(self._motion, self._tokens, self)
        self._scroll_filter = SmoothScrollFilter(
            self._motion, enabled=self._prefs.smooth_scrolling, parent=self
        )
        self._scrollbar_filter = AutoHideScrollBarFilter(self._motion, self._tokens, self)
        self._app.installEventFilter(self._hover_filter)
        self._app.installEventFilter(self._scroll_filter)
        self._app.installEventFilter(self._scrollbar_filter)
        self._app.installEventFilter(self._resize_filter)
        self._color_scheme_connected = False
        with contextlib.suppress(AttributeError, RuntimeError):
            self._app.styleHints().colorSchemeChanged.connect(self._on_system_color_scheme_changed)
            self._color_scheme_connected = True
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
        self._coalesce_timer.timeout.connect(self.refresh_async)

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

    def _build_window_controls(self) -> None:
        bar = QtWidgets.QWidget(self._menu_bar)
        lay = QtWidgets.QHBoxLayout(bar)
        lay.setContentsMargins(0, 1, 4, 1)
        lay.setSpacing(2)

        self._win_min_btn = QtWidgets.QPushButton("", bar)
        self._win_min_btn.setObjectName("WinCtrlBtn")
        self._win_min_btn.setFixedSize(32, 26)
        self._win_min_btn.setIconSize(QtCore.QSize(13, 13))
        self._win_min_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self._win_min_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._win_min_btn.setToolTip("Minimize")
        self._win_min_btn.clicked.connect(self.showMinimized)

        self._win_max_btn = QtWidgets.QPushButton("", bar)
        self._win_max_btn.setObjectName("WinCtrlBtn")
        self._win_max_btn.setFixedSize(32, 26)
        self._win_max_btn.setIconSize(QtCore.QSize(13, 13))
        self._win_max_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self._win_max_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._win_max_btn.setToolTip("Maximize")
        self._win_max_btn.clicked.connect(self._toggle_maximize_window)

        self._win_close_btn = QtWidgets.QPushButton("", bar)
        self._win_close_btn.setObjectName("WinCloseBtn")
        self._win_close_btn.setFixedSize(32, 26)
        self._win_close_btn.setIconSize(QtCore.QSize(13, 13))
        self._win_close_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self._win_close_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._win_close_btn.setToolTip("Close")
        self._win_close_btn.clicked.connect(self.close)

        for b in (self._win_min_btn, self._win_max_btn, self._win_close_btn):
            lay.addWidget(b)
        self._win_ctrl_bar = bar
        self._refresh_window_control_icons()
        self._menu_bar.setCornerWidget(self._win_ctrl_bar, QtCore.Qt.Corner.TopRightCorner)

    def _toggle_maximize_window(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self._refresh_window_control_icons()

    def _refresh_window_control_icons(self) -> None:
        if not hasattr(self, "_win_min_btn"):
            return
        self._win_min_btn.setIcon(get_icon("minimize", color=self._tokens.text))
        is_max = self.isMaximized()
        self._win_max_btn.setIcon(get_icon("restore" if is_max else "maximize", color=self._tokens.text))
        self._win_max_btn.setToolTip("Restore" if is_max else "Maximize")
        self._win_close_btn.setIcon(get_icon("close", color=self._tokens.text))

    def _apply_titlebar_mode(self, use_native: bool, *, initial: bool = False) -> None:
        self._applied_native_titlebar = bool(use_native)
        was_visible = self.isVisible()
        flags = (
            QtCore.Qt.WindowType.Window
            | QtCore.Qt.WindowType.WindowSystemMenuHint
            | QtCore.Qt.WindowType.WindowMinimizeButtonHint
            | QtCore.Qt.WindowType.WindowMaximizeButtonHint
            | QtCore.Qt.WindowType.WindowCloseButtonHint
        )
        if not use_native:
            flags |= QtCore.Qt.WindowType.FramelessWindowHint
        self.setWindowFlags(flags)
        self._win_ctrl_bar.setVisible(not use_native)
        self._resize_filter.set_enabled(not use_native)
        if not initial and was_visible:
            self.show()

    def _on_system_color_scheme_changed(self, _scheme: Any = None) -> None:
        if self._prefs.theme == "system":
            self._apply_theme_tokens("system", animate=False)

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.WindowStateChange:
            self._refresh_window_control_icons()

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
            qt_text(tr("act_rotate_token", "Rotate Session Token")),
            self.page_home._rotate_token,
        )
        m_session.addAction(
            qt_text(tr("act_reset_admin", "Reset Admin Claim")),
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
        m_profile = m_view.addMenu(qt_text(tr("act_ui_profile", "Home Layout Profile")))
        for p_key, p_lbl in (
            ("simple", "Simple (Default)"),
            ("advanced", "Advanced"),
        ):
            m_profile.addAction(qt_text(p_lbl), partial(self._set_ui_profile_direct, p_key))
        m_theme = m_view.addMenu(qt_text(tr("act_theme", "Appearance Theme")))
        for t_key, t_lbl in (
            ("system", "System (Auto)"),
            ("dark", "Dark"),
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
            qt_text(tr("act_purge_session", "Clear Session Data")),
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

        m_about = mb.addMenu(qt_text(tr("menu_about", "About")))
        m_about.addAction(qt_text(tr("act_about_slider", "About Slider")), self.open_about)
        m_about.addSeparator()
        m_about.addAction(qt_text(tr("act_local_docs", "Local HTML Docs")), self.open_local_docs)
        m_about.addAction(qt_text(tr("act_github_docs", "GitHub Documentation")), self.open_github_docs)
        m_about.addSeparator()
        m_about.addAction(qt_text(tr("act_check_updates", "Check for Updates")), self.open_updater)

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

        self.stop_btn = HeaderPowerButton(self._motion, self._tokens, bar)
        self.stop_btn.setText(tr_text("Stop"))
        self.stop_btn.setToolTip("Stop server into Standby mode")
        self.stop_btn.clicked.connect(self._on_stop_button_clicked)

        for w in (
            self.palette_btn,
            self.theme_btn,
            self.settings_btn,
            self.detach_btn,
            self.reconnect_btn,
            self.tls_lock_btn,
            self.stop_btn,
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
            ui_profile=self._prefs.ui_profile,
        )
        self.page_live = LiveStagePage(
            lambda: self._backend,
            self._motion,
            self._tokens,
            self._runner,
            self.show_toast,
            self.refresh_now,
            self.stack,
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
            ui_profile=self._prefs.ui_profile,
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
        # Split Stage cleanly into Live (preview + drawing moderation), Rehearsal, Live Q&A, Reports
        self.page_reports.attach_live_and_rehearsal_tabs(self.page_live, self.page_room)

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
        # Embed Live Telemetry, Spooled Logs & Moderation Log cleanly inside Dev Mode
        self.page_dev.attach_telemetry_and_logs(self.page_logs)
        mod_tab_w = self.page_reports.detach_moderation_tab()
        if mod_tab_w is not None:
            self.page_dev.attach_moderation_tab(
                mod_tab_w, on_focus_search=self.page_reports.focus_moderation_search
            )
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
            if hasattr(self.page_dev, "focus_search") and self.page_dev.focus_search():
                return True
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
        init_tray_status = (
            "standby"
            if getattr(self._backend, "is_standby", False)
            else ("attached" if self._backend.is_daemon else "online")
        )
        self._tray = QtTrayController(
            self,
            on_toggle_window=self._toggle_visibility,
            on_copy_remote=self.page_home._copy_active_url,
            on_copy_admin=self._copy_admin_url,
            on_switch_mode=self._switch_mode_quick,
            on_panic_clear=self.page_home._panic_clear,
            on_quit=self.request_stop_and_quit,
            initial_status=init_tray_status,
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

    def _disconnect_color_scheme(self) -> None:
        if getattr(self, "_color_scheme_connected", False):
            self._color_scheme_connected = False
            with contextlib.suppress(AttributeError, RuntimeError):
                self._app.styleHints().colorSchemeChanged.disconnect(
                    self._on_system_color_scheme_changed
                )

    def _unsubscribe_event_bus(self) -> None:
        self._bus_stop.set()
        sub = self._bus_sub
        self._bus_sub = None
        if sub is not None:
            with contextlib.suppress(Exception):
                sub.push(None)
                sub.close()
        if self._force_quit:
            self._set_app_filters_installed(False)
            self._disconnect_color_scheme()

    def _schedule_coalesced_refresh(self) -> None:
        if not self._coalesce_timer.isActive():
            self._coalesce_timer.start()

    def _on_periodic_tick(self) -> None:
        if self.isVisible() or self._tray.available:
            self.refresh_async()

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
            self._tray.update_status(client_count=0, mode="offline", is_online=False, status="offline")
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

    @staticmethod
    def _make_header_power_icon(name: str, color: str) -> QtGui.QIcon:
        """Render a bold, crisp rounded Start/Stop icon with trailing breathing room before text."""
        base_pm = get_icon(name, color=color).pixmap(20, 20)
        dpr = max(1.0, float(base_pm.devicePixelRatio()))
        w_px = round(28 * dpr)
        h_px = round(20 * dpr)
        padded = QtGui.QPixmap(w_px, h_px)
        padded.fill(QtCore.Qt.GlobalColor.transparent)
        padded.setDevicePixelRatio(dpr)
        p = QtGui.QPainter(padded)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, True)
        p.drawPixmap(0, 0, 20, 20, base_pm)
        p.end()
        return QtGui.QIcon(padded)

    def _sync_standby_button(self) -> None:
        self.detach_btn.setVisible(not self._owned_server)
        if not self._owned_server:
            self.stop_btn.setVisible(not self._backend_offline)
            self.stop_btn.setText(tr_text("Stop"))
            self.stop_btn.setToolTip("Stop running Slider server")
            self.stop_btn.set_standby(False, animate=True)
            return
        standby = bool(getattr(self._backend, "is_standby", False))
        self.stop_btn.setVisible(True)
        if standby:
            self.stop_btn.setText(tr_text("Start"))
            self.stop_btn.setToolTip("Start server from Standby")
        else:
            self.stop_btn.setText(tr_text("Stop"))
            self.stop_btn.setToolTip("Stop server into Standby mode")
        self.stop_btn.set_standby(standby, animate=True)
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

    def refresh_async(self) -> None:
        """Fetch snapshot + invite URLs off the Qt UI thread so Windows never hits Not Responding."""
        if self._refresh_in_flight:
            self._refresh_pending = True
            return
        self._refresh_in_flight = True
        self._refresh_pending = False
        self._refresh_gen = getattr(self, "_refresh_gen", 0) + 1
        gen = self._refresh_gen
        backend = self._backend

        def _work() -> tuple[dict[str, Any], dict[str, Any]]:
            snap = backend.snapshot()
            urls = backend.invite_urls(snapshot=snap)
            return snap, urls

        def _done(res: tuple[dict[str, Any], dict[str, Any]]) -> None:
            self._refresh_in_flight = False
            if gen == getattr(self, "_refresh_gen", 0):
                snap, urls = res
                self._apply_refresh_result(snap, urls)
            if self._refresh_pending:
                self._refresh_pending = False
                self.refresh_async()

        def _err(err_msg: str) -> None:
            self._refresh_in_flight = False
            if gen == getattr(self, "_refresh_gen", 0):
                self._apply_refresh_error(err_msg)
            if self._refresh_pending:
                self._refresh_pending = False

        self._runner.submit(_work, on_done=_done, on_error=_err)

    def refresh_now(self) -> None:
        self._refresh_gen = getattr(self, "_refresh_gen", 0) + 1
        try:
            snap = self._backend.snapshot()
            urls = self._backend.invite_urls(snapshot=snap)
        except Exception as exc:
            self._apply_refresh_error(str(exc))
            return
        self._apply_refresh_result(snap, urls)

    def _apply_refresh_error(self, exc_text: str) -> None:
        was_offline = self._backend_offline
        self._backend_offline = True
        self.status_dot.set_state("offline")
        self._tray.update_status(client_count=0, mode="offline", is_online=False, status="offline")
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
            self.show_toast(f"Server disconnected: {exc_text}", "err")

    def _apply_refresh_result(self, snap: dict[str, Any], urls: dict[str, Any]) -> None:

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
        tray_status = "standby" if is_standby else ("attached" if self._backend.is_daemon else "online")
        self._tray.update_status(
            client_count=online,
            mode=mode,
            is_online=not is_standby,
            status=tray_status,
        )

        self._notify_firewall_issue(snap)
        self._notify_new_qa_questions(snap)
        self.page_home.refresh(snap, urls)
        cur_idx = self.stack.currentIndex()
        if cur_idx == self._page_indices["room"]:
            self.page_live.refresh(snap)
            self.page_room.refresh(snap)
            self.page_reports.refresh(snap)
        elif cur_idx == self._page_indices["clients"]:
            self.page_clients.refresh(snap)
        elif cur_idx == self._page_indices["dev"]:
            self.page_logs.refresh_telemetry(snap)
            self.page_logs.reload_logs(full=False)
            self.page_reports.refresh_moderation(snap)

    def _notify_firewall_issue(self, snap: dict[str, Any]) -> None:
        """Notify the host user in-app if automatic temporary firewall port opening failed."""
        fw = as_dict(snap.get("firewall"))
        if not fw.get("failed"):
            if fw.get("opened"):
                self._notified_firewall_sig = ""
            return
        mgr = str(fw.get("manager") or "firewall").strip()
        port = int(fw.get("port") or 0)
        reason_raw = str(fw.get("reason") or "Permission denied").strip()
        reason_line = " ".join(part.strip() for part in reason_raw.splitlines() if part.strip())
        if len(reason_line) > 120:
            reason_line = reason_line[:119] + "…"
        cmd = str(fw.get("command") or "").strip()
        sig = f"{mgr}:{port}:{reason_line}"
        if sig == self._notified_firewall_sig:
            return
        self._notified_firewall_sig = sig
        port_txt = f"TCP port {port}" if port > 0 else "the server port"
        body = f"Could not auto-open {port_txt} ({mgr}): {reason_line}."
        if cmd:
            body += f" Run manually: {cmd}"
        self.show_toast(body, "warn", title="Firewall Port Not Opened", duration_ms=9500)

    def _notify_new_qa_questions(self, snap: dict[str, Any]) -> None:
        """Show a non-intrusive in-app Qt toast when a client submits a new Q&A question."""
        qa = as_dict(snap.get("qa"))
        raw_items = qa.get("items") or qa.get("questions") or []
        questions = [q for q in raw_items if isinstance(q, dict)]
        cur_ids = {str(q.get("id") or "") for q in questions if q.get("id")}
        if self._seen_qa_ids is None:
            self._seen_qa_ids = cur_ids
            return
        new_qs = [
            q for q in questions if str(q.get("id") or "") and str(q.get("id")) not in self._seen_qa_ids
        ]
        self._seen_qa_ids = cur_ids
        if not new_qs:
            return
        if len(new_qs) == 1:
            q0 = new_qs[0]
            author = str(q0.get("author") or "Audience").strip() or "Audience"
            excerpt = str(q0.get("text") or "").strip().replace("\n", " ")
            if len(excerpt) > 76:
                excerpt = excerpt[:75] + "…"
            self.show_toast(f"{author}: {excerpt}", "info", title="New Q&A Question")
        else:
            self.show_toast(
                f"{len(new_qs)} new audience questions received — open Stage → Live Q&A.",
                "info",
                title="New Q&A Questions",
            )

    def navigate_to(self, key: str) -> None:
        if key == "reports":
            key = "room"
            self.page_reports.select_tab("reports")
        elif key == "logs":
            key = "dev"
            if self.page_dev.tabs.count() >= 2:
                self.page_dev.tabs.setCurrentIndex(1)
        if key == "dev" and not self._prefs.dev_mode:
            self._prefs.dev_mode = True
            self._sync_dev_mode_visibility(True)
            save_gui_preferences(self._prefs, ephemeral=self._backend.is_ephemeral)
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

    def show_toast(
        self,
        message: str,
        kind: str = "info",
        title: str | None = None,
        *,
        duration_ms: int = 3800,
    ) -> None:
        self._toast.show_toast(message, kind=kind, title=title, duration_ms=duration_ms)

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
        full_stop = "Stop" if self._owned_server else "Detach"

        # Rail auto-collapse for narrow/half-tile WM widths unless user explicitly toggled
        if mode == "compact":
            self.nav_rail.set_collapsed(True)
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
            self.hdr_mode.setVisible(True)
            self.hdr_access.setVisible(True)
            self.palette_btn.setText("Command Palette  Ctrl+K")
            self.palette_btn.setToolTip("")
            self.stop_btn.setText(full_stop)
            self._sb_sep3.setVisible(True)
            self.sb_endpoint.setVisible(True)

        for page in (
            self.page_home,
            self.page_live,
            self.page_room,
            self.page_clients,
            self.page_config,
        ):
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

    def _record_palette_recent(self, action_id: str) -> None:
        clean = (action_id or "").strip()[:80]
        if not clean:
            return
        recents = [r for r in self._prefs.palette_recents if r != clean]
        recents.insert(0, clean)
        self._prefs.palette_recents = recents[:10]
        save_gui_preferences(self._prefs, ephemeral=self._backend.is_ephemeral)

    def open_command_palette(self) -> None:
        if self._palette_dlg is not None and self._palette_dlg.isVisible():
            self._palette_dlg.reject()
            return
        snap = self._last_snapshot
        is_standby = bool(getattr(self._backend, "is_standby", False))
        is_offline = bool(self._backend_offline)
        live_ok = (not is_standby) and (not is_offline)
        cur_mode = str(snap.get("mode") or "presentation")
        cur_pol = str(snap.get("join_policy") or "allow")
        sec = as_dict(snap.get("security"))
        pin_on = bool(as_dict(sec.get("pin")).get("enabled", sec.get("pin_enabled", False)))
        lock_ip = bool(snap.get("lock_ip", True))
        disabled_why = "Offline" if is_offline else ("Standby" if is_standby else "")

        actions: list[PaletteAction] = [
            PaletteAction(
                f"Go to {label}",
                "Navigate",
                f"Ctrl+{i}",
                partial(self.navigate_to, key),
                action_id=f"nav:{key}",
                aliases=("tab", "page", key, label.lower()),
                scope="command",
            )
            for i, (key, label, _ic) in enumerate(NAV_ITEMS, start=1)
            if key != "dev" or self._prefs.dev_mode
        ]
        actions.extend(
            PaletteAction(
                f"Switch mode to {m.title()}",
                "Mode",
                "",
                partial(self._switch_mode_quick, m),
                action_id=f"mode:{m}",
                aliases=("mode", m),
                badge="Active" if cur_mode == m else "",
                badge_tone="ok" if cur_mode == m else "neutral",
                scope="mode",
                enabled=live_ok,
                disabled_reason=disabled_why,
            )
            for m in sorted(MODES)
        )
        actions.extend(
            PaletteAction(
                f"Set join policy to {p.title()}",
                "Security",
                "",
                partial(self._set_policy_quick, p),
                action_id=f"policy:{p}",
                aliases=("policy", "join", p),
                badge="Active" if cur_pol == p else "",
                badge_tone="accent" if cur_pol == p else "neutral",
                scope="mode",
                enabled=live_ok,
                disabled_reason=disabled_why,
            )
            for p in sorted(VALID_JOIN_POLICIES)
        )

        # Live connected remote clients (@ prefix, opt-in via Command Palette settings)
        if self._prefs.palette_include_moderation:
            for c in snap.get("clients") or []:
                if not isinstance(c, dict) or str(c.get("role") or "") == "host":
                    continue
                cip = str(c.get("ip") or "")
                cname = str(c.get("display_name") or cip)
                if not cip:
                    continue
                is_muted = bool(c.get("muted"))
                is_banned = bool(c.get("banned"))
                actions.append(
                    PaletteAction(
                        f"{'Unmute' if is_muted else 'Mute'} {cname} ({cip})",
                        "Client",
                        "",
                        partial(self._quick_toggle_client_mute, cip, not is_muted),
                        action_id=f"client:mute:{cip}",
                        aliases=("client", "mute", cname.lower(), cip),
                        badge="Muted" if is_muted else ("Online" if c.get("online") else "Away"),
                        badge_tone="warn" if is_muted else ("ok" if c.get("online") else "neutral"),
                        scope="client",
                        enabled=live_ok,
                        disabled_reason=disabled_why,
                    )
                )
                actions.append(
                    PaletteAction(
                        f"Kick {cname} ({cip})",
                        "Client",
                        "",
                        partial(self._quick_kick_client, cip),
                        action_id=f"client:kick:{cip}",
                        aliases=("client", "kick", "disconnect", cname.lower(), cip),
                        badge=str(c.get("role") or "presenter").title(),
                        badge_tone="err",
                        scope="client",
                        destructive=True,
                        enabled=live_ok,
                        disabled_reason=disabled_why,
                    )
                )
                actions.append(
                    PaletteAction(
                        f"{'Unban' if is_banned else 'Ban'} {cname} ({cip})",
                        "Client",
                        "",
                        partial(self._quick_toggle_client_ban, cip, not is_banned),
                        action_id=f"client:ban:{cip}",
                        aliases=("client", "ban", "unban", "block", cname.lower(), cip),
                        badge="Banned" if is_banned else str(c.get("role") or "presenter").title(),
                        badge_tone="err",
                        scope="client",
                        destructive=not is_banned,
                        enabled=live_ok,
                        disabled_reason=disabled_why,
                    )
                )

        actions.extend(
            [
                PaletteAction(
                    "Toggle Sidebar",
                    "Navigate",
                    "Ctrl+B",
                    self.toggle_sidebar,
                    action_id="cmd:sidebar",
                    aliases=("rail", "nav", "collapse"),
                ),
                PaletteAction(
                    "Start Server" if is_standby else "Stop Server (Standby)",
                    "Server",
                    "",
                    self.toggle_server_standby,
                    action_id="cmd:standby",
                    aliases=("stop", "start", "standby", "server"),
                    badge="Standby" if is_standby else "Online",
                    badge_tone="warn" if is_standby else "ok",
                    destructive=not is_standby,
                    enabled=not is_offline,
                    disabled_reason=disabled_why,
                ),
                PaletteAction(
                    "Toggle Single / Multi-Client Room",
                    "Security",
                    "",
                    self.page_home._release_ip_lock,
                    action_id="cmd:room_access",
                    aliases=("lock", "single", "multi", "unlock"),
                    badge="Single" if lock_ip else "Multi",
                    badge_tone="accent",
                    enabled=live_ok,
                    disabled_reason=disabled_why,
                ),
                PaletteAction(
                    "Open 1-Use Invite Link",
                    "Security",
                    "",
                    self.page_home._open_one_use_dialog,
                    action_id="cmd:one_use_invite",
                    aliases=("qr", "invite", "guest", "once", "link"),
                    enabled=live_ok,
                    disabled_reason=disabled_why,
                ),
                PaletteAction(
                    "Reset Admin Claim",
                    "Security",
                    "",
                    self.page_home._reset_admin_claim,
                    action_id="cmd:reset_admin",
                    aliases=("admin", "claim", "reset"),
                    destructive=True,
                    enabled=live_ok,
                    disabled_reason=disabled_why,
                ),
                PaletteAction(
                    "Panic Clear Screen Overlay",
                    "Room",
                    "",
                    self.page_home._panic_clear,
                    action_id="cmd:panic_clear",
                    aliases=("draw", "paint", "ink", "clear", "laser", "overlay"),
                    enabled=live_ok,
                    disabled_reason=disabled_why,
                ),
                PaletteAction(
                    "Toggle Join PIN",
                    "Security",
                    "",
                    self.page_home._toggle_pin,
                    action_id="cmd:pin",
                    aliases=("pin", "code", "lock", "security"),
                    badge="On" if pin_on else "Off",
                    badge_tone="ok" if pin_on else "neutral",
                    enabled=live_ok,
                    disabled_reason=disabled_why,
                ),
                PaletteAction(
                    "Rotate Session Token",
                    "Security",
                    "",
                    self.page_home._rotate_token,
                    action_id="cmd:rotate_token",
                    aliases=("rotate", "token", "qr", "kick", "disconnect"),
                    destructive=True,
                    enabled=live_ok,
                    disabled_reason=disabled_why,
                ),
                PaletteAction(
                    "Clear Session Data",
                    "Security",
                    "",
                    self.page_home._purge_session,
                    action_id="cmd:purge_session",
                    aliases=("purge", "wipe", "clear", "qa", "logs"),
                    destructive=True,
                    enabled=live_ok,
                    disabled_reason=disabled_why,
                ),
                PaletteAction(
                    "Copy Sanitized Debug JSON",
                    "Diagnostics",
                    "",
                    self.page_home._copy_debug,
                    action_id="cmd:copy_debug",
                    aliases=("debug", "json", "diag", "copy"),
                ),
                PaletteAction(
                    "Home Layout: Simple",
                    "Appearance",
                    "",
                    partial(self._set_ui_profile_direct, "simple"),
                    action_id="pref:profile:simple",
                    aliases=("layout", "simple", "profile"),
                    badge="Active" if self._prefs.ui_profile == "simple" else "",
                    badge_tone="ok",
                ),
                PaletteAction(
                    "Home Layout: Advanced",
                    "Appearance",
                    "",
                    partial(self._set_ui_profile_direct, "advanced"),
                    action_id="pref:profile:advanced",
                    aliases=("layout", "advanced", "profile"),
                    badge="Active" if self._prefs.ui_profile == "advanced" else "",
                    badge_tone="ok",
                ),
                PaletteAction(
                    "Check GitHub Releases Updates",
                    "Updates",
                    "",
                    self.open_updater,
                    action_id="cmd:updates",
                    aliases=("update", "release", "version"),
                ),
                PaletteAction(
                    "Attach to Running Daemon (-d)",
                    "Daemon",
                    "",
                    self._attach_running_daemon,
                    action_id="cmd:attach",
                    aliases=("daemon", "attach", "connect"),
                ),
                PaletteAction(
                    "Cycle Appearance Theme",
                    "Appearance",
                    "",
                    self._cycle_theme,
                    action_id="cmd:theme",
                    aliases=("theme", "dark", "light", "system", "contrast"),
                    badge=self._prefs.theme.replace("_", " ").title(),
                    badge_tone="accent",
                ),
                PaletteAction(
                    "Increase UI Font Size",
                    "Appearance",
                    "Ctrl++",
                    partial(self._adjust_font_size, 1),
                    action_id="cmd:font_up",
                    aliases=("font", "zoom", "bigger"),
                ),
                PaletteAction(
                    "Decrease UI Font Size",
                    "Appearance",
                    "Ctrl+-",
                    partial(self._adjust_font_size, -1),
                    action_id="cmd:font_down",
                    aliases=("font", "zoom", "smaller"),
                ),
                PaletteAction(
                    f"Reset UI Font Size ({DEFAULT_UI_FONT_SIZE}px)",
                    "Appearance",
                    "Ctrl+0",
                    self._reset_font_size,
                    action_id="cmd:font_reset",
                    aliases=("font", "reset"),
                ),
                PaletteAction(
                    "Open Settings",
                    "Settings",
                    "",
                    self.open_settings,
                    action_id="cmd:settings",
                    aliases=("prefs", "config", "options"),
                ),
                PaletteAction(
                    "About Slider",
                    "Settings",
                    "",
                    self.open_about,
                    action_id="cmd:about",
                    aliases=("about", "version", "docs"),
                ),
                PaletteAction(
                    "Stop Server & Quit",
                    "Server",
                    "",
                    self.request_stop_and_quit,
                    action_id="cmd:quit",
                    aliases=("quit", "exit", "stop"),
                    destructive=True,
                ),
            ]
        )

        # Optional Settings section jump entries (/ prefix)
        if self._prefs.palette_include_settings:
            from .page_config import OUTLINE_SECTIONS

            for sec_key, sec_lbl in OUTLINE_SECTIONS:
                actions.append(
                    PaletteAction(
                        f"Setting: {sec_lbl}",
                        "Settings",
                        "",
                        partial(self._jump_to_setting_section, sec_key),
                        action_id=f"setting:{sec_key}",
                        aliases=("setting", "config", sec_key, sec_lbl.lower()),
                        scope="setting",
                    )
                )

        dlg = CommandPaletteDialog(
            actions,
            motion=self._motion,
            tokens=self._tokens,
            icon_color=self._tokens.muted,
            search_mode=self._prefs.palette_search_mode,
            include_settings=self._prefs.palette_include_settings,
            include_moderation=self._prefs.palette_include_moderation,
            recent_ids=self._prefs.palette_recents,
            on_executed=self._record_palette_recent,
            parent=self,
        )
        self._palette_dlg = dlg
        try:
            dlg.exec()
        finally:
            if self._palette_dlg is dlg:
                self._palette_dlg = None

    def _jump_to_setting_section(self, section_key: str) -> None:
        self.navigate_to("config")
        QtCore.QTimer.singleShot(
            max(0, self._motion.duration(180)),
            lambda k=section_key: self.page_config.scroll_to_section(k),
        )

    def _quick_toggle_client_mute(self, ip: str, muted: bool) -> None:
        def _done(_r: object) -> None:
            self.refresh_async()
            self.show_toast(f"{'Muted' if muted else 'Unmuted'} {ip}.", "ok")

        self._runner.submit(
            lambda: self._backend.mute_client(ip, muted),
            on_done=_done,
            on_error=lambda e: self.show_toast(e, "err"),
        )

    def _quick_kick_client(self, ip: str) -> None:
        def _done(_r: object) -> None:
            self.refresh_async()
            self.show_toast(f"Kicked {ip}.", "info")

        self._runner.submit(
            lambda: self._backend.kick_client(ip),
            on_done=_done,
            on_error=lambda e: self.show_toast(e, "err"),
        )

    def _quick_toggle_client_ban(self, ip: str, banned: bool) -> None:
        def _done(_r: object) -> None:
            self.refresh_async()
            self.show_toast(f"{'Banned' if banned else 'Unbanned'} {ip}.", "warn" if banned else "ok")

        self._runner.submit(
            lambda: self._backend.ban_client(ip, banned),
            on_done=_done,
            on_error=lambda e: self.show_toast(e, "err"),
        )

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
        if hasattr(self.page_live, "refresh_motion"):
            self.page_live.refresh_motion()
        if hasattr(self.page_room, "refresh_motion"):
            self.page_room.refresh_motion()
        self._poll_timer.setInterval(prefs.telemetry_interval_ms)
        self._sync_dev_mode_visibility(prefs.dev_mode)
        if not prefs.dev_mode and self.stack.currentIndex() == self._page_indices["dev"]:
            self.navigate_to("home")
        if prefs.theme != prev_theme or prefs.ui_font_size != prev_font:
            self._apply_theme_tokens(prefs.theme, animate=False)
        if prefs.use_native_titlebar != self._applied_native_titlebar:
            self._apply_titlebar_mode(prefs.use_native_titlebar, initial=False)
        if prefs.language != prev_lang:
            self.retranslate_ui()
        if hasattr(self.page_clients, "set_default_search_mode"):
            self.page_clients.set_default_search_mode(prefs.default_search_mode)
        if hasattr(self.page_logs, "set_default_search_mode"):
            self.page_logs.set_default_search_mode(prefs.default_search_mode)
        if hasattr(self.page_reports, "set_default_search_mode"):
            self.page_reports.set_default_search_mode(prefs.default_search_mode)
        self.page_home.set_ui_profile(prefs.ui_profile)
        self.page_clients.set_ui_profile(prefs.ui_profile)
        self.page_config.sync_preferences_from_app()

    def _set_ui_profile_direct(self, profile: str) -> None:
        if profile == self._prefs.ui_profile:
            return
        self._prefs.ui_profile = profile
        save_gui_preferences(self._prefs, ephemeral=self._backend.is_ephemeral)
        self.page_home.set_ui_profile(profile)
        self.page_clients.set_ui_profile(profile)
        self.page_config.sync_preferences_from_app()
        self.show_toast(f"Home Layout Profile: {profile.title()}", "info")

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
            self.page_live.set_theme(self._tokens)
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

    def _set_app_filters_installed(self, installed: bool) -> None:
        for flt in (
            self._hover_filter,
            self._scroll_filter,
            self._scrollbar_filter,
            self._resize_filter,
        ):
            with contextlib.suppress(RuntimeError):
                if installed:
                    self._app.installEventFilter(flt)
                else:
                    self._app.removeEventFilter(flt)

    def _apply_theme_tokens(self, theme_name: str, *, animate: bool = False) -> None:
        _ = animate
        self._applied_theme = theme_name
        self._applied_font_size = self._prefs.ui_font_size
        # Instant theme switch: pause app input filters during setStyleSheet to avoid 100k+ Python calls.
        self.setUpdatesEnabled(False)
        self._set_app_filters_installed(False)
        try:
            self._tokens = apply_theme(self._app, theme_name, QtGui, font_size=self._prefs.ui_font_size)
            self._menu_bar.set_theme(self._tokens)
            self._refresh_window_control_icons()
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
            self.stop_btn.set_theme(self._tokens)
            self._sync_standby_button()
            self.hdr_mode.set_theme(self._tokens)
            self.hdr_status.set_theme(self._tokens)
            self.hdr_access.set_theme(self._tokens)

            self._hover_filter.set_theme(self._tokens)
            self._scrollbar_filter.set_theme(self._tokens)
            self._toast.set_theme(self._tokens)

            cur_idx = self.stack.currentIndex()
            active_key = next((k for k, idx in self._page_indices.items() if idx == cur_idx), "home")
            self._dirty_theme_pages = set(self._page_theme_map().keys())
            self._flush_dirty_theme_for_page(active_key)
        finally:
            self._set_app_filters_installed(True)
            self.setUpdatesEnabled(True)
        if self._dirty_theme_pages:
            QtCore.QTimer.singleShot(25, self._flush_remaining_dirty_themes)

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
        self._set_app_filters_installed(False)
        self._disconnect_color_scheme()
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
        self._app.removeEventFilter(self._scrollbar_filter)
        self._app.removeEventFilter(self._resize_filter)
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
        self._set_app_filters_installed(False)
        self._disconnect_color_scheme()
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

    def _stop_window_timers(self) -> None:
        self._poll_timer.stop()
        if hasattr(self, "_coalesce_timer"):
            with contextlib.suppress(RuntimeError):
                self._coalesce_timer.stop()
        if hasattr(self, "page_room") and hasattr(self.page_room, "_play_timer"):
            with contextlib.suppress(RuntimeError):
                self.page_room._play_timer.stop()
        with contextlib.suppress(RuntimeError):
            self.status_dot.set_state("offline")
        with contextlib.suppress(RuntimeError):
            self.busy_spinner.stop()
        with contextlib.suppress(RuntimeError):
            self._scroll_filter.set_enabled(False)
        with contextlib.suppress(RuntimeError):
            self._hover_filter.cancel_all()
        if hasattr(self, "page_logs") and hasattr(self.page_logs, "rtt_chart"):
            for chart in (self.page_logs.rtt_chart, self.page_logs.fps_chart):
                with contextlib.suppress(RuntimeError, AttributeError):
                    chart.canvas._scroll_timer.stop()

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if not self._owned_server:
            self._stop_window_timers()
            self._unsubscribe_event_bus()
            self._set_app_filters_installed(False)
            self._disconnect_color_scheme()
            self._tray.hide()
            event.accept()
            self._app.quit()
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
        self._stop_window_timers()
        self._unsubscribe_event_bus()
        self._set_app_filters_installed(False)
        self._disconnect_color_scheme()
        self._tray.hide()
        if not self._force_quit:
            with contextlib.suppress(Exception):
                self._backend.stop_server()
        event.accept()
        self._app.quit()
