"""Cross-platform active window inspection (title, app id, mini-icon key, and slide hint)."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

_TITLE_SLIDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:Slide|Page)\s+(\d{1,4})\s*(?:of|/)\s*(\d{1,4})\b", re.IGNORECASE),
    re.compile(r"[\(\[]\s*(\d{1,4})\s*/\s*(\d{1,4})\s*[\)\]]"),
    re.compile(r"(?:^|\s)(\d{1,4})\s*/\s*(\d{1,4})(?:\s*[-—|:]|\s*$)"),
)


@dataclass(frozen=True, slots=True)
class WindowInfo:
    """Snapshot of the currently focused desktop window."""

    title: str = ""
    app_id: str = ""
    icon_key: str = "window"
    parsed_slide: int | None = None
    parsed_total: int | None = None
    source: str = "unavailable"
    pid: int | None = None
    wid: int | None = None
    rect: tuple[int, int, int, int] | None = None  # (x, y, width, height)
    output_name: str | None = None
    window_class: str = ""
    is_fullscreen: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "app_id": self.app_id,
            "icon_key": self.icon_key,
            "parsed_slide": self.parsed_slide,
            "parsed_total": self.parsed_total,
            "source": self.source,
            "window_class": self.window_class,
            "is_fullscreen": self.is_fullscreen,
        }


def parse_slide_numbers_from_title(title: str) -> tuple[int | None, int | None]:
    """Extract ``(current_slide, total_slides)`` from common document/slide window titles."""
    if not title:
        return None, None
    for pattern in _TITLE_SLIDE_PATTERNS:
        match = pattern.search(title)
        if not match:
            continue
        cur = int(match.group(1))
        total = int(match.group(2))
        if 1 <= cur <= total <= 9999:
            return cur, total
    return None, None


def infer_icon_key(app_id: str, title: str = "") -> str:
    """Map a desktop app identifier or window title to a UI mini-icon key."""
    app_l = (app_id or "").lower()
    title_l = (title or "").lower()
    haystack = f"{app_l} {title_l}"
    if any(k in app_l for k in ("powerpnt", "powerpoint")) or "powerpoint" in title_l:
        return "powerpoint"
    if (
        any(k in app_l for k in ("impress", "libreoffice", "soffice"))
        or "libreoffice impress" in title_l
    ):
        return "impress"
    if any(k in app_l for k in ("onlyoffice", "desktopeditors")) or "onlyoffice" in title_l:
        return "onlyoffice"
    if "keynote" in app_l or "keynote" in title_l:
        return "keynote"
    is_browser_app = any(
        k in app_l
        for k in (
            "firefox",
            "librewolf",
            "zen",
            "floorp",
            "chromium",
            "chrome",
            "brave",
            "vivaldi",
            "safari",
            "msedge",
            "edge",
        )
    )
    is_slider_web_tab = is_browser_app and any(
        k in title_l
        for k in (
            "presentation remote",
            "desktop remote",
            "media remote",
            "navigation remote",
            "slider admin",
            "admin console",
        )
    )
    if is_slider_web_tab:
        return "browser"
    if any(k in haystack for k in ("google slides", "slides -", "reveal.js", "speaker deck")) or (
        is_browser_app
        and any(
            k in title_l
            for k in ("canva presentation", "pitch presentation", "powerpoint online", "slides.com")
        )
    ):
        return "slides"
    if (
        any(k in app_l for k in ("okular", "evince", "zathura", "mupdf", "acrobat", "foxit", "sumatra"))
        or ".pdf" in title_l
    ):
        return "pdf"
    if is_browser_app or any(
        k in title_l for k in ("mozilla firefox", "google chrome", "chromium", "microsoft edge")
    ):
        return "browser"
    if any(
        k in app_l
        for k in (
            "foot",
            "kitty",
            "alacritty",
            "wezterm",
            "iterm",
            "terminal",
            "powershell",
            "cmd.exe",
            "windowsterminal",
            "konsole",
        )
    ):
        return "terminal"
    if any(k in app_l for k in ("code", "vscode", "neovim", "nvim", "vim", "emacs", "pycharm")):
        return "editor"
    return "window"


def _make_window_info(
    title: str,
    app_id: str,
    source: str,
    *,
    pid: int | None = None,
    wid: int | None = None,
    rect: tuple[int, int, int, int] | None = None,
    output_name: str | None = None,
    window_class: str = "",
    is_fullscreen: bool = False,
) -> WindowInfo:
    clean_title = title.strip()
    clean_app = app_id.strip()
    slide, total = parse_slide_numbers_from_title(clean_title)
    return WindowInfo(
        title=clean_title,
        app_id=clean_app,
        icon_key=infer_icon_key(clean_app, clean_title),
        parsed_slide=slide,
        parsed_total=total,
        source=source,
        pid=pid,
        wid=wid,
        rect=rect,
        output_name=output_name,
        window_class=window_class.strip(),
        is_fullscreen=bool(is_fullscreen),
    )


def parse_sway_tree_focused(tree_json: str) -> WindowInfo | None:
    """Parse ``swaymsg -t get_tree`` JSON to locate the focused window."""
    try:
        data = json.loads(tree_json)
    except json.JSONDecodeError:
        return None

    def _walk(node: dict[str, Any], output_name: str | None) -> tuple[dict[str, Any], str | None] | None:
        next_output = output_name
        if node.get("type") == "output":
            raw_name = str(node.get("name") or "").strip()
            if raw_name and not raw_name.startswith("__"):
                next_output = raw_name
        if node.get("focused"):
            return node, next_output
        for key in ("nodes", "floating_nodes"):
            for child in node.get(key, ()) or ():
                if isinstance(child, dict):
                    found = _walk(child, next_output)
                    if found is not None:
                        return found
        return None

    if not isinstance(data, dict):
        return None
    found_pair = _walk(data, None)
    if found_pair is None:
        return None
    focused, output_name = found_pair
    title = str(focused.get("name") or "")
    app_id = str(focused.get("app_id") or "")
    win_props = focused.get("window_properties") or {}
    window_class = ""
    if isinstance(win_props, dict):
        window_class = str(win_props.get("class") or win_props.get("instance") or "")
        if not app_id:
            app_id = window_class
    is_fullscreen = bool(focused.get("fullscreen_mode"))
    raw_pid = focused.get("pid")
    pid = int(raw_pid) if isinstance(raw_pid, int) and raw_pid > 0 else None
    raw_rect = focused.get("rect")
    rect: tuple[int, int, int, int] | None = None
    if isinstance(raw_rect, dict):
        try:
            x, y, w, h = (
                int(raw_rect["x"]),
                int(raw_rect["y"]),
                int(raw_rect["width"]),
                int(raw_rect["height"]),
            )
            if w > 0 and h > 0:
                rect = (x, y, w, h)
        except (KeyError, TypeError, ValueError):
            rect = None
    return _make_window_info(
        title,
        app_id,
        "sway",
        pid=pid,
        rect=rect,
        output_name=output_name,
        window_class=window_class,
        is_fullscreen=is_fullscreen,
    )


def parse_hyprctl_activewindow(raw_json: str) -> WindowInfo | None:
    """Parse ``hyprctl activewindow -j`` output."""
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    title = str(data.get("title") or "")
    app_id = str(data.get("class") or data.get("initialClass") or "")
    if not title and not app_id:
        return None
    is_fullscreen = bool(data.get("fullscreen") or data.get("fullscreenClient"))
    raw_pid = data.get("pid")
    pid = int(raw_pid) if isinstance(raw_pid, int) and raw_pid > 0 else None
    rect: tuple[int, int, int, int] | None = None
    at, sz = data.get("at"), data.get("size")
    if isinstance(at, list) and isinstance(sz, list) and len(at) == 2 and len(sz) == 2:
        try:
            x, y, w, h = int(at[0]), int(at[1]), int(sz[0]), int(sz[1])
            if w > 0 and h > 0:
                rect = (x, y, w, h)
        except (TypeError, ValueError):
            rect = None
    return _make_window_info(
        title,
        app_id,
        "hyprland",
        pid=pid,
        rect=rect,
        window_class=app_id,
        is_fullscreen=is_fullscreen,
    )


def parse_xprop_wm_class(raw_xprop: str) -> str:
    """Extract the application class from ``xprop -id <wid> WM_CLASS``."""
    match = re.findall(r'"([^"]+)"', raw_xprop)
    return match[-1] if match else ""


def _enable_windows_dpi_awareness(user32: Any) -> None:
    """Opt into Per-Monitor V2 DPI awareness so Win32 window rects match physical screen pixels."""
    import ctypes
    from ctypes import wintypes

    with contextlib.suppress(AttributeError, OSError):
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
            user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
        if hasattr(user32, "SetProcessDPIAware"):
            user32.SetProcessDPIAware.argtypes = ()
            user32.SetProcessDPIAware.restype = wintypes.BOOL
            user32.SetProcessDPIAware()


def _configure_win32_inspector_apis(user32: Any, kernel32: Any) -> None:
    """Bind explicit Win32 ctypes argtypes/restype to prevent 64-bit HANDLE/HWND truncation."""
    import ctypes
    from ctypes import wintypes

    user32.GetForegroundWindow.argtypes = ()
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.GetWindowRect.restype = wintypes.BOOL
    with contextlib.suppress(AttributeError):
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetClassNameW.restype = ctypes.c_int
    with contextlib.suppress(AttributeError):
        user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
        user32.MonitorFromWindow.restype = wintypes.HANDLE
    with contextlib.suppress(AttributeError):
        user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
        user32.GetMonitorInfoW.restype = wintypes.BOOL

    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL


def _is_win32_rect_fullscreen(user32: Any, hwnd: Any, wrect: Any) -> bool:
    """Return True when *wrect* covers its monitor's full bounds (typical active slideshow)."""
    import ctypes
    from ctypes import wintypes

    class _MonitorInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    try:
        hmon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        if not hmon:
            return False
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return False
        mon = info.rcMonitor
        tol = 4
        return bool(
            wrect.left <= mon.left + tol
            and wrect.top <= mon.top + tol
            and wrect.right >= mon.right - tol
            and wrect.bottom >= mon.bottom - tol
        )
    except Exception:
        return False


