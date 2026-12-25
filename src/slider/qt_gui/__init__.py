"""PySide6 (Qt 6) Desktop Control GUI package for Slider."""

from __future__ import annotations

from dataclasses import dataclass
import importlib.metadata
import importlib.util
import os
import sys
from typing import Any

__all__ = [
    "QtCapability",
    "_load_pyside6",
    "detect_qt_capability",
]


@dataclass(frozen=True, slots=True)
class QtCapability:
    """Runtime availability report for the optional PySide6 Qt 6 GUI."""

    has_display: bool
    has_pyside6: bool
    has_pyqtgraph: bool = False
    has_qtawesome: bool = False
    has_pillow: bool = False
    has_httpx: bool = False
    has_system_tray: bool = False
    qt_version: str = ""
    reason: str = ""

    @property
    def can_launch(self) -> bool:
        return self.has_display and self.has_pyside6

    @property
    def gui_ready(self) -> bool:
        return self.can_launch


def _has_desktop_display(platform: str | None = None, env: dict[str, str] | None = None) -> bool:
    plat = platform or sys.platform
    if plat in ("win32", "darwin"):
        return True
    mapping = env if env is not None else os.environ
    qpa = (mapping.get("QT_QPA_PLATFORM") or "").strip().lower()
    if qpa in ("offscreen", "minimal", "wayland", "xcb"):
        return True
    return bool(mapping.get("DISPLAY") or mapping.get("WAYLAND_DISPLAY"))


def detect_qt_capability(
    *,
    platform: str | None = None,
    env: dict[str, str] | None = None,
) -> QtCapability:
    """Detect whether PySide6 and its optional GUI helpers can run in this environment."""
    has_display = _has_desktop_display(platform=platform, env=env)
    has_pyside6 = importlib.util.find_spec("PySide6") is not None
    has_pyqtgraph = (
        importlib.util.find_spec("pyqtgraph") is not None
        and importlib.util.find_spec("numpy") is not None
    )
    has_qtawesome = importlib.util.find_spec("qtawesome") is not None
    has_pillow = importlib.util.find_spec("PIL") is not None
    has_httpx = importlib.util.find_spec("httpx") is not None
    if not has_display:
        reason = "No graphical desktop display detected (DISPLAY/WAYLAND_DISPLAY unset)."
    elif not has_pyside6:
        reason = "PySide6 is not installed (install with `pip install 'slider[gui]'`)."
    else:
        reason = "Ready"
    qt_version = ""
    if has_pyside6:
        try:
            qt_version = importlib.metadata.version("PySide6")
        except Exception:
            qt_version = "6.x"
    return QtCapability(
        has_display=has_display,
        has_pyside6=has_pyside6,
        has_pyqtgraph=has_pyqtgraph,
        has_qtawesome=has_qtawesome,
        has_pillow=has_pillow,
        has_httpx=has_httpx,
        has_system_tray=has_display and has_pyside6,
        qt_version=qt_version,
        reason=reason,
    )


def _load_pyside6() -> tuple[Any, Any, Any]:
    """Lazily import ``(QtCore, QtGui, QtWidgets)`` from PySide6."""
    from PySide6 import QtCore, QtGui, QtWidgets

    return QtCore, QtGui, QtWidgets
