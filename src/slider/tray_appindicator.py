"""Standalone hardened Linux AppIndicator/StatusNotifierItem tray bridge.

When Slider runs inside a virtualenv that lacks system ``PyGObject`` bindings,
``_SystemAppIndicatorTray`` launches this file directly under system Python
with ``-I`` (isolated mode) instead of passing an inline ``python -c`` string.
It supports ``--probe`` (check GTK3 + Ayatana/AppIndicator3 availability) and
normal bridge execution reading ``status:<text>`` / ``quit`` lines from stdin.
"""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import importlib
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from typing import Any

_BRIDGE_PATH = Path(__file__).resolve()


def _resolve_bridge_script_path() -> Path | None:
    """Locate the readable ``tray_appindicator.py`` file (checkout, wheel, or PyInstaller)."""
    if _BRIDGE_PATH.is_file():
        return _BRIDGE_PATH
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str | Path):
        candidate = Path(meipass) / "slider" / "tray_appindicator.py"
        if candidate.is_file():
            return candidate
    return None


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


def _find_system_gi_python() -> str | None:
    """Return a Linux system Python path with ``gi`` + ``AppIndicator3``/``AyatanaAppIndicator3``."""
    is_frozen = bool(getattr(sys, "frozen", False))
    if not sys.platform.startswith("linux") or (sys.prefix == sys.base_prefix and not is_frozen):
        return None
    bridge_script = _resolve_bridge_script_path()
    if bridge_script is None:
        return None
    cur_exe = str(sys.executable or "")
    candidates: list[str] = []
    for raw in ("/usr/bin/python3", shutil.which("python3") or ""):
        if not raw or raw in candidates or raw == cur_exe:
            continue
        if Path(raw).is_file():
            candidates.append(raw)

    for py_bin in candidates:
        try:
            res = subprocess.run(
                [py_bin, "-I", str(bridge_script), "--probe"],
                stdin=subprocess.DEVNULL,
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

    @staticmethod
    def _read_startup_stderr(proc: subprocess.Popen[str]) -> str:
        if proc.stderr is None:
            return ""
        with contextlib.suppress(OSError, ValueError, TypeError):
            if proc.poll() is not None:
                return proc.stderr.read(200).strip()
            try:
                err_fds, _, _ = select.select([proc.stderr], [], [], 0.1)
            except (OSError, ValueError, TypeError):
                err_fds = [proc.stderr]
            if err_fds:
                return proc.stderr.readline().strip()[:200]
        return ""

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
        bridge_script = _resolve_bridge_script_path()
        if bridge_script is None:
            raise RuntimeError("AppIndicator bridge module file is unavailable")

        self._stopped = False
        self._write_lock = threading.Lock()
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="slider-tray-")
        with contextlib.suppress(OSError):
            os.chmod(self._tmp_dir.name, 0o700)
        icon_path = Path(self._tmp_dir.name) / "slider.png"
        icon_img.save(icon_path, "PNG")
        with contextlib.suppress(OSError):
            os.chmod(icon_path, 0o600)

        self._proc = subprocess.Popen(
            [
                python_bin,
                "-I",
                str(bridge_script),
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
            err = self._read_startup_stderr(self._proc)
            self.stop()
            raise RuntimeError(err or "AppIndicator bridge failed to start")

        def _pump_stdout() -> None:
            if self._proc.stdout is None:
                return
            try:
                for raw in self._proc.stdout:
                    cmd = raw.strip()
                    if cmd in ("show", "admin", "remote", "copy", "quit"):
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
        safe = text.replace("\n", " ").replace("\r", " ")[:240]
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


def _load_appindicator() -> tuple[Any, Any, Any] | None:
    """Import ``GLib``, ``Gtk``, and ``AyatanaAppIndicator3``/``AppIndicator3`` if present."""
    try:
        gi = importlib.import_module("gi")
        gi.require_version("Gtk", "3.0")
        gi_repo = importlib.import_module("gi.repository")
        glib = gi_repo.GLib
        gtk = gi_repo.Gtk
    except Exception:
        return None
    for ns in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(ns, "0.1")
            app_ind = importlib.import_module(f"gi.repository.{ns}")
            return glib, gtk, app_ind
        except Exception:
            continue
    return None


def _run_bridge_process(argv: list[str]) -> int:  # pragma: no cover - runs under system GTK3
    """Subprocess entrypoint executed directly by system Python with ``-I``."""
    if argv == ["--probe"]:
        return 0 if _load_appindicator() is not None else 1
    if len(argv) < 4:
        return 2

    signal.signal(signal.SIGINT, signal.SIG_IGN)
    loaded = _load_appindicator()
    if loaded is None:
        return 2
    glib, gtk, app_ind = loaded

    icon_path, title, has_qr, init_status = argv[0:4]
    ind = app_ind.Indicator.new(
        "slider",
        "",
        app_ind.IndicatorCategory.APPLICATION_STATUS,
    )
    ind.set_icon_full(icon_path, title)
    ind.set_title(title)
    ind.set_status(app_ind.IndicatorStatus.ACTIVE)

    def emit(cmd: str) -> None:
        sys.stdout.write(cmd + "\n")
        sys.stdout.flush()

    menu = gtk.Menu()
    status_item = gtk.MenuItem.new_with_label(init_status)
    status_item.set_sensitive(False)
    menu.append(status_item)
    menu.append(gtk.SeparatorMenuItem())
    if has_qr == "1":
        qr_item = gtk.MenuItem.new_with_label("Show QR Code")
        qr_item.connect("activate", lambda *_: emit("show"))
        menu.append(qr_item)
    for label, act in (
        ("Open Admin Console", "admin"),
        ("Open Remote UI", "remote"),
        ("Copy Remote URL", "copy"),
    ):
        mi = gtk.MenuItem.new_with_label(label)
        mi.connect("activate", lambda *_a, a=act: emit(a))
        menu.append(mi)
    menu.append(gtk.SeparatorMenuItem())
    quit_item = gtk.MenuItem.new_with_label("Quit Server")
    quit_item.connect("activate", lambda *_: emit("quit"))
    menu.append(quit_item)
    menu.show_all()
    ind.set_menu(menu)

    buf = ""

    def on_stdin(fd: int, _cond: object) -> bool:
        nonlocal buf
        try:
            chunk = os.read(fd, 1024).decode("utf-8", errors="ignore")
        except OSError:
            chunk = ""
        if not chunk:
            gtk.main_quit()
            return False
        buf += chunk
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            if line == "quit":
                gtk.main_quit()
                return False
            if line.startswith("status:"):
                status_item.set_label(line[7:247])
        return True

    glib.io_add_watch(sys.stdin.fileno(), glib.IO_IN | glib.IO_HUP, on_stdin)
    sys.stdout.write("ready\n")
    sys.stdout.flush()
    gtk.main()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_run_bridge_process(sys.argv[1:]))
