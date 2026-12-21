"""Cross-platform presentation privacy guardrails (desktop audio mute & Do-Not-Disturb)."""

from __future__ import annotations

from collections.abc import Callable
import logging
import shutil
import subprocess
import sys
import threading
from typing import Any

logger = logging.getLogger(__name__)


def _default_run(argv: list[str], timeout: float = 2.5) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


class PrivacyGuardController:
    """Safe, reversible OS-aware desktop audio mute and notification DND guardrail."""

    def __init__(
        self,
        *,
        platform: str = sys.platform,
        which: Callable[[str], str | None] = shutil.which,
        run: Callable[..., subprocess.CompletedProcess[str]] = _default_run,
    ) -> None:
        self._platform = platform
        self._which = which
        self._run = run
        self._lock = threading.Lock()
        self._audio_muted_by_us = False
        self._audio_backend: str = ""
        self._dnd_enabled_by_us = False
        self._dnd_backend: str = ""
        self._last_note: str = ""

    def _detect_audio_backend(self) -> str:
        if self._platform.startswith("linux"):
            if self._which("wpctl"):
                return "wpctl"
            if self._which("pactl"):
                return "pactl"
        elif self._platform == "darwin":
            if self._which("osascript"):
                return "osascript"
        elif self._platform == "win32" and (self._which("powershell") or self._which("pwsh")):
            return "powershell"
        return "none"

    def _detect_dnd_backend(self) -> str:
        if self._platform.startswith("linux"):
            if self._which("makoctl"):
                return "makoctl"
            if self._which("dunstctl"):
                return "dunstctl"
            if self._which("gsettings"):
                return "gsettings"
        elif self._platform == "darwin" and self._which("shortcuts"):
            return "shortcuts"
        return "none"

    def _apply_audio_mute(self, mute: bool) -> tuple[bool, str, str]:
        backend = self._detect_audio_backend()
        try:
            if backend == "wpctl":
                flag = "1" if mute else "0"
                res = self._run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", flag], timeout=2.0)
                return res.returncode == 0, backend, "" if res.returncode == 0 else "wpctl failed"
            if backend == "pactl":
                flag = "1" if mute else "0"
                res = self._run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", flag], timeout=2.0)
                return res.returncode == 0, backend, "" if res.returncode == 0 else "pactl failed"
            if backend == "osascript":
                script = "set volume with output muted" if mute else "set volume without output muted"
                res = self._run(["osascript", "-e", script], timeout=2.0)
                return res.returncode == 0, backend, "" if res.returncode == 0 else "osascript failed"
            if backend == "powershell":
                ps = self._which("pwsh") or self._which("powershell") or "powershell"
                # Toggle Windows system audio mute via WScript.Shell VK_VOLUME_MUTE (173).
                cmd = "$obj = New-Object -ComObject WScript.Shell; $obj.SendKeys([char]173)"
                res = self._run([ps, "-NoProfile", "-Command", cmd], timeout=3.0)
                return res.returncode == 0, backend, "" if res.returncode == 0 else "powershell failed"
        except (OSError, subprocess.SubprocessError) as exc:
            return False, backend, str(exc)
        return False, "none", "No supported desktop audio mute tool detected"

    def _apply_dnd(self, enable: bool) -> tuple[bool, str, str]:
        backend = self._detect_dnd_backend()
        try:
            if backend == "makoctl":
                argv = ["makoctl", "mode", "-a" if enable else "-r", "do-not-disturb"]
                res = self._run(argv, timeout=2.0)
                return res.returncode == 0, backend, "" if res.returncode == 0 else "makoctl failed"
            if backend == "dunstctl":
                argv = ["dunstctl", "set-paused", "true" if enable else "false"]
                res = self._run(argv, timeout=2.0)
                return res.returncode == 0, backend, "" if res.returncode == 0 else "dunstctl failed"
            if backend == "gsettings":
                val = "false" if enable else "true"
                argv = [
                    "gsettings",
                    "set",
                    "org.gnome.desktop.notifications",
                    "show-banners",
                    val,
                ]
                res = self._run(argv, timeout=2.0)
                return res.returncode == 0, backend, "" if res.returncode == 0 else "gsettings failed"
        except (OSError, subprocess.SubprocessError) as exc:
            return False, backend, str(exc)
        return False, "none", "No supported Do-Not-Disturb tool detected on this desktop"

    def set_guardrails(
        self,
        *,
        mute_audio: bool | None = None,
        dnd: bool | None = None,
    ) -> dict[str, Any]:
        """Enable or restore desktop audio mute and Do-Not-Disturb guardrails."""
        notes: list[str] = []
        with self._lock:
            if mute_audio is not None:
                ok, backend, err = self._apply_audio_mute(bool(mute_audio))
                self._audio_backend = backend
                if ok:
                    self._audio_muted_by_us = bool(mute_audio)
                    logger.info(
                        "Privacy guard: desktop audio %s (%s)",
                        "muted" if mute_audio else "unmuted",
                        backend,
                    )
                elif err:
                    notes.append(err)
            if dnd is not None:
                ok, backend, err = self._apply_dnd(bool(dnd))
                self._dnd_backend = backend
                if ok:
                    self._dnd_enabled_by_us = bool(dnd)
                    logger.info(
                        "Privacy guard: Do-Not-Disturb %s (%s)",
                        "enabled" if dnd else "disabled",
                        backend,
                    )
                elif err:
                    notes.append(err)
            self._last_note = "; ".join(notes)
            return self._status_locked()

    def restore(self) -> None:
        """Restore any audio mute or DND state modified by this session on shutdown."""
        with self._lock:
            if self._audio_muted_by_us:
                self._apply_audio_mute(False)
                self._audio_muted_by_us = False
            if self._dnd_enabled_by_us:
                self._apply_dnd(False)
                self._dnd_enabled_by_us = False

    def _status_locked(self) -> dict[str, Any]:
        audio_avail = self._detect_audio_backend()
        dnd_avail = self._detect_dnd_backend()
        return {
            "audio_muted": self._audio_muted_by_us,
            "audio_backend": self._audio_backend or audio_avail,
            "audio_supported": audio_avail != "none",
            "dnd_active": self._dnd_enabled_by_us,
            "dnd_backend": self._dnd_backend or dnd_avail,
            "dnd_supported": dnd_avail != "none",
            "note": self._last_note,
        }

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            return self._status_locked()
