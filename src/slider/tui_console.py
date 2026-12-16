"""Cross-platform ANSI cell layout, box drawing, and raw console I/O for Slider TUI."""

from __future__ import annotations

from collections import deque
import contextlib
from dataclasses import dataclass
import importlib
import logging
import os
import re
import shutil
import signal
import sys
import time
from typing import IO, Any
import unicodedata

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SGR_TOKEN_RE = re.compile(r"(\x1b\[[0-9;]*m)")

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
    out.extend(
        f"{border_color}{v}{_RESET} {_pad_ansi(line, inner_w)} {border_color}{v}{_RESET}"
        for line in inner_lines
    )
    out.append(f"{border_color}{bl}{h * (w - 2)}{br}{_RESET}")
    return out


_CSI_SEQS: tuple[tuple[str, str], ...] = (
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
)

_SS3_MAP: dict[int, str] = {
    ord("A"): "UP",
    ord("B"): "DOWN",
    ord("C"): "RIGHT",
    ord("D"): "LEFT",
    ord("H"): "HOME",
    ord("F"): "END",
}

_CTRL_BYTES: dict[int, str] = {
    9: "TAB",
    21: "CTRL_U",
    4: "CTRL_D",
    2: "CTRL_B",
    6: "CTRL_F",
}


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
        self._pending_bytes: bytes = b""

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
    def parse_posix_keys_buffered(
        raw: bytes, *, flush_incomplete: bool = False
    ) -> tuple[list[str], bytes]:
        """Parse POSIX terminal bytes, returning ``(keys, leftover_incomplete_bytes)``."""
        keys: list[str] = []
        i = 0
        n = len(raw)
        while i < n:
            b = raw[i]
            if b == 0x1B:
                if i + 1 == n:
                    if not flush_incomplete:
                        return keys, raw[i:]
                    keys.append("ESC")
                    i += 1
                    continue
                nxt = raw[i + 1]
                if nxt == ord("["):
                    if i + 2 >= n:
                        if not flush_incomplete:
                            return keys, raw[i:]
                        i += 2
                        continue
                    tail = raw[i + 2 : i + 8].decode("ascii", errors="ignore")
                    matched = None
                    step = 0
                    for seq, name in _CSI_SEQS:
                        if tail.startswith(seq):
                            matched = name
                            step = 2 + len(seq)
                            break
                    if matched is not None:
                        keys.append(matched)
                        i += step
                        continue
                    j = i + 2
                    while j < n and not (0x40 <= raw[j] <= 0x7E):
                        j += 1
                    if j >= n and not flush_incomplete and (n - i) < 12:
                        return keys, raw[i:]
                    i = min(n, j + 1)
                    continue
                if nxt == ord("O"):
                    if i + 2 >= n:
                        if not flush_incomplete:
                            return keys, raw[i:]
                        i += 2
                        continue
                    if raw[i + 2] in _SS3_MAP:
                        keys.append(_SS3_MAP[raw[i + 2]])
                        i += 3
                        continue
                    i += 2
                    continue
                keys.append("ESC")
                i += 1
                continue
            if b in _CTRL_BYTES:
                keys.append(_CTRL_BYTES[b])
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
            needed = 1
            if b >= 0xC0:
                if b < 0xE0:
                    needed = 2
                elif b < 0xF0:
                    needed = 3
                else:
                    needed = 4
            if i + needed > n:
                if not flush_incomplete:
                    return keys, raw[i:]
                needed = n - i
            ch = raw[i : i + needed].decode("utf-8", errors="ignore")
            if ch:
                keys.append(ch)
            i += needed
        return keys, b""

    @classmethod
    def parse_posix_keys(cls, raw: bytes) -> list[str]:
        """Parse a complete chunk of POSIX terminal bytes (pasted text + ANSI/SS3/Ctrl sequences)."""
        keys, _ = cls.parse_posix_keys_buffered(raw, flush_incomplete=True)
        return keys

    def _read_key_posix(self, timeout: float) -> str | None:
        import select

        if self._key_queue:
            return self._key_queue.popleft()
        if self._posix_fd is None:
            if timeout > 0:
                time.sleep(timeout)
            return None
        wait_t = min(timeout, 0.025) if self._pending_bytes else timeout
        try:
            ready, _, _ = select.select([self._posix_fd], [], [], wait_t)
        except (OSError, ValueError):
            return None
        if not ready:
            if self._pending_bytes:
                flushed, _ = self.parse_posix_keys_buffered(self._pending_bytes, flush_incomplete=True)
                self._pending_bytes = b""
                self._key_queue.extend(flushed)
                return self._key_queue.popleft() if self._key_queue else None
            return None
        try:
            raw = os.read(self._posix_fd, 128)
        except OSError:
            return None
        if not raw:
            return None
        combined = self._pending_bytes + raw
        keys, leftover = self.parse_posix_keys_buffered(combined, flush_incomplete=False)
        self._pending_bytes = leftover
        self._key_queue.extend(keys)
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
