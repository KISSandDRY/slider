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

    def _read_windows_sink_name(self) -> str:
        """Read default output device name via ``winmm.waveOutGetDevCapsW`` (pure ctypes, <1ms)."""
        if sys.platform != "win32":
            return ""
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
            wave_mapper = ctypes.c_size_t(-1).value
            if winmm.waveOutGetDevCapsW(wave_mapper, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                return (caps.szPname or "").strip()
        except Exception:
            pass
        return ""

    @staticmethod
    def _with_windows_coreaudio_endpoint(
        action: Callable[[Any, Any], Any],
    ) -> Any | None:  # pragma: no cover - Win32 COM runtime
        """Invoke *action(ep_vol, vtable)* on the Windows CoreAudio default render endpoint."""
        if sys.platform != "win32":
            return None
        import ctypes
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        clsid_mmdev = _GUID(
            0xBCDE0395,
            0xE52F,
            0x467C,
            (ctypes.c_ubyte * 8)(0x8E, 0x3D, 0xC4, 0x57, 0x92, 0x91, 0x69, 0x2E),
        )
        iid_mmdev_enum = _GUID(
            0xA95664D2,
            0x9614,
            0x4F35,
            (ctypes.c_ubyte * 8)(0xA7, 0x46, 0xDE, 0x8D, 0xB6, 0x36, 0x17, 0xE6),
        )
        iid_ep_vol = _GUID(
            0x5CDF2C82,
            0x841E,
            0x4546,
            (ctypes.c_ubyte * 8)(0x97, 0x22, 0x0C, 0xF7, 0x40, 0x78, 0x22, 0x9A),
        )

        ole32 = ctypes.WinDLL("ole32", use_last_error=False)
        ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
        ole32.CoInitializeEx.restype = ctypes.c_long
        ole32.CoUninitialize.argtypes = ()
        ole32.CoUninitialize.restype = None
        ole32.CoCreateInstance.argtypes = (
            ctypes.POINTER(_GUID),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        )
        ole32.CoCreateInstance.restype = ctypes.c_long

        # COINIT_MULTITHREADED = 0x0; RPC_E_CHANGED_MODE = -2147417850 (already STA-initialized)
        hr_init = int(ole32.CoInitializeEx(None, 0x0))
        should_uninit = hr_init in (0, 1)
        if not should_uninit and hr_init != -2147417850:
            return None

        winfunctype = getattr(ctypes, "WINFUNCTYPE", None)
        if winfunctype is None:
            return None
        release_t = winfunctype(wintypes.ULONG, ctypes.c_void_p)
        get_default_t = winfunctype(
            ctypes.c_long,
            ctypes.c_void_p,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
        )
        activate_t = winfunctype(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )

        def _vtable_of(ptr_val: int, count: int) -> Any:
            vt_ptr = ctypes.cast(ptr_val, ctypes.POINTER(ctypes.c_void_p)).contents.value
            return ctypes.cast(vt_ptr, ctypes.POINTER(ctypes.c_void_p * count)).contents

        def _release(ptr: ctypes.c_void_p) -> None:
            if ptr.value:
                vt = _vtable_of(int(ptr.value), 3)
                release_t(vt[2])(ptr.value)

        enumerator = ctypes.c_void_p()
        device = ctypes.c_void_p()
        ep_vol = ctypes.c_void_p()
        try:
            # CLSCTX_ALL = 23
            if (
                ole32.CoCreateInstance(
                    ctypes.byref(clsid_mmdev),
                    None,
                    23,
                    ctypes.byref(iid_mmdev_enum),
                    ctypes.byref(enumerator),
                )
                != 0
                or not enumerator.value
            ):
                return None
            enum_vt = _vtable_of(int(enumerator.value), 5)
            # IMMDeviceEnumerator::GetDefaultAudioEndpoint (slot 4): eRender=0, eMultimedia=1
            if (
                get_default_t(enum_vt[4])(enumerator.value, 0, 1, ctypes.byref(device)) != 0
                or not device.value
            ):
                return None
            dev_vt = _vtable_of(int(device.value), 4)
            # IMMDevice::Activate (slot 3)
            if (
                activate_t(dev_vt[3])(
                    device.value, ctypes.byref(iid_ep_vol), 23, None, ctypes.byref(ep_vol)
                )
                != 0
                or not ep_vol.value
            ):
                return None
            ep_vt = _vtable_of(int(ep_vol.value), 16)
            return action(ep_vol.value, ep_vt)
        finally:
            _release(ep_vol)
            _release(device)
            _release(enumerator)
            if should_uninit:
                ole32.CoUninitialize()

    def _read_windows_winmm(self) -> HostAudioStatus:
        """Read Windows master output volume & mute via CoreAudio COM (``IAudioEndpointVolume``)."""
        if sys.platform != "win32":
            return HostAudioStatus(supported=False, backend="coreaudio")
        try:
            import ctypes
            from ctypes import wintypes

            winfunctype = getattr(ctypes, "WINFUNCTYPE", None)
            if winfunctype is None:
                return HostAudioStatus(supported=False, backend="coreaudio")
            get_scalar_t = winfunctype(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float))
            get_mute_t = winfunctype(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))

            def _read(ep_ptr: Any, vt: Any) -> tuple[int, bool] | None:
                level = ctypes.c_float(0.5)
                muted_flag = wintypes.BOOL(0)
                if get_scalar_t(vt[9])(ep_ptr, ctypes.byref(level)) != 0:
                    return None
                if get_mute_t(vt[15])(ep_ptr, ctypes.byref(muted_flag)) != 0:
                    return None
                return max(0, min(100, round(float(level.value) * 100.0))), bool(muted_flag.value)

            res = self._with_windows_coreaudio_endpoint(_read)
            if res is None:
                return HostAudioStatus(supported=False, backend="coreaudio")
            vol, muted = res
            name = self._read_windows_sink_name() or "Speakers"
            return HostAudioStatus(
                supported=True,
                volume=vol,
                muted=muted,
                sink_type=classify_sink_type(name),
                sink_name=name[:64],
                backend="coreaudio",
            )
        except Exception as exc:
            logger.debug("Windows CoreAudio status probe failed: %s", exc)
            return HostAudioStatus(supported=False, backend="coreaudio")

    def _write_windows_coreaudio(self, *, volume: int | None, muted: bool | None) -> bool:
        """Write Windows master output volume and/or mute via CoreAudio ``IAudioEndpointVolume``."""
        if sys.platform != "win32":
            return False
        try:
            import ctypes
            from ctypes import wintypes

            winfunctype = getattr(ctypes, "WINFUNCTYPE", None)
            if winfunctype is None:
                return False
            set_scalar_t = winfunctype(ctypes.c_long, ctypes.c_void_p, ctypes.c_float, ctypes.c_void_p)
            set_mute_t = winfunctype(ctypes.c_long, ctypes.c_void_p, wintypes.BOOL, ctypes.c_void_p)

            def _write(ep_ptr: Any, vt: Any) -> bool:
                ok = True
                if volume is not None:
                    scalar = max(0.0, min(1.0, float(volume) / 100.0))
                    ok = ok and (set_scalar_t(vt[7])(ep_ptr, ctypes.c_float(scalar), None) == 0)
                if muted is not None:
                    ok = ok and (set_mute_t(vt[14])(ep_ptr, wintypes.BOOL(1 if muted else 0), None) == 0)
                return ok

            return bool(self._with_windows_coreaudio_endpoint(_write))
        except Exception as exc:
            logger.debug("Windows CoreAudio set_volume failed: %s", exc)
            return False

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
            elif backend == "winmm":
                self._write_windows_coreaudio(volume=clamped, muted=muted)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("Host audio set_volume (%s) failed: %s", backend, exc)
        return self.get_status(force=True)
