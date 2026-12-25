"""Qt 6 QSystemTrayIcon controller with dynamic client badge and quick host actions."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PySide6 import QtWidgets

from ..config import MODES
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
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            return

        tray = QtWidgets.QSystemTrayIcon(build_qt_tray_icon(64, client_count=0, is_online=True), window)
        tray.setToolTip("Slider Host Cockpit")
        menu = QtWidgets.QMenu(window)
        menu.addAction("Show / Hide Cockpit", on_toggle_window)
        menu.addSeparator()
        menu.addAction("Copy Remote URL", on_copy_remote)
        menu.addAction("Copy Admin URL", on_copy_admin)

        mode_menu = menu.addMenu("Switch Mode")
        for mode_name in sorted(MODES):
            mode_menu.addAction(mode_name.capitalize(), partial(on_switch_mode, mode_name))

        menu.addSeparator()
        menu.addAction("Panic Clear Overlay", on_panic_clear)
        menu.addSeparator()
        menu.addAction("Stop Server & Quit", on_quit)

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
