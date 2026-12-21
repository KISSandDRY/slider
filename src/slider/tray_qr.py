"""Tkinter QR control window, tray icon renderer, and clipboard helpers."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import importlib
from typing import Any

from . import format_version
from .backends.base import copy_text_to_clipboard as _os_copy_to_clipboard
from .qr import encode_qr_matrix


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
    draw.rounded_rectangle(
        [_sx(6), _sx(10), _sx(30), _sx(54)],
        radius=pane_radius,
        fill=(21, 101, 192, 255),
    )
    draw.polygon(
        [(_sx(22), _sx(24)), (_sx(12), _sx(32)), (_sx(22), _sx(40))],
        fill=(255, 255, 255, 255),
    )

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


def _draw_qr_matrix(canvas: Any, matrix: list[list[bool]], cell_px: int, border_px: int) -> None:
    """Draw run-length merged dark QR modules onto a Tk Canvas."""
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
                canvas.create_rectangle(
                    border_px + start * cell_px,
                    y0,
                    border_px + c_idx * cell_px,
                    y1,
                    fill="#0f1115",
                    outline="",
                )
            else:
                c_idx += 1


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

        tk_mod.Label(
            container,
            text=f"Slider v{format_version()}  •  {mode}",
            bg=bg,
            fg=fg,
            font=("TkDefaultFont", 12, "bold"),
        ).pack(anchor="w")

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
        _draw_qr_matrix(canvas, matrix, cell_px, border_px)

        info = tk_mod.Frame(container, bg=surface, padx=10, pady=8)
        info.pack(fill="x", pady=(12, 8))
        for heading, url_text, color, pad_y in (
            ("Remote URL:", remote_url, fg, (0, 6)),
            ("Admin URL:", admin_url, "#93c5fd", (0, 0)),
        ):
            tk_mod.Label(info, text=heading, bg=surface, fg=muted, font=("TkDefaultFont", 8)).pack(
                anchor="w"
            )
            tk_mod.Label(
                info,
                text=url_text,
                bg=surface,
                fg=color,
                font=("TkFixedFont", 9),
                wraplength=310,
                justify="left",
            ).pack(anchor="w", pady=pad_y)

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
