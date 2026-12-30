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
    con_id: str = ""
    window_role: str = ""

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
            "window_role": self.window_role,
        }


_PRESENTER_CONSOLE_TITLE_MARKERS: tuple[str, ...] = (
    "presenter console",
    "presenter view",
    "presenter display",
    "speaker notes",
    "консоль доповідача",
    "режим доповідача",
    "referentenansicht",
    "vista del moderador",
    "mode présentateur",
    "発表者ツール",
)


def is_presenter_console_window(title: str, app_id: str = "", window_class: str = "") -> bool:
    """Return True when a window is a secondary Presenter Console / Presenter View (not audience screen)."""
    title_l = (title or "").strip().lower()
    app_l = (app_id or "").strip().lower()
    cls_l = (window_class or "").strip().lower()
    if not title_l and not cls_l:
        return False
    # LibreOffice Impress Presenter Console titles start with "Console: ..." (vs "Presenting: ...")
    if title_l.startswith("console:") or title_l.startswith("консоль:"):
        return True
    if any(marker in title_l for marker in _PRESENTER_CONSOLE_TITLE_MARKERS):
        return True
    # pdfpc opens two windows: "pdfpc - presenter" vs "pdfpc - presentation"
    if ("pdfpc" in app_l or "pdfpc" in title_l) and "presenter" in title_l:
        return True
    # PowerPoint Presenter View has its own window class or title while audience show is screenClass
    return bool(cls_l == "presenterviewclass")


