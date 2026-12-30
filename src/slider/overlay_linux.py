"""Hardened standalone Linux GTK3 + GtkLayerShell/X11 + Cairo click-through screen overlay.

Launched directly via ``[python_bin, "-I", overlay_linux.py]`` (never ``python -c``) so
virtualenvs without system PyGObject can render an anti-aliased, 100% click-through visual
laser pointer and slide annotation layer over Wayland (via ``gtk-layer-shell``) or X11.
"""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import importlib
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import Any

_SCRIPT_PATH = Path(__file__).resolve()


def resolve_overlay_script_path() -> Path | None:
    """Locate the readable ``overlay_linux.py`` file (checkout, wheel, or PyInstaller)."""
    if _SCRIPT_PATH.is_file():
        return _SCRIPT_PATH
    meipass = getattr(sys, "_MEIPASS", None)
    if isinstance(meipass, str | Path):
        candidate = Path(meipass) / "slider" / "overlay_linux.py"
        if candidate.is_file():
            return candidate
    return None


def parse_hex_rgba(color: str, alpha: float = 1.0) -> tuple[float, float, float, float]:
    """Convert ``#rrggbb`` into normalized ``(r, g, b, a)`` floats for Cairo."""
    raw = color.strip().lstrip("#")
    if len(raw) != 6:
        return (0.94, 0.27, 0.27, max(0.0, min(1.0, alpha)))
    try:
        r = int(raw[0:2], 16) / 255.0
        g = int(raw[2:4], 16) / 255.0
        b = int(raw[4:6], 16) / 255.0
    except ValueError:
        return (0.94, 0.27, 0.27, max(0.0, min(1.0, alpha)))
    return (r, g, b, max(0.0, min(1.0, alpha)))


