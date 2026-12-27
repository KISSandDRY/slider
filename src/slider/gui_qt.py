"""PySide6 (Qt 6) Desktop Control GUI facade for Slider.

Keeps core CLI startup lightweight via lazy PySide6 imports while re-exporting all
public GUI entry points and helpers implemented cleanly under ``slider.qt_gui``.
"""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import logging
import signal
import sys
import threading
from typing import Any

from .qt_gui import QtCapability, _load_pyside6, detect_qt_capability
from .qt_gui.bridge import (
    DaemonBackend,
    InProcessBackend,
    build_config_from_gui_options,
    build_gui_health_badges,
    build_sanitized_debug_summary,
)
from .qt_gui.icons import build_qt_tray_icon, render_qr_matrix_to_pixmap

logger = logging.getLogger(__name__)

__all__ = [
    "QtCapability",
    "_load_pyside6",
    "build_config_from_gui_options",
    "build_gui_health_badges",
    "build_qt_tray_icon",
    "build_sanitized_debug_summary",
    "detect_qt_capability",
    "render_qr_matrix_to_pixmap",
    "run_attached_qt_gui",
    "run_qt_guided_setup",
    "run_server_with_qt_gui",
]


_QT_MSG_HANDLER_INSTALLED = False


def _install_qt_wayland_log_filter(qt_core: Any) -> None:
    """Silence QtWayland's benign popup mouse-grab warning while forwarding all real Qt logs."""
    global _QT_MSG_HANDLER_INSTALLED
    if _QT_MSG_HANDLER_INSTALLED or not hasattr(qt_core, "qInstallMessageHandler"):
        return
    _QT_MSG_HANDLER_INSTALLED = True

    def _handler(msg_type: Any, _context: Any, message: str) -> None:
        text = str(message or "")
        if "supports grabbing the mouse only for popup windows" in text:
            return
        if "does not support setting window opacity" in text:
            return
        try:
            sys.stderr.write(text + "\n")
            sys.stderr.flush()
        except OSError:
            pass

    with contextlib.suppress(Exception):
        qt_core.qInstallMessageHandler(_handler)


def _exec_qt_with_clean_signals(
    app: Any,
    *,
    qt_core: Any,
    on_interrupt: Callable[[], None],
) -> None:
    """Run ``app.exec()`` with a clean SIGINT/SIGTERM bridge avoiding PySide6 KeyboardInterrupt spam."""
    is_main_thread = threading.current_thread() is threading.main_thread()
    triggered = False
    prev_sigint: Any = None
    prev_sigterm: Any = None
    pulse_timer: Any = None

    def _trigger_shutdown() -> None:
        nonlocal triggered
        if triggered:
            return
        triggered = True
        with contextlib.suppress(Exception):
            on_interrupt()
        with contextlib.suppress(Exception):
            app.quit()

    def _sig_handler(_signum: int, _frame: Any) -> None:
        with contextlib.suppress(Exception):
            qt_core.QTimer.singleShot(0, _trigger_shutdown)

    if is_main_thread:
        with contextlib.suppress(ValueError, OSError):
            prev_sigint = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, _sig_handler)
        if sys.platform != "win32" and hasattr(signal, "SIGTERM"):
            with contextlib.suppress(ValueError, OSError):
                prev_sigterm = signal.getsignal(signal.SIGTERM)
                signal.signal(signal.SIGTERM, _sig_handler)
        # Keep Python's signal checker responsive while C++ QApplication.exec() is idle
        with contextlib.suppress(Exception):
            pulse_timer = qt_core.QTimer()
            pulse_timer.setInterval(150)
            pulse_timer.timeout.connect(lambda: None)
            pulse_timer.start()

    try:
        app.exec()
    finally:
        if pulse_timer is not None:
            with contextlib.suppress(Exception):
                pulse_timer.stop()
        if is_main_thread:
            if prev_sigint is not None:
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(signal.SIGINT, prev_sigint)
            if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
                with contextlib.suppress(ValueError, OSError):
                    signal.signal(signal.SIGTERM, prev_sigterm)


