"""Shared fast offscreen PySide6 test utilities with guaranteed timer/window cleanup."""

from __future__ import annotations

import contextlib
import os
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from slider.window_info import WindowInfo


def stub_fast_window_inspector(state: Any) -> None:
    """Replace OS window-manager subprocess polling with an instant in-memory WindowInfo stub."""
    demo_win = WindowInfo(
        app_id="test-presenter",
        title="Demo Deck — Slide 1 of 5",
        parsed_slide=1,
        parsed_total=5,
        is_fullscreen=True,
        source="stub",
    )
    if hasattr(state, "window_inspector"):
        state.window_inspector.get_active_window = lambda *args, **kwargs: demo_win


def close_qt_window(win: Any, app: Any = None) -> None:
    """Cleanly stop all timers/subscriptions and destroy a SliderMainWindow without leaking zombies."""
    if win is None:
        return
    with contextlib.suppress(RuntimeError, AttributeError):
        win._force_quit = True
    with contextlib.suppress(RuntimeError, AttributeError):
        if hasattr(win, "_stop_window_timers"):
            win._stop_window_timers()
        else:
            win._poll_timer.stop()
    with contextlib.suppress(RuntimeError, AttributeError):
        win._unsubscribe_event_bus()
    with contextlib.suppress(RuntimeError, AttributeError):
        win._tray.hide()
    with contextlib.suppress(RuntimeError):
        win.close()
    if app is not None:
        with contextlib.suppress(RuntimeError):
            app.processEvents()
