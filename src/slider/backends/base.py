"""Base abstractions, shared key tables, and command helpers for input backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
import logging
import os
import shutil
import subprocess
import sys
import time

logger = logging.getLogger(__name__)

KEY_ALIASES: dict[str, str] = {
    "esc": "escape",
    "del": "delete",
    "return": "enter",
    "pgup": "page_up",
    "pgdn": "page_down",
    "pageup": "page_up",
    "pagedown": "page_down",
    "control": "ctrl",
    "win": "super",
    "meta": "super",
    "cmd": "super",
    "play": "media_play_pause",
    "play_pause": "media_play_pause",
    "pause": "media_play_pause",
    "next_track": "media_next",
    "prev_track": "media_prev",
    "vol_up": "volume_up",
    "vol_down": "volume_down",
    "volume_mute": "mute",
    "plus": "equal",
    "=": "equal",
    "-": "minus",
}

MODIFIER_KEYS = frozenset({"ctrl", "shift", "alt", "super"})

# Shared X11/Wayland keysym names used by xdotool and wtype
X11_KEYSYMS: dict[str, str] = {
    "left": "Left",
    "right": "Right",
    "up": "Up",
    "down": "Down",
    "space": "space",
    "enter": "Return",
    "escape": "Escape",
    "tab": "Tab",
    "backspace": "BackSpace",
    "delete": "Delete",
    "home": "Home",
    "end": "End",
    "insert": "Insert",
    "page_up": "Prior",
    "page_down": "Next",
    "minus": "minus",
    "equal": "equal",
    "media_play_pause": "XF86AudioPlay",
    "media_next": "XF86AudioNext",
    "media_prev": "XF86AudioPrev",
    "volume_up": "XF86AudioRaiseVolume",
    "volume_down": "XF86AudioLowerVolume",
    "mute": "XF86AudioMute",
    **{f"f{i}": f"F{i}" for i in range(1, 13)},
    **{chr(c): chr(c) for c in range(ord("0"), ord("9") + 1)},
    **{chr(c): chr(c) for c in range(ord("a"), ord("z") + 1)},
}


class BackendError(RuntimeError):
    """Raised when an input backend cannot initialize or dispatch a key event."""


def normalize_key(key: str) -> str:
    """Normalize a key name or alias into its canonical form."""
    cleaned = key.strip().lower().replace("-", "_")
    return KEY_ALIASES.get(cleaned, cleaned)


def normalize_combo(keys: Sequence[str]) -> list[str]:
    """Normalize and validate a non-empty sequence of keys."""
    if not keys:
        raise BackendError("Key sequence cannot be empty.")
    normalized = [normalize_key(k) for k in keys]
    if any(not k for k in normalized):
        raise BackendError(f"Key sequence contains empty key: {keys!r}")
    return normalized


def run_input_command(
    cmd: Sequence[str],
    *,
    tool_name: str,
    env: Mapping[str, str] | None = None,
    input_text: str | None = None,
    timeout: float = 5.0,
) -> None:
    """Execute an external input tool with uniform error handling and debug logging."""
    start = time.perf_counter()
    logger.debug("Running %s command: %s", tool_name, cmd)
    try:
        subprocess.run(
            cmd,
            env=env,
            stdin=subprocess.DEVNULL if input_text is None else None,
            input=input_text,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.CalledProcessError as exc:
        err = (exc.stderr or exc.stdout or "").strip()
        raise BackendError(f"{tool_name} failed: {err or exc}") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise BackendError(f"Failed to execute {tool_name}: {exc}") from exc
    logger.debug("%s completed in %.1f ms", tool_name, (time.perf_counter() - start) * 1000.0)


_MPRIS_MEDIA_COMMANDS: dict[str, tuple[str, str]] = {
    "media_play_pause": ("play-pause", "PlayPause"),
    "media_next": ("next", "Next"),
    "media_prev": ("previous", "Previous"),
}
_BROWSER_MPRIS_HINTS: tuple[str, ...] = (
    "firefox",
    "librewolf",
    "zen",
    "floorp",
    "chromium",
    "chrome",
    "brave",
    "edge",
    "vivaldi",
    "opera",
)
_MPRIS_STATE: dict[str, str | None] = {"last_player": None}


def _pick_mpris_target(players: Sequence[tuple[str, str]], last_player: str | None) -> str | None:
    if not players:
        return None
    playing = [name for name, status in players if status == "Playing"]
    if playing:
        for name in playing:
            if any(h in name.lower() for h in _BROWSER_MPRIS_HINTS):
                return name
        return playing[0]
    names = [name for name, _ in players]
    if last_player and last_player in names:
        return last_player
    for name in names:
        if any(h in name.lower() for h in _BROWSER_MPRIS_HINTS):
            return name
    return names[0]


def try_linux_mpris_media(
    keys: Sequence[str],
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> bool:
    """Dispatch Linux media transport keys via MPRIS (playerctl / busctl) for Firefox/Chromium/players."""
    normalized = normalize_combo(keys)
    if len(normalized) != 1 or normalized[0] not in _MPRIS_MEDIA_COMMANDS:
        return False

    playerctl_verb, dbus_method = _MPRIS_MEDIA_COMMANDS[normalized[0]]

    playerctl_bin = which("playerctl")
    if playerctl_bin:
        try:
            meta = run(
                [playerctl_bin, "-a", "metadata", "--format", "{{playerName}}\t{{status}}"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            players: list[tuple[str, str]] = []
            for line in (meta.stdout or "").splitlines():
                parts = line.split("\t", 1)
                if parts[0].strip():
                    players.append((parts[0].strip(), parts[1].strip() if len(parts) > 1 else ""))
            target = _pick_mpris_target(players, _MPRIS_STATE["last_player"])
            cmd = (
                [playerctl_bin, "--player", target, playerctl_verb]
                if target
                else [playerctl_bin, playerctl_verb]
            )
            res = run(
                cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1.5, check=False
            )
            if res.returncode == 0:
                if target:
                    _MPRIS_STATE["last_player"] = target
                logger.debug(
                    "Dispatched %s via playerctl (target=%s)", playerctl_verb, target or "default"
                )
                return True
        except (OSError, subprocess.SubprocessError):
            pass

    busctl_bin = which("busctl")
    if busctl_bin:
        try:
            listed = run(
                [busctl_bin, "--user", "list"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            services: list[tuple[str, str]] = []
            for line in (listed.stdout or "").splitlines():
                token = line.split(None, 1)[0] if line.strip() else ""
                if token.startswith("org.mpris.MediaPlayer2.") and not token.endswith(".playerctld"):
                    services.append((token, ""))
            target_svc = _pick_mpris_target(services, _MPRIS_STATE["last_player"])
            if target_svc:
                res = run(
                    [
                        busctl_bin,
                        "--user",
                        "call",
                        target_svc,
                        "/org/mpris/MediaPlayer2",
                        "org.mpris.MediaPlayer2.Player",
                        dbus_method,
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                if res.returncode == 0:
                    _MPRIS_STATE["last_player"] = target_svc
                    logger.debug("Dispatched %s via busctl (%s)", dbus_method, target_svc)
                    return True
        except (OSError, subprocess.SubprocessError):
            pass

    return False


def probe_media_playback_state(
    *,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    """Best-effort probe returning host media playback state: ``'playing'``, ``'paused'``, or ``'unknown'``."""
    plat = platform if platform is not None else sys.platform
    if plat.startswith("linux"):
        playerctl_bin = which("playerctl")
        if playerctl_bin:
            try:
                res = run(
                    [playerctl_bin, "-a", "status"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=0.8,
                    check=False,
                )
                statuses = [
                    line.strip().lower() for line in (res.stdout or "").splitlines() if line.strip()
                ]
                if "playing" in statuses:
                    return "playing"
                if "paused" in statuses or "stopped" in statuses:
                    return "paused"
            except (OSError, subprocess.SubprocessError):
                pass
        busctl_bin = which("busctl")
        if busctl_bin:
            target_svc = _MPRIS_STATE.get("last_player") or ""
            if target_svc.startswith("org.mpris.MediaPlayer2."):
                try:
                    res = run(
                        [
                            busctl_bin,
                            "--user",
                            "get-property",
                            target_svc,
                            "/org/mpris/MediaPlayer2",
                            "org.mpris.MediaPlayer2.Player",
                            "PlaybackStatus",
                        ],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=0.8,
                        check=False,
                    )
                    low = (res.stdout or "").lower()
                    if "playing" in low:
                        return "playing"
                    if "paused" in low or "stopped" in low:
                        return "paused"
                except (OSError, subprocess.SubprocessError):
                    pass
        return "unknown"

    if plat == "darwin":
        osascript_bin = which("osascript")
        if osascript_bin:
            script = (
                'if application "Spotify" is running then\n'
                '  tell application "Spotify" to return player state as string\n'
                'else if application "Music" is running then\n'
                '  tell application "Music" to return player state as string\n'
                "end if"
            )
            try:
                res = run(
                    [osascript_bin, "-e", script],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=0.8,
                    check=False,
                )
                low = (res.stdout or "").strip().lower()
                if low == "playing":
                    return "playing"
                if low in ("paused", "stopped"):
                    return "paused"
            except (OSError, subprocess.SubprocessError):
                pass
        return "unknown"

    return "unknown"


def copy_text_to_clipboard(
    text: str,
    *,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> bool:
    """Copy *text* to the system clipboard (Windows/macOS/Linux Wayland/X11)."""
    if not text:
        return True
    plat = platform if platform is not None else sys.platform
    cmd: list[str] | None = None
    if plat == "win32":
        clip = which("clip")
        if clip:
            cmd = [clip]
    elif plat == "darwin":
        pbcopy = which("pbcopy")
        if pbcopy:
            cmd = [pbcopy]
    else:
        wl_copy = which("wl-copy")
        xclip = which("xclip")
        xsel = which("xsel")
        if os.environ.get("WAYLAND_DISPLAY") and wl_copy:
            cmd = [wl_copy]
        elif xclip:
            cmd = [xclip, "-selection", "clipboard", "-in"]
        elif xsel:
            cmd = [xsel, "--clipboard", "--input"]
        elif wl_copy:
            cmd = [wl_copy]

    if cmd is None:
        return False

    kwargs: dict[str, object] = {
        "input": text.encode("utf-8"),
        "stdin": None,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "timeout": 1.5,
        "check": False,
    }
    if plat != "win32":
        kwargs["start_new_session"] = True
    try:
        res = run(cmd, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0


MAX_CLIPBOARD_LEN = 4096


def read_text_from_clipboard(
    *,
    max_len: int = MAX_CLIPBOARD_LEN,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> str | None:
    """Read UTF-8 text from the host system clipboard (Windows/macOS/Linux Wayland/X11)."""
    plat = platform if platform is not None else sys.platform
    cmd: list[str] | None = None
    if plat == "win32":
        ps = which("powershell.exe") or which("powershell")
        if ps:
            cmd = [ps, "-NoProfile", "-Command", "Get-Clipboard -Raw"]
    elif plat == "darwin":
        pbpaste = which("pbpaste")
        if pbpaste:
            cmd = [pbpaste]
    else:
        wl_paste = which("wl-paste")
        xclip = which("xclip")
        xsel = which("xsel")
        if os.environ.get("WAYLAND_DISPLAY") and wl_paste:
            cmd = [wl_paste, "--no-newline"]
        elif xclip:
            cmd = [xclip, "-selection", "clipboard", "-o"]
        elif xsel:
            cmd = [xsel, "--clipboard", "--output"]
        elif wl_paste:
            cmd = [wl_paste, "--no-newline"]

    if cmd is None:
        return None
    try:
        res = run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    text = (res.stdout or b"").decode("utf-8", errors="replace")
    if len(text) > max_len:
        text = text[:max_len]
    return text


def try_linux_clipboard_type(
    text: str,
    press_fn: Callable[[Sequence[str]], None],
    *,
    paste_keys: Sequence[str] = ("ctrl", "v"),
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Copy *text* to the desktop clipboard and paste it for full Unicode/multilingual support."""
    if not text:
        return True

    if not copy_text_to_clipboard(text, platform="linux", which=which, run=run):
        return False

    sleep(0.025)
    press_fn(list(paste_keys))
    return True


