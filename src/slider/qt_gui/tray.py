"""Qt 6 QSystemTrayIcon controller with dynamic client badge and quick host actions."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PySide6 import QtWidgets

from ..config import MODES
from .i18n import tr
from .icons import build_qt_tray_icon


class QtTrayController:
    """Manages Slider's native Qt 6 system tray icon and context menu."""

    def __init__(
        self,
        window: QtWidgets.QMainWindow,
        *,
        on_toggle_window: Callable[[], None],
        on_copy_remote: Callable[[], None],
        on_copy_admin: Callable[[], None],
        on_switch_mode: Callable[[str], None],
        on_panic_clear: Callable[[], None],
        on_quit: Callable[[], None],
    ) -> None:
        self._window = window
        self._tray: QtWidgets.QSystemTrayIcon | None = None
        self._last_badge: tuple[int, bool] = (-1, True)
        self._actions: dict[str, QtWidgets.QWidget | object] = {}
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            return

        tray = QtWidgets.QSystemTrayIcon(build_qt_tray_icon(64, client_count=0, is_online=True), window)
        tray.setToolTip("Slider")
        menu = QtWidgets.QMenu(window)
        self._act_toggle = menu.addAction(tr("tray_show_hide", "Show / Hide Slider"), on_toggle_window)
        menu.addSeparator()
        self._act_copy_remote = menu.addAction(tr("tray_copy_remote", "Copy Remote URL"), on_copy_remote)
        self._act_copy_admin = menu.addAction(tr("tray_copy_admin", "Copy Admin URL"), on_copy_admin)

        self._mode_menu = menu.addMenu(tr("tray_switch_mode", "Switch Mode"))
        for mode_name in sorted(MODES):
            self._mode_menu.addAction(mode_name.capitalize(), partial(on_switch_mode, mode_name))

        menu.addSeparator()
        self._act_panic = menu.addAction(tr("tray_panic_clear", "Panic Clear Overlay"), on_panic_clear)
        menu.addSeparator()
        self._act_quit = menu.addAction(tr("tray_quit", "Stop Server & Quit"), on_quit)

        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: (
                on_toggle_window()
                if reason == QtWidgets.QSystemTrayIcon.ActivationReason.Trigger
                else None
            )
        )
        tray.show()
        self._tray = tray

    @property
    def available(self) -> bool:
        return self._tray is not None

    def retranslate_ui(self) -> None:
        if self._tray is None:
            return
        self._act_toggle.setText(tr("tray_show_hide", "Show / Hide Slider"))
        self._act_copy_remote.setText(tr("tray_copy_remote", "Copy Remote URL"))
        self._act_copy_admin.setText(tr("tray_copy_admin", "Copy Admin URL"))
        self._mode_menu.setTitle(tr("tray_switch_mode", "Switch Mode"))
        self._act_panic.setText(tr("tray_panic_clear", "Panic Clear Overlay"))
        self._act_quit.setText(tr("tray_quit", "Stop Server & Quit"))

    def update_status(self, *, client_count: int, mode: str, is_online: bool = True) -> None:
        if self._tray is None:
            return
        key = (client_count, is_online)
        if key != self._last_badge:
            self._last_badge = key
            self._tray.setIcon(build_qt_tray_icon(64, client_count=client_count, is_online=is_online))
        self._tray.setToolTip(f"Slider · {mode} · {client_count} connected")

    def notify(self, title: str, message: str) -> None:
        if self._tray is not None:
            self._tray.showMessage(
                title, message, QtWidgets.QSystemTrayIcon.MessageIcon.Information, 2500
            )

    def hide(self) -> None:
        if self._tray is not None:
            self._tray.hide()
