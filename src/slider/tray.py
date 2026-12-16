"""Optional desktop system-tray indicator (pystray + Pillow) and stdlib Tk QR control window."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import importlib
import importlib.util
import logging
import os
from pathlib import Path
import queue
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import IO, TYPE_CHECKING, Any
import webbrowser

from . import format_version
from ._security import mask_token_in_text
from .backends.base import copy_text_to_clipboard as _os_copy_to_clipboard
from .qr import encode_qr_matrix

if TYPE_CHECKING:
    from .server import SliderHTTPServer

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


def _has_x11_systray() -> bool:
    """Return True if an X11 ``_NET_SYSTEM_TRAY_S<screen>`` manager owns the tray selection."""
    try:
        xlib_x = importlib.import_module("Xlib.X")
        xlib_display = importlib.import_module("Xlib.display")
        disp = xlib_display.Display()
    except Exception:
        return False
    try:
        screen = disp.get_default_screen()
        atom = disp.intern_atom(f"_NET_SYSTEM_TRAY_S{screen}")
        owner = disp.get_selection_owner(atom)
        return bool(owner != xlib_x.NONE)
    except Exception:
        return False
    finally:
        with contextlib.suppress(Exception):
            disp.close()


_SYSTEM_APPINDICATOR_SCRIPT = """
import signal, sys
signal.signal(signal.SIGINT, signal.SIG_IGN)
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk
AppIndicator = None
for ns in ("AyatanaAppIndicator3", "AppIndicator3"):
    try:
        gi.require_version(ns, "0.1")
        AppIndicator = __import__("gi.repository." + ns, fromlist=[ns])
        break
    except ValueError:
        continue
if AppIndicator is None:
    sys.exit(2)

icon_path, title, has_qr, init_status = sys.argv[1:5]
ind = AppIndicator.Indicator.new(
    "slider",
    "",
    AppIndicator.IndicatorCategory.APPLICATION_STATUS,
)
ind.set_icon_full(icon_path, title)
ind.set_title(title)
ind.set_status(AppIndicator.IndicatorStatus.ACTIVE)

def emit(cmd):
    sys.stdout.write(cmd + "\\n")
    sys.stdout.flush()

menu = Gtk.Menu()
status_item = Gtk.MenuItem.new_with_label(init_status)
status_item.set_sensitive(False)
menu.append(status_item)
menu.append(Gtk.SeparatorMenuItem())
if has_qr == "1":
    qr_item = Gtk.MenuItem.new_with_label("Show QR Code")
    qr_item.connect("activate", lambda *_: emit("show"))
    menu.append(qr_item)
for label, act in (
    ("Open Admin Console", "admin"),
    ("Open Remote UI", "remote"),
    ("Copy Remote URL", "copy"),
):
    mi = Gtk.MenuItem.new_with_label(label)
    mi.connect("activate", lambda *_a, a=act: emit(a))
    menu.append(mi)
menu.append(Gtk.SeparatorMenuItem())
quit_item = Gtk.MenuItem.new_with_label("Quit Server")
quit_item.connect("activate", lambda *_: emit("quit"))
menu.append(quit_item)
menu.show_all()
ind.set_menu(menu)

buf = ""
def on_stdin(fd, cond):
    global buf
    try:
        import os
        chunk = os.read(fd, 1024).decode("utf-8", errors="ignore")
    except OSError:
        chunk = ""
    if not chunk:
        Gtk.main_quit()
        return False
    buf += chunk
    while "\\n" in buf:
        line, buf = buf.split("\\n", 1)
        if line == "quit":
            Gtk.main_quit()
            return False
        if line.startswith("status:"):
            status_item.set_label(line[7:])
    return True