def classify_presentation_window_role(info: WindowInfo | None) -> str:
    """Classify a window as ``audience_slideshow``, ``presenter_console``, ``deck_editor``, or ``''``."""
    if info is None or (not info.title and not info.app_id and not info.window_class):
        return ""
    if is_presenter_console_window(info.title, info.app_id, info.window_class):
        return "presenter_console"
    cls_l = (info.window_class or "").lower()
    title_l = (info.title or "").lower()
    if info.icon_key == "powerpoint":
        if cls_l == "screenclass" or "slide show" in title_l or info.is_fullscreen:
            return "audience_slideshow"
        return "deck_editor"
    if info.icon_key in ("impress", "onlyoffice", "keynote"):
        if (
            title_l.startswith("presenting:")
            or "presenting:" in title_l
            or "slide show" in title_l
            or "slideshow" in title_l
            or info.is_fullscreen
        ):
            return "audience_slideshow"
        return "deck_editor"
    if info.icon_key == "pdf":
        return "audience_slideshow" if info.is_fullscreen else "deck_editor"
    if info.icon_key == "slides":
        return "audience_slideshow" if info.is_fullscreen else "deck_editor"
    if info.icon_key == "browser":
        if any(
            k in title_l
            for k in (
                "presentation remote",
                "desktop remote",
                "media remote",
                "navigation remote",
                "slider admin",
                "admin console",
            )
        ):
            return ""
        if any(
            k in title_l
            for k in (
                "google slides",
                "canva",
                "pitch",
                "reveal.js",
                "figma",
                "slide show",
                "slideshow",
                ".pptx",
                ".odp",
                ".pdf",
            )
        ):
            return "audience_slideshow" if info.is_fullscreen else "deck_editor"
    if info.parsed_slide is not None:
        return "audience_slideshow" if info.is_fullscreen else "deck_editor"
    return ""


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
    con_id: str = "",
) -> WindowInfo:
    clean_title = title.strip()
    clean_app = app_id.strip()
    clean_cls = window_class.strip()
    slide, total = parse_slide_numbers_from_title(clean_title)
    base = WindowInfo(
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
        window_class=clean_cls,
        is_fullscreen=bool(is_fullscreen),
        con_id=str(con_id or "").strip(),
    )
    role = classify_presentation_window_role(base)
    if not role:
        return base
    return WindowInfo(
        title=base.title,
        app_id=base.app_id,
        icon_key=base.icon_key,
        parsed_slide=base.parsed_slide,
        parsed_total=base.parsed_total,
        source=base.source,
        pid=base.pid,
        wid=base.wid,
        rect=base.rect,
        output_name=base.output_name,
        window_class=base.window_class,
        is_fullscreen=base.is_fullscreen,
        con_id=base.con_id,
        window_role=role,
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
    raw_con_id = focused.get("id")
    con_id = str(raw_con_id) if isinstance(raw_con_id, int) and raw_con_id > 0 else ""
    return _make_window_info(
        title,
        app_id,
        "sway",
        pid=pid,
        wid=int(focused["window"]) if isinstance(focused.get("window"), int) else None,
        rect=rect,
        output_name=output_name,
        window_class=window_class,
        is_fullscreen=is_fullscreen,
        con_id=con_id,
    )


def parse_hyprctl_activewindow(
    raw_json: str, *, monitor_map: dict[int, str] | None = None
) -> WindowInfo | None:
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
    out_name: str | None = None
    raw_mon = data.get("monitor")
    if isinstance(raw_mon, int) and monitor_map and raw_mon in monitor_map:
        out_name = monitor_map[raw_mon]
    return _make_window_info(
        title,
        app_id,
        "hyprland",
        pid=pid,
        rect=rect,
        output_name=out_name,
        window_class=app_id,
        is_fullscreen=is_fullscreen,
        con_id=str(data.get("address") or ""),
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
    with contextlib.suppress(AttributeError):
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.IsWindowVisible.restype = wintypes.BOOL
    with contextlib.suppress(AttributeError):
        user32.IsIconic.argtypes = (wintypes.HWND,)
        user32.IsIconic.restype = wintypes.BOOL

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


_PRESENTATION_ICON_KEYS = frozenset({"powerpoint", "impress", "keynote", "pdf"})


def _is_presentation_candidate(info: WindowInfo) -> bool:
    """Return True when *info* represents an audience slideshow or deck editor (never Presenter Console)."""
    role = info.window_role or classify_presentation_window_role(info)
    if role == "presenter_console":
        return False
    return role in ("audience_slideshow", "deck_editor")


def _presentation_priority(info: WindowInfo) -> tuple[int, int]:
    """Higher tuple wins when picking a background presentation window."""
    role = info.window_role or classify_presentation_window_role(info)
    role_rank = 3 if role == "audience_slideshow" else (1 if role == "deck_editor" else 0)
    app_rank = (
        3
        if info.icon_key in ("powerpoint", "impress", "keynote", "onlyoffice")
        else (2 if info.icon_key in ("pdf", "slides") else 1)
    )
    return (role_rank, app_rank)


def parse_sway_tree_presentation(raw_json: str, *, target_monitor: str = "auto") -> WindowInfo | None:
    """Find the best visible presentation window in ``swaymsg -t get_tree``, optionally on *target_monitor*."""
    try:
        tree = json.loads(raw_json)
    except ValueError:
        return None
    clean_mon = (target_monitor or "auto").strip().lower()
    candidates: list[tuple[tuple[int, int, int], WindowInfo]] = []

    def _walk(node: dict[str, Any], cur_output: str) -> None:
        ntype = str(node.get("type") or "")
        out_name = str(node.get("name") or "") if ntype == "output" else cur_output
        if ntype in ("con", "floating_con") and node.get("name") and not node.get("nodes"):
            title = str(node.get("name") or "")
            app_id = str(node.get("app_id") or "")
            if not app_id:
                props = node.get("window_properties") or {}
                if isinstance(props, dict):
                    app_id = str(props.get("class") or props.get("instance") or "")
            rect_raw = node.get("rect") or {}
            rect = None
            if isinstance(rect_raw, dict):
                w = int(rect_raw.get("width") or 0)
                h = int(rect_raw.get("height") or 0)
                if w > 0 and h > 0:
                    rect = (int(rect_raw.get("x") or 0), int(rect_raw.get("y") or 0), w, h)
            raw_con_id = node.get("id")
            con_id = str(raw_con_id) if isinstance(raw_con_id, int) and raw_con_id > 0 else ""
            info = _make_window_info(
                title,
                app_id,
                "sway",
                pid=int(node["pid"]) if isinstance(node.get("pid"), int) else None,
                wid=int(node["window"]) if isinstance(node.get("window"), int) else None,
                rect=rect,
                output_name=out_name,
                is_fullscreen=bool(node.get("fullscreen_mode")),
                con_id=con_id,
            )
            if _is_presentation_candidate(info):
                mon_match = (
                    1 if (clean_mon in ("", "auto", "primary") or out_name.lower() == clean_mon) else 0
                )
                if clean_mon in ("", "auto", "primary") or mon_match:
                    prio = _presentation_priority(info)
                    candidates.append(((mon_match, prio[0], prio[1]), info))
        for key in ("nodes", "floating_nodes"):
            children = node.get(key)
            if isinstance(children, list):
                for child in children:
                    if isinstance(child, dict):
                        _walk(child, out_name)

    if isinstance(tree, dict):
        _walk(tree, "")
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def parse_hyprctl_clients_presentation(
    raw_json: str, *, target_monitor: str = "auto", monitor_map: dict[int, str] | None = None
) -> WindowInfo | None:
    """Find the best presentation window in ``hyprctl clients -j``."""
    try:
        clients = json.loads(raw_json)
    except ValueError:
        return None
    if not isinstance(clients, list):
        return None
    clean_mon = (target_monitor or "auto").strip().lower()
    candidates: list[tuple[tuple[int, int, int], WindowInfo]] = []
    for data in clients:
        if not isinstance(data, dict) or data.get("hidden"):
            continue
        title = str(data.get("title") or "")
        app_id = str(data.get("class") or data.get("initialClass") or "")
        if not title and not app_id:
            continue
        mon_idx = data.get("monitor")
        out_name = (
            monitor_map.get(int(mon_idx), "")
            if (monitor_map and isinstance(mon_idx, int))
            else str(mon_idx or "")
        )
        at = data.get("at")
        size = data.get("size")
        rect = None
        if isinstance(at, list) and len(at) == 2 and isinstance(size, list) and len(size) == 2:
            with contextlib.suppress(TypeError, ValueError):
                w, h = int(size[0]), int(size[1])
                if w > 0 and h > 0:
                    rect = (int(at[0]), int(at[1]), w, h)
        info = _make_window_info(
            title,
            app_id,
            "hyprland",
            pid=int(data["pid"]) if isinstance(data.get("pid"), int) else None,
            rect=rect,
            output_name=out_name,
            window_class=app_id,
            is_fullscreen=bool(data.get("fullscreen")),
            con_id=str(data.get("address") or ""),
        )
        if _is_presentation_candidate(info):
            mon_match = (
                1 if (clean_mon in ("", "auto", "primary") or out_name.lower() == clean_mon) else 0
            )
            if clean_mon in ("", "auto", "primary") or mon_match:
                prio = _presentation_priority(info)
                candidates.append(((mon_match, prio[0], prio[1]), info))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _inspect_win32_presentation_hwnd(
    user32: Any,
    kernel32: Any,
    hwnd: Any,
    target_rect: tuple[int, int, int, int] | None,
) -> tuple[tuple[int, int, int], WindowInfo] | None:
    """Inspect one Win32 HWND and return ``(sort_key, WindowInfo)`` if it matches a presentation."""
    import ctypes
    from ctypes import wintypes

    if not hwnd:
        return None
    if hasattr(user32, "IsWindowVisible") and not user32.IsWindowVisible(hwnd):
        return None
    if hasattr(user32, "IsIconic") and user32.IsIconic(hwnd):
        return None
    length = int(user32.GetWindowTextLengthW(hwnd))
    if length <= 0:
        return None
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    title = buf.value
    if not title.strip():
        return None
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    window_class = ""
    with contextlib.suppress(AttributeError, OSError):
        cls_buf = ctypes.create_unicode_buffer(256)
        if user32.GetClassNameW(hwnd, cls_buf, 256) > 0:
            window_class = cls_buf.value
    app_id = _read_win32_process_image(kernel32, int(pid.value))
    rect: tuple[int, int, int, int] | None = None
    is_fs = False
    wrect = wintypes.RECT()
    if user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
        w = int(wrect.right - wrect.left)
        h = int(wrect.bottom - wrect.top)
        if w > 50 and h > 50:
            rect = (int(wrect.left), int(wrect.top), w, h)
            is_fs = _is_win32_rect_fullscreen(user32, hwnd, wrect)
    info = _make_window_info(
        title,
        app_id,
        "win32",
        pid=int(pid.value) or None,
        wid=int(hwnd),
        rect=rect,
        window_class=window_class,
        is_fullscreen=is_fs,
    )
    if not _is_presentation_candidate(info):
        return None
    mon_match = 1
    if target_rect is not None and rect is not None:
        cx = rect[0] + rect[2] // 2
        cy = rect[1] + rect[3] // 2
        tx, ty, tw, th = target_rect
        mon_match = 1 if (tx <= cx < tx + tw and ty <= cy < ty + th) else 0
        if not mon_match:
            return None
    prio = _presentation_priority(info)
    return (mon_match, prio[0], prio[1]), info


def _read_win32_process_image(kernel32: Any, pid_val: int) -> str:
    """Return executable basename for a Win32 PID, or empty string."""
    if not pid_val:
        return ""
    import ctypes
    from ctypes import wintypes

    handle = kernel32.OpenProcess(0x1000, False, pid_val)
    if not handle:
        return ""
    try:
        exe_buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if kernel32.QueryFullProcessImageNameW(handle, 0, exe_buf, ctypes.byref(size)):
            return str(exe_buf.value).replace("\\", "/").rsplit("/", 1)[-1]
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _resolve_win32_target_monitor_rect(
    user32: Any, target_monitor: str
) -> tuple[int, int, int, int] | None:
    clean_mon = (target_monitor or "auto").strip().lower()
    if clean_mon in ("", "auto"):
        return None
    from .preview import _enumerate_win32_monitors

    for mon_id, _lbl, mrect, is_pri in _enumerate_win32_monitors(user32):
        if clean_mon == mon_id.lower() or (clean_mon == "primary" and is_pri):
            return mrect
    return None


def _focus_win32_hwnd(hwnd_val: int) -> bool:
    """Bring a Win32 HWND to the foreground for cross-monitor slideshow key delivery."""
    if sys.platform != "win32" or not hwnd_val:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=False)
        user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
        user32.SetForegroundWindow.restype = wintypes.BOOL
        return bool(user32.SetForegroundWindow(wintypes.HWND(hwnd_val)))
    except Exception:
        return False


def _query_windows_presentation(
    *,
    target_monitor: str = "auto",
    platform: str | None = None,
    user32: Any | None = None,
    kernel32: Any | None = None,
) -> WindowInfo | None:
    """Scan visible Win32 top-level windows for an active presentation (even when unfocused)."""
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
        winfunctype = getattr(ctypes, "WINFUNCTYPE", None)
        if winfunctype is None or not hasattr(user32, "EnumWindows"):
            return None

        target_rect = _resolve_win32_target_monitor_rect(user32, target_monitor)
        enum_cb_t = winfunctype(wintypes.BOOL, wintypes.HWND, ctypes.c_ssize_t)
        with contextlib.suppress(AttributeError, TypeError):
            user32.EnumWindows.argtypes = (enum_cb_t, ctypes.c_ssize_t)
            user32.EnumWindows.restype = wintypes.BOOL

        candidates: list[tuple[tuple[int, int, int], WindowInfo]] = []

        def _cb(hwnd: Any, _lparam: int) -> bool:
            found = _inspect_win32_presentation_hwnd(user32, kernel32, hwnd, target_rect)
            if found is not None:
                candidates.append(found)
            return True

        user32.EnumWindows(enum_cb_t(_cb), 0)
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]
    except Exception:
        return None


