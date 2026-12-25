"""Opt-in low-latency host desktop audio streaming for Remote mode (PCM over HTTP stream)."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import logging
import queue
import shutil
import subprocess
import sys
import threading
from typing import Any

logger = logging.getLogger(__name__)

AUDIO_SAMPLE_RATE = 24000
AUDIO_CHANNELS = 1
AUDIO_CHUNK_BYTES = 1920  # 40ms @ 24kHz mono s16le (24000 * 2 * 0.04)
MAX_AUDIO_LISTENERS = 8
MAX_LISTENER_QUEUE = 12  # ~480ms max buffer before dropping oldest frame


def _resolve_linux_monitor_device(
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str:
    """Resolve the active default sink's monitor source on PipeWire/PulseAudio."""
    pactl = which("pactl")
    if pactl:
        try:
            res = run(
                [pactl, "get-default-sink"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            sink = (res.stdout or "").strip()
            if res.returncode == 0 and sink and "\n" not in sink:
                return sink if sink.endswith(".monitor") else f"{sink}.monitor"
        except (OSError, subprocess.SubprocessError):
            pass
    return "@DEFAULT_MONITOR@"


def detect_audio_capture_command(
    *,
    platform: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[list[str], str] | None:
    """Return ``(argv, backend_name)`` for capturing host loopback audio, or None if unavailable."""
    plat = platform if platform is not None else sys.platform
    if plat.startswith("linux"):
        parec = which("parec")
        if parec:
            monitor_dev = _resolve_linux_monitor_device(which=which, run=run)
            return (
                [
                    parec,
                    "--format=s16le",
                    f"--rate={AUDIO_SAMPLE_RATE}",
                    f"--channels={AUDIO_CHANNELS}",
                    "--latency-msec=40",
                    "-d",
                    monitor_dev,
                ],
                "parec",
            )
        ffmpeg = which("ffmpeg")
        if ffmpeg:
            monitor_dev = _resolve_linux_monitor_device(which=which, run=run)
            return (
                [
                    ffmpeg,
                    "-loglevel",
                    "error",
                    "-f",
                    "pulse",
                    "-i",
                    monitor_dev,
                    "-ac",
                    str(AUDIO_CHANNELS),
                    "-ar",
                    str(AUDIO_SAMPLE_RATE),
                    "-f",
                    "s16le",
                    "-",
                ],
                "ffmpeg-pulse",
            )
        return None
    if plat == "win32":
        ffmpeg = which("ffmpeg")
        if ffmpeg:
            return (
                [
                    ffmpeg,
                    "-loglevel",
                    "error",
                    "-f",
                    "wasapi",
                    "-i",
                    "default",
                    "-ac",
                    str(AUDIO_CHANNELS),
                    "-ar",
                    str(AUDIO_SAMPLE_RATE),
                    "-f",
                    "s16le",
                    "-",
                ],
                "ffmpeg-wasapi",
            )
        return None
    if plat == "darwin":
        ffmpeg = which("ffmpeg")
        if ffmpeg:
            return (
                [
                    ffmpeg,
                    "-loglevel",
                    "error",
                    "-f",
                    "avfoundation",
                    "-i",
                    ":0",
                    "-ac",
                    str(AUDIO_CHANNELS),
                    "-ar",
                    str(AUDIO_SAMPLE_RATE),
                    "-f",
                    "s16le",
                    "-",
                ],
                "ffmpeg-avfoundation",
            )
        return None
    return None


class HostAudioStreamer:
    """Lazy, thread-safe host audio loopback streamer (off by default, admin-controlled)."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        popen_fn: Callable[..., Any] = subprocess.Popen,
        command_detector: Callable[[], tuple[list[str], str] | None] = detect_audio_capture_command,
    ) -> None:
        self._lock = threading.Lock()
        self._enabled = bool(enabled)
        self._popen_fn = popen_fn
        self._command_detector = command_detector
        self._detected = command_detector()
        self._listeners: set[queue.Queue[bytes | None]] = set()
        self._proc: Any = None
        self._reader_thread: threading.Thread | None = None
        self._closed = False

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def available(self) -> bool:
        return self._detected is not None

    def set_enabled(self, enabled: bool) -> bool:
        want = bool(enabled)
        with self._lock:
            if self._closed:
                return False
            self._enabled = want
            if not want:
                self._stop_capture_locked()
                for q in list(self._listeners):
                    with contextlib.suppress(queue.Full):
                        q.put_nowait(None)
            elif self._listeners:
                self._ensure_capture_locked()
            return self._enabled

    def subscribe(self) -> queue.Queue[bytes | None] | None:
        """Register an audio stream listener; returns None if disabled, unavailable, or full."""
        with self._lock:
            if self._closed or not self._enabled or self._detected is None:
                return None
            if len(self._listeners) >= MAX_AUDIO_LISTENERS:
                return None
            q: queue.Queue[bytes | None] = queue.Queue(maxsize=MAX_LISTENER_QUEUE)
            self._listeners.add(q)
            self._ensure_capture_locked()
            return q

    def unsubscribe(self, q: queue.Queue[bytes | None]) -> None:
        with self._lock:
            self._listeners.discard(q)
            if not self._listeners:
                self._stop_capture_locked()

    def _ensure_capture_locked(self) -> None:
        if self._proc is not None:
            return
        # Re-resolve active sink/monitor right before spawning so output switches take effect immediately.
        refreshed = self._command_detector()
        if refreshed is not None:
            self._detected = refreshed
        if self._detected is None:
            return
        argv, backend_name = self._detected
        try:
            proc = self._popen_fn(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            logger.warning("Failed to start host audio capture (%s): %s", backend_name, exc)
            return
        self._proc = proc
        t = threading.Thread(
            target=self._pump_loop,
            args=(proc,),
            name="slider-audio-pump",
            daemon=True,
        )
        self._reader_thread = t
        t.start()
        logger.info("Host audio stream started (%s, %dHz mono)", backend_name, AUDIO_SAMPLE_RATE)

    def _pump_loop(self, proc: Any) -> None:
        stdout = getattr(proc, "stdout", None)
        try:
            while stdout is not None:
                chunk = stdout.read(AUDIO_CHUNK_BYTES)
                if not chunk:
                    break
                with self._lock:
                    if self._proc is not proc or not self._enabled or not self._listeners:
                        break
                    targets = list(self._listeners)
                for q in targets:
                    if q.full():
                        with contextlib.suppress(queue.Empty):
                            q.get_nowait()
                    with contextlib.suppress(queue.Full):
                        q.put_nowait(chunk)
        except Exception:
            logger.debug("Host audio capture loop ended", exc_info=True)
        finally:
            with self._lock:
                if self._proc is proc:
                    self._proc = None
                for q in list(self._listeners):
                    with contextlib.suppress(queue.Full):
                        q.put_nowait(None)
            self._terminate_proc(proc)

    @staticmethod
    def _terminate_proc(proc: Any) -> None:
        if proc is None:
            return
        with contextlib.suppress(Exception):
            proc.terminate()
        with contextlib.suppress(Exception):
            proc.wait(timeout=1.0)
        with contextlib.suppress(Exception):
            if getattr(proc, "poll", lambda: 0)() is None:
                proc.kill()
        with contextlib.suppress(Exception):
            if getattr(proc, "stdout", None) is not None:
                proc.stdout.close()

    def _stop_capture_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            self._terminate_proc(proc)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._enabled = False
            self._stop_capture_locked()
            for q in list(self._listeners):
                with contextlib.suppress(queue.Full):
                    q.put_nowait(None)
            self._listeners.clear()

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._enabled,
                "available": self._detected is not None,
                "backend": self._detected[1] if self._detected is not None else "unavailable",
                "sample_rate": AUDIO_SAMPLE_RATE,
                "channels": AUDIO_CHANNELS,
                "listeners": len(self._listeners),
            }