def _query_windows_foreground(
    *,
    platform: str | None = None,
    user32: Any | None = None,
    kernel32: Any | None = None,
) -> WindowInfo | None:
    plat = platform if platform is not None else sys.platform
    if plat != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        if user32 is None:
            if sys.platform != "win32":
                return None
            user32 = ctypes.WinDLL("user32", use_last_error=False)
        if kernel32 is None:
            if sys.platform != "win32":
                return None
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=False)
        _enable_windows_dpi_awareness(user32)
        _configure_win32_inspector_apis(user32, kernel32)

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None

        length = int(user32.GetWindowTextLengthW(hwnd))
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        app_id = ""
        window_class = ""
        with contextlib.suppress(AttributeError, OSError):
            cls_buf = ctypes.create_unicode_buffer(256)
            if user32.GetClassNameW(hwnd, cls_buf, 256) > 0:
                window_class = cls_buf.value
        rect: tuple[int, int, int, int] | None = None
        is_fullscreen = False
        wrect = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
            w = int(wrect.right - wrect.left)
            h = int(wrect.bottom - wrect.top)
            if w > 0 and h > 0:
                rect = (int(wrect.left), int(wrect.top), w, h)
                is_fullscreen = _is_win32_rect_fullscreen(user32, hwnd, wrect)
        if pid.value:
            process_query_limited = 0x1000
            handle = kernel32.OpenProcess(process_query_limited, False, pid.value)
            if handle:
                try:
                    exe_buf = ctypes.create_unicode_buffer(512)
                    size = wintypes.DWORD(512)
                    if kernel32.QueryFullProcessImageNameW(handle, 0, exe_buf, ctypes.byref(size)):
                        # Use PureWindowsPath semantics when exe path has Windows separators on non-Windows hosts.
                        app_id = exe_buf.value.replace("\\", "/").rsplit("/", 1)[-1]
                finally:
                    kernel32.CloseHandle(handle)

        return _make_window_info(
            title,
            app_id,
            "win32",
            pid=int(pid.value) or None,
            wid=int(hwnd),
            rect=rect,
            window_class=window_class,
            is_fullscreen=is_fullscreen,
        )
    except Exception:
        return None


