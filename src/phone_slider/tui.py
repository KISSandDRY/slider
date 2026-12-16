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
import webbrowser

from . import __version__
from .config import PROFILE_ALIASES
from .network import _supports_unicode_blocks, render_terminal_qr
from .tray import copy_text_to_clipboard

if TYPE_CHECKING:
    from .server import PhoneSliderHTTPServer

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_LOG_LEVEL_CYCLE = ("ALL", "INFO", "WARNING", "ERROR", "DEBUG")

_CSI = "\x1b["
_RESET = "\x1b[0m"
_BOLD = "\x1b[1m"
_DIM = "\x1b[2m"
_CYAN = "\x1b[36m"
_BLUE = "\x1b[34m"
_GREEN = "\x1b[32m"
_YELLOW = "\x1b[33m"
_RED = "\x1b[31m"
_BG_ACCENT = "\x1b[44;97m"
_BG_TAB = "\x1b[48;5;237;97m"


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _clip_line(text: str, max_width: int) -> str:
    """Clip *text* preserving whole characters to fit terminal width safely."""
    if max_width <= 0:
        return ""
    plain = _strip_ansi(text)
    if len(plain) <= max_width:
        return text
    if plain == text:
        return text[: max(0, max_width - 1)] + ("…" if max_width > 1 else "")
    return plain[: max(0, max_width - 1)] + ("…" if max_width > 1 else "")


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

    def set_profile(self, profile: str) -> str: ...

    def set_join_policy(self, policy: str) -> str: ...

    def set_client_muted(self, target: str, muted: bool) -> str: ...

    def set_client_banned(self, ip: str, banned: bool) -> str: ...

    def release_ip_lock(self) -> str | None: ...

    def request_shutdown(self) -> None: ...