GLib.io_add_watch(sys.stdin.fileno(), GLib.IO_IN | GLib.IO_HUP, on_stdin)
sys.stdout.write("ready\\n")
sys.stdout.flush()
Gtk.main()
"""


def _find_system_gi_python() -> str | None:
    """Return a Linux system Python path with ``gi`` + ``AppIndicator3``/``AyatanaAppIndicator3``."""
    if not sys.platform.startswith("linux") or sys.prefix == sys.base_prefix:
        return None
    cur_exe = str(sys.executable or "")
    candidates: list[str] = []
    for raw in ("/usr/bin/python3", shutil.which("python3") or ""):
        if not raw or raw in candidates or raw == cur_exe:
            continue
        if Path(raw).is_file():
            candidates.append(raw)

    probe_script = (
        "import gi; gi.require_version('Gtk', '3.0'); "
        "from gi.repository import Gtk\n"
        "for ns in ('AyatanaAppIndicator3', 'AppIndicator3'):\n"
        "    try:\n        gi.require_version(ns, '0.1')\n"
        "        __import__('gi.repository.' + ns)\n        raise SystemExit(0)\n"
        "    except ValueError:\n        pass\nraise SystemExit(1)"
    )
    for py_bin in candidates:
        try:
            res = subprocess.run(
                [py_bin, "-c", probe_script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
            )
            if res.returncode == 0:
                return py_bin
        except (OSError, subprocess.SubprocessError):
            continue
    return None


class _SystemAppIndicatorTray:
    """Bridge StatusNotifierItem/AppIndicator tray via system Python when venv lacks PyGObject."""

    def __init__(
        self,
        *,
        python_bin: str,
        icon_img: Any,
        title: str,
        has_qr: bool,
        init_status: str,
        on_action: Callable[[str], None],
    ) -> None:
        self._stopped = False
        self._write_lock = threading.Lock()
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="slider-tray-")
        icon_path = Path(self._tmp_dir.name) / "slider.png"
        icon_img.save(icon_path, "PNG")

        self._proc = subprocess.Popen(
            [
                python_bin,
                "-c",
                _SYSTEM_APPINDICATOR_SCRIPT,
                str(icon_path),
                title,
                "1" if has_qr else "0",
                init_status,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        ready_line = ""
        if self._proc.stdout is not None:
            can_read = True
            try:
                ready_fds, _, _ = select.select([self._proc.stdout], [], [], 5.0)
                can_read = bool(ready_fds)
            except (OSError, ValueError, TypeError):
                can_read = True
            if can_read:
                ready_line = self._proc.stdout.readline().strip()
        if ready_line != "ready" or self._proc.poll() is not None:
            err = ""
            if self._proc.stderr is not None:
                with contextlib.suppress(OSError):
                    err = self._proc.stderr.read(200).strip()
            self.stop()
            raise RuntimeError(err or "AppIndicator bridge failed to start")

        def _pump_stdout() -> None:
            if self._proc.stdout is None:
                return
            try:
                for raw in self._proc.stdout:
                    cmd = raw.strip()
                    if cmd:
                        on_action(cmd)
            except (OSError, ValueError):
                pass

        def _drain_stderr() -> None:
            if self._proc.stderr is None:
                return
            try:
                while self._proc.stderr.read(4096):
                    pass
            except (OSError, ValueError):
                pass

        threading.Thread(
            target=_pump_stdout,
            name="slider-appindicator-events",
            daemon=True,
        ).start()
        threading.Thread(
            target=_drain_stderr,
            name="slider-appindicator-stderr",
            daemon=True,
        ).start()

    def set_status(self, text: str) -> None:
        if self._stopped or self._proc.poll() is not None or self._proc.stdin is None:
            return
        safe = text.replace("\n", " ").replace("\r", " ")
        with self._write_lock, contextlib.suppress(OSError, ValueError):
            self._proc.stdin.write(f"status:{safe}\n")
            self._proc.stdin.flush()

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        with self._write_lock:
            if self._proc.stdin is not None:
                with contextlib.suppress(OSError, ValueError):
                    self._proc.stdin.write("quit\n")
                    self._proc.stdin.flush()
                    self._proc.stdin.close()
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            self._proc.wait(timeout=1.5)
        if self._proc.poll() is None:
            with contextlib.suppress(OSError):
                self._proc.terminate()
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                self._proc.wait(timeout=1.0)
        if self._proc.poll() is None:
            with contextlib.suppress(OSError):
                self._proc.kill()
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                self._proc.wait(timeout=1.0)
        for pipe in (self._proc.stdout, self._proc.stderr):
            if pipe is not None:
                with contextlib.suppress(OSError, ValueError):
                    pipe.close()
        self._tmp_dir.cleanup()


def compute_qr_canvas_layout(
    module_count: int,
    *,
    target_px: int = 240,
    border_modules: int = 2,
) -> tuple[int, int, int]:
    """Compute ``(cell_px, canvas_px, border_px)`` for integer-snapped crisp QR rendering."""
    if module_count <= 0:
        raise ValueError("module_count must be positive")
    total_modules = module_count + 2 * border_modules
    cell_px = max(2, target_px // total_modules)
    canvas_px = total_modules * cell_px
    border_px = border_modules * cell_px
    return cell_px, canvas_px, border_px


def build_tray_icon_image(size: int = 64, *, image_mod: Any = None, draw_mod: Any = None) -> Any:
    """Render a crisp split-pane tray icon matching ``web/favicon.svg`` using Pillow."""
    if image_mod is None or draw_mod is None:
        image_mod = importlib.import_module("PIL.Image")
        draw_mod = importlib.import_module("PIL.ImageDraw")

    img = image_mod.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = draw_mod.Draw(img)

    # Outer dark badge (#0f1115)
    pad = max(1, size // 32)
    radius = max(4, (size * 14) // 64)
    draw.rounded_rectangle(
        [pad, pad, size - pad - 1, size - pad - 1],
        radius=radius,
        fill=(15, 17, 21, 255),
    )

    def _sx(v: int) -> int:
        return round((v * size) / 64)

    pane_radius = max(2, _sx(7))
    # Left Prev pane (#1565c0) + chevron
    draw.rounded_rectangle(
        [_sx(6), _sx(10), _sx(30), _sx(54)],
        radius=pane_radius,
        fill=(21, 101, 192, 255),
    )
    draw.polygon(
        [(_sx(22), _sx(24)), (_sx(12), _sx(32)), (_sx(22), _sx(40))],
        fill=(255, 255, 255, 255),
    )

    # Right Next pane (#2e7d32) + chevron
    draw.rounded_rectangle(
        [_sx(34), _sx(10), _sx(58), _sx(54)],
        radius=pane_radius,
        fill=(46, 125, 50, 255),
    )
    draw.polygon(
        [(_sx(42), _sx(24)), (_sx(52), _sx(32)), (_sx(42), _sx(40))],
        fill=(255, 255, 255, 255),
    )
    return img


def copy_text_to_clipboard(text: str, *, tk_root: Any = None) -> bool:
    """Copy *text* to the system clipboard via Tk or OS helpers without invoking a shell."""
    if tk_root is not None:
        try:
            tk_root.clipboard_clear()
            tk_root.clipboard_append(text)
            tk_root.update_idletasks()
            return True
        except Exception:
            pass
    return _os_copy_to_clipboard(text)


class TkQrWindow:
    """Stdlib Tkinter control card displaying the live QR code, URLs, and server actions."""

    def __init__(
        self,
        *,
        remote_url: str,
        admin_url: str,
        mode: str,
        lock_ip: bool,
        get_status_text: Callable[[], str],
        on_open_url: Callable[[str], None],
        on_quit: Callable[[], None],
        hide_on_close: bool = True,
        tk_mod: Any = None,
    ) -> None:
        if tk_mod is None:
            import tkinter as tk

            tk_mod = tk

        self._tk = tk_mod
        self.remote_url = remote_url
        self.admin_url = admin_url
        self._get_status_text = get_status_text
        self._on_open_url = on_open_url
        self._on_quit = on_quit
        self._hide_on_close = hide_on_close
        self._visible = True
        self._closed = False

        bg = "#0f1115"
        surface = "#181c23"
        surface2 = "#222834"
        fg = "#f3f5f8"
        muted = "#98a2b3"
        accent = "#1d4ed8"

        self.root = tk_mod.Tk()
        self.root.title(f"Slider v{format_version()}")
        self.root.configure(bg=bg)
        self.root.resizable(False, False)

        container = tk_mod.Frame(self.root, bg=bg, padx=16, pady=14)
        container.pack(fill="both", expand=True)

        header = tk_mod.Label(
            container,
            text=f"Slider v{format_version()}  •  {mode}",
            bg=bg,
            fg=fg,
            font=("TkDefaultFont", 12, "bold"),
        )
        header.pack(anchor="w")

        sec_text = "IP Lock: ON (first connected phone)" if lock_ip else "Multi-device (--no-ip-lock)"
        tk_mod.Label(
            container,
            text=sec_text,
            bg=bg,
            fg=muted,
            font=("TkDefaultFont", 9),
        ).pack(anchor="w", pady=(2, 10))

        matrix = encode_qr_matrix(remote_url)
        cell_px, canvas_px, border_px = compute_qr_canvas_layout(len(matrix), target_px=236)
        qr_frame = tk_mod.Frame(container, bg="#ffffff", padx=4, pady=4, bd=0)
        qr_frame.pack()

        canvas = tk_mod.Canvas(
            qr_frame,
            width=canvas_px,
            height=canvas_px,
            bg="#ffffff",
            highlightthickness=0,
        )
        canvas.pack()
        for r_idx, row in enumerate(matrix):
            y0 = border_px + r_idx * cell_px
            y1 = y0 + cell_px
            c_idx = 0
            n_cols = len(row)
            while c_idx < n_cols:
                if row[c_idx]:
                    start = c_idx
                    while c_idx < n_cols and row[c_idx]:
                        c_idx += 1
                    x0 = border_px + start * cell_px
                    x1 = border_px + c_idx * cell_px
                    canvas.create_rectangle(x0, y0, x1, y1, fill="#0f1115", outline="")
                else:
                    c_idx += 1

        info = tk_mod.Frame(container, bg=surface, padx=10, pady=8)
        info.pack(fill="x", pady=(12, 8))
        tk_mod.Label(info, text="Remote URL:", bg=surface, fg=muted, font=("TkDefaultFont", 8)).pack(
            anchor="w"
        )
        tk_mod.Label(
            info,
            text=remote_url,
            bg=surface,
            fg=fg,
            font=("TkFixedFont", 9),
            wraplength=310,
            justify="left",
        ).pack(anchor="w", pady=(0, 6))
        tk_mod.Label(info, text="Admin URL:", bg=surface, fg=muted, font=("TkDefaultFont", 8)).pack(
            anchor="w"
        )
        tk_mod.Label(
            info,
            text=admin_url,
            bg=surface,
            fg="#93c5fd",
            font=("TkFixedFont", 9),
            wraplength=310,
            justify="left",
        ).pack(anchor="w")

        self._status_var = tk_mod.StringVar(value=get_status_text())
        self._status_label = tk_mod.Label(
            container,
            textvariable=self._status_var,
            bg=bg,
            fg=muted,
            font=("TkDefaultFont", 9),
        )
        self._status_label.pack(anchor="w", pady=(0, 8))

        btn_row = tk_mod.Frame(container, bg=bg)
        btn_row.pack(fill="x")
        self._feedback_var = tk_mod.StringVar(value="")

        def _btn(parent: Any, label: str, cmd: Callable[[], None], *, primary: bool = False) -> Any:
            return tk_mod.Button(
                parent,
                text=label,
                command=cmd,
                bg=accent if primary else surface2,
                fg=fg,
                activebackground=accent if primary else "#2d3545",
                activeforeground=fg,
                relief="flat",
                padx=8,
                pady=5,
                cursor="hand2",
            )

        _btn(btn_row, "Copy URL", self.copy_url, primary=True).pack(side="left", padx=(0, 5))
        _btn(btn_row, "Admin", lambda: self._on_open_url(self.admin_url)).pack(side="left", padx=(0, 5))
        _btn(btn_row, "Open UI", lambda: self._on_open_url(self.remote_url)).pack(
            side="left", padx=(0, 5)
        )
        if hide_on_close:
            _btn(btn_row, "Hide", self.hide).pack(side="left", padx=(0, 5))
        _btn(btn_row, "Quit", self._on_quit).pack(side="right")

        tk_mod.Label(
            container,
            textvariable=self._feedback_var,
            bg=bg,
            fg="#4ade80",
            font=("TkDefaultFont", 8),
        ).pack(anchor="w", pady=(6, 0))
        self.root.protocol("WM_DELETE_WINDOW", self._handle_window_close)

    def _handle_window_close(self) -> None:
        if self._hide_on_close:
            self.hide()
        else:
            self._on_quit()

    def set_hide_on_close(self, enabled: bool) -> None:
        self._hide_on_close = enabled

    def copy_url(self) -> None:
        copied = copy_text_to_clipboard(self.remote_url, tk_root=self.root)
        self._feedback_var.set(
            "Copied Remote URL to clipboard." if copied else "Clipboard helper unavailable."
        )

    def show(self) -> None:
        if self._closed:
            return
        self._visible = True
        with contextlib.suppress(Exception):
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
            self.refresh_status()

    def hide(self) -> None:
        if self._closed:
            return
        self._visible = False
        with contextlib.suppress(Exception):
            self.root.withdraw()

    def refresh_status(self) -> None:
        if self._closed:
            return
        with contextlib.suppress(Exception):
            self._status_var.set(self._get_status_text())

    def pump_once(self) -> None:
        if self._closed:
            return
        try:
            self.root.update()
        except Exception:
            self._closed = True

    def destroy(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            self.root.destroy()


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
    if cmd in ("help", "h", "?"):
        print(
            "[TRAY] Commands: qr (show QR window), open (open Remote UI), "
            "admin (open Admin Console), status, quit",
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
            threading.Thread(
                target=server.shutdown,
                name="slider-shutdown",
                daemon=True,
            ).start()

    server.state.on_shutdown_requested = request_quit

    def _run_terminal_fallback() -> None:
        if main_loop is None:
            server.serve_forever()
            return
        srv_thread = threading.Thread(
            target=server.serve_forever,
            name="slider-http",
            daemon=True,
        )
        srv_thread.start()
        try:
            main_loop(stop_event, lambda: None, request_quit)
        finally:
            request_quit()
            srv_thread.join(timeout=2.0)

    if not cap.has_display:
        print(
            "[TRAY] No desktop display session detected (DISPLAY/WAYLAND_DISPLAY unset); "
            "continuing in headless terminal mode.",
            file=stream,
            flush=True,
        )
        _run_terminal_fallback()
        return

    if not cap.tray_ready and not cap.window_ready:
        print(
            '[TRAY] Optional tray packages are not installed. Install with: pip install "slider[tray]"',
            file=stream,
            flush=True,
        )
        print("[TRAY] Continuing in terminal mode.", file=stream, flush=True)
        _run_terminal_fallback()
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

    ps_mod: Any = None
    icon_img: Any = None
    gi_python: str | None = None
    tray_mode = "none"
    tray_probe_failed = False
    if (cap.tray_ready or pystray_mod is not None) and (cap.has_pillow or pil_modules is not None):
        try:
            ps_mod = pystray_mod if pystray_mod is not None else importlib.import_module("pystray")
            img_mod, draw_mod = pil_modules if pil_modules is not None else (None, None)
            icon_img = build_tray_icon_image(64, image_mod=img_mod, draw_mod=draw_mod)

            icon_cls_mod = getattr(ps_mod.Icon, "__module__", "")
            need_x11_check = pystray_mod is None and icon_cls_mod == "pystray._xorg"
            if need_x11_check and not _has_x11_systray():
                gi_python = _find_system_gi_python()
                tray_mode = "appindicator" if gi_python is not None else "none"
            else:
                tray_mode = "pystray"
        except Exception as exc:
            logger.warning("Could not start system tray icon (%s)", exc)
            ps_mod = None
            icon_img = None
            tray_mode = "none"
            tray_probe_failed = True

    qr_window: TkQrWindow | None = None
    if cap.window_ready or tk_mod is not None:
        try:
            qr_window = TkQrWindow(
                remote_url=remote_url,
                admin_url=admin_url,
                mode=server.state.config.mode,
                lock_ip=server.state.config.lock_ip,
                get_status_text=status_line,
                on_open_url=open_url,
                on_quit=request_quit,
                hide_on_close=tray_mode != "none",
                tk_mod=tk_mod,
            )
        except Exception as exc:
            logger.warning("Could not initialize Tk QR window (%s)", exc)
            qr_window = None

    def _dispatch_tray_action(cmd: str) -> None:
        if cmd == "show":
            ui_queue.put("show")
        elif cmd == "admin":
            open_url(admin_url)
        elif cmd == "remote":
            open_url(remote_url)
        elif cmd == "copy":
            if qr_window is not None:
                ui_queue.put("copy")
            else:
                copy_text_to_clipboard(remote_url)
        elif cmd == "quit":
            request_quit()

    tray_icon: Any = None
    appindicator_bridge: _SystemAppIndicatorTray | None = None
    if tray_mode == "appindicator" and gi_python is not None:
        try:
            appindicator_bridge = _SystemAppIndicatorTray(
                python_bin=gi_python,
                icon_img=icon_img,
                title=f"Slider ({server.state.config.mode})",
                has_qr=qr_window is not None,
                init_status=status_line(),
                on_action=_dispatch_tray_action,
            )
            print("[TRAY] System tray icon active (AppIndicator).", file=stream, flush=True)
        except Exception as exc:
            logger.warning("Could not start system tray icon (%s)", exc)
            appindicator_bridge = None
            if qr_window is not None:
                qr_window.set_hide_on_close(False)
    elif tray_mode == "pystray" and ps_mod is not None:
        try:
            menu_items = [
                ps_mod.MenuItem(lambda _item: status_line(), None, enabled=False),
                ps_mod.Menu.SEPARATOR,
            ]
            if qr_window is not None:
                menu_items.append(
                    ps_mod.MenuItem("Show QR Code", lambda _i, _m: ui_queue.put("show"), default=True)
                )
            menu_items.extend(
                [
                    ps_mod.MenuItem("Open Admin Console", lambda _i, _m: open_url(admin_url)),
                    ps_mod.MenuItem("Open Remote UI", lambda _i, _m: open_url(remote_url)),
                    ps_mod.MenuItem(
                        "Copy Remote URL",
                        lambda _i, _m: (
                            ui_queue.put("copy")
                            if qr_window is not None
                            else copy_text_to_clipboard(remote_url)
                        ),
                    ),
                    ps_mod.Menu.SEPARATOR,
                    ps_mod.MenuItem("Quit Server", lambda _i, _m: request_quit()),
                ]
            )
            tray_icon = ps_mod.Icon(
                "slider",
                icon_img,
                f"Slider ({server.state.config.mode})",
                menu=ps_mod.Menu(*menu_items),
            )
            run_fn = getattr(tray_icon, "run", None)
            if callable(run_fn) and sys.platform != "darwin":
                # Run pystray in a daemon thread so AppIndicator starts GLib.MainLoop and shutdown never hangs
                threading.Thread(
                    target=run_fn,
                    name="slider-tray",
                    daemon=True,
                ).start()
            else:
                tray_icon.run_detached()
            print("[TRAY] System tray icon active.", file=stream, flush=True)
        except Exception as exc:
            logger.warning("Could not start system tray icon (%s)", exc)
            tray_icon = None
            if qr_window is not None:
                qr_window.set_hide_on_close(False)
    elif (cap.tray_ready or pystray_mod is not None) and not tray_probe_failed:
        print(
            "[TRAY] No X11 systray manager or AppIndicator3 detected; showing QR window only.",
            file=stream,
            flush=True,
        )
    elif not cap.tray_ready and not tray_probe_failed:
        print(
            '[TRAY] Showing QR window only. Install "slider[tray]" (pystray + pillow) for system-tray support.',
            file=stream,
            flush=True,
        )

    if tray_icon is None and appindicator_bridge is None and qr_window is None:
        print(
            "[TRAY] Desktop tray/window unavailable; continuing in terminal mode.",
            file=stream,
            flush=True,
        )
        _run_terminal_fallback()
        return

    server_thread = threading.Thread(
        target=server.serve_forever,
        name="slider-http",
        daemon=True,
    )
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
        while not ui_queue.empty():
            action = ui_queue.get_nowait()
            if action == "quit":
                stop_event.set()
                break
            if action == "show" and qr_window is not None:
                qr_window.show()
            elif action == "copy" and qr_window is not None:
                qr_window.copy_url()
        if qr_window is not None:
            qr_window.pump_once()
        now = time.monotonic()
        if now - last_refresh_at >= 1.0:
            last_refresh_at = now
            if qr_window is not None:
                qr_window.refresh_status()
            cur_status = status_line()
            if cur_status != last_tray_status:
                last_tray_status = cur_status
                if appindicator_bridge is not None:
                    appindicator_bridge.set_status(cur_status)
                elif tray_icon is not None:
                    with contextlib.suppress(Exception):
                        tray_icon.update_menu()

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