def _same_display_region(active: WindowInfo, candidate: WindowInfo) -> bool:
    """Return True when *active* sits on the same display output or overlaps *candidate*."""
    out_a = (active.output_name or "").strip().lower()
    out_b = (candidate.output_name or "").strip().lower()
    if out_a and out_b:
        return out_a == out_b
    ra, rb = active.rect, candidate.rect
    if ra and rb and ra[2] > 0 and ra[3] > 0 and rb[2] > 0 and rb[3] > 0:
        ix1 = max(ra[0], rb[0])
        iy1 = max(ra[1], rb[1])
        ix2 = min(ra[0] + ra[2], rb[0] + rb[2])
        iy2 = min(ra[1] + ra[3], rb[1] + rb[3])
        if ix2 > ix1 and iy2 > iy1:
            inter = (ix2 - ix1) * (iy2 - iy1)
            smaller = min(ra[2] * ra[3], rb[2] * rb[3])
            return inter >= smaller * 0.25
    return False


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
        self._pres_cache: dict[str, tuple[float, WindowInfo]] = {}
        self._sway_mouse_warping: str | None = None
        self._hypr_no_warps: str | None = None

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

    def find_presentation_window(
        self,
        *,
        target_monitor: str = "auto",
        force_refresh: bool = False,
        allow_unfocused: bool = True,
    ) -> WindowInfo:
        """Return the active audience presentation window; skip Presenter Consoles and resolve paired shows."""
        active = self.get_active_window(force_refresh=force_refresh)
        clean_mon = (target_monitor or "auto").strip().lower()
        active_role = active.window_role or classify_presentation_window_role(active)
        mon_matches_active = clean_mon in ("", "auto", "primary") or (
            active.output_name is not None and active.output_name.lower() == clean_mon
        )
        # Immediately accept an already-focused audience slideshow on the matching display.
        if active_role == "audience_slideshow" and mon_matches_active:
            return active
        # When window inspection has no live compositor source (e.g. unavailable/stubbed),
        # respect the focused deck editor directly without probing external compositors.
        if active_role == "deck_editor" and active.source == "unavailable" and mon_matches_active:
            return active
        # Even on single-monitor setups, if the focused window is a Presenter Console
        # (e.g. LibreOffice "Console: ..." or "PowerPoint Presenter View"), always look for
        # the paired audience slideshow window instead of targeting the console itself.
        must_scan = allow_unfocused or active_role == "presenter_console"
        if not must_scan:
            return active
        now = time.monotonic()
        cache_key = (
            f"{clean_mon}|{(active.output_name or '').lower()}|{active.rect}|"
            f"{active_role}|{active.con_id or ''}|{active.title}"
        )
        with self._lock:
            cached = self._pres_cache.get(cache_key)
            if not force_refresh and cached is not None and (now - cached[0]) < self._cache_ttl:
                return cached[1]
        found = self._probe_presentation_uncached(clean_mon)
        if found is not None:
            found_role = found.window_role or classify_presentation_window_role(found)
            # If host is focused on the deck editor on Monitor 1 while an audience slideshow
            # is running on Monitor 2, always prefer the audience slideshow!
            if (
                active_role == "deck_editor"
                and found_role != "audience_slideshow"
                and mon_matches_active
            ):
                result = active
            elif active_role != "presenter_console" and _same_display_region(active, found):
                # Another window is focused directly over the presentation on the same monitor.
                result = active
            else:
                result = found
        else:
            result = active
        with self._lock:
            self._pres_cache[cache_key] = (time.monotonic(), result)
            if len(self._pres_cache) > 16:
                self._pres_cache.clear()
        return result

    def _get_sway_mouse_warping(self, swaymsg: str) -> str:
        """Read and cache Sway's configured ``mouse_warping`` mode (default ``output``)."""
        if self._sway_mouse_warping is not None:
            return self._sway_mouse_warping
        mode = "output"
        cfg_json = self._run_quiet([swaymsg, "-t", "get_config"], timeout=0.6)
        if not cfg_json:
            return mode
        raw_cfg = cfg_json
        with contextlib.suppress(ValueError, TypeError):
            parsed = json.loads(cfg_json)
            if isinstance(parsed, dict) and isinstance(parsed.get("config"), str):
                raw_cfg = parsed["config"]
        for line in raw_cfg.splitlines():
            m = re.match(r"^\s*mouse_warping\s+(output|container|none)\b", line, re.IGNORECASE)
            if m:
                mode = m.group(1).lower()
        self._sway_mouse_warping = mode
        return mode

    def _get_hypr_no_warps(self, hyprctl: str) -> str:
        """Read and cache Hyprland's ``cursor:no_warps`` integer flag (default ``0``)."""
        if self._hypr_no_warps is not None:
            return self._hypr_no_warps
        val = "0"
        out = self._run_quiet([hyprctl, "getoption", "cursor:no_warps", "-j"], timeout=0.6)
        if not out:
            return val
        with contextlib.suppress(ValueError, TypeError):
            parsed = json.loads(out)
            if isinstance(parsed, dict) and "int" in parsed:
                val = "1" if int(parsed["int"]) else "0"
        self._hypr_no_warps = val
        return val

    def focus_window(self, win: WindowInfo | None, *, suppress_warp: bool = False) -> bool:
        """Briefly focus *win* so global keyboard injection reaches an unfocused slideshow.

        When *suppress_warp* is True on Sway/Hyprland, cursor warping is suppressed atomically
        in the same compositor command so the mouse pointer never flashes onto the audience display.
        """
        if win is None:
            return False
        if self._platform == "win32" and win.wid:
            return _focus_win32_hwnd(win.wid)
        if self._platform.startswith("linux"):
            if win.source == "sway" and win.con_id:
                swaymsg = self._find_tool("swaymsg")
                if swaymsg:
                    if suppress_warp:
                        self._get_sway_mouse_warping(swaymsg)
                        cmd = f"mouse_warping none; [con_id={win.con_id}] focus"
                    else:
                        cmd = f"[con_id={win.con_id}] focus"
                    out = self._run_quiet([swaymsg, cmd], timeout=0.6)
                    return out is not None
            if win.source == "hyprland" and win.con_id:
                hyprctl = self._find_tool("hyprctl")
                if hyprctl:
                    if suppress_warp:
                        self._get_hypr_no_warps(hyprctl)
                        out = self._run_quiet(
                            [
                                hyprctl,
                                "--batch",
                                f"keyword cursor:no_warps 1; dispatch focuswindow address:{win.con_id}",
                            ],
                            timeout=0.6,
                        )
                    else:
                        out = self._run_quiet(
                            [hyprctl, "dispatch", "focuswindow", f"address:{win.con_id}"],
                            timeout=0.6,
                        )
                    return out is not None
            if win.wid:
                xdotool = self._find_tool("xdotool")
                if xdotool and os.environ.get("DISPLAY"):
                    out = self._run_quiet(
                        [xdotool, "windowactivate", "--sync", str(win.wid)], timeout=0.8
                    )
                    return out is not None
        if self._platform == "darwin" and win.app_id:
            osascript = self._find_tool("osascript")
            if osascript:
                safe_app = win.app_id.replace('"', "")
                out = self._run_quiet(
                    [osascript, "-e", f'tell application "{safe_app}" to activate'],
                    timeout=0.8,
                )
                return out is not None
        return False

    def restore_window_focus(
        self, prev_win: WindowInfo | None, *, target_win: WindowInfo | None = None
    ) -> bool:
        """Restore focus to *prev_win* and re-enable Sway/Hyprland cursor warping after a pulse."""
        src = (target_win.source if target_win else "") or (prev_win.source if prev_win else "")
        if self._platform.startswith("linux") and src == "sway":
            swaymsg = self._find_tool("swaymsg")
            if swaymsg:
                orig_warp = self._sway_mouse_warping or "output"
                if prev_win is not None and prev_win.con_id:
                    cmd = f"[con_id={prev_win.con_id}] focus; mouse_warping {orig_warp}"
                else:
                    cmd = f"mouse_warping {orig_warp}"
                return self._run_quiet([swaymsg, cmd], timeout=0.6) is not None
        if self._platform.startswith("linux") and src == "hyprland":
            hyprctl = self._find_tool("hyprctl")
            if hyprctl:
                orig_nw = self._hypr_no_warps or "0"
                if prev_win is not None and prev_win.con_id:
                    batch = (
                        f"dispatch focuswindow address:{prev_win.con_id}; "
                        f"keyword cursor:no_warps {orig_nw}"
                    )
                else:
                    batch = f"keyword cursor:no_warps {orig_nw}"
                return self._run_quiet([hyprctl, "--batch", batch], timeout=0.6) is not None
        if prev_win is not None and (prev_win.con_id or prev_win.wid or prev_win.app_id):
            return self.focus_window(prev_win)
        return False

    def send_x11_window_key(self, wid: int, x11_key: str) -> bool:
        """Send a key directly to an unfocused X11 window via ``xdotool key --window``."""
        if not self._platform.startswith("linux") or not wid or not x11_key:
            return False
        xdotool = self._find_tool("xdotool")
        if not xdotool or not os.environ.get("DISPLAY"):
            return False
        out = self._run_quiet(
            [xdotool, "key", "--clearmodifiers", "--window", str(wid), x11_key],
            timeout=0.8,
        )
        return out is not None

    def _probe_presentation_uncached(self, target_monitor: str) -> WindowInfo | None:
        if self._platform == "win32":
            return _query_windows_presentation(target_monitor=target_monitor)
        if self._platform.startswith("linux"):
            strategy, binary = self._resolve_linux_strategy()
            if strategy == "sway" and binary:
                out = self._run_quiet([binary, "-t", "get_tree"])
                if out:
                    return parse_sway_tree_presentation(out, target_monitor=target_monitor)
            if strategy == "hyprland" and binary:
                mon_map: dict[int, str] = {}
                mons_out = self._run_quiet([binary, "monitors", "-j"])
                if mons_out:
                    with contextlib.suppress(ValueError, TypeError):
                        for m in json.loads(mons_out):
                            if isinstance(m, dict) and isinstance(m.get("id"), int) and m.get("name"):
                                mon_map[m["id"]] = str(m["name"])
                out = self._run_quiet([binary, "clients", "-j"])
                if out:
                    return parse_hyprctl_clients_presentation(
                        out, target_monitor=target_monitor, monitor_map=mon_map
                    )
        return None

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
                mon_map: dict[int, str] = {}
                mons_out = self._run_quiet([binary, "monitors", "-j"])
                if mons_out:
                    with contextlib.suppress(ValueError, TypeError):
                        for m in json.loads(mons_out):
                            if isinstance(m, dict) and isinstance(m.get("id"), int) and m.get("name"):
                                mon_map[m["id"]] = str(m["name"])
                parsed = parse_hyprctl_activewindow(out, monitor_map=mon_map)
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