class WindowInspector:
    """Cross-platform cached reader for the currently focused desktop window."""

    def __init__(
        self,
        *,
        cache_ttl: float = 0.5,
        platform: str | None = None,
        which: Callable[[str], str | None] = shutil.which,
        run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        self._cache_ttl = cache_ttl
        self._platform = platform if platform is not None else sys.platform
        self._which = which
        self._run = run
        self._which_cache: dict[str, str | None] = {}
        self._lock = threading.Lock()
        self._probe_lock = threading.Lock()
        self._cached: WindowInfo = WindowInfo()
        self._cached_at: float = 0.0

    def _find_tool(self, name: str) -> str | None:
        if self._which is not shutil.which:
            return self._which(name)
        if name not in self._which_cache:
            self._which_cache[name] = self._which(name)
        return self._which_cache[name]

    def _resolve_linux_strategy(self) -> tuple[str, str | None]:
        """Return ``(strategy_id, binary_path)`` consistently for doctor and probing."""
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        swaymsg = self._find_tool("swaymsg")
        if swaymsg and (os.environ.get("SWAYSOCK") or desktop.startswith("sway")):
            return "sway", swaymsg
        hyprctl = self._find_tool("hyprctl")
        if hyprctl and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            return "hyprland", hyprctl
        kdotool = self._find_tool("kdotool")
        if kdotool and ("kde" in desktop or "plasma" in desktop or not os.environ.get("DISPLAY")):
            return "kde", kdotool
        xdotool = self._find_tool("xdotool")
        if xdotool and os.environ.get("DISPLAY"):
            return "x11", xdotool
        if kdotool:
            return "kde", kdotool
        return "unavailable", None

    def detect_source_name(self) -> str:
        """Return the name of the active window inspection strategy for ``--doctor``."""
        if self._platform == "win32":
            return "win32 (GetForegroundWindow)"
        if self._platform == "darwin":
            return "osascript (System Events)" if self._find_tool("osascript") else "unavailable"
        if self._platform.startswith("linux"):
            strategy, _bin = self._resolve_linux_strategy()
            labels = {
                "sway": "sway (swaymsg)",
                "hyprland": "hyprland (hyprctl)",
                "kde": "kde (kdotool)",
                "x11": "x11 (xdotool)",
            }
            return labels.get(strategy, "unavailable")
        return "unavailable"

    def get_active_window(self, *, force_refresh: bool = False) -> WindowInfo:
        """Return the active window info, using a short TTL cache to avoid IPC overhead."""
        now = time.monotonic()
        with self._lock:
            if not force_refresh and (now - self._cached_at) < self._cache_ttl:
                return self._cached

        with self._probe_lock:
            now = time.monotonic()
            with self._lock:
                if not force_refresh and (now - self._cached_at) < self._cache_ttl:
                    return self._cached
            info = self._probe_uncached() or WindowInfo()
            with self._lock:
                self._cached = info
                self._cached_at = time.monotonic()
            return info

    def _run_quiet(self, cmd: list[str], *, timeout: float = 1.0) -> str | None:
        try:
            res = self._run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if res.returncode == 0:
                return res.stdout
        except (OSError, subprocess.SubprocessError):
            return None
        return None

    def _probe_uncached(self) -> WindowInfo | None:
        if self._platform == "win32":
            return _query_windows_foreground()

        if self._platform == "darwin":
            osascript = self._find_tool("osascript")
            if not osascript:
                return None
            script = (
                'tell application "System Events"\n'
                "set frontApp to first application process whose frontmost is true\n"
                "set appName to name of frontApp\n"
                'set winTitle to ""\n'
                "try\n"
                "set winTitle to name of front window of frontApp\n"
                "end try\n"
                "return appName & linefeed & winTitle\n"
                "end tell"
            )
            out = self._run_quiet([osascript, "-e", script], timeout=1.5)
            if out is None:
                return None
            lines = out.splitlines()
            app_id = lines[0] if lines else ""
            title = lines[1] if len(lines) > 1 else ""
            return _make_window_info(title, app_id, "macos")

        if self._platform.startswith("linux"):
            return self._probe_linux()

        return None

    def _probe_linux(self) -> WindowInfo | None:
        strategy, binary = self._resolve_linux_strategy()
        if strategy == "sway" and binary:
            out = self._run_quiet([binary, "-t", "get_tree"])
            if out:
                parsed = parse_sway_tree_focused(out)
                if parsed is not None:
                    return parsed

        if strategy == "hyprland" and binary:
            out = self._run_quiet([binary, "activewindow", "-j"])
            if out:
                parsed = parse_hyprctl_activewindow(out)
                if parsed is not None:
                    return parsed

        if strategy == "kde" and binary:
            wid = self._run_quiet([binary, "getactivewindow"])
            wid_s = wid.strip() if wid else ""
            if wid_s and not wid_s.startswith("-") and not any(ch.isspace() for ch in wid_s):
                title = self._run_quiet([binary, "getwindowname", wid_s]) or ""
                app_id = self._run_quiet([binary, "getwindowclassname", wid_s]) or ""
                return _make_window_info(title, app_id, "kde")

        xdotool = binary if strategy == "x11" else self._find_tool("xdotool")
        if xdotool and os.environ.get("DISPLAY"):
            wid = self._run_quiet([xdotool, "getactivewindow"])
            wid_s = wid.strip() if wid else ""
            if wid_s.isdigit():
                wid_int = int(wid_s)
                title = self._run_quiet([xdotool, "getwindowname", wid_s]) or ""
                pid_raw = self._run_quiet([xdotool, "getwindowpid", wid_s]) or ""
                pid_int = int(pid_raw.strip()) if pid_raw.strip().isdigit() else None
                app_id = ""
                xprop = self._find_tool("xprop")
                if xprop:
                    raw_prop = self._run_quiet([xprop, "-id", wid_s, "WM_CLASS"]) or ""
                    app_id = parse_xprop_wm_class(raw_prop)
                return _make_window_info(title, app_id, "x11", pid=pid_int, wid=wid_int)

        return None