def _probe_python_for_overlay(py_bin: str, script: Path) -> str | None:
    """Run ``--probe`` under *py_bin* and return ``'wayland'``/``'x11'`` or None."""
    try:
        res = subprocess.run(
            [py_bin, "-I", str(script), "--probe"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode == 0:
        return res.stdout.strip() or "gtk3"
    return None


def find_linux_overlay_python() -> tuple[str, str] | None:
    """Return ``(python_bin, mode)`` capable of running the GTK3+Cairo Linux overlay."""
    if not sys.platform.startswith("linux"):
        return None
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return None
    script = resolve_overlay_script_path()
    if script is None:
        return None

    candidates: list[str] = []
    # Never self-execute a PyInstaller frozen binary as a Python interpreter.
    raw_candidates = (
        ("/usr/bin/python3", shutil.which("python3") or "")
        if getattr(sys, "frozen", False)
        else (str(sys.executable or ""), "/usr/bin/python3", shutil.which("python3") or "")
    )
    for raw in raw_candidates:
        if raw and raw not in candidates and Path(raw).is_file():
            candidates.append(raw)

    for py_bin in candidates:
        mode = _probe_python_for_overlay(py_bin, script)
        if mode is not None:
            return (py_bin, mode)
    return None


class LinuxOverlayProcess:
    """Controller for the isolated Linux GTK3/Cairo screen overlay subprocess."""

    def __init__(
        self,
        *,
        python_bin: str,
        script_path: Path | None = None,
        on_panic_clear: Callable[[], Any] | None = None,
    ) -> None:
        resolved = script_path or resolve_overlay_script_path()
        if resolved is None:
            raise RuntimeError("Linux overlay script is unavailable")
        self._python_bin = python_bin
        self._script_path = resolved
        self._on_panic_clear = on_panic_clear
        self._proc: subprocess.Popen[str] | None = None
        self._write_lock = threading.Lock()
        self._stopped = False
        self.backend_mode = "unknown"

    def start(self) -> None:
        """Spawn the isolated GTK3 overlay process and wait briefly for its ready handshake."""
        if self._proc is not None and self._proc.poll() is None:
            return
        self._stopped = False
        proc = subprocess.Popen(
            [self._python_bin, "-I", str(self._script_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._proc = proc
        ready_line = ""
        if proc.stdout is not None:
            can_read = True
            try:
                ready_fds, _, _ = select.select([proc.stdout], [], [], 5.0)
                can_read = bool(ready_fds)
            except (OSError, ValueError, TypeError):
                can_read = True
            if can_read:
                ready_line = proc.stdout.readline().strip()

        if not ready_line.startswith("ready:") or proc.poll() is not None:
            err = ""
            if proc.stderr is not None:
                with contextlib.suppress(OSError, ValueError, TypeError):
                    if proc.poll() is not None:
                        err = proc.stderr.read(240).strip()
                    else:
                        try:
                            err_fds, _, _ = select.select([proc.stderr], [], [], 0.1)
                        except (OSError, ValueError, TypeError):
                            err_fds = [proc.stderr]
                        if err_fds:
                            err = proc.stderr.readline().strip()[:240]
            self.stop()
            raise RuntimeError(err or "Linux overlay process failed to start")

        self.backend_mode = ready_line.split(":", 1)[1] or "gtk3"
        if proc.stdout is not None:
            threading.Thread(
                target=self._watch_stdout,
                args=(proc.stdout,),
                name="slider-overlay-linux-stdout",
                daemon=True,
            ).start()
        if proc.stderr is not None:
            threading.Thread(
                target=self._drain_pipe,
                args=(proc.stderr,),
                name="slider-overlay-linux-stderr",
                daemon=True,
            ).start()

    def _watch_stdout(self, pipe: Any) -> None:
        try:
            for line in pipe:
                if line.strip() == "panic_clear" and self._on_panic_clear is not None:
                    with contextlib.suppress(Exception):
                        self._on_panic_clear()
        except (OSError, ValueError):
            pass

    @staticmethod
    def _drain_pipe(pipe: Any) -> None:
        try:
            while pipe.read(4096):
                pass
        except (OSError, ValueError):
            pass

    def set_target_monitor(self, monitor_id: str, rect: tuple[int, int, int, int] | None = None) -> None:
        """Move the overlay window to *monitor_id* (connector name, rect, or 1-based index)."""
        proc = self._proc
        if self._stopped or proc is None or proc.poll() is not None or proc.stdin is None:
            return
        body: dict[str, Any] = {"cmd": "monitor", "monitor": monitor_id or "auto"}
        if rect is not None and len(rect) == 4:
            body["rect"] = [int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])]
        payload = json.dumps(body, separators=(",", ":"))
        with self._write_lock, contextlib.suppress(OSError, ValueError):
            proc.stdin.write(payload + "\n")
            proc.stdin.flush()

    def set_content_aspect(self, aspect: float | None) -> None:
        """Set optional fitted slide aspect ratio for letterbox-aligned rendering."""
        proc = self._proc
        if self._stopped or proc is None or proc.poll() is not None or proc.stdin is None:
            return
        payload = json.dumps(
            {"cmd": "aspect", "aspect": float(aspect) if aspect is not None else None},
            separators=(",", ":"),
        )
        with self._write_lock, contextlib.suppress(OSError, ValueError):
            proc.stdin.write(payload + "\n")
            proc.stdin.flush()

    def push_laser(self, laser: dict[str, Any]) -> None:
        """Send a lightweight laser-only update over stdin without re-serializing strokes."""
        proc = self._proc
        if self._stopped or proc is None or proc.poll() is not None or proc.stdin is None:
            return
        payload = json.dumps({"cmd": "laser", "laser": laser}, separators=(",", ":"))
        with self._write_lock, contextlib.suppress(OSError, ValueError):
            proc.stdin.write(payload + "\n")
            proc.stdin.flush()

    def push_delta(self, delta: dict[str, Any]) -> None:
        """Send an incremental stroke begin/append delta over stdin without copying all strokes."""
        proc = self._proc
        if self._stopped or proc is None or proc.poll() is not None or proc.stdin is None:
            return
        payload = json.dumps({"cmd": "delta", **delta}, separators=(",", ":"))
        with self._write_lock, contextlib.suppress(OSError, ValueError):
            proc.stdin.write(payload + "\n")
            proc.stdin.flush()

    def push_state(self, snapshot: dict[str, Any]) -> None:
        """Send the latest normalized strokes and laser state over stdin as JSON."""
        proc = self._proc
        if self._stopped or proc is None or proc.poll() is not None or proc.stdin is None:
            return
        payload = json.dumps(
            {
                "cmd": "state",
                "strokes": snapshot.get("strokes", []),
                "laser": snapshot.get("laser", {"active": False}),
                "active_drawers": snapshot.get("active_drawers", []),
            },
            separators=(",", ":"),
        )
        with self._write_lock, contextlib.suppress(OSError, ValueError):
            proc.stdin.write(payload + "\n")
            proc.stdin.flush()

    def stop(self) -> None:
        """Stop the overlay helper cleanly."""
        self._stopped = True
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        with self._write_lock:
            if proc.stdin is not None:
                with contextlib.suppress(OSError, ValueError):
                    proc.stdin.write('{"cmd":"quit"}\n')
                    proc.stdin.flush()
                    proc.stdin.close()
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            proc.wait(timeout=1.5)
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.terminate()
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                proc.wait(timeout=1.0)
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                proc.wait(timeout=1.0)
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                with contextlib.suppress(OSError, ValueError):
                    pipe.close()


def _load_gtk_overlay_modules() -> tuple[Any, Any, Any, Any, Any | None] | None:
    """Import ``GLib``, ``Gdk``, ``Gtk``, ``cairo``, and optional ``GtkLayerShell``."""
    try:
        gi = importlib.import_module("gi")
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        glib = importlib.import_module("gi.repository.GLib")
        gdk = importlib.import_module("gi.repository.Gdk")
        gtk = importlib.import_module("gi.repository.Gtk")
        cairo = importlib.import_module("cairo")
    except Exception:
        return None

    layer_shell = None
    if os.environ.get("WAYLAND_DISPLAY"):
        with contextlib.suppress(Exception):
            gi.require_version("GtkLayerShell", "0.1")
            layer_shell = importlib.import_module("gi.repository.GtkLayerShell")
    return glib, gdk, gtk, cairo, layer_shell


def _stroke_cairo_segments(
    ctx: Any,
    pts: list[list[float]],
    width: int,
    height: int,
    base_lw: float,
) -> None:
    """Stroke *pts* onto *ctx*, applying variable pressure width when ``pt[2]`` is present."""
    if len(pts) == 1:
        p0 = float(pts[0][2]) if len(pts[0]) >= 3 else 1.0
        r = max(1.0, (base_lw * p0) / 2.0)
        ctx.arc(float(pts[0][0]) * width, float(pts[0][1]) * height, r, 0.0, 6.283185307179586)
        ctx.fill()
        return

    has_pressure = any(len(pt) >= 3 for pt in pts)
    if len(pts) == 2:
        p0 = float(pts[0][2]) if len(pts[0]) >= 3 else 1.0
        p1 = float(pts[1][2]) if len(pts[1]) >= 3 else 1.0
        ctx.set_line_width(max(1.5, base_lw * ((p0 + p1) * 0.5)) if has_pressure else base_lw)
        ctx.new_path()
        ctx.move_to(float(pts[0][0]) * width, float(pts[0][1]) * height)
        ctx.line_to(float(pts[1][0]) * width, float(pts[1][1]) * height)
        ctx.stroke()
        return

    def _quad_to(x0: float, y0: float, qx: float, qy: float, x1: float, y1: float) -> None:
        if hasattr(ctx, "curve_to"):
            c1x = x0 + (2.0 / 3.0) * (qx - x0)
            c1y = y0 + (2.0 / 3.0) * (qy - y0)
            c2x = x1 + (2.0 / 3.0) * (qx - x1)
            c2y = y1 + (2.0 / 3.0) * (qy - y1)
            ctx.curve_to(c1x, c1y, c2x, c2y, x1, y1)
        else:
            ctx.line_to(x1, y1)

    if not has_pressure:
        ctx.set_line_width(base_lw)
        ctx.new_path()
        cur_x = float(pts[0][0]) * width
        cur_y = float(pts[0][1]) * height
        ctx.move_to(cur_x, cur_y)
        for idx in range(1, len(pts) - 1):
            qx = float(pts[idx][0]) * width
            qy = float(pts[idx][1]) * height
            nx = (qx + float(pts[idx + 1][0]) * width) * 0.5
            ny = (qy + float(pts[idx + 1][1]) * height) * 0.5
            _quad_to(cur_x, cur_y, qx, qy, nx, ny)
            cur_x, cur_y = nx, ny
        ctx.line_to(float(pts[-1][0]) * width, float(pts[-1][1]) * height)
        ctx.stroke()
        return

    prev_mx = float(pts[0][0]) * width
    prev_my = float(pts[0][1]) * height
    for idx in range(1, len(pts)):
        a = pts[idx - 1]
        b = pts[idx]
        pa = float(a[2]) if len(a) >= 3 else 1.0
        pb = float(b[2]) if len(b) >= 3 else 1.0
        qx = float(b[0]) * width
        qy = float(b[1]) * height
        if idx + 1 < len(pts):
            next_mx = (qx + float(pts[idx + 1][0]) * width) * 0.5
            next_my = (qy + float(pts[idx + 1][1]) * height) * 0.5
        else:
            next_mx, next_my = qx, qy
        seg_w = max(1.5, base_lw * ((pa + pb) * 0.5))
        ctx.set_line_width(seg_w)
        ctx.new_path()
        ctx.move_to(prev_mx, prev_my)
        if idx + 1 < len(pts):
            _quad_to(prev_mx, prev_my, qx, qy, next_mx, next_my)
        else:
            ctx.line_to(next_mx, next_my)
        ctx.stroke()
        prev_mx, prev_my = next_mx, next_my


def _draw_cairo_author_pills(
    ctx: Any,
    cairo: Any,
    width: int,
    height: int,
    active_drawers: list[dict[str, Any]],
) -> None:
    """Draw Miro/Meet-style floating colored author name pills next to active stroke tips."""
    if not active_drawers or not hasattr(ctx, "show_text"):
        return
    ctx.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    font_px = max(12.0, min(16.0, float(min(width, height)) * 0.015))
    ctx.set_font_size(font_px)
    pad_x = 9.0
    pill_h = font_px + 10.0
    radius = pill_h * 0.5
    pi = 3.141592653589793
    for drawer in active_drawers[:6]:
        label = str(drawer.get("client_name") or "").strip()[:20]
        if not label:
            continue
        r, g, b, _ = parse_hex_rgba(str(drawer.get("color", "#3b82f6")), 1.0)
        ext = ctx.text_extents(label)
        text_w = float(getattr(ext, "x_advance", len(label) * font_px * 0.6))
        pill_w = max(36.0, text_w + pad_x * 2.0)
        tip_x = float(drawer.get("x", 0.5)) * width
        tip_y = float(drawer.get("y", 0.5)) * height
        px = min(max(8.0, tip_x + 14.0), max(8.0, width - pill_w - 8.0))
        py = min(max(8.0, tip_y - pill_h - 10.0), max(8.0, height - pill_h - 8.0))

        # Rounded capsule background
        ctx.new_sub_path()
        ctx.arc(px + pill_w - radius, py + radius, radius, -pi / 2.0, pi / 2.0)
        ctx.arc(px + radius, py + radius, radius, pi / 2.0, 1.5 * pi)
        ctx.close_path()
        ctx.set_source_rgba(r, g, b, 0.94)
        ctx.fill_preserve()
        ctx.set_line_width(1.25)
        ctx.set_source_rgba(1.0, 1.0, 1.0, 0.45)
        ctx.stroke()

        # High-contrast label text
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        if luma > 0.62:
            ctx.set_source_rgba(0.06, 0.09, 0.16, 0.98)
        else:
            ctx.set_source_rgba(1.0, 1.0, 1.0, 0.98)
        ctx.move_to(px + pad_x, py + pill_h - 7.0)
        ctx.show_text(label)


def _fit_content_rect(
    width: int, height: int, content_aspect: float | None
) -> tuple[float, float, int, int]:
    """Fit a slide with *content_aspect* inside *(width, height)* (letterbox/pillarbox)."""
    if content_aspect is None or content_aspect <= 0 or width <= 0 or height <= 0:
        return 0.0, 0.0, max(1, width), max(1, height)
    mon_ar = float(width) / float(height)
    if abs(mon_ar - content_aspect) < 0.015:
        return 0.0, 0.0, width, height
    if content_aspect > mon_ar:
        cw = width
        ch = max(1, round(width / content_aspect))
        return 0.0, (height - ch) * 0.5, cw, ch
    ch = height
    cw = max(1, round(height * content_aspect))
    return (width - cw) * 0.5, 0.0, cw, ch


def _draw_overlay_cairo(
    ctx: Any,
    cairo: Any,
    width: int,
    height: int,
    strokes: list[dict[str, Any]],
    laser: dict[str, Any],
    active_drawers: list[dict[str, Any]] | None = None,
    content_aspect: float | None = None,
) -> None:
    """Render translucent highlighter, crisp pen strokes, floating author tags, and laser dot."""
    ctx.set_operator(cairo.OPERATOR_SOURCE)
    ctx.set_source_rgba(0.0, 0.0, 0.0, 0.0)
    ctx.paint()
    ctx.set_operator(cairo.OPERATOR_OVER)

    ox, oy, cw, ch = _fit_content_rect(width, height, content_aspect)
    ctx.save()
    if ox or oy:
        ctx.translate(ox, oy)
    width, height = cw, ch

    scale = max(1.0, float(min(width, height)))
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.set_line_join(cairo.LINE_JOIN_ROUND)

    # Render highlighters first, then pen strokes so ink stays crisp over highlights.
    ordered = [s for s in strokes if s.get("tool") == "highlighter"] + [
        s for s in strokes if s.get("tool") != "highlighter"
    ]
    for stroke in ordered:
        pts = stroke.get("points") or []
        if not pts:
            continue
        is_hl = stroke.get("tool") == "highlighter"
        r, g, b, a = parse_hex_rgba(str(stroke.get("color", "#ef4444")), 0.36 if is_hl else 0.95)
        lw = max(2.0, float(stroke.get("width", 0.005)) * scale)
        if is_hl:
            # Draw highlighter onto an isolated Cairo group at alpha=1.0, then composite once
            # at alpha=0.36 so overlapping stroke segments never compound into opaque blobs.
            ctx.push_group()
            ctx.set_source_rgba(r, g, b, 1.0)
            _stroke_cairo_segments(ctx, pts, width, height, lw)
            ctx.pop_group_to_source()
            ctx.paint_with_alpha(a)
            continue
        ctx.set_source_rgba(r, g, b, a)
        _stroke_cairo_segments(ctx, pts, width, height, lw)

    if laser.get("active"):
        r, g, b, _ = parse_hex_rgba(str(laser.get("color", "#ef4444")), 1.0)
        size_mul = max(0.5, min(2.2, float(laser.get("size", 1.0))))
        radius = max(10.0, scale * 0.022 * size_mul)
        lx = float(laser.get("x", 0.5)) * width
        ly = float(laser.get("y", 0.5)) * height
        grad = cairo.RadialGradient(lx, ly, 1.0, lx, ly, radius)
        grad.add_color_stop_rgba(0.0, 1.0, 0.95, 0.95, 0.98)
        grad.add_color_stop_rgba(0.28, r, g, b, 0.92)
        grad.add_color_stop_rgba(0.65, r, g, b, 0.35)
        grad.add_color_stop_rgba(1.0, r, g, b, 0.0)
        ctx.set_source(grad)
        ctx.new_path()
        ctx.arc(lx, ly, radius, 0.0, 6.283185307179586)
        ctx.fill()

    if active_drawers:
        _draw_cairo_author_pills(ctx, cairo, width, height, active_drawers)
    ctx.restore()


def _configure_overlay_window(
    win: Any, gdk: Any, gtk: Any, cairo: Any, layer_shell: Any | None
) -> str:  # pragma: no cover - GUI runtime
    """Configure a transparent, click-through fullscreen GTK3 window."""
    win.set_decorated(False)
    win.set_app_paintable(True)
    win.set_accept_focus(False)
    win.set_focus_on_map(False)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    screen = win.get_screen()
    if screen is not None:
        visual = screen.get_rgba_visual()
        if visual is not None:
            win.set_visual(visual)

    mode = "x11"
    if layer_shell is not None and layer_shell.is_supported():
        layer_shell.init_for_window(win)
        layer_shell.set_layer(win, layer_shell.Layer.OVERLAY)
        layer_shell.set_namespace(win, "slider-overlay")
        layer_shell.set_exclusive_zone(win, -1)
        layer_shell.set_keyboard_mode(win, layer_shell.KeyboardMode.NONE)
        for edge in (
            layer_shell.Edge.TOP,
            layer_shell.Edge.BOTTOM,
            layer_shell.Edge.LEFT,
            layer_shell.Edge.RIGHT,
        ):
            layer_shell.set_anchor(win, edge, True)
        mode = "wayland"
    else:
        win.set_type_hint(gdk.WindowTypeHint.DOCK)
        win.set_keep_above(True)
        win.stick()
        display = gdk.Display.get_default()
        monitor = display.get_primary_monitor() if display is not None else None
        if monitor is None and display is not None and display.get_n_monitors() > 0:
            monitor = display.get_monitor(0)
        if monitor is not None:
            geo = monitor.get_geometry()
            win.move(geo.x, geo.y)
            win.set_default_size(geo.width, geo.height)
            win.resize(geo.width, geo.height)
        else:
            win.fullscreen()

    def apply_click_through(*_args: Any) -> None:
        win.input_shape_combine_region(cairo.Region())
        gdk_win = win.get_window()
        if gdk_win is not None:
            gdk_win.set_pass_through(True)

    win.connect("realize", apply_click_through)
    win.connect("map", apply_click_through)
    win.connect("size-allocate", apply_click_through)
    return mode


def _probe_compositor_output_info(
    monitor_id: str,
) -> tuple[tuple[int, int, int, int] | None, str]:
    """Resolve connector name (e.g. ``HDMI-A-1``) to ``(rect, model)`` via Sway/Hyprland/xrandr."""
    clean = (monitor_id or "").strip().lower()
    if not clean or clean in ("auto", "primary"):
        return None, ""
    if os.environ.get("SWAYSOCK") and shutil.which("swaymsg"):
        with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
            res = subprocess.run(
                ["swaymsg", "-t", "get_outputs"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                for out in json.loads(res.stdout):
                    if not isinstance(out, dict):
                        continue
                    if str(out.get("name") or "").strip().lower() != clean:
                        continue
                    r = out.get("rect") or {}
                    rect = None
                    if isinstance(r, dict) and int(r.get("width") or 0) > 0:
                        rect = (
                            int(r.get("x") or 0),
                            int(r.get("y") or 0),
                            int(r.get("width") or 0),
                            int(r.get("height") or 0),
                        )
                    return rect, str(out.get("model") or "").strip().lower()
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
            res = subprocess.run(
                ["hyprctl", "monitors", "-j"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                for mon in json.loads(res.stdout):
                    if not isinstance(mon, dict):
                        continue
                    if str(mon.get("name") or "").strip().lower() != clean:
                        continue
                    scale = float(mon.get("scale") or 1.0) or 1.0
                    w = round(int(mon.get("width") or 0) / scale)
                    h = round(int(mon.get("height") or 0) / scale)
                    rect = (int(mon.get("x") or 0), int(mon.get("y") or 0), w, h) if w > 0 else None
                    return rect, str(mon.get("model") or "").strip().lower()
    if os.environ.get("DISPLAY") and shutil.which("xrandr"):
        with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
            res = subprocess.run(
                ["xrandr", "--listmonitors"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                import re

                for line in res.stdout.splitlines():
                    parts = line.split()
                    if len(parts) >= 4 and parts[-1].strip().lower() == clean:
                        m = re.match(r"(\d+)(?:/\d+)?x(\d+)(?:/\d+)?([+-]\d+)([+-]\d+)", parts[2])
                        if m:
                            return (
                                int(m.group(3)),
                                int(m.group(4)),
                                int(m.group(1)),
                                int(m.group(2)),
                            ), ""
    return None, ""


def _match_gdk_monitor_by_rect(
    monitors: list[Any], target_rect: tuple[int, int, int, int]
) -> Any | None:
    """Find the Gdk.Monitor matching *target_rect* by origin or closest-center geometry."""
    tx, ty, tw, th = target_rect
    if tw <= 0 or th <= 0:
        return None
    origin_matches = []
    for mon in monitors:
        geo = mon.get_geometry()
        gx, gy = int(geo.x), int(geo.y)
        if abs(gx - tx) <= 4 and abs(gy - ty) <= 4:
            origin_matches.append(mon)
    if len(origin_matches) == 1:
        return origin_matches[0]
    cx = tx + tw * 0.5
    cy = ty + th * 0.5
    containing_mon = None
    containing_dist = float("inf")
    best_mon = None
    best_dist = float("inf")
    for mon in monitors:
        geo = mon.get_geometry()
        gx, gy, gw, gh = int(geo.x), int(geo.y), int(geo.width), int(geo.height)
        mx = gx + gw * 0.5
        my = gy + gh * 0.5
        dist = (cx - mx) ** 2 + (cy - my) ** 2
        if gx <= cx < gx + gw and gy <= cy < gy + gh and dist < containing_dist:
            containing_dist = dist
            containing_mon = mon
        if dist < best_dist:
            best_dist = dist
            best_mon = mon
    if containing_mon is not None:
        return containing_mon
    # Only accept nearest fallback if reasonably close to the target rectangle
    return best_mon if best_dist <= (max(tw, th) ** 2) else None


def _gdk_monitor_plug_name(display: Any, idx: int, mon: Any) -> str:
    """Return the connector/plug name (e.g. ``HDMI-A-1``) for GTK3/GTK4 monitors."""
    if hasattr(mon, "get_connector"):
        conn = str(mon.get_connector() or "").strip()
        if conn:
            return conn.lower()
    if hasattr(display, "get_default_screen"):
        screen = display.get_default_screen()
        if screen is not None and hasattr(screen, "get_monitor_plug_name"):
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                plug = str(screen.get_monitor_plug_name(idx) or "").strip()
            if plug:
                return plug.lower()
    return ""


def _resolve_gdk_monitor(
    gdk: Any,
    monitor_id: str,
    target_rect: tuple[int, int, int, int] | None = None,
) -> Any | None:  # pragma: no cover - GUI runtime
    display = gdk.Display.get_default()
    if display is None:
        return None
    n = int(display.get_n_monitors())
    if n <= 0:
        return None
    monitors = [display.get_monitor(i) for i in range(n)]
    clean = (monitor_id or "auto").strip().lower()
    if clean in ("", "auto", "primary") and target_rect is None:
        return display.get_primary_monitor() or monitors[0]
    idx_str = clean.removeprefix("monitor:")
    if idx_str.isdigit():
        idx = max(0, min(n - 1, int(idx_str) - 1))
        return monitors[idx]
    # Exact connector/model match first so e.g. 'DP-1' never matches 'DP-1-1' on MST docks.
    for idx, mon in enumerate(monitors):
        connector = _gdk_monitor_plug_name(display, idx, mon)
        model = str(mon.get_model() or "").lower() if hasattr(mon, "get_model") else ""
        if clean and clean in (connector, model):
            return mon
    for idx, mon in enumerate(monitors):
        connector = _gdk_monitor_plug_name(display, idx, mon)
        if clean and connector and clean in connector:
            return mon
    # Fallback when plug name is absent: match via logical rect or compositor output map.
    rect_to_match = target_rect
    probed_model = ""
    if rect_to_match is None and clean not in ("", "auto", "primary"):
        rect_to_match, probed_model = _probe_compositor_output_info(clean)
    if rect_to_match is not None:
        by_rect = _match_gdk_monitor_by_rect(monitors, rect_to_match)
        if by_rect is not None:
            return by_rect
    if probed_model:
        for mon in monitors:
            model = str(mon.get_model() or "").lower() if hasattr(mon, "get_model") else ""
            if model and (probed_model == model or probed_model in model or model in probed_model):
                return mon
    return display.get_primary_monitor() or monitors[0]


def _apply_overlay_monitor(
    win: Any,
    gdk: Any,
    cairo: Any,
    layer_shell: Any | None,
    mode: str,
    monitor_id: str,
    target_rect: tuple[int, int, int, int] | None = None,
) -> None:  # pragma: no cover - GUI runtime
    mon = _resolve_gdk_monitor(gdk, monitor_id, target_rect=target_rect)
    if mon is None:
        return
    if mode == "wayland" and layer_shell is not None:
        with contextlib.suppress(Exception):
            cur_mon = layer_shell.get_monitor(win) if hasattr(layer_shell, "get_monitor") else None
            if cur_mon == mon:
                return
            was_mapped = bool(hasattr(win, "get_mapped") and win.get_mapped())
            if was_mapped:
                win.hide()
            layer_shell.set_monitor(win, mon)
            if was_mapped:
                win.show_all()
            win.input_shape_combine_region(cairo.Region())
            gdk_win = win.get_window()
            if gdk_win is not None:
                gdk_win.set_pass_through(True)
        return
    # GDK logical geometry automatically respects fractional/integer display scale factors.
    geo = mon.get_geometry()
    win.move(geo.x, geo.y)
    win.set_default_size(geo.width, geo.height)
    win.resize(geo.width, geo.height)


def _apply_overlay_delta(state: dict[str, Any], msg: dict[str, Any]) -> bool:
    """Apply one incremental ``delta`` stroke command to *state*; return True to redraw."""
    op = msg.get("op")
    strokes = state.setdefault("strokes", [])
    if op == "begin" and isinstance(msg.get("stroke"), dict):
        stroke = dict(msg["stroke"])
        sid = stroke.get("id")
        strokes[:] = [s for s in strokes if s.get("id") != sid]
        strokes.append(stroke)
    elif op == "append":
        sid = msg.get("id")
        pts = msg.get("points")
        if isinstance(pts, list) and pts:
            for s in reversed(strokes):
                if s.get("id") == sid:
                    s.setdefault("points", []).extend(pts)
                    break
    else:
        return False
    if "active_drawers" in msg:
        drawers = msg.get("active_drawers", [])
        state["active_drawers"] = drawers if isinstance(drawers, list) else []
        if state["active_drawers"]:
            state["drawers_ts"] = time.monotonic()
    return True


def _apply_overlay_command(state: dict[str, Any], line: str) -> tuple[bool, bool]:
    """Apply one JSON stdin line to *state*; return ``(should_quit, should_redraw)``."""
    if not line.strip():
        return False, False
    try:
        msg = json.loads(line)
    except ValueError:
        return False, False
    cmd = msg.get("cmd")
    if cmd == "quit":
        return True, False
    if cmd == "monitor":
        state["monitor"] = str(msg.get("monitor") or "auto")
        raw_rect = msg.get("rect")
        if isinstance(raw_rect, list) and len(raw_rect) == 4:
            with contextlib.suppress(TypeError, ValueError):
                state["monitor_rect"] = (
                    int(raw_rect[0]),
                    int(raw_rect[1]),
                    int(raw_rect[2]),
                    int(raw_rect[3]),
                )
        else:
            state["monitor_rect"] = None
        state["monitor_dirty"] = True
        return False, True
    if cmd == "aspect":
        raw_ar = msg.get("aspect")
        if (
            isinstance(raw_ar, int | float)
            and not isinstance(raw_ar, bool)
            and 0.4 <= float(raw_ar) <= 3.0
        ):
            state["content_aspect"] = float(raw_ar)
        else:
            state["content_aspect"] = None
        return False, True
    if cmd == "delta":
        return False, _apply_overlay_delta(state, msg)
    if cmd == "state":
        state["strokes"] = msg.get("strokes", [])
        drawers = msg.get("active_drawers", [])
        state["active_drawers"] = drawers if isinstance(drawers, list) else []
        if state["active_drawers"]:
            state["drawers_ts"] = time.monotonic()
    elif cmd != "laser":
        return False, False
    laser = msg.get("laser", {"active": False})
    state["laser"] = laser
    if laser.get("active"):
        state["laser_ts"] = time.monotonic()
    return False, True


def _expire_overlay_timers(state: dict[str, Any], now: float) -> bool:
    """Clear expired transient laser and active-drawer pills; return True if dirty."""
    dirty = False
    if state["laser"].get("active") and (now - float(state["laser_ts"])) > 1.6:
        state["laser"] = {"active": False}
        dirty = True
    if state.get("active_drawers") and (now - float(state.get("drawers_ts", 0.0))) > 1.9:
        state["active_drawers"] = []
        dirty = True
    return dirty


def _run_overlay_process(argv: list[str]) -> int:  # pragma: no cover - runs under system GTK3
    """Subprocess entrypoint executed via ``python -I overlay_linux.py``."""
    loaded = _load_gtk_overlay_modules()
    if argv == ["--probe"]:
        if loaded is None:
            return 1
        _glib, _gdk, _gtk, _cairo, layer_shell = loaded
        mode = "wayland" if (layer_shell is not None and os.environ.get("WAYLAND_DISPLAY")) else "x11"
        sys.stdout.write(mode + "\n")
        sys.stdout.flush()
        return 0

    if loaded is None:
        return 2
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    glib, gdk, gtk, cairo, layer_shell = loaded

    state: dict[str, Any] = {
        "strokes": [],
        "laser": {"active": False},
        "laser_ts": 0.0,
        "active_drawers": [],
        "drawers_ts": 0.0,
    }
    win = gtk.Window(type=gtk.WindowType.TOPLEVEL)
    mode = _configure_overlay_window(win, gdk, gtk, cairo, layer_shell)

    drawing = gtk.DrawingArea()
    drawing.set_app_paintable(True)

    def on_draw(widget: Any, ctx: Any) -> bool:
        alloc = widget.get_allocation()
        _draw_overlay_cairo(
            ctx,
            cairo,
            max(1, alloc.width),
            max(1, alloc.height),
            state["strokes"],
            state["laser"],
            state.get("active_drawers", []),
            content_aspect=state.get("content_aspect"),
        )
        return False

    drawing.connect("draw", on_draw)
    win.add(drawing)
    win.show_all()

    buf = ""

    def on_stdin(fd: int, _cond: object) -> bool:
        nonlocal buf
        try:
            chunk = os.read(fd, 65536).decode("utf-8", errors="ignore")
        except OSError:
            chunk = ""
        if not chunk:
            gtk.main_quit()
            return False
        buf += chunk
        redraw = False
        while "\n" in buf:
            line, buf = buf.split("\n", 1)
            should_quit, did_redraw = _apply_overlay_command(state, line)
            if should_quit:
                gtk.main_quit()
                return False
            redraw = redraw or did_redraw
        if state.pop("monitor_dirty", False):
            _apply_overlay_monitor(
                win,
                gdk,
                cairo,
                layer_shell,
                mode,
                str(state.get("monitor") or "auto"),
                target_rect=state.get("monitor_rect"),
            )
        if redraw:
            drawing.queue_draw()
        return True

    def on_tick() -> bool:
        if _expire_overlay_timers(state, time.monotonic()):
            drawing.queue_draw()
        return True

    def on_panic_sigusr2(*_args: Any) -> None:
        def _do_clear() -> bool:
            state["strokes"] = []
            state["laser"] = {"active": False}
            state["active_drawers"] = []
            drawing.queue_draw()
            with contextlib.suppress(OSError, ValueError):
                sys.stdout.write("panic_clear\n")
                sys.stdout.flush()
            return False

        glib.idle_add(_do_clear)

    if hasattr(signal, "SIGUSR2"):
        with contextlib.suppress(OSError, ValueError):
            signal.signal(signal.SIGUSR2, on_panic_sigusr2)

    glib.io_add_watch(sys.stdin.fileno(), glib.IO_IN | glib.IO_HUP, on_stdin)
    glib.timeout_add(250, on_tick)
    sys.stdout.write(f"ready:{mode}\n")
    sys.stdout.flush()
    gtk.main()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_run_overlay_process(sys.argv[1:]))
