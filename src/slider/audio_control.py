"""Cross-platform host audio volume & output sink inspector/controller (cached, non-blocking)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

_CACHE_TTL_S = 1.5
_WPCTL_VOL_RE = re.compile(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
_PACTL_VOL_RE = re.compile(r"(\d{1,3})%")
_MAC_VOL_RE = re.compile(r"output volume:\s*(\d{1,3})", re.IGNORECASE)
_MAC_MUTE_RE = re.compile(r"output muted:\s*(true|false)", re.IGNORECASE)


def classify_sink_type(sink_name: str, active_port: str = "", form_factor: str = "") -> str:
    """Classify an audio output sink into ``headphones|headset|bluetooth|hdmi|usb|speakers``."""
    hay = f"{sink_name} {active_port} {form_factor}".lower()
    if any(k in hay for k in ("headset", "handsfree", "hfp", "hsp", "airpods", "buds", "earbuds")):
        return "headset"
    if any(k in hay for k in ("headphone", "earphone", "analog-output-headphones")):
        return "headphones"
    if any(k in hay for k in ("bluez", "bluetooth", "a2dp")):
        return "bluetooth"
    if any(k in hay for k in ("hdmi", "displayport", "dp-", "tv", "monitor")):
        return "hdmi"
    if any(k in hay for k in ("usb", "dac", "scarlett", "focusrite", "fiio")):
        return "usb"
    return "speakers"


@dataclass(frozen=True, slots=True)
class HostAudioStatus:
    """Snapshot of the host default audio output sink."""

    supported: bool = False
    volume: int = 50
    muted: bool = False
    sink_type: str = "speakers"
    sink_name: str = ""
    backend: str = "none"

    def to_dict(self) -> dict[str, Any]:
        return {
            "supported": self.supported,
            "volume": self.volume,
            "muted": self.muted,
            "sink_type": self.sink_type,
            "sink_name": self.sink_name,
            "backend": self.backend,
        }


def _default_run(argv: list[str], timeout: float = 1.5) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


class HostAudioController:
    """Thread-safe host volume & sink controller with short TTL caching."""

    def __init__(
        self,
        *,
        platform: str | None = None,
        which: Callable[[str], str | None] = shutil.which,
        run: Callable[..., subprocess.CompletedProcess[str]] = _default_run,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._platform = platform if platform is not None else sys.platform
        self._which = which
        self._run = run
        self._clock = clock
        self._lock = threading.Lock()
        self._cached: HostAudioStatus | None = None
        self._cached_at = 0.0

    def _detect_backend(self) -> str:
        if self._platform.startswith("linux"):
            if self._which("pactl"):
                return "pactl"
            if self._which("wpctl"):
                return "wpctl"
        elif self._platform == "darwin" and self._which("osascript"):
            return "osascript"
        elif self._platform == "win32":
            return "winmm"
        return "none"

    def _read_linux_pactl(self) -> HostAudioStatus:
        try:
            def_res = self._run(["pactl", "get-default-sink"], timeout=1.2)
            default_sink = (def_res.stdout or "").strip() if def_res.returncode == 0 else ""

            vol_res = self._run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], timeout=1.2)
            mute_res = self._run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"], timeout=1.2)
            if vol_res.returncode != 0:
                return HostAudioStatus(supported=False, backend="pactl")
            m_vol = _PACTL_VOL_RE.search(vol_res.stdout or "")
            vol = max(0, min(100, int(m_vol.group(1)))) if m_vol else 50
            muted = "yes" in (mute_res.stdout or "").lower()

            desc = default_sink
            active_port = ""
            form_factor = ""
            list_res = self._run(["pactl", "list", "sinks"], timeout=1.5)
            if list_res.returncode == 0 and list_res.stdout:
                desc, active_port, form_factor = self._parse_pactl_sinks(list_res.stdout, default_sink)
            sink_type = classify_sink_type(desc or default_sink, active_port, form_factor)
            return HostAudioStatus(
                supported=True,
                volume=vol,
                muted=muted,
                sink_type=sink_type,
                sink_name=(desc or default_sink or "Audio Output")[:64],
                backend="pactl",
            )
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            logger.debug("pactl audio status probe failed: %s", exc)
            return HostAudioStatus(supported=False, backend="pactl")

    @staticmethod
    def _parse_pactl_sinks(output: str, default_sink: str) -> tuple[str, str, str]:
        blocks = re.split(r"(?=^Sink #\d+)", output, flags=re.MULTILINE)
        chosen: str | None = None
        for blk in blocks:
            if not blk.strip():
                continue
            if default_sink and f"Name: {default_sink}" in blk:
                chosen = blk
                break
            if chosen is None and "State: RUNNING" in blk:
                chosen = blk
        if chosen is None and blocks:
            chosen = next((b for b in blocks if "Name:" in b), "")
        if not chosen:
            return default_sink, "", ""
        desc = default_sink
        active_port = ""
        form_factor = ""
        for raw_line in chosen.splitlines():
            line = raw_line.strip()
            if line.startswith("Description:"):
                desc = line.split(":", 1)[1].strip()
            elif line.startswith("Active Port:"):
                active_port = line.split(":", 1)[1].strip()
            elif line.startswith("device.form_factor") or (
                line.startswith("device.icon_name") and not form_factor
            ):
                form_factor = line.split("=", 1)[-1].strip().strip('"')
        return desc, active_port, form_factor

    def _read_linux_wpctl(self) -> HostAudioStatus:
        try:
            res = self._run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=1.2)
            if res.returncode != 0:
                return HostAudioStatus(supported=False, backend="wpctl")
            out = res.stdout or ""
            m_vol = _WPCTL_VOL_RE.search(out)
            vol = max(0, min(100, round(float(m_vol.group(1)) * 100.0))) if m_vol else 50
            muted = "[MUTED]" in out.upper()

            desc = "Audio Output"
            form_factor = ""
            insp = self._run(["wpctl", "inspect", "@DEFAULT_AUDIO_SINK@"], timeout=1.2)
            if insp.returncode == 0 and insp.stdout:
                for raw_line in insp.stdout.splitlines():
                    line = raw_line.strip()
                    if "node.description" in line and "=" in line:
                        desc = line.split("=", 1)[1].strip().strip('"')
                    elif "device.form-factor" in line and "=" in line:
                        form_factor = line.split("=", 1)[1].strip().strip('"')
            sink_type = classify_sink_type(desc, "", form_factor)
            return HostAudioStatus(
                supported=True,
                volume=vol,
                muted=muted,
                sink_type=sink_type,
                sink_name=desc[:64],
                backend="wpctl",
            )
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            logger.debug("wpctl audio status probe failed: %s", exc)
            return HostAudioStatus(supported=False, backend="wpctl")

    def _read_macos(self) -> HostAudioStatus:
        try:
            res = self._run(["osascript", "-e", "get volume settings"], timeout=1.5)
            if res.returncode != 0:
                return HostAudioStatus(supported=False, backend="osascript")
            out = res.stdout or ""
            m_vol = _MAC_VOL_RE.search(out)
            m_mute = _MAC_MUTE_RE.search(out)
            vol = max(0, min(100, int(m_vol.group(1)))) if m_vol else 50
            muted = bool(m_mute and m_mute.group(1).lower() == "true")
            return HostAudioStatus(
                supported=True,
                volume=vol,
                muted=muted,
                sink_type="speakers",
                sink_name="System Output",
                backend="osascript",
            )
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            logger.debug("osascript audio status probe failed: %s", exc)
            return HostAudioStatus(supported=False, backend="osascript")

    def _read_windows_winmm(self) -> HostAudioStatus:
        """Read default output device name via ``winmm.waveOutGetDevCapsW`` (pure ctypes, <1ms)."""
        if sys.platform != "win32":
            return HostAudioStatus(supported=False, backend="winmm")
        try:
            import ctypes
            from ctypes import wintypes

            class _WaveOutCapsW(ctypes.Structure):
                _fields_ = [
                    ("wMid", wintypes.WORD),
                    ("wPid", wintypes.WORD),
                    ("vDriverVersion", wintypes.UINT),
                    ("szPname", wintypes.WCHAR * 32),
                    ("dwFormats", wintypes.DWORD),
                    ("wChannels", wintypes.WORD),
                    ("wReserved1", wintypes.WORD),
                    ("dwSupport", wintypes.DWORD),
                ]

            winmm = ctypes.WinDLL("winmm", use_last_error=False)
            winmm.waveOutGetDevCapsW.argtypes = (
                ctypes.c_size_t,
                ctypes.POINTER(_WaveOutCapsW),
                wintypes.UINT,
            )
            winmm.waveOutGetDevCapsW.restype = wintypes.UINT
            caps = _WaveOutCapsW()
            # WAVE_MAPPER == (UINT_PTR)(-1)
            wave_mapper = ctypes.c_size_t(-1).value
            if winmm.waveOutGetDevCapsW(wave_mapper, ctypes.byref(caps), ctypes.sizeof(caps)) != 0:
                return HostAudioStatus(supported=False, backend="winmm")
            name = (caps.szPname or "").strip() or "Speakers"
            vol = 50
            if hasattr(winmm, "waveOutGetVolume"):
                winmm.waveOutGetVolume.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))
                winmm.waveOutGetVolume.restype = wintypes.UINT
                raw_vol = wintypes.DWORD(0)
                if winmm.waveOutGetVolume(None, ctypes.byref(raw_vol)) == 0:
                    vol = max(0, min(100, round(((raw_vol.value & 0xFFFF) / 65535.0) * 100.0)))
            return HostAudioStatus(
                supported=True,
                volume=vol,
                muted=(vol == 0),
                sink_type=classify_sink_type(name),
                sink_name=name[:64],
                backend="winmm",
            )
        except Exception as exc:
            logger.debug("winmm audio status probe failed: %s", exc)
            return HostAudioStatus(supported=False, backend="winmm")

    def _probe_status(self) -> HostAudioStatus:
        backend = self._detect_backend()
        if backend == "pactl":
            return self._read_linux_pactl()
        if backend == "wpctl":
            return self._read_linux_wpctl()
        if backend == "osascript":
            return self._read_macos()
        if backend == "winmm":
            return self._read_windows_winmm()
        return HostAudioStatus(supported=False, backend="none")

    def get_status(self, *, force: bool = False) -> dict[str, Any]:
        """Return cached host audio status dict without blocking on repeated polls."""
        now = self._clock()
        with self._lock:
            if not force and self._cached is not None and (now - self._cached_at) < _CACHE_TTL_S:
                return self._cached.to_dict()
        status = self._probe_status()
        with self._lock:
            self._cached = status
            self._cached_at = self._clock()
            return status.to_dict()

    def set_volume(self, *, volume: int | None = None, muted: bool | None = None) -> dict[str, Any]:
        """Set host output volume (0-100) and/or mute state, returning the refreshed status."""
        backend = self._detect_backend()
        clamped: int | None = None
        if volume is not None:
            clamped = max(0, min(100, int(volume)))
        try:
            if backend == "pactl":
                if clamped is not None:
                    self._run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{clamped}%"], timeout=1.2)
                if muted is not None:
                    self._run(
                        ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if muted else "0"],
                        timeout=1.2,
                    )
            elif backend == "wpctl":
                if clamped is not None:
                    self._run(
                        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{clamped / 100.0:.2f}"],
                        timeout=1.2,
                    )
                if muted is not None:
                    self._run(
                        ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muted else "0"],
                        timeout=1.2,
                    )
            elif backend == "osascript":
                if clamped is not None:
                    self._run(
                        ["osascript", "-e", f"set volume output volume {clamped}"],
                        timeout=1.5,
                    )
                if muted is not None:
                    cmd = "set volume with output muted" if muted else "set volume without output muted"
                    self._run(["osascript", "-e", cmd], timeout=1.5)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("Host audio set_volume (%s) failed: %s", backend, exc)
        return self.get_status(force=True)
