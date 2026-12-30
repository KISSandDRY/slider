"""Cross-platform click-through host screen overlay controller."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import logging
import os
import sys
import threading
import time
from typing import Any, Protocol

from .overlay_linux import LinuxOverlayProcess, find_linux_overlay_python
from .overlay_win32 import Win32OverlayWindow

logger = logging.getLogger(__name__)

OVERLAY_PUSH_INTERVAL_S = 1.0 / 60.0


class OverlayBackend(Protocol):
    """Minimal protocol implemented by OS screen overlay backends."""

    def start(self) -> None: ...
    def push_state(self, snapshot: dict[str, Any]) -> None: ...
    def stop(self) -> None: ...


@dataclass(frozen=True, slots=True)
class OverlayCapability:
    """Read-only report of native screen overlay readiness."""

    backend: str
    ready: bool
    detail: str


def detect_overlay_capability() -> OverlayCapability:
    """Inspect whether the current host supports a native click-through screen overlay."""
    if sys.platform == "win32":
        return OverlayCapability(
            backend="win32_layered",
            ready=True,
            detail="Win32 layered GDI+ click-through overlay (built-in)",
        )
    if sys.platform.startswith("linux"):
        if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
            return OverlayCapability(
                backend="none",
                ready=False,
                detail="No DISPLAY or WAYLAND_DISPLAY session detected",
            )
        found = find_linux_overlay_python()
        if found is None:
            return OverlayCapability(
                backend="none",
                ready=False,
                detail="GTK3 + PyGObject + Cairo not found (web canvas preview still works)",
            )
        _py, mode = found
        return OverlayCapability(
            backend=f"linux_{mode}",
            ready=True,
            detail=f"GTK3 + Cairo click-through overlay ({mode})",
        )
    return OverlayCapability(
        backend="none",
        ready=False,
        detail="Web canvas preview only (native desktop overlay not available on this OS)",
    )


_ORIG_DETECT_CAPABILITY = detect_overlay_capability
_CAP_CACHE_LOCK = threading.Lock()
_CAP_CACHE_KEY: tuple[str, str, str] | None = None
_CAP_CACHE_VAL: OverlayCapability | None = None
_CAP_CACHE_TS: float = 0.0
_CAP_CACHE_TTL_S = 60.0


def _detect_overlay_capability_cached() -> OverlayCapability:
    """Cached capability check for hot status paths; bypassed automatically when patched in tests."""
    if detect_overlay_capability is not _ORIG_DETECT_CAPABILITY:
        return detect_overlay_capability()
    key = (sys.platform, os.environ.get("WAYLAND_DISPLAY", ""), os.environ.get("DISPLAY", ""))
    now = time.monotonic()
    with _CAP_CACHE_LOCK:
        if (
            _CAP_CACHE_VAL is not None
            and key == _CAP_CACHE_KEY
            and (now - _CAP_CACHE_TS) < _CAP_CACHE_TTL_S
        ):
            return _CAP_CACHE_VAL
    cap = detect_overlay_capability()
    with _CAP_CACHE_LOCK:
        globals()["_CAP_CACHE_KEY"] = key
        globals()["_CAP_CACHE_VAL"] = cap
        globals()["_CAP_CACHE_TS"] = now
    return cap


def _create_default_backend(
    on_panic_clear: Callable[[], Any] | None = None,
) -> tuple[OverlayBackend | None, str]:
    if sys.platform == "win32":
        return (Win32OverlayWindow(on_panic_clear=on_panic_clear), "win32_layered")
    if sys.platform.startswith("linux"):
        found = find_linux_overlay_python()
        if found is not None:
            py_bin, mode = found
            return (
                LinuxOverlayProcess(python_bin=py_bin, on_panic_clear=on_panic_clear),
                f"linux_{mode}",
            )
    return (None, "none")


class ScreenOverlayController:
    """Lazy, ~60 Hz coalesced controller for the host's visual laser & paint overlay."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        backend_factory: Callable[[], tuple[OverlayBackend | None, str]] | None = None,
        on_status_change: Callable[[], None] | None = None,
        on_panic_clear: Callable[[], Any] | None = None,
    ) -> None:
        self._enabled = bool(enabled)
        self._on_panic_clear = on_panic_clear
        self._uses_default_factory = backend_factory is None
        self._backend_factory = backend_factory or (
            lambda: _create_default_backend(on_panic_clear=self._on_panic_clear)
        )
        self._on_status_change = on_status_change
        self._lock = threading.Lock()
        self._wakeup = threading.Event()
        self._stop_event = threading.Event()
        self._backend: OverlayBackend | None = None
        self._backend_name = "disabled" if not self._enabled else "idle"
        self._failed = False
        self._retry_count = 0
        self._max_retries = 3
        self._last_failure_at = 0.0
        self._retry_cooldown_s = 15.0
        self._available = bool(self._enabled)
        self._fallback_reason = ""
        self._cap_checked = not (self._enabled and self._uses_default_factory)
        self._started = False
        self._last_pushed_strokes_ver: int = -1
        self._last_snapshot_strokes: list[dict[str, Any]] = []
        self._pending_snapshot: dict[str, Any] | None = None
        self._pending_deltas: list[dict[str, Any]] = []
        self._pending_laser: tuple[dict[str, Any], int] | None = None
        self._target_monitor: str = "auto"
        self._target_rect: tuple[int, int, int, int] | None = None
        self._content_aspect: float | None = None
        self._worker: threading.Thread | None = None

    @staticmethod
    def _apply_backend_aspect(backend: Any, aspect: float | None) -> None:
        setter = getattr(backend, "set_content_aspect", None)
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(aspect)

    def set_content_aspect(self, aspect: float | None) -> None:
        """Set optional fitted slide aspect ratio (e.g. 16/9) for letterbox-aligned rendering."""
        norm = float(aspect) if (aspect is not None and 0.4 <= float(aspect) <= 3.0) else None
        with self._lock:
            if (
                self._content_aspect is not None
                and norm is not None
                and abs(self._content_aspect - norm) < 0.002
            ) or (self._content_aspect is None and norm is None):
                return
            self._content_aspect = norm
            backend = self._backend
        if backend is not None:
            self._apply_backend_aspect(backend, norm)

    @staticmethod
    def _apply_backend_monitor(
        backend: Any, monitor_id: str, rect: tuple[int, int, int, int] | None
    ) -> None:
        setter = getattr(backend, "set_target_monitor", None)
        if not callable(setter):
            return
        with contextlib.suppress(Exception):
            try:
                setter(monitor_id, rect=rect)
            except TypeError:
                setter(monitor_id)

    def set_target_monitor(
        self, monitor_id: str, *, rect: tuple[int, int, int, int] | None = None
    ) -> str:
        """Select the host display monitor (and optional logical rect) targeted by the overlay."""
        clean = (monitor_id or "auto").strip()[:64] or "auto"
        with self._lock:
            self._target_monitor = clean
            self._target_rect = rect
            backend = self._backend
        if backend is not None:
            self._apply_backend_monitor(backend, clean, rect)
        return clean

    def _ensure_cap_checked(self) -> None:
        with self._lock:
            if self._cap_checked or not self._enabled or not self._uses_default_factory:
                return
        cap = _detect_overlay_capability_cached()
        with self._lock:
            if self._cap_checked:
                return
            self._cap_checked = True
            self._available = cap.ready
            if not cap.ready:
                self._backend_name = cap.backend
                self._fallback_reason = cap.detail

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        """Enable or disable the native screen overlay live without restarting the server."""
        want = bool(enabled)
        should_stop = False
        with self._lock:
            self._enabled = want
            if want:
                self._stop_event.clear()
                self._failed = False
                self._retry_count = 0
                self._cap_checked = not self._uses_default_factory
                if self._backend_name == "disabled":
                    self._backend_name = "idle"
            else:
                self._backend_name = "disabled"
                should_stop = self._started or self._backend is not None
        if should_stop:
            self.stop()

    def reset_for_resume(self, *, enabled: bool | None = None) -> None:
        """Re-arm the overlay controller after Standby stop() so laser/ink work on resume."""
        with self._lock:
            if enabled is not None:
                self._enabled = bool(enabled)
            self._stop_event.clear()
            self._started = False
            self._failed = False
            self._retry_count = 0
            self._last_failure_at = 0.0
            self._fallback_reason = ""
            self._pending_snapshot = None
            self._pending_deltas.clear()
            self._pending_laser = None
            self._last_pushed_strokes_ver = -1
            self._last_snapshot_strokes = []
            self._cap_checked = not (self._enabled and self._uses_default_factory)
            self._available = bool(self._enabled)
            self._backend_name = "idle" if self._enabled else "disabled"

    @property
    def can_render(self) -> bool:
        self._ensure_cap_checked()
        with self._lock:
            if not self._enabled or not self._available or self._stop_event.is_set():
                return False
            if self._failed:
                return self._can_retry_locked()
            return True

    def trigger_panic_clear(self) -> None:
        """Immediately clear the active overlay window and invoke any registered panic callback."""
        self.push_snapshot({"strokes": [], "strokes_version": -1, "laser": {"active": False}})
        if self._on_panic_clear is not None:
            self._on_panic_clear()

    def status_dict(self) -> dict[str, Any]:
        self._ensure_cap_checked()
        with self._lock:
            panic_hint = (
                "Ctrl+Shift+Alt+X (Host) / Ctrl+Shift+X (Web)"
                if sys.platform == "win32"
                else "Ctrl+Shift+X (Web) / Tray / TUI :clear-ink"
            )
            return {
                "enabled": self._enabled,
                "active": self._backend is not None,
                "available": self._available and not self._failed,
                "backend": self._backend_name,
                "failed": self._failed,
                "fallback_reason": self._fallback_reason,
                "panic_hotkey": panic_hint,
                "target_monitor": self._target_monitor,
            }

    @staticmethod
    def _snapshot_has_content(snapshot: dict[str, Any]) -> bool:
        laser = snapshot.get("laser") or {}
        return bool(laser.get("active") or snapshot.get("strokes"))

    def _can_retry_locked(self) -> bool:
        if not self._available or self._stop_event.is_set():
            return False
        if self._retry_count < self._max_retries:
            return True
        if (
            self._last_failure_at > 0
            and (time.monotonic() - self._last_failure_at) >= self._retry_cooldown_s
        ):
            self._retry_count = 0
            return True
        return False

    def _start_worker_if_needed_locked(self) -> threading.Thread | None:
        if self._started and self._worker is not None and self._worker.is_alive():
            return None
        if self._failed:
            if not self._can_retry_locked():
                return None
            self._failed = False
            self._fallback_reason = ""
            self._retry_count += 1
        self._started = True
        worker = threading.Thread(
            target=self._run_worker,
            name="slider-overlay-worker",
            daemon=True,
        )
        self._worker = worker
        return worker

    def push_snapshot(self, snapshot: dict[str, Any]) -> None:
        """Schedule a coalesced render update; starts or recovers the native overlay lazily."""
        if not self._enabled or self._stop_event.is_set():
            return
        worker: threading.Thread | None = None
        with self._lock:
            if not self._available:
                return
            if self._failed and not self._can_retry_locked():
                return
            if not self._started and not self._snapshot_has_content(snapshot):
                return
            self._pending_snapshot = snapshot
            self._pending_deltas.clear()
            self._pending_laser = None
            worker = self._start_worker_if_needed_locked()
        if worker is not None:
            worker.start()
        self._wakeup.set()

    def push_delta(self, delta: dict[str, Any]) -> None:
        """Schedule a lightweight incremental stroke delta (begin/append) without full copy."""
        if not self._enabled or self._stop_event.is_set():
            return
        worker: threading.Thread | None = None
        with self._lock:
            if not self._available:
                return
            if self._failed and not self._can_retry_locked():
                return
            # Coalesce consecutive appends to the same stroke ID to minimize pipe traffic.
            if (
                delta.get("op") == "append"
                and self._pending_deltas
                and self._pending_deltas[-1].get("op") == "append"
                and self._pending_deltas[-1].get("id") == delta.get("id")
            ):
                prev = self._pending_deltas[-1]
                prev["points"] = list(prev.get("points") or []) + list(delta.get("points") or [])
                prev["active_drawers"] = delta.get("active_drawers", prev.get("active_drawers", []))
                prev["strokes_version"] = delta.get("strokes_version", prev.get("strokes_version", -1))
            else:
                self._pending_deltas.append(dict(delta))
            worker = self._start_worker_if_needed_locked()
        if worker is not None:
            worker.start()
        self._wakeup.set()

    def push_laser(self, laser: dict[str, Any], *, strokes_version: int = 0) -> None:
        """Schedule a lightweight 60 Hz laser-only update without deep-copying stroke lists."""
        if not self._enabled or self._stop_event.is_set():
            return
        worker: threading.Thread | None = None
        with self._lock:
            if not self._available:
                return
            if self._failed and not self._can_retry_locked():
                return
            if not self._started and not laser.get("active"):
                return
            self._pending_laser = (dict(laser), strokes_version)
            worker = self._start_worker_if_needed_locked()
        if worker is not None:
            worker.start()
        self._wakeup.set()

    def _ensure_backend_started(self) -> OverlayBackend | None:
        with self._lock:
            if self._backend is not None or self._failed:
                return self._backend
        try:
            backend, name = self._backend_factory()
            if backend is None:
                with self._lock:
                    self._backend_name = name
                    self._failed = True
                    self._available = False
                    if not self._fallback_reason:
                        self._fallback_reason = (
                            f"Native desktop overlay unavailable ({name}); browser-only ink active"
                        )
                logger.info(
                    "Native desktop overlay unavailable (%s); continuing with browser canvas.", name
                )
                if self._on_status_change is not None:
                    self._on_status_change()
                return None
            backend.start()
        except Exception as exc:
            with self._lock:
                self._backend_name = "unavailable"
                self._failed = True
                self._last_failure_at = time.monotonic()
                if self._retry_count >= self._max_retries:
                    self._available = False
                self._fallback_reason = (
                    f"Desktop compositing overlay failed ({exc}); browser-only ink active"
                )
            logger.warning("Could not start desktop annotation overlay: %s", exc)
            if self._on_status_change is not None:
                self._on_status_change()
            return None

        with self._lock:
            if self._stop_event.is_set():
                backend.stop()
                return None
            self._backend = backend
            self._backend_name = getattr(backend, "backend_mode", name)
            self._retry_count = 0
            self._failed = False
            target_mon = self._target_monitor
            target_rect = self._target_rect
            content_aspect = self._content_aspect
            logger.info("Desktop annotation overlay active (%s)", self._backend_name)
        if (target_mon and target_mon != "auto") or target_rect is not None:
            self._apply_backend_monitor(backend, target_mon, target_rect)
        if content_aspect is not None:
            self._apply_backend_aspect(backend, content_aspect)
        return backend

    def _dispatch_pending_frame(
        self,
        backend: OverlayBackend,
        snap: dict[str, Any] | None,
        deltas: list[dict[str, Any]],
        laser_req: tuple[dict[str, Any], int] | None,
    ) -> None:
        if snap is not None:
            if laser_req is not None:
                snap = {**snap, "laser": laser_req[0]}
            self._last_snapshot_strokes = list(snap.get("strokes") or [])
            self._last_pushed_strokes_ver = int(snap.get("strokes_version", -1))
            backend.push_state(snap)
            # Replay any newer stroke deltas queued during the pacing sleep after the snapshot.
            deltas = [
                d
                for d in deltas
                if int(d.get("strokes_version", 0) or 0) > self._last_pushed_strokes_ver
            ]
            if not deltas:
                return
            laser_req = None
        if deltas:
            push_delta_fn = getattr(backend, "push_delta", None)
            for d in deltas:
                self._apply_local_delta_cache(d)
                if callable(push_delta_fn):
                    push_delta_fn(d)
                else:
                    backend.push_state(
                        {
                            "strokes": self._last_snapshot_strokes,
                            "laser": laser_req[0] if laser_req else {"active": False},
                            "active_drawers": d.get("active_drawers", []),
                        }
                    )
            if laser_req is not None:
                push_laser_fn = getattr(backend, "push_laser", None)
                if callable(push_laser_fn):
                    push_laser_fn(laser_req[0])
            return
        if laser_req is not None:
            laser_data, s_ver = laser_req
            push_laser_fn = getattr(backend, "push_laser", None)
            if callable(push_laser_fn) and (
                self._last_pushed_strokes_ver == s_ver
                or (self._last_pushed_strokes_ver == -1 and s_ver == 0)
            ):
                push_laser_fn(laser_data)
            else:
                backend.push_state({"strokes": self._last_snapshot_strokes, "laser": laser_data})

    def _run_worker(self) -> None:
        last_push = 0.0
        try:
            while not self._stop_event.is_set():
                self._wakeup.wait(timeout=0.5)
                self._wakeup.clear()
                if self._stop_event.is_set():
                    break
                with self._lock:
                    snap = self._pending_snapshot
                    deltas = list(self._pending_deltas)
                    laser_req = self._pending_laser
                    self._pending_snapshot = None
                    self._pending_deltas.clear()
                    self._pending_laser = None
                if snap is None and not deltas and laser_req is None:
                    continue
                backend = self._ensure_backend_started()
                if backend is None:
                    break
                now = time.monotonic()
                wait_s = OVERLAY_PUSH_INTERVAL_S - (now - last_push)
                if wait_s > 0 and self._stop_event.wait(wait_s):
                    break
                with self._lock:
                    if self._pending_snapshot is not None:
                        snap = self._pending_snapshot
                        self._pending_snapshot = None
                        deltas.clear()
                    if self._pending_deltas:
                        deltas.extend(self._pending_deltas)
                        self._pending_deltas.clear()
                    if self._pending_laser is not None:
                        laser_req = self._pending_laser
                        self._pending_laser = None
                try:
                    self._dispatch_pending_frame(backend, snap, deltas, laser_req)
                    last_push = time.monotonic()
                    child_proc = getattr(backend, "_proc", None)
                    if child_proc is not None and child_proc.poll() is not None:
                        raise RuntimeError("Desktop overlay subprocess exited unexpectedly")
                except Exception as exc:
                    logger.warning(
                        "Desktop overlay frame push failed (%s); will auto-recover on next draw.",
                        exc,
                    )
                    with self._lock:
                        self._failed = True
                        self._started = False
                        self._last_failure_at = time.monotonic()
                        self._fallback_reason = (
                            f"Desktop overlay restarting after disconnect ({exc}); browser ink active"
                        )
                    if self._on_status_change is not None:
                        self._on_status_change()
                    break
        finally:
            self._shutdown_backend()

    def _apply_local_delta_cache(self, delta: dict[str, Any]) -> None:
        op = delta.get("op")
        if op == "begin" and isinstance(delta.get("stroke"), dict):
            stroke = dict(delta["stroke"])
            stroke["points"] = [list(pt) for pt in stroke.get("points") or []]
            sid = stroke.get("id")
            self._last_snapshot_strokes = [s for s in self._last_snapshot_strokes if s.get("id") != sid]
            self._last_snapshot_strokes.append(stroke)
        elif op == "append":
            sid = delta.get("id")
            pts = delta.get("points") or []
            for s in reversed(self._last_snapshot_strokes):
                if s.get("id") == sid:
                    s.setdefault("points", []).extend(pts)
                    break
        if "strokes_version" in delta:
            self._last_pushed_strokes_ver = int(delta["strokes_version"])

    def _shutdown_backend(self) -> None:
        with self._lock:
            backend = self._backend
            self._backend = None
        if backend is not None:
            try:
                backend.stop()
            except Exception as exc:
                logger.debug("Desktop overlay stop failed: %s", exc)

    def stop(self) -> None:
        """Stop the overlay worker and close any active desktop overlay window."""
        self._stop_event.set()
        self._wakeup.set()
        worker = self._worker
        self._worker = None
        if worker is not None and worker.is_alive():
            worker.join(timeout=2.0)
        self._shutdown_backend()
