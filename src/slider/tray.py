"""Desktop system-tray controller orchestrating pystray, AppIndicator, Tk QR card, and TTY."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import importlib
import importlib.util
import logging
import os
import queue
import sys
import threading
import time
from typing import IO, TYPE_CHECKING, Any
import webbrowser

from ._security import mask_token_in_text
from .tray_appindicator import (
    _find_system_gi_python,
    _has_x11_systray,
    _SystemAppIndicatorTray,
)
from .tray_qr import (
    TkQrWindow,
    build_tray_icon_image,
    compute_qr_canvas_layout,
    copy_text_to_clipboard,
)

if TYPE_CHECKING:
    from .server import SliderHTTPServer

__all__ = [
    "TkQrWindow",
    "TrayCapability",
    "_SystemAppIndicatorTray",
    "_find_system_gi_python",
    "_has_x11_systray",
    "build_tray_icon_image",
    "compute_qr_canvas_layout",
    "copy_text_to_clipboard",
    "detect_tray_capability",
    "handle_tty_command",
    "run_server_with_tray",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TrayCapability:
    """Availability report for optional desktop tray and QR popup dependencies."""

    has_display: bool
    has_pystray: bool
    has_pillow: bool
    has_tkinter: bool

    @property
    def tray_ready(self) -> bool:
        return self.has_display and self.has_pystray and self.has_pillow

    @property
    def window_ready(self) -> bool:
        return self.has_display and self.has_tkinter


def detect_tray_capability() -> TrayCapability:
    """Probe whether GUI display, ``pystray``, ``Pillow``, and ``tkinter`` are available."""
    has_display = sys.platform in ("win32", "darwin") or bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    )
    return TrayCapability(
        has_display=has_display,
        has_pystray=importlib.util.find_spec("pystray") is not None,
        has_pillow=importlib.util.find_spec("PIL") is not None,
        has_tkinter=importlib.util.find_spec("tkinter") is not None,
    )


def _format_server_status(server: SliderHTTPServer, remote_url: str) -> str:
    snap = server.state.get_admin_snapshot()
    ws_count = int(snap.get("ws_clients", 0))
    sse_count = int(snap.get("sse_subscribers", 0))
    online_clients = sum(
        1 for c in snap.get("clients", []) if c.get("online") and c.get("role") != "host"
    )
    return (
        f"Clients: {online_clients} online (WS {ws_count}, SSE {sse_count}) | "
        f"Mode: {snap.get('mode')} | URL: {remote_url}"
    )


def handle_tty_command(
    raw_line: str,
    *,
    server: SliderHTTPServer,
    remote_url: str,
    admin_url: str,
    on_show_qr: Callable[[], None],
    on_open_url: Callable[[str], None],
    on_quit: Callable[[], None],
    out: IO[str] | None = None,
) -> bool:
    """Process a single interactive terminal command line; return False to stop loop."""
    stream = out if out is not None else sys.stdout
    cmd = raw_line.strip().lower()
    if not cmd:
        return True
    if cmd in ("quit", "exit", "q"):
        print("[TRAY] Stopping server...", file=stream, flush=True)
        on_quit()
        return False
    if cmd in ("qr", "show"):
        on_show_qr()
        print("[TRAY] Raised QR window.", file=stream, flush=True)
        return True
    if cmd in ("open", "remote"):
        on_open_url(remote_url)
        print(f"[TRAY] Opened {remote_url}", file=stream, flush=True)
        return True
    if cmd == "admin":
        on_open_url(admin_url)
        print(f"[TRAY] Opened {admin_url}", file=stream, flush=True)
        return True
    if cmd in ("status", "s"):
        print(f"[STATUS] {_format_server_status(server, remote_url)}", file=stream, flush=True)
        return True
    if cmd in ("clear-ink", "panic-clear", "panic"):
        removed = server.state.panic_clear_overlay()
        print(f"[TRAY] Panic-cleared overlay & paints ({removed} removed).", file=stream, flush=True)
        return True
    if cmd in ("help", "h", "?"):
        print(
            "[TRAY] Commands: qr (show QR window), open (open Remote UI), "
            "admin (open Admin Console), clear-ink (panic clear overlay), status, quit",
            file=stream,
            flush=True,
        )
        return True
    print(f"[TRAY] Unknown command {cmd!r}. Type 'help' or 'quit'.", file=stream, flush=True)
    return True


def _start_tty_command_listener(
    *,
    stop_event: threading.Event,
    server: SliderHTTPServer,
    remote_url: str,
    admin_url: str,
    on_show_qr: Callable[[], None],
    on_open_url: Callable[[str], None],
    on_quit: Callable[[], None],
    stdin: IO[str] | None = None,
    out: IO[str] | None = None,
) -> None:
    src = stdin if stdin is not None else sys.stdin
    stream = out if out is not None else sys.stdout
    try:
        if src is None or not src.isatty():
            return
    except (OSError, ValueError):
        return

    print(
        "[TRAY] Terminal control active: type 'qr', 'open', 'admin', 'status', or 'quit' (Ctrl+C also stops).",
        file=stream,
        flush=True,
    )

    def _reader() -> None:
        while not stop_event.is_set():
            try:
                line = src.readline()
            except (OSError, ValueError):
                break
            if line == "":
                break
            keep_going = handle_tty_command(
                line,
                server=server,
                remote_url=remote_url,
                admin_url=admin_url,
                on_show_qr=on_show_qr,
                on_open_url=on_open_url,
                on_quit=on_quit,
                out=stream,
            )
            if not keep_going:
                break

    threading.Thread(target=_reader, name="slider-tty", daemon=True).start()


def _probe_tray_backend(
    cap: TrayCapability,
    *,
    pystray_mod: Any,
    pil_modules: tuple[Any, Any] | None,
) -> tuple[str, Any, Any, str | None, bool]:
    """Select ``('pystray' | 'appindicator' | 'none', ps_mod, icon_img, gi_python, failed)``."""
    if not ((cap.tray_ready or pystray_mod is not None) and (cap.has_pillow or pil_modules is not None)):
        return "none", None, None, None, False
    try:
        ps_mod = pystray_mod if pystray_mod is not None else importlib.import_module("pystray")
        img_mod, draw_mod = pil_modules if pil_modules is not None else (None, None)
        icon_img = build_tray_icon_image(64, image_mod=img_mod, draw_mod=draw_mod)

        icon_cls_mod = getattr(ps_mod.Icon, "__module__", "")
        need_x11_check = pystray_mod is None and icon_cls_mod == "pystray._xorg"
        if need_x11_check and not _has_x11_systray():
            gi_python = _find_system_gi_python()
            return (
                ("appindicator" if gi_python is not None else "none"),
                ps_mod,
                icon_img,
                gi_python,
                False,
            )
        return "pystray", ps_mod, icon_img, None, False
    except Exception as exc:
        logger.warning("Could not start system tray icon (%s)", exc)
        return "none", None, None, None, True


def _start_pystray_icon(
    ps_mod: Any,
    icon_img: Any,
    *,
    mode: str,
    has_qr: bool,
    status_line: Callable[[], str],
    on_action: Callable[[str], None],
) -> Any:
    """Create and launch a pystray ``Icon`` safely across Linux/Windows/macOS."""
    menu_items = [
        ps_mod.MenuItem(lambda _item: status_line(), None, enabled=False),
        ps_mod.Menu.SEPARATOR,
    ]
    if has_qr:
        menu_items.append(
            ps_mod.MenuItem("Show QR Code", lambda _i, _m: on_action("show"), default=True)
        )
    menu_items.extend(
        [
            ps_mod.MenuItem("Open Admin Console", lambda _i, _m: on_action("admin")),
            ps_mod.MenuItem("Open Remote UI", lambda _i, _m: on_action("remote")),
            ps_mod.MenuItem("Copy Remote URL", lambda _i, _m: on_action("copy")),
            ps_mod.MenuItem("Panic Clear Overlay", lambda _i, _m: on_action("panic_clear")),
            ps_mod.Menu.SEPARATOR,
            ps_mod.MenuItem("Quit Server", lambda _i, _m: on_action("quit")),
        ]
    )
    tray_icon = ps_mod.Icon(
        "slider",
        icon_img,
        f"Slider ({mode})",
        menu=ps_mod.Menu(*menu_items),
    )
    run_fn = getattr(tray_icon, "run", None)
    if callable(run_fn) and sys.platform != "darwin":
        threading.Thread(target=run_fn, name="slider-tray", daemon=True).start()
    else:
        tray_icon.run_detached()
    return tray_icon


def _start_tray_frontend(
    *,
    tray_mode: str,
    tray_probe_failed: bool,
    cap: TrayCapability,
    pystray_mod: Any,
    ps_mod: Any,
    icon_img: Any,
    gi_python: str | None,
    mode: str,
    qr_window: TkQrWindow | None,
    status_line: Callable[[], str],
    on_action: Callable[[str], None],
    stream: IO[str],
) -> tuple[Any, _SystemAppIndicatorTray | None]:
    """Start whichever tray frontend was probed and emit user-facing status."""
    if tray_mode == "appindicator" and gi_python is not None:
        try:
            bridge = _SystemAppIndicatorTray(
                python_bin=gi_python,
                icon_img=icon_img,
                title=f"Slider ({mode})",
                has_qr=qr_window is not None,
                init_status=status_line(),
                on_action=on_action,
            )
            print("[TRAY] System tray icon active (AppIndicator).", file=stream, flush=True)
            return None, bridge
        except Exception as exc:
            logger.warning("Could not start system tray icon (%s)", exc)
            if qr_window is not None:
                qr_window.set_hide_on_close(False)
            return None, None

    if tray_mode == "pystray" and ps_mod is not None:
        try:
            icon = _start_pystray_icon(
                ps_mod,
                icon_img,
                mode=mode,
                has_qr=qr_window is not None,
                status_line=status_line,
                on_action=on_action,
            )
            print("[TRAY] System tray icon active.", file=stream, flush=True)
            return icon, None
        except Exception as exc:
            logger.warning("Could not start system tray icon (%s)", exc)
            if qr_window is not None:
                qr_window.set_hide_on_close(False)
            return None, None

    if not tray_probe_failed:
        if cap.tray_ready or pystray_mod is not None:
            msg = "[TRAY] No X11 systray manager or AppIndicator3 detected; showing QR window only."
        else:
            msg = '[TRAY] Showing QR window only. Install "slider[tray]" (pystray + pillow) for system-tray support.'
        print(msg, file=stream, flush=True)
    return None, None


def _create_qr_window(
    cap: TrayCapability,
    *,
    remote_url: str,
    admin_url: str,
    mode: str,
    lock_ip: bool,
    status_line: Callable[[], str],
    on_open_url: Callable[[str], None],
    on_quit: Callable[[], None],
    hide_on_close: bool,
    tk_mod: Any,
) -> TkQrWindow | None:
    if not (cap.window_ready or tk_mod is not None):
        return None
    try:
        return TkQrWindow(
            remote_url=remote_url,
            admin_url=admin_url,
            mode=mode,
            lock_ip=lock_ip,
            get_status_text=status_line,
            on_open_url=on_open_url,
            on_quit=on_quit,
            hide_on_close=hide_on_close,
            tk_mod=tk_mod,
        )
    except Exception as exc:
        logger.warning("Could not initialize Tk QR window (%s)", exc)
        return None


def _drain_tray_ui_queue(
    ui_queue: queue.SimpleQueue[str],
    stop_event: threading.Event,
    qr_window: TkQrWindow | None,
) -> None:
    while not ui_queue.empty():
        action = ui_queue.get_nowait()
        if action == "quit":
            stop_event.set()
            return
        if qr_window is None:
            continue
        if action == "show":
            qr_window.show()
        elif action == "copy":
            qr_window.copy_url()


def _refresh_tray_status(
    *,
    qr_window: TkQrWindow | None,
    appindicator_bridge: _SystemAppIndicatorTray | None,
    tray_icon: Any,
    cur_status: str,
    last_status: str,
) -> str:
    if qr_window is not None:
        qr_window.refresh_status()
    if cur_status == last_status:
        return last_status
    if appindicator_bridge is not None:
        appindicator_bridge.set_status(cur_status)
    elif tray_icon is not None:
        with contextlib.suppress(Exception):
            tray_icon.update_menu()
    return cur_status


def _cleanup_tray_resources(
    *,
    stop_event: threading.Event,
    server: SliderHTTPServer,
    server_thread: threading.Thread,
    appindicator_bridge: _SystemAppIndicatorTray | None,
    tray_icon: Any,
    qr_window: TkQrWindow | None,
) -> None:
    stop_event.set()
    with contextlib.suppress(Exception):
        server.shutdown()
    server_thread.join(timeout=2.0)
    if appindicator_bridge is not None:
        appindicator_bridge.stop()
    if tray_icon is not None:
        with contextlib.suppress(Exception):
            tray_icon.stop()
    if qr_window is not None:
        qr_window.destroy()


def _run_terminal_fallback_loop(
    server: SliderHTTPServer,
    *,
    main_loop: Callable[[threading.Event, Callable[[], None], Callable[[], None]], Any] | None,
    stop_event: threading.Event,
    request_quit: Callable[[], None],
) -> None:
    if main_loop is None:
        server.serve_forever()
        return
    srv_thread = threading.Thread(target=server.serve_forever, name="slider-http", daemon=True)
    srv_thread.start()
    try:
        main_loop(stop_event, lambda: None, request_quit)
    finally:
        request_quit()
        srv_thread.join(timeout=2.0)


def _dispatch_tray_cmd(
    cmd: str,
    *,
    ui_queue: queue.SimpleQueue[str],
    qr_window: TkQrWindow | None,
    remote_url: str,
    admin_url: str,
    open_url: Callable[[str], None],
    request_quit: Callable[[], None],
    on_panic_clear: Callable[[], Any] | None = None,
) -> None:
    if cmd == "show":
        ui_queue.put("show")
    elif cmd == "admin":
        open_url(admin_url)
    elif cmd == "remote":
        open_url(remote_url)
    elif cmd == "copy":
        ui_queue.put("copy") if qr_window is not None else copy_text_to_clipboard(remote_url)
    elif cmd == "panic_clear":
        if on_panic_clear is not None:
            on_panic_clear()
    elif cmd == "quit":
        request_quit()


def run_server_with_tray(
    server: SliderHTTPServer,
    *,
    remote_url: str,
    capability: TrayCapability | None = None,
    pystray_mod: Any = None,
    pil_modules: tuple[Any, Any] | None = None,
    tk_mod: Any = None,
    browser_opener: Callable[[str], Any] = webbrowser.open,
    main_loop: Callable[[threading.Event, Callable[[], None], Callable[[], None]], Any] | None = None,
    stdin: IO[str] | None = None,
    out: IO[str] | None = None,
) -> None:
    """Serve HTTP/WS on a worker thread while running desktop tray, Tk QR popup, and TUI/TTY control."""
    cap = capability or detect_tray_capability()
    stream = out if out is not None else sys.stdout
    admin_url = f"{remote_url.rstrip('/')}/admin"
    stop_event = threading.Event()
    ui_queue: queue.SimpleQueue[str] = queue.SimpleQueue()

    def request_quit() -> None:
        if not stop_event.is_set():
            stop_event.set()
            ui_queue.put("quit")
            threading.Thread(target=server.shutdown, name="slider-shutdown", daemon=True).start()

    server.state.on_shutdown_requested = request_quit

    if not cap.has_display:
        print(
            "[TRAY] No desktop display session detected (DISPLAY/WAYLAND_DISPLAY unset); "
            "continuing in headless terminal mode.",
            file=stream,
            flush=True,
        )
        _run_terminal_fallback_loop(
            server, main_loop=main_loop, stop_event=stop_event, request_quit=request_quit
        )
        return

    if not cap.tray_ready and not cap.window_ready:
        print(
            '[TRAY] Optional tray packages are not installed. Install with: pip install "slider[tray]"',
            file=stream,
            flush=True,
        )
        print("[TRAY] Continuing in terminal mode.", file=stream, flush=True)
        _run_terminal_fallback_loop(
            server, main_loop=main_loop, stop_event=stop_event, request_quit=request_quit
        )
        return

    def open_url(target_url: str) -> None:
        try:
            browser_opener(target_url)
        except Exception as exc:
            safe_url = mask_token_in_text(target_url, server.state.config.token)
            logger.warning("Could not open browser for %s: %s", safe_url, exc)

    def status_line() -> str:
        snap = server.state.get_admin_snapshot()
        online = sum(1 for c in snap.get("clients", []) if c.get("online") and c.get("role") != "host")
        ws = int(snap.get("ws_clients", 0))
        return f"Connected devices: {online} active  •  WebSocket: {ws}"

    tray_mode, ps_mod, icon_img, gi_python, tray_probe_failed = _probe_tray_backend(
        cap, pystray_mod=pystray_mod, pil_modules=pil_modules
    )
    qr_window = _create_qr_window(
        cap,
        remote_url=remote_url,
        admin_url=admin_url,
        mode=server.state.config.mode,
        lock_ip=server.state.config.lock_ip,
        status_line=status_line,
        on_open_url=open_url,
        on_quit=request_quit,
        hide_on_close=tray_mode != "none",
        tk_mod=tk_mod,
    )

    tray_icon, appindicator_bridge = _start_tray_frontend(
        tray_mode=tray_mode,
        tray_probe_failed=tray_probe_failed,
        cap=cap,
        pystray_mod=pystray_mod,
        ps_mod=ps_mod,
        icon_img=icon_img,
        gi_python=gi_python,
        mode=server.state.config.mode,
        qr_window=qr_window,
        status_line=status_line,
        on_action=lambda cmd: _dispatch_tray_cmd(
            cmd,
            ui_queue=ui_queue,
            qr_window=qr_window,
            remote_url=remote_url,
            admin_url=admin_url,
            open_url=open_url,
            request_quit=request_quit,
            on_panic_clear=lambda: server.state.panic_clear_overlay(),
        ),
        stream=stream,
    )

    if tray_icon is None and appindicator_bridge is None and qr_window is None:
        if main_loop is None:
            from .gui_qt import detect_qt_capability, run_server_with_qt_gui

            if detect_qt_capability().gui_ready and run_server_with_qt_gui(
                server, remote_url=remote_url, start_minimized=True
            ):
                return
        print(
            "[TRAY] Desktop tray/window unavailable; continuing in terminal mode.",
            file=stream,
            flush=True,
        )
        _run_terminal_fallback_loop(
            server, main_loop=main_loop, stop_event=stop_event, request_quit=request_quit
        )
        return

    server_thread = threading.Thread(target=server.serve_forever, name="slider-http", daemon=True)
    server_thread.start()

    if main_loop is None:
        _start_tty_command_listener(
            stop_event=stop_event,
            server=server,
            remote_url=remote_url,
            admin_url=admin_url,
            on_show_qr=lambda: ui_queue.put("show"),
            on_open_url=open_url,
            on_quit=request_quit,
            stdin=stdin,
            out=stream,
        )

    last_refresh_at = time.monotonic()
    last_tray_status = status_line()

    def _tick_tray() -> None:
        nonlocal last_refresh_at, last_tray_status
        _drain_tray_ui_queue(ui_queue, stop_event, qr_window)
        if qr_window is not None:
            qr_window.pump_once()
        now = time.monotonic()
        if now - last_refresh_at >= 1.0:
            last_refresh_at = now
            last_tray_status = _refresh_tray_status(
                qr_window=qr_window,
                appindicator_bridge=appindicator_bridge,
                tray_icon=tray_icon,
                cur_status=status_line(),
                last_status=last_tray_status,
            )

    try:
        if main_loop is not None:
            main_loop(stop_event, _tick_tray, request_quit)
        else:
            while not stop_event.is_set() and server_thread.is_alive():
                _tick_tray()
                stop_event.wait(0.08)
    except KeyboardInterrupt:
        stop_event.set()
        raise
    finally:
        _cleanup_tray_resources(
            stop_event=stop_event,
            server=server,
            server_thread=server_thread,
            appindicator_bridge=appindicator_bridge,
            tray_icon=tray_icon,
            qr_window=qr_window,
        )
