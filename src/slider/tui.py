"""Zero-dependency cross-platform Interactive Terminal UI (Info/QR, Logs, Clients, Commands)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import importlib
import logging
import os
import re
import shlex
import shutil
import signal
import sys
import time
from typing import IO, TYPE_CHECKING, Any, Protocol
import unicodedata
import webbrowser

from . import __version__
from .config import MODE_ALIASES
from .log_buffer import LOG_LEVEL_BADGES, LOG_LEVELS
from .network import _supports_unicode_blocks, render_terminal_qr
from .tray import copy_text_to_clipboard

if TYPE_CHECKING:
    from .server import SliderHTTPServer

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SGR_TOKEN_RE = re.compile(r"(\x1b\[[0-9;]*m)")


@dataclass(frozen=True, slots=True)
class _TabSpec:
    tab_id: str
    title: str
    keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ConfirmPrompt:
    title: str
    message: str
    confirm_label: str
    action: Callable[[], str]


_TABS: tuple[_TabSpec, ...] = (
    _TabSpec("info", "1 Info/QR", ("1", "i", "I")),
    _TabSpec("logs", "2 Logs", ("2",)),
    _TabSpec("clients", "3 Clients", ("3", "c", "C")),
)
_TAB_ORDER: tuple[str, ...] = tuple(t.tab_id for t in _TABS)
_TAB_HOTKEYS: dict[str, str] = {k: spec.tab_id for spec in _TABS for k in spec.keys}

_CSI = "\x1b["
_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"
_DIM = "\x1b[2m"
_RED = "\x1b[31m"
_GREEN = "\x1b[32m"
_YELLOW = "\x1b[33m"
_BLUE = "\x1b[34m"
_MAGENTA = "\x1b[35m"
_CYAN = "\x1b[36m"
_BRIGHT_GREEN = "\x1b[92m"
_BRIGHT_CYAN = "\x1b[96m"
_BG_ACCENT = "\x1b[44;97m"
_BG_TAB = "\x1b[100;97m"
_BG_BADGE_GREEN = "\x1b[42;30m"
_BG_BADGE_YELLOW = "\x1b[43;30m"
_BG_BADGE_RED = "\x1b[41;97m"
_BG_ROW_SEL = "\x1b[48;5;24;97m"


def _char_display_width(ch: str) -> int:
    """Return terminal cell width (0, 1, or 2) for a single Unicode scalar."""
    if not ch or ord(ch) < 32 or ord(ch) == 127:
        return 0
    if unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def _display_width(text: str) -> int:
    return sum(_char_display_width(ch) for ch in text)


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _ansi_len(text: str) -> int:
    return _display_width(_strip_ansi(text))


def _clip_line(text: str, max_width: int) -> str:
    """Clip *text* to *max_width* visible columns while preserving open ANSI styles."""
    if max_width <= 0:
        return ""
    if _ansi_len(text) <= max_width:
        return text
    if max_width == 1:
        plain = _strip_ansi(text)
        return plain[:1] if plain and _char_display_width(plain[0]) <= 1 else ""

    budget = max_width - 1
    parts: list[str] = []
    used = 0
    saw_ansi = False
    for chunk in _SGR_TOKEN_RE.split(text):
        if not chunk:
            continue
        if _SGR_TOKEN_RE.fullmatch(chunk):
            parts.append(chunk)
            saw_ansi = True
            continue
        # Strip non-SGR escapes safely inside visible segments
        visible = _ANSI_RE.sub("", chunk)
        for ch in visible:
            cw = _char_display_width(ch)
            if used + cw > budget:
                break
            parts.append(ch)
            used += cw
        else:
            continue
        break
    suffix = f"…{_RESET}" if saw_ansi else "…"
    return "".join(parts) + suffix


def _pad_ansi(text: str, target_width: int) -> str:
    """Clip or right-pad *text* with spaces to exact visible column width."""
    clipped = _clip_line(text, target_width)
    pad = max(0, target_width - _ansi_len(clipped))
    return clipped + (" " * pad)


def _wrap_cells(text: str, max_width: int) -> list[str]:
    """Wrap plain *text* across lines of at most *max_width* terminal display cells."""
    w = max(8, max_width)
    out: list[str] = []
    for raw_para in (text or "").splitlines() or [""]:
        if not raw_para:
            out.append("")
            continue
        buf: list[str] = []
        used = 0
        last_space_idx = -1
        for ch in raw_para:
            cw = _char_display_width(ch)
            if used + cw > w and buf:
                if last_space_idx >= len(buf) // 3:
                    line = "".join(buf[:last_space_idx]).rstrip()
                    rem = buf[last_space_idx + 1 :]
                    out.append(line)
                    buf = list(rem)
                    used = sum(_char_display_width(c) for c in buf)
                    last_space_idx = -1
                    for idx, c in enumerate(buf):
                        if c == " ":
                            last_space_idx = idx
                    if cw == 1 and ch == " " and not buf:
                        continue
                else:
                    out.append("".join(buf))
                    buf = []
                    used = 0
                    last_space_idx = -1
            buf.append(ch)
            if ch == " ":
                last_space_idx = len(buf) - 1
            used += cw
        if buf:
            out.append("".join(buf))
    return out or [""]


def _slice_cells(text: str, start_col: int, max_width: int) -> str:
    """Return substring of plain *text* starting at display cell *start_col*, clipped to *max_width*."""
    if max_width <= 0:
        return ""
    if start_col <= 0:
        return _clip_line(text, max_width)
    col = 0
    idx = 0
    for i, ch in enumerate(text):
        if col >= start_col:
            idx = i
            break
        col += _char_display_width(ch)
    else:
        return ""
    sliced = text[idx:]
    if not sliced:
        return ""
    if max_width > 2:
        return "< " + _clip_line(sliced, max_width - 2)
    return _clip_line(sliced, max_width)


def _box_card(
    title: str,
    inner_lines: list[str],
    outer_width: int,
    *,
    unicode_box: bool,
    border_color: str = _DIM,
    title_color: str = _CYAN,
) -> list[str]:
    """Render a framed rounded/ASCII card with a titled top border."""
    w = max(12, outer_width)
    tl, h, tr, v, bl, br = (
        ("╭", "─", "╮", "│", "╰", "╯") if unicode_box else ("+", "-", "+", "|", "+", "+")
    )
    inner_w = w - 4
    title_text = f" {title} " if title else ""
    max_title = max(0, w - 4)
    if _display_width(title_text) > max_title:
        title_text = _clip_line(title_text, max_title)
    top_fill = max(0, w - 3 - _display_width(title_text))
    top_line = (
        f"{border_color}{tl}{h}{_RESET}{_BOLD}{title_color}{title_text}{_RESET}"
        f"{border_color}{h * top_fill}{tr}{_RESET}"
    )
    out = [top_line]
    for line in inner_lines:
        out.append(f"{border_color}{v}{_RESET} {_pad_ansi(line, inner_w)} {border_color}{v}{_RESET}")
    out.append(f"{border_color}{bl}{h * (w - 2)}{br}{_RESET}")
    return out


def _overlay_confirm_dialog(
    body_lines: list[str],
    draw_w: int,
    prompt: _ConfirmPrompt,
    *,
    unicode_box: bool,
) -> list[str]:
    """Render a crisp centered confirmation dialog box cleanly over *body_lines*."""
    dialog_w = min(
        draw_w,
        max(40, min(68, max(_display_width(prompt.title) + 10, _display_width(prompt.message) + 8))),
    )
    inner_w = max(20, dialog_w - 4)
    msg_rows = _wrap_cells(prompt.message, inner_w)
    btn_line = (
        f"{_BG_BADGE_RED}{_BOLD} [y] {prompt.confirm_label} {_RESET}   "
        f"{_BG_TAB} [n / Esc] Cancel {_RESET}"
    )
    dialog_rows = _box_card(
        prompt.title,
        [*msg_rows, "", btn_line],
        dialog_w,
        unicode_box=unicode_box,
        border_color=_YELLOW,
        title_color=_YELLOW,
    )
    out = list(body_lines)
    top_row = max(0, (len(out) - len(dialog_rows)) // 2)
    left_col = max(0, (draw_w - dialog_w) // 2)
    margin = " " * left_col
    for idx, dline in enumerate(dialog_rows):
        row_idx = top_row + idx
        if row_idx < len(out):
            out[row_idx] = _clip_line(margin + dline, draw_w)
    return out


class TuiDataSource(Protocol):
    """Unified interface for both in-process server TUI and detached daemon ``attach`` TUI."""

    @property
    def supports_detach(self) -> bool: ...

    @property
    def remote_url(self) -> str: ...

    @property
    def admin_url(self) -> str: ...

    @property
    def no_qr(self) -> bool: ...

    @property
    def hotspot_ssid(self) -> str: ...

    @property
    def hotspot_password(self) -> str: ...

    def get_snapshot(self) -> dict[str, Any]: ...

    def get_logs(
        self, *, since: int = 0, min_level: str = "ALL", limit: int = 300
    ) -> tuple[list[dict[str, Any]], int]: ...

    def clear_logs(self) -> int: ...

    def set_mode(self, mode: str) -> str: ...

    def set_join_policy(self, policy: str) -> str: ...

    def set_client_muted(self, target: str, muted: bool) -> str: ...

    def set_client_banned(self, ip: str, banned: bool) -> str: ...

    def release_ip_lock(self) -> str | None: ...

    def request_shutdown(self) -> None: ...


class DirectStateSource:
    """In-process ``TuiDataSource`` wrapping a running ``SliderHTTPServer``."""

    def __init__(
        self,
        server: SliderHTTPServer,
        *,
        remote_url: str,
        tls_fingerprint: str = "",
        no_qr: bool = False,
        hotspot_ssid: str = "",
        hotspot_password: str = "",
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        self._server = server
        self._remote_url = remote_url
        self._tls_fingerprint = tls_fingerprint
        self._no_qr = no_qr
        self._hotspot_ssid = hotspot_ssid
        self._hotspot_password = hotspot_password
        self._on_quit = on_quit

    @property
    def supports_detach(self) -> bool:
        return False

    @property
    def remote_url(self) -> str:
        return self._remote_url

    @property
    def admin_url(self) -> str:
        return f"{self._remote_url.rstrip('/')}/admin"

    @property
    def no_qr(self) -> bool:
        return self._no_qr

    @property
    def hotspot_ssid(self) -> str:
        return self._hotspot_ssid

    @property
    def hotspot_password(self) -> str:
        return self._hotspot_password

    def get_snapshot(self) -> dict[str, Any]:
        snap = self._server.state.get_admin_snapshot()
        if self._tls_fingerprint and not snap.get("tls_sha256"):
            snap["tls_sha256"] = self._tls_fingerprint
        return snap

    def get_logs_page(
        self,
        *,
        since: int = 0,
        before: int = 0,
        from_start: bool = False,
        min_level: str = "ALL",
        query: str = "",
        limit: int = 250,
    ) -> dict[str, Any]:
        return self._server.state.log_buffer.snapshot_page(
            since=since,
            before=before,
            from_start=from_start,
            min_level=min_level,
            query=query,
            limit=limit,
        )

    def get_logs(
        self, *, since: int = 0, min_level: str = "ALL", limit: int = 300
    ) -> tuple[list[dict[str, Any]], int]:
        return self._server.state.log_buffer.snapshot(since=since, min_level=min_level, limit=limit)

    def clear_logs(self) -> int:
        return self._server.state.log_buffer.clear()

    def set_mode(self, mode: str) -> str:
        resolved = MODE_ALIASES.get(mode.strip().lower(), mode.strip().lower())
        return self._server.state.set_mode(resolved)

    def set_join_policy(self, policy: str) -> str:
        return self._server.state.set_join_policy(policy.strip().lower())

    def set_client_muted(self, target: str, muted: bool) -> str:
        cleaned = target.strip()
        if cleaned.lower() == "all":
            self._server.state.set_all_clients_muted(muted)
            return f"All clients {'muted' if muted else 'unmuted'}"
        self._server.state.set_client_muted(cleaned, muted)
        return f"{cleaned} {'muted' if muted else 'unmuted'}"

    def set_client_banned(self, ip: str, banned: bool) -> str:
        cleaned = ip.strip()
        self._server.state.set_client_banned(cleaned, banned)
        return f"{cleaned} {'banned' if banned else 'unbanned'}"

    def release_ip_lock(self) -> str | None:
        return self._server.state.release_ip_lock()

    def request_shutdown(self) -> None:
        self._server.state._stop_event.set()
        if self._on_quit is not None:
            self._on_quit()


class _ConsoleIO:
    """Cross-platform raw/cbreak key reader + ANSI terminal context (Linux, macOS, Windows)."""

    def __init__(self, *, out: IO[str] | None = None, platform: str | None = None) -> None:
        self.out = out if out is not None else sys.stdout
        self._platform = platform or sys.platform
        self._posix_fd: int | None = None
        self._posix_orig: Any = None
        self._win_handle: Any = None
        self._win_orig_mode: int | None = None
        self._resize_flag = False
        self._prev_winch: Any = None
        self._key_queue: deque[str] = deque()

    def __enter__(self) -> _ConsoleIO:
        if self._platform == "win32":
            self._setup_windows()
        else:
            self._setup_posix()
        with contextlib.suppress(OSError, ValueError):
            self.out.write("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H")
            self.out.flush()
        return self

    def __exit__(self, *_args: object) -> None:
        with contextlib.suppress(OSError, ValueError):
            self.out.write("\x1b[?25h\x1b[?1049l")
            self.out.flush()
        if self._platform == "win32":
            self._restore_windows()
        else:
            self._restore_posix()

    def _setup_windows(self) -> None:
        try:
            import ctypes
            from ctypes import wintypes

            win_dll = getattr(ctypes, "WinDLL", None)
            if win_dll is None:
                return
            kernel32 = win_dll("kernel32", use_last_error=True)
            kernel32.GetStdHandle.argtypes = (wintypes.DWORD,)
            kernel32.GetStdHandle.restype = wintypes.HANDLE
            kernel32.GetConsoleMode.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            kernel32.GetConsoleMode.restype = wintypes.BOOL
            kernel32.SetConsoleMode.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            kernel32.SetConsoleMode.restype = wintypes.BOOL

            std_output_handle = 0xFFFFFFF5  # -11
            enable_vt = 0x0004
            handle = kernel32.GetStdHandle(std_output_handle)
            mode = wintypes.DWORD(0)
            if handle and kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                self._win_handle = handle
                self._win_orig_mode = int(mode.value)
                kernel32.SetConsoleMode(handle, mode.value | enable_vt)
        except Exception:
            pass

    def _restore_windows(self) -> None:
        if self._win_handle is None or self._win_orig_mode is None:
            return
        with contextlib.suppress(Exception):
            import ctypes
            from ctypes import wintypes

            win_dll = getattr(ctypes, "WinDLL", None)
            if win_dll is None:
                return
            kernel32 = win_dll("kernel32", use_last_error=True)
            kernel32.SetConsoleMode.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            kernel32.SetConsoleMode.restype = wintypes.BOOL
            kernel32.SetConsoleMode(self._win_handle, self._win_orig_mode)

    def _setup_posix(self) -> None:
        try:
            import termios
            import tty

            if sys.stdin is not None and sys.stdin.isatty():
                fd = sys.stdin.fileno()
                self._posix_orig = termios.tcgetattr(fd)
                self._posix_fd = fd
                tty.setcbreak(fd)
        except Exception:
            self._posix_fd = None
            self._posix_orig = None

        if hasattr(signal, "SIGWINCH"):
            with contextlib.suppress(ValueError, OSError):

                def _on_winch(_sig: int, _frame: object) -> None:
                    self._resize_flag = True

                self._prev_winch = signal.signal(signal.SIGWINCH, _on_winch)

    def _restore_posix(self) -> None:
        if self._posix_fd is not None and self._posix_orig is not None:
            with contextlib.suppress(Exception):
                import termios

                termios.tcsetattr(self._posix_fd, termios.TCSADRAIN, self._posix_orig)
        if hasattr(signal, "SIGWINCH") and self._prev_winch is not None:
            with contextlib.suppress(ValueError, OSError):
                signal.signal(signal.SIGWINCH, self._prev_winch)

    def consume_resize(self) -> bool:
        was = self._resize_flag
        self._resize_flag = False
        return was

    def terminal_size(self) -> tuple[int, int]:
        sz = shutil.get_terminal_size(fallback=(80, 24))
        return max(40, sz.columns), max(12, sz.lines)

    def read_key(self, timeout: float = 0.08) -> str | None:
        if self._platform == "win32":
            return self._read_key_windows(timeout)
        return self._read_key_posix(timeout)

    def _read_key_windows(self, timeout: float) -> str | None:
        try:
            msvcrt: Any = importlib.import_module("msvcrt")
        except ImportError:
            time.sleep(timeout)
            return None
        deadline = time.monotonic() + timeout
        while True:
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch == "\x03":
                    raise KeyboardInterrupt
                if ch in ("\xe0", "\x00"):
                    ext = msvcrt.getwch()
                    return {
                        "H": "UP",
                        "P": "DOWN",
                        "K": "LEFT",
                        "M": "RIGHT",
                        "I": "PGUP",
                        "Q": "PGDN",
                        "G": "HOME",
                        "O": "END",
                    }.get(ext)
                ctrl_map = {
                    "\t": "TAB",
                    "\x15": "CTRL_U",
                    "\x04": "CTRL_D",
                    "\x02": "CTRL_B",
                    "\x06": "CTRL_F",
                }
                if ch in ctrl_map:
                    return ctrl_map[ch]
                if ch in ("\r", "\n"):
                    return "ENTER"
                if ch in ("\x08", "\x7f"):
                    return "BACKSPACE"
                if ch == "\x1b":
                    return "ESC"
                return str(ch)
            if time.monotonic() >= deadline:
                return None
            time.sleep(min(0.015, max(0.0, deadline - time.monotonic())))

    @staticmethod
    def parse_posix_keys(raw: bytes) -> list[str]:
        """Parse a chunk of POSIX terminal bytes (pasted text + ANSI/SS3/Ctrl sequences)."""
        keys: list[str] = []
        i = 0
        n = len(raw)
        while i < n:
            b = raw[i]
            if b == 0x1B:
                if i + 1 < n and raw[i + 1] == ord("["):
                    tail = raw[i + 2 : i + 8].decode("ascii", errors="ignore")
                    matched = None
                    step = 0
                    for seq, name in (
                        ("A", "UP"),
                        ("B", "DOWN"),
                        ("C", "RIGHT"),
                        ("D", "LEFT"),
                        ("Z", "SHIFT_TAB"),
                        ("5~", "PGUP"),
                        ("6~", "PGDN"),
                        ("1~", "HOME"),
                        ("4~", "END"),
                        ("H", "HOME"),
                        ("F", "END"),
                    ):
                        if tail.startswith(seq):
                            matched = name
                            step = 2 + len(seq)
                            break
                    if matched is not None:
                        keys.append(matched)
                        i += step
                        continue
                    # Advance safely past unknown CSI sequence to its final byte (0x40..0x7E)
                    j = i + 2
                    while j < n and not (0x40 <= raw[j] <= 0x7E):
                        j += 1
                    i = min(n, j + 1)
                    continue
                if i + 1 < n and raw[i + 1] == ord("O"):
                    ss3_map = {
                        ord("A"): "UP",
                        ord("B"): "DOWN",
                        ord("C"): "RIGHT",
                        ord("D"): "LEFT",
                        ord("H"): "HOME",
                        ord("F"): "END",
                    }
                    if i + 2 < n and raw[i + 2] in ss3_map:
                        keys.append(ss3_map[raw[i + 2]])
                        i += 3
                        continue
                    i += 2
                    continue
                keys.append("ESC")
                i += 1
                continue
            ctrl_bytes = {
                9: "TAB",
                21: "CTRL_U",
                4: "CTRL_D",
                2: "CTRL_B",
                6: "CTRL_F",
            }
            if b in ctrl_bytes:
                keys.append(ctrl_bytes[b])
                i += 1
                continue
            if b in (13, 10):
                keys.append("ENTER")
                i += 1
                continue
            if b in (127, 8):
                keys.append("BACKSPACE")
                i += 1
                continue
            # Decode UTF-8 scalar cleanly
            end = i + 1
            if b >= 0xC0:
                if b < 0xE0:
                    end = min(n, i + 2)
                elif b < 0xF0:
                    end = min(n, i + 3)
                else:
                    end = min(n, i + 4)
            ch = raw[i:end].decode("utf-8", errors="ignore")
            if ch:
                keys.append(ch)
            i = end
        return keys

    def _read_key_posix(self, timeout: float) -> str | None:
        import select

        if self._key_queue:
            return self._key_queue.popleft()
        if self._posix_fd is None:
            if timeout > 0:
                time.sleep(timeout)
            return None
        try:
            ready, _, _ = select.select([self._posix_fd], [], [], timeout)
        except (OSError, ValueError):
            return None
        if not ready:
            return None
        try:
            raw = os.read(self._posix_fd, 128)
        except OSError:
            return None
        if not raw:
            return None
        self._key_queue.extend(self.parse_posix_keys(raw))
        return self._key_queue.popleft() if self._key_queue else None


@dataclass
class _SilencedStreamHandlers:
    """Temporarily detach console StreamHandlers while the TUI owns stdout."""

    removed: list[tuple[logging.Logger, logging.Handler]]

    def __enter__(self) -> _SilencedStreamHandlers:
        root = logging.getLogger()
        for lg in (root, logging.getLogger("slider")):
            for h in list(lg.handlers):
                if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
                    stream = getattr(h, "stream", None)
                    if stream in (sys.stdout, sys.stderr):
                        lg.removeHandler(h)
                        self.removed.append((lg, h))
        return self

    def __exit__(self, *_args: object) -> None:
        for lg, h in self.removed:
            if h not in lg.handlers:
                lg.addHandler(h)


class SliderTUI:
    """Interactive terminal dashboard: Info/QR <-> Live Logs <-> Clients + Command Bar."""

    def __init__(
        self,
        source: TuiDataSource,
        *,
        initial_view: str = "info",
        browser_opener: Callable[[str], Any] = webbrowser.open,
        clipboard_fn: Callable[[str], bool] = copy_text_to_clipboard,
        unicode_blocks: bool | None = None,
    ) -> None:
        self.source = source
        self.view = initial_view if initial_view in _TAB_ORDER else "info"
        self.log_level = "ALL"
        self.log_query = ""
        self.log_wrap = True
        self.log_x_offset = 0
        self.log_scroll_offset = 0
        self.log_has_older = False
        self.log_has_newer = False
        self.log_total_count = 0
        self._log_nav_request: str | None = None
        self._last_log_width = 80
        self._last_log_mod_w = 12
        self._last_log_total_rows = 0
        self._last_log_list_rows = 24
        self._last_entry_row_counts: dict[int, int] = {}
        self.selected_client_idx = 0
        self.command_active = False
        self.search_active = False
        self.pending_confirm: _ConfirmPrompt | None = None
        self.command_buf = ""
        self.status_message = ""
        self.status_expires_at = 0.0
        self._browser_opener = browser_opener
        self._clipboard_fn = clipboard_fn
        self._unicode = _supports_unicode_blocks() if unicode_blocks is None else unicode_blocks
        self._cached_qr_url = ""
        self._cached_qr_lines: list[str] = []
        self._last_client_count = -1
        self._last_locked_ip = ""
        self._should_exit = False
        self._detached = False

    @property
    def detached(self) -> bool:
        return self._detached

    def set_toast(self, msg: str, *, ttl_s: float = 5.0) -> None:
        self.status_message = msg
        self.status_expires_at = time.monotonic() + ttl_s

    def _reset_log_scroll(self) -> None:
        self.log_scroll_offset = 0
        if self.log_has_newer:
            self._log_nav_request = "live"

    def _step_tab(self, delta: int) -> bool:
        idx = _TAB_ORDER.index(self.view) if self.view in _TAB_ORDER else 0
        self.view = _TAB_ORDER[(idx + delta) % len(_TAB_ORDER)]
        if self.view == "logs":
            self._reset_log_scroll()
        return True

    def _filter_logs(self, logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        query = self.log_query.strip().lower()
        if not query:
            return logs
        out: list[dict[str, Any]] = []
        for entry in logs:
            haystack = (
                f"{entry.get('ts', '')} {entry.get('level', '')} "
                f"{entry.get('logger', '')} {entry.get('message', '')}"
            ).lower()
            if query in haystack:
                out.append(entry)
        return out

    def _get_qr_lines(self, url: str) -> list[str]:
        if not url or self.source.no_qr:
            return []
        if url != self._cached_qr_url:
            rendered = render_terminal_qr(url, unicode_blocks=self._unicode)
            self._cached_qr_url = url
            self._cached_qr_lines = rendered.splitlines() if rendered else []
        return self._cached_qr_lines

    def execute_command(self, raw_line: str) -> str:
        """Execute a host/control command entered in the command bar or CLI."""
        stripped = raw_line.strip().lstrip(":/")
        if not stripped:
            return ""
        try:
            parts = shlex.split(stripped)
        except ValueError as exc:
            return f"Parse error: {exc}"
        if not parts:
            return ""
        cmd = parts[0].lower()
        args = parts[1:]

        try:
            if cmd in ("help", "h", "?"):
                return (
                    "Commands: info|qr, logs [lvl], filter <txt>, clients, mode <m>, "
                    "mute/unmute <ip|all>, ban/unban <ip>, policy <p>, unlock, wrap|nowrap, "
                    "open, admin, copy, clear, quit (append '!' to skip confirm)"
                )
            if cmd in ("info", "qr"):
                self.view = "info"
                return "Switched to Info & QR view."
            if cmd in ("logs", "log"):
                self.view = "logs"
                self.log_scroll_offset = 0
                if args:
                    lvl = args[0].upper()
                    if lvl in LOG_LEVELS:
                        self.log_level = lvl
                    else:
                        return f"Unknown log level {args[0]!r}."
                return f"Showing Logs view ({self.log_level})."
            if cmd in ("filter", "search"):
                self.log_query = " ".join(args).strip()
                self.view = "logs"
                self.log_scroll_offset = 0
                if not self.log_query:
                    return "Cleared log search filter."
                return f"Filtering logs for {self.log_query!r}."
            if cmd in ("clients", "devices"):
                self.view = "clients"
                return "Showing Clients view."
            if cmd == "status":
                snap = self.source.get_snapshot()
                clients = [
                    c for c in snap.get("clients", []) if c.get("online") and c.get("role") != "host"
                ]
                lock_status = snap.get("authorized_ip") or ("Waiting" if snap.get("lock_ip") else "Off")
                return (
                    f"Mode: {snap.get('mode')} | Online: {len(clients)} "
                    f"(WS {snap.get('ws_clients', 0)}) | Lock: {lock_status}"
                )
            if cmd == "mode":
                if not args:
                    return "Usage: mode <presentation|remote|media|navigation|simple>"
                updated = self.source.set_mode(args[0])
                return f"Mode switched to '{updated}'."
            if cmd == "policy":
                if not args:
                    return "Usage: policy <allow|muted|reject>"
                updated = self.source.set_join_policy(args[0])
                return f"Join policy set to '{updated}'."
            if cmd in ("mute", "unmute"):
                if not args:
                    return f"Usage: {cmd} <ip|all>"
                return self.source.set_client_muted(args[0], cmd == "mute")
            if cmd in ("ban", "unban"):
                if not args:
                    return f"Usage: {cmd} <ip>"
                return self.source.set_client_banned(args[0], cmd == "ban")
            if cmd == "unlock":
                prev = self.source.release_ip_lock()
                return f"Released IP lock ({prev or 'none'})."
            if cmd in ("open", "remote"):
                self._browser_opener(self.source.remote_url)
                return f"Opened {self.source.remote_url}"
            if cmd == "admin":
                self._browser_opener(self.source.admin_url)
                return f"Opened {self.source.admin_url}"
            if cmd == "copy":
                ok = self._clipboard_fn(self.source.remote_url)
                return "Copied Remote URL to clipboard." if ok else "Clipboard helper unavailable."
            if cmd == "clear":
                cleared = self.source.clear_logs()
                self.log_scroll_offset = 0
                self.log_x_offset = 0
                self.log_has_older = False
                self.log_has_newer = False
                self._log_nav_request = "live"
                return f"Cleared {cleared} log entries."
            if cmd in ("wrap", "nowrap"):
                self.log_wrap = cmd == "wrap"
                self.log_x_offset = 0
                self.log_scroll_offset = 0
                self.view = "logs"
                return f"Log line wrap: {'ON' if self.log_wrap else 'OFF'}."
            if cmd in ("detach", "d"):
                if not self.source.supports_detach:
                    return "Detach only applies to 'slider attach'; use 'quit' to stop server."
                self._detached = True
                self._should_exit = True
                return "Detaching TUI (server continues running)."
            if cmd in ("q", "quit", "exit", "stop"):
                self._should_exit = True
                self.source.request_shutdown()
                return "Stopping server..."
        except ValueError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            return f"Command failed: {exc}"

        return f"Unknown command {cmd!r}. Type 'help'."

    def _ask_confirm(
        self,
        *,
        title: str,
        message: str,
        confirm_label: str,
        action: Callable[[], str],
    ) -> bool:
        self.pending_confirm = _ConfirmPrompt(
            title=title,
            message=message,
            confirm_label=confirm_label,
            action=action,
        )
        return True

    def _run_quit_action(self) -> str:
        self._should_exit = True
        self.source.request_shutdown()
        return "Stopping server..."

    def _submit_command_bar(self, raw_line: str) -> str:
        """Run `:command` from the interactive prompt, confirming destructive actions unless forced with `!`."""
        stripped = raw_line.strip().lstrip(":/")
        if not stripped:
            return ""
        try:
            parts = shlex.split(stripped)
        except ValueError as exc:
            return f"Parse error: {exc}"
        if not parts:
            return ""

        raw_cmd = parts[0].lower()
        forced = raw_cmd.endswith("!")
        cmd = raw_cmd[:-1] if forced else raw_cmd
        args = parts[1:]

        if not forced:
            if cmd in ("quit", "q", "exit", "stop"):
                target_desc = (
                    "Stop background Slider server and exit?"
                    if self.source.supports_detach
                    else "Stop Slider server and disconnect all clients?"
                )
                self._ask_confirm(
                    title="Confirm Stop Server",
                    message=target_desc,
                    confirm_label="Stop server",
                    action=self._run_quit_action,
                )
                return ""
            if cmd == "ban" and args:
                ip = args[0]
                self._ask_confirm(
                    title="Confirm Ban",
                    message=f"Ban client {ip} and drop its active connections?",
                    confirm_label="Ban IP",
                    action=lambda: self.execute_command(f"ban {shlex.quote(ip)}"),
                )
                return ""
            if cmd == "clear":
                self._ask_confirm(
                    title="Confirm Clear Logs",
                    message="Clear all buffered server log entries?",
                    confirm_label="Clear logs",
                    action=lambda: self.execute_command("clear"),
                )
                return ""
            if cmd == "mute" and args and args[0].lower() == "all":
                self._ask_confirm(
                    title="Confirm Mute All",
                    message="Mute input from all non-admin connected clients?",
                    confirm_label="Mute all",
                    action=lambda: self.execute_command("mute all"),
                )
                return ""
            if cmd == "unlock":
                self._ask_confirm(
                    title="Confirm Release IP Lock",
                    message="Release the current first-device IP lock so another phone can claim it?",
                    confirm_label="Release lock",
                    action=lambda: self.execute_command("unlock"),
                )
                return ""

        normalized = " ".join([cmd, *(shlex.quote(a) for a in args)])
        return self.execute_command(normalized)

    def handle_key(
        self, key: str, *, clients_count: int = 0, selected_client: dict[str, Any] | None = None
    ) -> bool:
        """Process a single keystroke; return True when an immediate redraw is needed."""
        if self.pending_confirm is not None:
            if key in ("y", "Y"):
                prompt = self.pending_confirm
                self.pending_confirm = None
                try:
                    msg = prompt.action()
                    if msg:
                        self.set_toast(msg)
                except Exception as exc:
                    self.set_toast(f"Action failed: {exc}")
                return True
            if key in ("n", "N", "ESC"):
                self.pending_confirm = None
                self.set_toast("Action cancelled.", ttl_s=3.0)
                return True
            return False

        if self.command_active or self.search_active:
            if key == "ESC":
                self.command_active = False
                self.search_active = False
                self.command_buf = ""
                return True
            if key == "ENTER":
                raw = self.command_buf
                was_search = self.search_active
                self.command_active = False
                self.search_active = False
                self.command_buf = ""
                if was_search:
                    self.log_query = raw.strip()
                    self.view = "logs"
                    self.log_scroll_offset = 0
                    self._log_nav_request = "live"
                    self.set_toast(
                        f"Log filter: {self.log_query!r}"
                        if self.log_query
                        else "Cleared log search filter."
                    )
                    return True
                msg = self._submit_command_bar(raw)
                if msg:
                    self.set_toast(msg)
                return True
            if key == "BACKSPACE":
                self.command_buf = self.command_buf[:-1]
                return True
            if len(key) == 1 and key.isprintable():
                self.command_buf += key
                return True
            return False

        if key == ":":
            self.command_active = True
            self.search_active = False
            self.command_buf = ""
            return True
        if key == "/":
            self.search_active = True
            self.command_active = False
            self.command_buf = self.log_query
            return True
        if key == "ESC" and self.view == "logs" and self.log_query:
            self.log_query = ""
            self.log_scroll_offset = 0
            self._log_nav_request = "live"
            self.set_toast("Cleared log search filter.")
            return True

        # Tab navigation via Arrows, Tab/Shift-Tab, Vim h/l, or number/letter direct keys
        if key in ("LEFT", "SHIFT_TAB", "h", "H"):
            return self._step_tab(-1)
        if key in ("RIGHT", "TAB", "l", "L"):
            return self._step_tab(1)
        if key in _TAB_HOTKEYS:
            self.view = _TAB_HOTKEYS[key]
            if self.view == "logs":
                self._reset_log_scroll()
            return True

        if key in ("o", "O"):
            self.set_toast(self.execute_command("open"))
            return True
        if key in ("a", "A"):
            self.set_toast(self.execute_command("admin"))
            return True
        if key in ("u", "U"):
            self.set_toast(self.execute_command("copy"))
            return True
        if key in ("q", "Q"):
            if self.source.supports_detach:
                self._detached = True
                self._should_exit = True
                return True
            return self._ask_confirm(
                title="Confirm Quit",
                message="Stop Slider server and disconnect all clients?",
                confirm_label="Stop server",
                action=self._run_quit_action,
            )
        if key in ("d", "D") and self.source.supports_detach:
            self._detached = True
            self._should_exit = True
            return True

        if self.view == "logs":
            if key in ("f", "F"):
                idx = LOG_LEVELS.index(self.log_level) if self.log_level in LOG_LEVELS else 0
                self.log_level = LOG_LEVELS[(idx + 1) % len(LOG_LEVELS)]
                self.log_scroll_offset = 0
                self.set_toast(f"Log filter: {self.log_level}")
                return True
            if key in ("w", "W"):
                self.log_wrap = not self.log_wrap
                self.log_x_offset = 0
                self.log_scroll_offset = 0
                self.set_toast(f"Log wrap: {'ON' if self.log_wrap else 'OFF'}")
                return True
            if key == "[":
                if not self.log_wrap and self.log_x_offset > 0:
                    self.log_x_offset = max(0, self.log_x_offset - 16)
                    return True
                return False
            if key == "]":
                self.log_wrap = False
                self.log_x_offset += 16
                return True
            if key in ("x", "X"):
                return self._ask_confirm(
                    title="Confirm Clear Logs",
                    message="Clear all buffered server log entries?",
                    confirm_label="Clear logs",
                    action=lambda: self.execute_command("clear"),
                )
            if key in ("UP", "k"):
                self.log_scroll_offset += 1
                return True
            if key in ("DOWN", "j"):
                self.log_scroll_offset = max(0, self.log_scroll_offset - 1)
                return True
            if key in ("PGUP", "K", "CTRL_U"):
                self.log_scroll_offset += 10
                return True
            if key in ("PGDN", "J", "CTRL_D"):
                self.log_scroll_offset = max(0, self.log_scroll_offset - 10)
                return True
            if key == "CTRL_B":
                self.log_scroll_offset += 20
                return True
            if key == "CTRL_F":
                self.log_scroll_offset = max(0, self.log_scroll_offset - 20)
                return True
            if key in ("HOME", "g"):
                self.log_scroll_offset = 10**9
                if self.log_has_older:
                    self._log_nav_request = "top"
                return True
            if key in ("END", "G"):
                self._reset_log_scroll()
                return True

        if self.view == "clients":
            if key in ("UP", "k") and clients_count > 0:
                self.selected_client_idx = max(0, self.selected_client_idx - 1)
                return True
            if key in ("DOWN", "j") and clients_count > 0:
                self.selected_client_idx = min(clients_count - 1, self.selected_client_idx + 1)
                return True
            if key in ("HOME", "g") and clients_count > 0:
                self.selected_client_idx = 0
                return True
            if key in ("END", "G") and clients_count > 0:
                self.selected_client_idx = clients_count - 1
                return True
            if key in ("m", "M") and selected_client and selected_client.get("ip"):
                ip = str(selected_client["ip"])
                target_muted = not bool(selected_client.get("muted"))
                cmd_name = "mute" if target_muted else "unmute"
                self.set_toast(self.execute_command(f"{cmd_name} {ip}"))
                return True
            if key in ("x", "X") and selected_client and selected_client.get("ip"):
                ip = str(selected_client["ip"])
                target_banned = not bool(selected_client.get("banned"))
                if target_banned:
                    return self._ask_confirm(
                        title="Confirm Ban",
                        message=f"Ban client {ip} and drop its active connections?",
                        confirm_label="Ban IP",
                        action=lambda: self.execute_command(f"ban {ip}"),
                    )
                self.set_toast(self.execute_command(f"unban {ip}"))
                return True

        return False

    def render_frame(
        self,
        *,
        width: int,
        height: int,
        snap: dict[str, Any],
        logs: list[dict[str, Any]],
    ) -> str:
        """Render one complete ANSI screen frame sized to *width* x *height*."""
        # Leave a crisp 2-column safety cushion so borders/hints never clip on rightmost cells.
        draw_w = max(36, width - 2)
        h = "─" if self._unicode else "-"
        dot_on = "*"
        dot_off = "o"
        clients = [c for c in snap.get("clients", []) if isinstance(c, dict)]
        online_remote = sum(1 for c in clients if c.get("online") and c.get("role") != "host")
        ws_count = int(snap.get("ws_clients", 0))
        locked_ip = str(snap.get("authorized_ip") or "")

        # Surface automatic connect notices without stealing the Info/QR screen
        if self._last_locked_ip != locked_ip and locked_ip:
            self.set_toast(f"Device connected & locked: {locked_ip}", ttl_s=6.0)
        elif self._last_client_count >= 0 and online_remote > self._last_client_count:
            self.set_toast(f"Client connected ({online_remote} online)", ttl_s=4.0)
        self._last_locked_ip = locked_ip
        self._last_client_count = online_remote

        lines: list[str] = []
        mode_name = str(snap.get("mode", "?")).upper()
        backend_name = str(snap.get("backend", "?"))
        if online_remote:
            conn_badge = (
                f"{_BG_BADGE_GREEN}{_BOLD} {dot_on} {online_remote} ONLINE (WS {ws_count}) {_RESET}"
            )
        else:
            conn_badge = f"{_DIM}{dot_off} Waiting (0 online){_RESET}"

        top_title = (
            f"{_BG_ACCENT}{_BOLD} Slider v{__version__} {_RESET} "
            f"{_CYAN}{_BOLD}[{mode_name}]{_RESET} "
            f"{_DIM}|{_RESET} {backend_name}  "
            f"{conn_badge}"
        )
        lines.append(_clip_line(top_title, draw_w))

        def _tab(tab_id: str, label: str) -> str:
            if self.view == tab_id:
                return f"{_BG_ACCENT}{_BOLD} {label} {_RESET}"
            return f"{_BG_TAB} {label} {_RESET}"

        log_count = snap.get("log_count", len(logs))
        tab_labels = {
            "info": "1 Info/QR",
            "logs": f"2 Logs ({log_count})" if not self.log_query else f"2 Logs ({log_count}|/)",
            "clients": f"3 Clients ({len(clients)})",
        }
        tabs_left = "  ".join(_tab(spec.tab_id, tab_labels[spec.tab_id]) for spec in _TABS)
        tab_cue = f"{_DIM}< h/Left  Tabs  l/Right >{_RESET}"
        gap = draw_w - _ansi_len(tabs_left) - _ansi_len(tab_cue)
        if gap >= 2:
            lines.append(tabs_left + (" " * gap) + tab_cue)
        else:
            lines.append(_clip_line(tabs_left, draw_w))
        lines.append(_DIM + (h * draw_w) + _RESET)

        now = time.monotonic()
        active_toast = (
            self.status_message if (self.status_message and now < self.status_expires_at) else ""
        )
        footer_rows = 3 if active_toast else 2
        body_height = max(4, height - len(lines) - footer_rows)

        if self.view == "info":
            body_lines = self._render_info_view(draw_w, body_height, snap)
        elif self.view == "logs":
            body_lines = self._render_logs_view(draw_w, body_height, logs)
        else:
            body_lines = self._render_clients_view(draw_w, body_height, clients)

        while len(body_lines) < body_height:
            body_lines.append("")
        body_lines = body_lines[:body_height]
        if self.pending_confirm is not None:
            body_lines = _overlay_confirm_dialog(
                body_lines,
                draw_w,
                self.pending_confirm,
                unicode_box=self._unicode,
            )
        lines.extend(body_lines)

        lines.append(_DIM + (h * draw_w) + _RESET)
        if active_toast:
            lines.append(_clip_line(f"{_YELLOW}{_BOLD}{dot_on} {active_toast}{_RESET}", draw_w))

        cursor = "\x1b[7m \x1b[0m"
        if self.pending_confirm is not None:
            lines.append(
                _clip_line(
                    f"{_YELLOW}{_BOLD}Confirmation required:{_RESET} [y] {self.pending_confirm.confirm_label} | [n / Esc] Cancel",
                    draw_w,
                )
            )
        elif self.command_active:
            left_p = f"{_BOLD}{_CYAN}:{_RESET} {self.command_buf}{cursor}"
            right_p = f"{_DIM}Enter Run | Esc Cancel | :help{_RESET}"
            p_gap = draw_w - _ansi_len(left_p) - _ansi_len(right_p)
            lines.append(left_p + (" " * p_gap) + right_p if p_gap >= 2 else _clip_line(left_p, draw_w))
        elif self.search_active:
            left_p = f"{_BOLD}{_YELLOW}/{_RESET} {self.command_buf}{cursor}"
            right_p = f"{_DIM}Enter Filter Logs | Esc Cancel{_RESET}"
            p_gap = draw_w - _ansi_len(left_p) - _ansi_len(right_p)
            lines.append(left_p + (" " * p_gap) + right_p if p_gap >= 2 else _clip_line(left_p, draw_w))
        else:
            detach_hint = " | [d/q] Detach" if self.source.supports_detach else " | [q] Quit"
            if self.view == "logs":
                wrap_lbl = "Wrap:ON" if self.log_wrap else f"Pan:+{self.log_x_offset}"
                hints = (
                    f"[h/l <-/->] Tabs | [j/k] Scroll | [g/G] Top/Live | [w] {wrap_lbl} | [[/]] Pan | "
                    f"[f] Lvl:{self.log_level} | [/] Search | [x] Clear{detach_hint}"
                )
            elif self.view == "clients":
                hints = (
                    f"[h/l <-/->] Tabs | [j/k] Select | [g/G] Top/End | [m] Mute | [x] Ban | "
                    f"[:] Cmd{detach_hint}"
                )
            else:
                hints = (
                    f"[h/l <-/->] Tabs | [1-3] Jump | [o] Open | [a] Admin | [u] Copy URL | "
                    f"[:] Cmd | [/] Logs{detach_hint}"
                )
            lines.append(_clip_line(f"{_DIM}{hints}{_RESET}", draw_w))

        return "\x1b[H" + "\n".join(f"{line}\x1b[K" for line in lines[:height]) + "\x1b[J"

    def _build_session_info_lines(self, snap: dict[str, Any]) -> list[str]:
        remote_url = str(snap.get("invite_url") or self.source.remote_url)
        admin_url = f"{remote_url.rstrip('/')}/admin"
        lock_enabled = bool(snap.get("lock_ip", True))
        locked_ip = str(snap.get("authorized_ip") or "")
        if lock_enabled and locked_ip:
            lock_str = f"{_GREEN}* Locked to {locked_ip}{_RESET}"
        elif lock_enabled:
            lock_str = f"{_YELLOW}~ Waiting for 1st phone{_RESET}"
        else:
            lock_str = f"{_CYAN}+ Multi-device (--no-ip-lock){_RESET}"

        tls_fp = str(snap.get("tls_sha256") or "")
        join_policy = snap.get("join_policy", "allow")
        admin_mode = snap.get("admin_mode", "first")
        out: list[str] = [
            f"{_BOLD}Remote URL:{_RESET}  {_BRIGHT_CYAN}{remote_url}{_RESET}",
            f"{_BOLD}Admin URL:{_RESET}   {_BLUE}{admin_url}{_RESET}",
            f"{_BOLD}IP Lock:{_RESET}     {lock_str}",
            f"{_BOLD}Access:{_RESET}      Join={join_policy}  |  Admin={admin_mode}",
        ]
        if tls_fp:
            out.append(f"{_BOLD}TLS SHA-256:{_RESET} {_DIM}{tls_fp}{_RESET}")
        hs = snap.get("hotspot") or (
            {"ssid": self.source.hotspot_ssid, "password": self.source.hotspot_password}
            if self.source.hotspot_ssid
            else None
        )
        if isinstance(hs, dict) and hs.get("ssid"):
            hs_ssid = hs.get("ssid")
            hs_ap = hs.get("ap_ip", "")
            out.append(f"{_BOLD}Hotspot:{_RESET}     SSID={hs_ssid}  |  AP={hs_ap}")

        pres = snap.get("presentation")
        win = snap.get("window") or {}
        if isinstance(pres, dict):
            s_tot = pres.get("total_slides")
            s_cur = pres.get("current_slide", 1)
            slide_info = f"Slide {s_cur}/{s_tot}" if s_tot else f"Slide {s_cur}"
            win_title = str(win.get("title") or pres.get("deck") or "").strip()
            dash = "—" if self._unicode else "-"
            focus_txt = f"{slide_info} {dash} {win_title}" if win_title else slide_info
            out.append(f"{_BOLD}Deck/Focus:{_RESET}  {focus_txt}")
        return out

    def _render_info_view(self, width: int, body_height: int, snap: dict[str, Any]) -> list[str]:
        remote_url = str(snap.get("invite_url") or self.source.remote_url)
        info_lines = self._build_session_info_lines(snap)
        qr_lines = self._get_qr_lines(remote_url)

        if self.source.no_qr:
            card = _box_card(
                "Connection & Session",
                [*info_lines, "", f"{_DIM}QR display disabled (--no-qr).{_RESET}"],
                width,
                unicode_box=self._unicode,
            )
            return card

        if not qr_lines:
            card = _box_card(
                "Connection & Session",
                [
                    *info_lines,
                    "",
                    f"{_YELLOW}QR unavailable (URL exceeds encoder capacity).{_RESET}",
                ],
                width,
                unicode_box=self._unicode,
            )
            return card

        qr_inner_w = max(len(line) for line in qr_lines)
        qr_card_w = qr_inner_w + 4
        # Side-by-side cards only when left card can show the full Remote URL cleanly without clipping
        min_left_w = max(56, len(remote_url) + 18)
        if width >= qr_card_w + min_left_w + 2 and body_height >= len(qr_lines) + 2:
            left_w = width - qr_card_w - 2
            left_card = _box_card(
                "Connection & Session",
                info_lines,
                left_w,
                unicode_box=self._unicode,
            )
            right_card = _box_card(
                "Scan on Phone",
                qr_lines,
                qr_card_w,
                unicode_box=self._unicode,
                title_color=_GREEN,
            )
            action_rows = [
                f"{_BOLD}[<-/-> h/l]{_RESET} Switch Tabs  {_BOLD}[1..3]{_RESET} Jump Tab",
                f"{_BOLD}[o]{_RESET} Open Remote        {_BOLD}[a]{_RESET} Open Admin",
                f"{_BOLD}[u]{_RESET} Copy URL           {_BOLD}[/]{_RESET} Search Logs",
                f"{_BOLD}[:]{_RESET} Run Command        {_BOLD}[{'d/q' if self.source.supports_detach else 'q'}]{_RESET} {'Detach' if self.source.supports_detach else 'Quit'}",
            ]
            if len(right_card) >= len(left_card) + len(action_rows) + 3:
                left_card.append("")
                left_card.extend(
                    _box_card(
                        "Quick Actions",
                        action_rows,
                        left_w,
                        unicode_box=self._unicode,
                        title_color=_YELLOW,
                    )
                )
            rows = max(len(left_card), len(right_card))
            combined: list[str] = []
            blank_left = " " * left_w
            for r in range(rows):
                l_part = _pad_ansi(left_card[r], left_w) if r < len(left_card) else blank_left
                r_part = right_card[r] if r < len(right_card) else ""
                combined.append(f"{l_part}  {r_part}".rstrip())
            return combined

        avail_qr_rows = max(0, body_height - (len(info_lines) + 4))
        if avail_qr_rows < len(qr_lines):
            hint = (
                f"Terminal height too small for full QR ({len(qr_lines)} rows needed) — press [o] Open"
            )
            card_title = (
                f"Connection & Session · {hint}"
                if len(info_lines) + 2 >= body_height
                else "Connection & Session"
            )
            out = _box_card(
                card_title,
                info_lines,
                width,
                unicode_box=self._unicode,
            )
            if len(out) < body_height:
                out.append(_clip_line(f"{_YELLOW}{hint}{_RESET}", width))
            return out

        out = _box_card(
            "Connection & Session",
            info_lines,
            width,
            unicode_box=self._unicode,
        )

        qr_box = _box_card(
            "Scan QR Code",
            qr_lines,
            min(width, qr_card_w),
            unicode_box=self._unicode,
            title_color=_GREEN,
        )
        left_pad = " " * max(0, (width - min(width, qr_card_w)) // 2)
        for qline in qr_box:
            out.append(_clip_line(f"{left_pad}{qline}", width))
        return out

    def _format_log_entry(self, entry: dict[str, Any], width: int, mod_col_w: int) -> list[str]:
        level_colors = {
            "DEBUG": _DIM,
            "INFO": _GREEN,
            "WARNING": _YELLOW,
            "ERROR": _RED,
            "CRITICAL": _RED,
        }
        ts = str(entry.get("ts", ""))
        lvl = str(entry.get("level", "INFO"))
        mod = str(entry.get("logger", "") or "-")
        msg = str(entry.get("message", ""))
        clr = level_colors.get(lvl, "")
        lvl_tag = f"[{lvl[:5]:5s}]"
        mod_pad = mod + (" " * max(0, mod_col_w - _display_width(mod)))
        prefix = f"{_DIM}{ts:8s}{_RESET} {clr}{lvl_tag}{_RESET} {_CYAN}{mod_pad}{_RESET} "
        prefix_w = _ansi_len(prefix)

        if not self.log_wrap:
            msg_w = max(8, width - prefix_w)
            if width - prefix_w < 16:
                return [
                    _clip_line(prefix.rstrip(), width),
                    "  " + _slice_cells(msg, self.log_x_offset, max(8, width - 2)),
                ]
            return [_clip_line(prefix + _slice_cells(msg, self.log_x_offset, msg_w), width)]

        out_lines: list[str] = []
        msg_avail = width - prefix_w
        if msg_avail >= 24:
            wrapped = _wrap_cells(msg, msg_avail)
            cont_indent = (" " * min(17, prefix_w)) + f"{_DIM}|{_RESET} "
            cont_avail = max(12, width - _ansi_len(cont_indent))
            out_lines.append(_clip_line(prefix + wrapped[0], width))
            if len(wrapped) > 1:
                rest_text = " ".join(wrapped[1:]) if "\n" not in msg else "\n".join(wrapped[1:])
                for cont in _wrap_cells(rest_text, cont_avail):
                    out_lines.append(_clip_line(cont_indent + cont, width))
        else:
            out_lines.append(_clip_line(prefix.rstrip(), width))
            for cont in _wrap_cells(msg, max(12, width - 2)):
                out_lines.append(_clip_line("  " + cont, width))
        return out_lines

    def count_entry_rows(self, entries: list[dict[str, Any]]) -> int:
        """Count wrapped visual lines *entries* would occupy at the latest log viewport width."""
        return sum(
            len(self._format_log_entry(e, self._last_log_width, self._last_log_mod_w)) for e in entries
        )

    def _render_logs_view(self, width: int, body_height: int, logs: list[dict[str, Any]]) -> list[str]:
        filtered = self._filter_logs(logs)
        pills = []
        for lvl in LOG_LEVELS:
            short = LOG_LEVEL_BADGES[lvl]
            if lvl == self.log_level:
                pills.append(f"{_BG_ACCENT}{_BOLD} {short} {_RESET}")
            else:
                pills.append(f"{_DIM}[{short}]{_RESET}")
        lvl_bar = " ".join(pills)
        query_chip = f"  {_BG_BADGE_YELLOW} /{self.log_query} {_RESET}" if self.log_query else ""
        if self.log_scroll_offset == 0 and not self.log_has_newer:
            tail_badge = f"{_BRIGHT_GREEN}[LIVE]{_RESET}"
        elif self.log_has_newer:
            tail_badge = f"{_YELLOW}[HIST +{self.log_scroll_offset}]{_RESET}"
        elif self.log_has_older:
            tail_badge = f"{_YELLOW}[+{self.log_scroll_offset} ^more]{_RESET}"
        else:
            tail_badge = f"{_YELLOW}[+{self.log_scroll_offset}]{_RESET}"
        mode_badge = (
            f"{_DIM}WRAP{_RESET}"
            if self.log_wrap
            else (
                f"{_YELLOW}PAN+{self.log_x_offset}{_RESET}"
                if self.log_x_offset
                else f"{_DIM}1-LINE{_RESET}"
            )
        )
        total_hint = (
            f"{len(filtered)}/{self.log_total_count}"
            if (not self.log_query and self.log_total_count > len(filtered))
            else f"{len(filtered)}"
        )
        left_hdr = (
            f"{_BOLD}Server Logs{_RESET}  {lvl_bar}{query_chip}  "
            f"{_DIM}({total_hint}){_RESET}  {mode_badge}"
        )
        hdr_gap = width - _ansi_len(left_hdr) - _ansi_len(tail_badge)
        header = (
            left_hdr + (" " * hdr_gap) + tail_badge
            if hdr_gap >= 2
            else _clip_line(f"{left_hdr} {tail_badge}", width)
        )

        list_rows = max(1, body_height - 1)
        self._last_log_width = width
        self._last_log_list_rows = list_rows
        if not filtered:
            self._last_log_total_rows = 0
            self._last_entry_row_counts = {}
            if self.log_query:
                empty_msg = f"No log entries matching level={self.log_level!r} and /{self.log_query}. Press [Esc] to clear search."
            else:
                empty_msg = f"No log entries matching '{self.log_level}' yet."
            return [header, f"{_DIM}{empty_msg}{_RESET}"]

        mod_col_w = min(
            28, max((_display_width(str(e.get("logger") or "-")) for e in filtered), default=10)
        )
        self._last_log_mod_w = mod_col_w
        visual_lines: list[str] = []
        row_counts: dict[int, int] = {}
        for entry in filtered:
            lines_for_entry = self._format_log_entry(entry, width, mod_col_w)
            seq_key = int(entry.get("seq", entry.get("id", 0)) or 0)
            if seq_key:
                row_counts[seq_key] = len(lines_for_entry)
            visual_lines.extend(lines_for_entry)

        total = len(visual_lines)
        max_offset = max(0, total - list_rows)
        self.log_scroll_offset = min(self.log_scroll_offset, max_offset)
        self._last_log_total_rows = total
        self._last_entry_row_counts = row_counts
        end_idx = total - self.log_scroll_offset
        start_idx = max(0, end_idx - list_rows)
        return [header, *visual_lines[start_idx:end_idx]]

    def _render_clients_view(
        self, width: int, body_height: int, clients: list[dict[str, Any]]
    ) -> list[str]:
        muted_n = sum(1 for c in clients if c.get("muted"))
        banned_n = sum(1 for c in clients if c.get("banned"))
        header = _clip_line(
            f"{_BOLD}Clients ({len(clients)}){_RESET}  "
            f"{_YELLOW}muted:{muted_n}{_RESET}  {_RED}banned:{banned_n}{_RESET}  "
            f"{_DIM}| j/k/Up/Down Select | m Mute | x Ban{_RESET}",
            width,
        )
        if not clients:
            return [header, f"{_DIM}No connected or observed clients yet.{_RESET}"]

        h_line = "─" if self._unicode else "-"
        col_hdr = _clip_line(
            f"{_DIM}  {'IP Address':15s} {'Hostname':14s} {'MAC Address':17s} "
            f"{'Link':5s} {'Role':6s} {'Flags':11s} {'Last Action'}{_RESET}",
            width,
        )
        list_rows = max(1, body_height - 3)
        self.selected_client_idx = max(0, min(self.selected_client_idx, len(clients) - 1))
        start_idx = max(0, self.selected_client_idx - list_rows + 1)
        end_idx = min(len(clients), start_idx + list_rows)
        out = [header, col_hdr, _DIM + (h_line * min(width, 90)) + _RESET]
        arrow = ">"
        for idx in range(start_idx, end_idx):
            c = clients[idx]
            is_sel = idx == self.selected_client_idx
            prefix = arrow if is_sel else " "
            ip = str(c.get("ip", "?"))
            host = str(c.get("hostname") or "-")
            mac = str(c.get("mac") or "-")
            role = str(c.get("role", "client"))
            online = bool(c.get("online"))
            tx = "WS" if c.get("ws") else ("HTTP" if online else "Left")
            flags = []
            if c.get("muted"):
                flags.append("MUTED")
            if c.get("banned"):
                flags.append("BANNED")
            if c.get("trusted"):
                flags.append("TRUSTED")
            flag_str = ",".join(flags) if flags else "OK"
            last_act = str(c.get("last_action") or "-")
            row = f"{prefix} {ip:15s} {host[:14]:14s} {mac:17s} {tx:5s} {role:6s} {flag_str:11s} {last_act}"
            if is_sel:
                out.append(_clip_line(f"{_BG_ROW_SEL}{_BOLD}{row}{_RESET}", width))
            elif c.get("banned"):
                out.append(_clip_line(f"{_RED}{row}{_RESET}", width))
            elif c.get("muted"):
                out.append(_clip_line(f"{_YELLOW}{row}{_RESET}", width))
            elif online:
                out.append(_clip_line(f"{_GREEN}{row}{_RESET}", width))
            else:
                out.append(_clip_line(f"{_DIM}{row}{_RESET}", width))
        return out


TUI_LOG_WINDOW_SIZE = 500
TUI_LOG_PAGE_SIZE = 250


class _PagedLogWindow:
    """Bounded sliding log window that lazily pages older/newer history into constant TUI RAM."""

    def __init__(
        self,
        *,
        window_size: int = TUI_LOG_WINDOW_SIZE,
        page_size: int = TUI_LOG_PAGE_SIZE,
    ) -> None:
        self.window_size = max(20, window_size)
        self.page_size = max(10, min(self.window_size, page_size))
        self.entries: list[dict[str, Any]] = []
        self.has_older = False
        self.has_newer = False
        self.total_count = 0
        self.latest_seq = 0
        self.generation = -1
        self._level = ""
        self._query = ""

    def _apply_reset_page(self, page: dict[str, Any], *, level: str, query: str) -> None:
        self.entries = list(page.get("entries") or [])[-self.window_size :]
        self.has_older = bool(page.get("has_older", False))
        self.has_newer = bool(page.get("has_newer", False))
        self.total_count = int(page.get("total_count", len(self.entries)))
        self.latest_seq = int(page.get("latest_seq", 0))
        self.generation = int(page.get("generation", 0))
        self._level = level
        self._query = query

    def sync(self, source: TuiDataSource, tui: SliderTUI) -> list[dict[str, Any]]:
        """Update bounded log slice for *tui* via incremental tailing or bidirectional paging."""
        page_fn = getattr(source, "get_logs_page", None)
        if not callable(page_fn):
            rows, _ = source.get_logs(since=0, min_level=tui.log_level, limit=self.window_size)
            self.entries = list(rows)[-self.window_size :]
            tui.log_has_older = False
            tui.log_has_newer = False
            tui.log_total_count = len(self.entries)
            return self.entries

        level = tui.log_level
        query = tui.log_query
        nav = tui._log_nav_request
        tui._log_nav_request = None

        if nav == "top":
            page = page_fn(from_start=True, min_level=level, query=query, limit=self.page_size)
            self._apply_reset_page(page, level=level, query=query)
            tui.log_scroll_offset = 10**9
        elif nav == "live" or level != self._level or query != self._query or self.generation < 0:
            page = page_fn(since=0, min_level=level, query=query, limit=self.page_size)
            self._apply_reset_page(page, level=level, query=query)
        elif (
            self.has_older
            and self.entries
            and tui.log_scroll_offset > 0
            and (tui._last_log_total_rows - tui.log_scroll_offset - tui._last_log_list_rows) <= 15
        ):
            oldest_seq = int(self.entries[0].get("seq", 0))
            page = page_fn(before=oldest_seq, min_level=level, query=query, limit=self.page_size)
            older = list(page.get("entries") or [])
            self.has_older = bool(page.get("has_older", False))
            self.total_count = int(page.get("total_count", self.total_count))
            if older:
                self.entries = older + self.entries
                if len(self.entries) > self.window_size:
                    dropped = self.entries[self.window_size :]
                    self.entries = self.entries[: self.window_size]
                    self.has_newer = True
                    dropped_rows = sum(
                        tui._last_entry_row_counts.get(int(e.get("seq", 0)), 1) for e in dropped
                    )
                    tui.log_scroll_offset = max(0, tui.log_scroll_offset - dropped_rows)
        elif self.has_newer and self.entries and tui.log_scroll_offset <= 15:
            newest_seq = int(self.entries[-1].get("seq", 0))
            page = page_fn(
                since=newest_seq,
                from_start=True,
                min_level=level,
                query=query,
                limit=self.page_size,
            )
            newer = list(page.get("entries") or [])
            self.has_newer = bool(page.get("has_newer", False))
            self.total_count = int(page.get("total_count", self.total_count))
            self.latest_seq = max(self.latest_seq, int(page.get("latest_seq", self.latest_seq)))
            if newer:
                added_rows = tui.count_entry_rows(newer)
                self.entries.extend(newer)
                tui.log_scroll_offset += added_rows
                if len(self.entries) > self.window_size:
                    self.entries = self.entries[-self.window_size :]
                    self.has_older = True
        elif not self.has_newer:
            page = page_fn(since=self.latest_seq, min_level=level, query=query, limit=self.page_size)
            gen = int(page.get("generation", self.generation))
            if gen != self.generation:
                reset_page = page_fn(since=0, min_level=level, query=query, limit=self.page_size)
                self._apply_reset_page(reset_page, level=level, query=query)
                tui.log_scroll_offset = 0
            else:
                last_seq = int(self.entries[-1].get("seq", 0)) if self.entries else 0
                new_entries = [e for e in (page.get("entries") or []) if int(e.get("seq", 0)) > last_seq]
                self.total_count = int(page.get("total_count", self.total_count))
                self.latest_seq = max(self.latest_seq, int(page.get("latest_seq", self.latest_seq)))
                if new_entries:
                    if tui.log_scroll_offset > 0:
                        tui.log_scroll_offset += tui.count_entry_rows(new_entries)
                    self.entries.extend(new_entries)
                    if len(self.entries) > self.window_size:
                        self.entries = self.entries[-self.window_size :]
                        self.has_older = True

        tui.log_has_older = self.has_older
        tui.log_has_newer = self.has_newer
        tui.log_total_count = self.total_count
        return self.entries


def run_tui_loop(
    source: TuiDataSource,
    *,
    initial_view: str = "info",
    console: _ConsoleIO | None = None,
    stop_event: Any = None,
    tick_fn: Callable[[], None] | None = None,
    silence_logging: bool = True,
    refresh_interval_s: float = 0.4,
) -> bool:
    """Run the interactive TUI event loop cleanly; return True if detached rather than stopping."""
    tui = SliderTUI(source, initial_view=initial_view)
    log_window = _PagedLogWindow()
    io_ctx = console or _ConsoleIO()
    silencer_ctx = _SilencedStreamHandlers([]) if silence_logging else contextlib.nullcontext()

    with silencer_ctx, io_ctx as term:
        last_refresh = 0.0
        cached_snap: dict[str, Any] = {}
        cached_logs: list[dict[str, Any]] = []
        dirty = True

        while not tui._should_exit:
            if stop_event is not None and stop_event.is_set():
                break
            if tick_fn is not None:
                tick_fn()
            if term.consume_resize():
                dirty = True
            now = time.monotonic()
            if dirty or (now - last_refresh) >= refresh_interval_s:
                try:
                    cached_snap = source.get_snapshot()
                    if tui.view == "logs":
                        cached_logs = log_window.sync(source, tui)
                except Exception as exc:
                    tui.set_toast(f"Connection error: {exc}", ttl_s=3.0)
                    if source.supports_detach:
                        tui._detached = True
                        break
                last_refresh = now
                w, h = term.terminal_size()
                frame = tui.render_frame(width=w, height=h, snap=cached_snap, logs=cached_logs)
                term.out.write(frame)
                term.out.flush()
                dirty = False

            key = term.read_key(timeout=0.08)
            while key is not None and not tui._should_exit:
                clients = [c for c in cached_snap.get("clients", []) if isinstance(c, dict)]
                sel = (
                    clients[tui.selected_client_idx]
                    if clients and 0 <= tui.selected_client_idx < len(clients)
                    else None
                )
                if tui.handle_key(key, clients_count=len(clients), selected_client=sel):
                    dirty = True
                if tui._should_exit:
                    break
                key = term.read_key(timeout=0.0)
    return tui.detached