class DirectStateSource:
    """In-process ``TuiDataSource`` wrapping a running ``PhoneSliderHTTPServer``."""

    def __init__(
        self,
        server: PhoneSliderHTTPServer,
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

    def get_logs(
        self, *, since: int = 0, min_level: str = "ALL", limit: int = 300
    ) -> tuple[list[dict[str, Any]], int]:
        return self._server.state.log_buffer.snapshot(since=since, min_level=min_level, limit=limit)

    def clear_logs(self) -> int:
        return self._server.state.log_buffer.clear()

    def set_profile(self, profile: str) -> str:
        resolved = PROFILE_ALIASES.get(profile.strip().lower(), profile.strip().lower())
        return self._server.state.set_profile(resolved)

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
                        "I": "PGUP",
                        "Q": "PGDN",
                        "G": "HOME",
                        "O": "END",
                    }.get(ext)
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
        """Parse a chunk of POSIX terminal bytes (pasted text + ANSI arrow/page sequences)."""
        keys: list[str] = []
        i = 0
        n = len(raw)
        while i < n:
            b = raw[i]
            if b == 0x1B:
                if i + 1 < n and raw[i + 1] == ord("["):
                    tail = raw[i + 2 : i + 6].decode("ascii", errors="ignore")
                    matched = None
                    step = 0
                    for seq, name in (
                        ("A", "UP"),
                        ("B", "DOWN"),
                        ("5~", "PGUP"),
                        ("6~", "PGDN"),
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
                    i += 2
                    continue
                keys.append("ESC")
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
        for lg in (root, logging.getLogger("phone_slider")):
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


class PhoneSliderTUI:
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
        self.view = initial_view if initial_view in ("info", "logs", "clients") else "info"
        self.log_level = "ALL"
        self.log_scroll_offset = 0
        self.selected_client_idx = 0
        self.command_active = False
        self.command_buf = ""
        self.status_message = ""
        self.status_expires_at = 0.0
        self._browser_opener = browser_opener
        self._clipboard_fn = clipboard_fn
        self._unicode = _supports_unicode_blocks() if unicode_blocks is None else unicode_blocks
        self._cached_qr_url = ""
        self._cached_qr_lines: list[str] = []
        self._cached_hotspot_qr_payload = ""
        self._cached_hotspot_qr_lines: list[str] = []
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
                return "Commands: info|qr, logs [lvl], clients, profile <p>, mute/unmute <ip|all>, ban/unban <ip>, policy <p>, unlock, open, admin, copy, clear, quit"
            if cmd in ("info", "qr"):
                self.view = "info"
                return "Switched to Info & QR view."
            if cmd in ("logs", "log"):
                self.view = "logs"
                self.log_scroll_offset = 0
                if args:
                    lvl = args[0].upper()
                    if lvl in _LOG_LEVEL_CYCLE:
                        self.log_level = lvl
                    else:
                        return f"Unknown log level {args[0]!r}."
                return f"Showing Logs view ({self.log_level})."
            if cmd in ("clients", "devices"):
                self.view = "clients"
                return "Showing Clients view."
            if cmd == "status":
                snap = self.source.get_snapshot()
                clients = [
                    c for c in snap.get("clients", []) if c.get("online") and c.get("role") != "host"
                ]
                return (
                    f"Profile: {snap.get('profile')} | Online: {len(clients)} "
                    f"(WS {snap.get('ws_clients', 0)}) | Lock: {snap.get('authorized_ip') or ('Waiting' if snap.get('lock_ip') else 'Off')}"
                )
            if cmd == "profile":
                if not args:
                    return "Usage: profile <presentation|remote|media|navigation|simple>"
                updated = self.source.set_profile(args[0])
                return f"Profile switched to '{updated}'."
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
                return f"Cleared {cleared} log entries."
            if cmd in ("detach", "d"):
                if not self.source.supports_detach:
                    return "Detach only applies to 'phone-slider attach'; use 'quit' to stop server."
                self._detached = True
                self._should_exit = True
                return "Detaching TUI (server continues running)."
            if cmd in ("quit", "exit", "stop"):
                self._should_exit = True
                self.source.request_shutdown()
                return "Stopping server..."
        except ValueError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            return f"Command failed: {exc}"

        return f"Unknown command {cmd!r}. Type 'help'."

    def handle_key(
        self, key: str, *, clients_count: int = 0, selected_client: dict[str, Any] | None = None
    ) -> bool:
        """Process a single keystroke; return True when an immediate redraw is needed."""
        if self.command_active:
            if key == "ESC":
                self.command_active = False
                self.command_buf = ""
                return True
            if key == "ENTER":
                raw = self.command_buf
                self.command_active = False
                self.command_buf = ""
                msg = self.execute_command(raw)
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

        if key in (":", "/"):
            self.command_active = True
            self.command_buf = ""
            return True
        if key in ("1", "i", "I"):
            self.view = "info"
            return True
        if key in ("2", "l", "L"):
            self.view = "logs"
            self.log_scroll_offset = 0
            return True
        if key in ("3", "c", "C"):
            self.view = "clients"
            return True
        if key in ("o", "O"):
            self.set_toast(self.execute_command("open"))
            return True
        if key in ("u", "U"):
            self.set_toast(self.execute_command("copy"))
            return True
        if key in ("q", "Q"):
            if self.source.supports_detach:
                self._detached = True
                self._should_exit = True
                return True
            self._should_exit = True
            self.source.request_shutdown()
            return True
        if key in ("d", "D") and self.source.supports_detach:
            self._detached = True
            self._should_exit = True
            return True

        if self.view == "logs":
            if key in ("f", "F"):
                idx = _LOG_LEVEL_CYCLE.index(self.log_level) if self.log_level in _LOG_LEVEL_CYCLE else 0
                self.log_level = _LOG_LEVEL_CYCLE[(idx + 1) % len(_LOG_LEVEL_CYCLE)]
                self.log_scroll_offset = 0
                self.set_toast(f"Log filter: {self.log_level}")
                return True
            if key in ("x", "X"):
                self.set_toast(self.execute_command("clear"))
                return True
            if key == "UP":
                self.log_scroll_offset += 1
                return True
            if key == "DOWN":
                self.log_scroll_offset = max(0, self.log_scroll_offset - 1)
                return True
            if key == "PGUP":
                self.log_scroll_offset += 10
                return True
            if key == "PGDN":
                self.log_scroll_offset = max(0, self.log_scroll_offset - 10)
                return True
            if key == "END":
                self.log_scroll_offset = 0
                return True

        if self.view == "clients":
            if key == "UP" and clients_count > 0:
                self.selected_client_idx = max(0, self.selected_client_idx - 1)
                return True
            if key == "DOWN" and clients_count > 0:
                self.selected_client_idx = min(clients_count - 1, self.selected_client_idx + 1)
                return True
            if key in ("m", "M") and selected_client and selected_client.get("ip"):
                ip = str(selected_client["ip"])
                target_muted = not bool(selected_client.get("muted"))
                self.set_toast(self.execute_command(f"{'mute' if target_muted else 'unmute'} {ip}"))
                return True
            if key in ("x", "X") and selected_client and selected_client.get("ip"):
                ip = str(selected_client["ip"])
                target_banned = not bool(selected_client.get("banned"))
                self.set_toast(self.execute_command(f"{'ban' if target_banned else 'unban'} {ip}"))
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
        h = "─" if self._unicode else "-"
        clients = [c for c in snap.get("clients", []) if isinstance(c, dict)]
        online_remote = sum(1 for c in clients if c.get("online") and c.get("role") != "host")
        ws_count = int(snap.get("ws_clients", 0))
        locked_ip = str(snap.get("authorized_ip") or "")

        # Surface automatic connect notices without stealing the QR screen
        if self._last_locked_ip != locked_ip and locked_ip:
            self.set_toast(f"Device connected & locked: {locked_ip}", ttl_s=6.0)
        elif self._last_client_count >= 0 and online_remote > self._last_client_count:
            self.set_toast(f"Client connected ({online_remote} online)", ttl_s=4.0)
        self._last_locked_ip = locked_ip
        self._last_client_count = online_remote

        lines: list[str] = []
        top_title = (
            f"{_BG_ACCENT} Phone Slider v{__version__} {_RESET} "
            f"{_BOLD}{snap.get('profile', '?')}{_RESET} | backend:{snap.get('backend', '?')} | "
            f"{_GREEN if online_remote else _DIM}{online_remote} online (WS {ws_count}){_RESET}"
        )
        lines.append(_clip_line(top_title, width))

        def _tab(tab_id: str, label: str) -> str:
            if self.view == tab_id:
                return f"{_BG_ACCENT} {label} {_RESET}"
            return f"{_BG_TAB} {label} {_RESET}"

        log_count = snap.get("log_count", len(logs))
        tabs_line = (
            f"{_tab('info', '1 Info/QR')}  "
            f"{_tab('logs', f'2 Logs ({log_count})')}  "
            f"{_tab('clients', f'3 Clients ({len(clients)})')}"
        )
        lines.append(tabs_line)
        lines.append(_DIM + (h * width) + _RESET)

        # Reserve header (3) + footer bar (2 or 3 if toast)
        now = time.monotonic()
        active_toast = (
            self.status_message if (self.status_message and now < self.status_expires_at) else ""
        )
        footer_rows = 3 if active_toast else 2
        body_height = max(4, height - len(lines) - footer_rows)

        if self.view == "info":
            body_lines = self._render_info_view(width, body_height, snap)
        elif self.view == "logs":
            body_lines = self._render_logs_view(width, body_height, logs)
        else:
            body_lines = self._render_clients_view(width, body_height, clients)

        while len(body_lines) < body_height:
            body_lines.append("")
        lines.extend(body_lines[:body_height])

        lines.append(_DIM + (h * width) + _RESET)
        if active_toast:
            lines.append(_clip_line(f"{_YELLOW}> {active_toast}{_RESET}", width))

        if self.command_active:
            prompt_txt = _clip_line(f"{_BOLD}{_CYAN}:{_RESET} {self.command_buf}_", width)
            lines.append(prompt_txt)
        else:
            detach_hint = "  [d] Detach  [q] Detach" if self.source.supports_detach else "  [q] Quit"
            if self.view == "logs":
                hints = f"[1] Info/QR  [3] Clients  [f] Filter:{self.log_level}  [Up/Dn] Scroll  [x] Clear  [:] Cmd{detach_hint}"
            elif self.view == "clients":
                hints = f"[1] Info/QR  [2] Logs  [Up/Dn] Select  [m] Mute  [x] Ban  [:] Cmd{detach_hint}"
            else:
                hints = f"[2/l] Logs  [3/c] Clients  [o] Open  [u] Copy URL  [:] Cmd{detach_hint}"
            lines.append(_clip_line(f"{_DIM}{hints}{_RESET}", width))

        rendered = "\x1b[H" + "\n".join(f"{line}\x1b[K" for line in lines[:height]) + "\x1b[J"
        return rendered

    def _render_info_view(self, width: int, body_height: int, snap: dict[str, Any]) -> list[str]:
        remote_url = str(snap.get("invite_url") or self.source.remote_url)
        admin_url = f"{remote_url.rstrip('/')}/admin"
        lock_enabled = bool(snap.get("lock_ip", True))
        locked_ip = str(snap.get("authorized_ip") or "")
        lock_str = (
            f"IP Lock ({locked_ip or 'waiting for 1st phone'})"
            if lock_enabled
            else "Multi-device (--no-ip-lock)"
        )
        tls_fp = str(snap.get("tls_sha256") or "")

        out: list[str] = [
            _clip_line(f"{_BOLD}Remote URL:{_RESET}  {_CYAN}{remote_url}{_RESET}", width),
            _clip_line(f"{_BOLD}Admin URL:{_RESET}   {_BLUE}{admin_url}{_RESET}", width),
            _clip_line(
                f"{_BOLD}Security:{_RESET}    {lock_str} | Join: {snap.get('join_policy', 'allow')} | Admin: {snap.get('admin_mode', 'first')}",
                width,
            ),
        ]
        if tls_fp:
            out.append(_clip_line(f"{_BOLD}TLS SHA-256:{_RESET} {tls_fp}", width))
        hs = snap.get("hotspot") or (
            {"ssid": self.source.hotspot_ssid, "password": self.source.hotspot_password}
            if self.source.hotspot_ssid
            else None
        )
        if isinstance(hs, dict) and hs.get("ssid"):
            out.append(
                _clip_line(
                    f"{_BOLD}Hotspot:{_RESET}     SSID={hs.get('ssid')} | AP={hs.get('ap_ip', '')}",
                    width,
                )
            )

        pres = snap.get("presentation")
        win = snap.get("window") or {}
        if isinstance(pres, dict):
            s_tot = pres.get("total_slides")
            s_cur = pres.get("current_slide", 1)
            slide_info = f"Slide {s_cur}/{s_tot}" if s_tot else f"Slide {s_cur}"
            win_title = str(win.get("title") or pres.get("deck") or "").strip()
            out.append(
                _clip_line(
                    f"{_BOLD}Deck/Focus:{_RESET}  {slide_info}"
                    + (f" — {win_title}" if win_title else ""),
                    width,
                )
            )

        out.append("")
        qr_lines = self._get_qr_lines(remote_url)
        avail_qr_rows = max(0, body_height - len(out))
        if self.source.no_qr:
            out.append(_clip_line(f"{_DIM}QR display disabled (--no-qr).{_RESET}", width))
        elif not qr_lines:
            out.append(
                _clip_line(f"{_YELLOW}QR unavailable (URL exceeds encoder capacity).{_RESET}", width)
            )
        elif avail_qr_rows < len(qr_lines):
            out.append(
                _clip_line(
                    f"{_YELLOW}Terminal height too small for full QR ({len(qr_lines)} rows needed, {avail_qr_rows} free). Enlarge window or press [o].{_RESET}",
                    width,
                )
            )
        else:
            qr_width = max(len(line) for line in qr_lines)
            left_pad = " " * max(0, (width - qr_width) // 2)
            for qline in qr_lines:
                out.append(_clip_line(f"{left_pad}{qline}", width))
        return out

    def _render_logs_view(self, width: int, body_height: int, logs: list[dict[str, Any]]) -> list[str]:
        level_colors = {
            "DEBUG": _DIM,
            "INFO": _GREEN,
            "WARNING": _YELLOW,
            "ERROR": _RED,
            "CRITICAL": _RED,
        }
        header = _clip_line(
            f"{_BOLD}Server Logs{_RESET} (filter: {_CYAN}{self.log_level}{_RESET}, entries: {len(logs)}, "
            + ("auto-scroll" if self.log_scroll_offset == 0 else f"paused +{self.log_scroll_offset}")
            + ")",
            width,
        )
        list_rows = max(1, body_height - 1)
        if not logs:
            return [header, f"{_DIM}No log entries matching '{self.log_level}' yet.{_RESET}"]

        total = len(logs)
        max_offset = max(0, total - list_rows)
        self.log_scroll_offset = min(self.log_scroll_offset, max_offset)
        end_idx = total - self.log_scroll_offset
        start_idx = max(0, end_idx - list_rows)
        out = [header]
        for entry in logs[start_idx:end_idx]:
            ts = entry.get("ts", "")
            lvl = str(entry.get("level", "INFO"))
            mod = entry.get("logger", "")
            msg = entry.get("message", "")
            clr = level_colors.get(lvl, "")
            line = f"{_DIM}{ts}{_RESET} {clr}[{lvl}]{_RESET} {mod}: {msg}"
            out.append(_clip_line(line, width))
        return out

    def _render_clients_view(
        self, width: int, body_height: int, clients: list[dict[str, Any]]
    ) -> list[str]:
        header = _clip_line(
            f"{_BOLD}Clients ({len(clients)}){_RESET} — Use Up/Down + [m] Mute + [x] Ban", width
        )
        if not clients:
            return [header, f"{_DIM}No connected or observed clients yet.{_RESET}"]

        self.selected_client_idx = max(0, min(self.selected_client_idx, len(clients) - 1))
        list_rows = max(1, body_height - 1)
        start_idx = max(0, self.selected_client_idx - list_rows + 1)
        end_idx = min(len(clients), start_idx + list_rows)
        out = [header]
        for idx in range(start_idx, end_idx):
            c = clients[idx]
            prefix = ">" if idx == self.selected_client_idx else " "
            ip = str(c.get("ip", "?"))
            host = str(c.get("hostname") or "")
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
            row = f"{prefix} {ip:15s} {host[:14]:14s} {mac:17s} {tx:4s} {role:6s} {flag_str:10s} {last_act}"
            if idx == self.selected_client_idx:
                out.append(_clip_line(f"{_BOLD}{_CYAN}{row}{_RESET}", width))
            else:
                out.append(_clip_line(row, width))
        return out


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
    tui = PhoneSliderTUI(source, initial_view=initial_view)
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
                        cached_logs, _ = source.get_logs(since=0, min_level=tui.log_level, limit=300)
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
