"""Retention policies, periodic auto-purge, and zero-trace ephemeral public-PC cleanup."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import shutil
import sys
import threading
import time
from typing import Any

from .deck_parsers import default_deck_cache_dir
from .session_file import default_state_dir
from .trust_store import default_trust_store_path

logger = logging.getLogger(__name__)

MAX_RETENTION_MINUTES = 1440.0


def default_prefs_path() -> Path:
    """Return the XDG/AppData path for optional GUI user preferences (skipped in ephemeral mode)."""
    env_override = os.environ.get("SLIDER_PREFS_PATH", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))).expanduser()
    return base / "slider" / "preferences.json"


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """Session retention settings controlling timed wipes and ephemeral public-PC cleanup."""

    retention_minutes: float = 0.0
    purge_on_exit: bool = False
    ephemeral: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.retention_minutes, bool) or not (
            0.0 <= float(self.retention_minutes) <= MAX_RETENTION_MINUTES
        ):
            raise ValueError(
                f"retention_minutes must be between 0 and {int(MAX_RETENTION_MINUTES)}, "
                f"got {self.retention_minutes!r}."
            )


class RetentionManager:
    """Thread-safe timed auto-purge coordinator for Q&A, logs, and ink strokes."""

    def __init__(
        self,
        *,
        policy: RetentionPolicy,
        purge_callback: Callable[[str], dict[str, int]],
        stop_event: threading.Event,
    ) -> None:
        self._lock = threading.Lock()
        self._policy = policy
        self._purge_callback = purge_callback
        self._stop_event = stop_event
        self._wake_event = threading.Event()
        self._last_purge_mono = time.monotonic()
        self._last_purge_at: float | None = None
        self._purge_count = 0
        self._worker_started = False
        if self._policy.retention_minutes > 0:
            self._ensure_worker_locked()

    @property
    def policy(self) -> RetentionPolicy:
        with self._lock:
            return self._policy

    def _ensure_worker_locked(self) -> None:
        if self._worker_started or self._stop_event.is_set():
            return
        self._worker_started = True
        threading.Thread(target=self._loop, name="slider-retention", daemon=True).start()

    def update_policy(
        self,
        *,
        retention_minutes: float | None = None,
        purge_on_exit: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            new_minutes = (
                self._policy.retention_minutes
                if retention_minutes is None
                else round(float(retention_minutes), 2)
            )
            new_on_exit = self._policy.purge_on_exit if purge_on_exit is None else bool(purge_on_exit)
            if self._policy.ephemeral:
                new_on_exit = True
            self._policy = RetentionPolicy(
                retention_minutes=new_minutes,
                purge_on_exit=new_on_exit,
                ephemeral=self._policy.ephemeral,
            )
            self._last_purge_mono = time.monotonic()
            if new_minutes > 0:
                self._ensure_worker_locked()
            self._wake_event.set()
        return self.status_dict()

    def purge_now(self, *, reason: str = "manual") -> dict[str, Any]:
        counts = self._purge_callback(reason)
        now_wall = time.time()
        now_mono = time.monotonic()
        with self._lock:
            self._last_purge_at = now_wall
            self._last_purge_mono = now_mono
            self._purge_count += 1
        return {"reason": reason, "purged": counts, **self.status_dict()}

    def on_session_end(self) -> dict[str, int] | None:
        self._wake_event.set()
        with self._lock:
            should_purge = (
                self._policy.purge_on_exit
                or self._policy.ephemeral
                or self._policy.retention_minutes > 0
            )
        if not should_purge:
            return None
        return self._purge_callback("session_end")

    def _loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                with self._lock:
                    mins = self._policy.retention_minutes
                    last_mono = self._last_purge_mono
                if mins <= 0:
                    self._wake_event.clear()
                    self._wake_event.wait(timeout=2.0)
                    continue
                interval_s = max(1.0, mins * 60.0)
                remaining = interval_s - (time.monotonic() - last_mono)
                if remaining <= 0:
                    self.purge_now(reason="auto_retention")
                    continue
                self._wake_event.clear()
                self._wake_event.wait(timeout=min(remaining, 15.0))
        except Exception:
            logger.exception("Retention auto-purge worker encountered an error")

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            mins = self._policy.retention_minutes
            next_in: int | None = None
            if mins > 0:
                rem = max(0.0, (mins * 60.0) - (time.monotonic() - self._last_purge_mono))
                next_in = round(rem)
            return {
                "retention_minutes": mins,
                "purge_on_exit": self._policy.purge_on_exit,
                "ephemeral": self._policy.ephemeral,
                "purge_count": self._purge_count,
                "last_purge_at": self._last_purge_at,
                "next_purge_in_s": next_in,
            }


def _safe_remove_path(target: Path, removed: list[str], errors: list[str]) -> None:
    if not target.exists() and not target.is_symlink():
        return
    try:
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink(missing_ok=True)
        removed.append(str(target))
    except OSError as exc:
        errors.append(f"{target}: {exc}")


def purge_all_local_traces(
    *,
    deck_cache_dir: Path | None = None,
    state_dir: Path | None = None,
    trust_store_path: Path | None = None,
    prefs_path: Path | None = None,
    extra_paths: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """Remove all local Slider trace artifacts (cache, session/logs, trust store, prefs)."""
    cache_target = deck_cache_dir or default_deck_cache_dir()
    state_target = state_dir or default_state_dir()
    trust_target = trust_store_path or default_trust_store_path()
    prefs_target = prefs_path or default_prefs_path()

    removed: list[str] = []
    errors: list[str] = []

    _safe_remove_path(cache_target, removed, errors)
    # Remove parent slider cache dir if now empty
    if cache_target.parent.name.lower() in ("cache", "slider"):
        with contextlib.suppress(OSError):
            cache_target.parent.rmdir()
    _safe_remove_path(state_target, removed, errors)
    _safe_remove_path(trust_target, removed, errors)
    _safe_remove_path(prefs_target, removed, errors)
    for extra in extra_paths:
        _safe_remove_path(extra, removed, errors)

    # Clean empty slider config dir if both trust store and prefs lived there
    for parent_dir in (trust_target.parent, prefs_target.parent):
        if parent_dir.name == "slider":
            with contextlib.suppress(OSError):
                parent_dir.rmdir()

    return {
        "ok": len(errors) == 0,
        "removed": removed,
        "removed_count": len(removed),
        "errors": errors,
    }