class InputBackend(ABC):
    """Abstract interface for OS-specific keyboard/media input dispatchers."""

    name: str = "base"

    def start(self) -> None:
        """Initialize resources or helper daemons needed by the backend."""

    def stop(self) -> None:
        """Release resources or stop managed helper processes."""

    @abstractmethod
    def press_keys(self, keys: Sequence[str]) -> None:
        """Press and release a single key or key combination (e.g. ['ctrl', 'f5'])."""

    def move_mouse(self, dx: int, dy: int) -> None:
        """Move the mouse cursor by relative pixel offsets *(dx, dy)*."""
        raise BackendError(f"Backend {self.name!r} does not support relative mouse movement.")

    def move_mouse_abs(
        self,
        norm_x: float,
        norm_y: float,
        *,
        bounds: tuple[int, int, int, int] | None = None,
    ) -> None:
        """Move the mouse cursor to normalized coordinates *(norm_x, norm_y)* in ``[0, 1]``."""
        raise BackendError(f"Backend {self.name!r} does not support absolute mouse positioning.")

    def click_mouse(self, button: str = "left") -> None:
        """Click a mouse button ('left', 'right', or 'middle')."""
        raise BackendError(f"Backend {self.name!r} does not support mouse clicks.")

    def mouse_down(self, button: str = "left") -> None:
        """Press and hold a mouse button ('left', 'right', or 'middle') for dragging."""
        raise BackendError(f"Backend {self.name!r} does not support mouse button hold.")

    def mouse_up(self, button: str = "left") -> None:
        """Release a previously held mouse button ('left', 'right', or 'middle')."""
        raise BackendError(f"Backend {self.name!r} does not support mouse button release.")

    def scroll_mouse(self, dy: int, dx: int = 0) -> None:
        """Scroll vertically (*dy*) and/or horizontally (*dx*) in wheel steps."""
        raise BackendError(f"Backend {self.name!r} does not support mouse wheel scrolling.")

    def zoom(self, delta: int) -> None:
        """Zoom in (*delta > 0*) or out (*delta < 0*) in the focused application."""
        raise BackendError(f"Backend {self.name!r} does not support zoom gestures.")

    def pinch_zoom(self, phase: str, scale: float = 1.0) -> None:
        """Dispatch a continuous 2-finger optical pinch-zoom gesture (``begin|update|end``).

        Backends with native multi-touch support (Linux uinput touchpad, Windows Touch Injection)
        override this for smooth visual-viewport magnification without page scaling. Other backends
        fall back to incremental ``zoom()`` steps.
        """
        prev = getattr(self, "_fallback_pinch_scale", 1.0)
        if phase == "begin":
            self._fallback_pinch_scale = 1.0
            return
        if phase == "end":
            self._fallback_pinch_scale = 1.0
            return
        if phase == "update" and scale > 0:
            ratio = scale / max(0.1, float(prev))
            if ratio >= 1.15:
                self.zoom(1)
                self._fallback_pinch_scale = scale
            elif ratio <= 0.87:
                self.zoom(-1)
                self._fallback_pinch_scale = scale

    def type_text(self, text: str) -> None:
        """Type raw UTF-8 text into the currently focused desktop window."""
        raise BackendError(f"Backend {self.name!r} does not support text typing.")

    def set_terminal_focused(self, active: bool) -> None:
        """Hint whether the focused window is a terminal (e.g. Ctrl+Shift+V vs Ctrl+V)."""
        _ = active

    def __enter__(self) -> InputBackend:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()