def run_attached_qt_gui(session: Any, *, start_minimized: bool = False) -> bool:
    """Attach Slider's Qt 6 Desktop Cockpit to an already-running local Slider server."""
    try:
        loaded = _load_pyside6()
        if not loaded:
            logger.info("PySide6 Qt GUI unavailable (PySide6 not installed).")
            return False
        qt_core, _qt_gui, qt_widgets = loaded
    except Exception as exc:
        logger.warning("Could not import PySide6: %s", exc)
        return False

    try:
        from PySide6 import QtWidgets as _real_qtw

        is_real_module = qt_widgets is _real_qtw
    except Exception:
        is_real_module = False

    if is_real_module:
        _install_qt_wayland_log_filter(qt_core)
        cap = detect_qt_capability()
        if not cap.can_launch:
            logger.info("PySide6 Qt GUI unavailable: %s", cap.reason)
            return False

    app = qt_widgets.QApplication.instance()
    if app is None:
        app = qt_widgets.QApplication(["slider"])
    app.setQuitOnLastWindowClosed(True)

    try:
        from PySide6 import QtWidgets as _real_qtw2

        is_real_qt = isinstance(app, _real_qtw2.QApplication)
    except Exception:
        is_real_qt = False

    if is_real_qt:
        from .qt_gui.window import SliderMainWindow

        backend = DaemonBackend(session)
        window = SliderMainWindow(backend, app=app, owned_server=False)
        if not start_minimized or not window._tray.available:
            window.show()
        _exec_qt_with_clean_signals(
            app,
            qt_core=qt_core,
            on_interrupt=window.detach_and_close,
        )
    else:
        window = qt_widgets.QMainWindow()
        if not start_minimized:
            window.show()
        _exec_qt_with_clean_signals(app, qt_core=qt_core, on_interrupt=window.close)
    return True


def run_qt_guided_setup(defaults: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Backward-compatible helper returning validated defaults without blocking startup.

    Slider's reworked Qt 6 Cockpit opens directly into the Home (Session & QR) view
    with live in-cockpit Configuration Studio instead of a modal pre-flight wizard.
    """
    opts = dict(defaults or {})
    if not detect_qt_capability().can_launch:
        return None
    return opts


def run_server_with_qt_gui(
    server: Any,
    *,
    remote_url: str,
    start_minimized: bool = False,
    start_in_standby: bool = False,
    hot_reload_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    standby_fns: tuple[Callable[[], dict[str, Any]], Callable[[], dict[str, Any]], Callable[[], bool]]
    | None = None,
) -> bool:
    """Start the HTTP server thread and launch Slider's PySide6 (Qt 6) Desktop Cockpit."""
    try:
        loaded = _load_pyside6()
        if not loaded:
            logger.info("PySide6 Qt GUI unavailable (PySide6 not installed).")
            return False
        qt_core, _qt_gui, qt_widgets = loaded
    except Exception as exc:
        logger.warning("Could not import PySide6: %s", exc)
        return False

    try:
        from PySide6 import QtWidgets as _real_qtw

        is_real_module = qt_widgets is _real_qtw
    except Exception:
        is_real_module = False

    if is_real_module:
        _install_qt_wayland_log_filter(qt_core)
        cap = detect_qt_capability()
        if not cap.can_launch:
            logger.info("PySide6 Qt GUI unavailable: %s", cap.reason)
            return False

    app = qt_widgets.QApplication.instance()
    if app is None:
        app = qt_widgets.QApplication(["slider"])
    app.setQuitOnLastWindowClosed(False)

    server_thread: threading.Thread | None = None
    if not start_in_standby:
        server_thread = threading.Thread(
            target=server.serve_forever, name="slider-http-gui", daemon=True
        )
        server_thread.start()

    try:
        from PySide6 import QtWidgets as _real_qtw2

        is_real_qt = isinstance(app, _real_qtw2.QApplication)
    except Exception:
        is_real_qt = False

    try:
        if is_real_qt:
            from .qt_gui.window import SliderMainWindow

            backend = InProcessBackend(
                server,
                remote_url=remote_url,
                hot_reload_fn=hot_reload_fn,
                standby_fns=standby_fns,
            )
            window = SliderMainWindow(backend, app=app)
            if not start_minimized or not window._tray.available:
                window.show()
            _exec_qt_with_clean_signals(
                app,
                qt_core=qt_core,
                on_interrupt=window.shutdown_from_signal,
            )
        else:
            window = qt_widgets.QMainWindow()
            if not start_minimized:
                window.show()
            _exec_qt_with_clean_signals(app, qt_core=qt_core, on_interrupt=window.close)
    finally:
        server.state.request_shutdown()
        if server_thread is not None:
            with contextlib.suppress(Exception):
                server.shutdown()
            server_thread.join(timeout=2.5)
    return True
