"""Retention policies (purge-on-exit) and zero-trace public-PC cleanup."""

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
from .tls import default_tls_dir
from .trust_store import default_trust_store_path

logger = logging.getLogger(__name__)


def default_prefs_path() -> Path:
    """Return the XDG/AppData path for optional GUI user preferences (skipped in zero-trace mode)."""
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
    """Session retention settings controlling purge-on-exit and zero-trace public-PC cleanup."""

    purge_on_exit: bool = False
    ephemeral: bool = False


class RetentionManager:
    """Thread-safe purge-on-exit and manual-purge coordinator for Q&A, logs, and ink strokes."""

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
        self._last_purge_at: float | None = None
        self._purge_count = 0

    @property
    def policy(self) -> RetentionPolicy:
        with self._lock:
            return self._policy

    def update_policy(
        self,
        *,
        purge_on_exit: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            new_on_exit = self._policy.purge_on_exit if purge_on_exit is None else bool(purge_on_exit)
            if self._policy.ephemeral:
                new_on_exit = True
            self._policy = RetentionPolicy(
                purge_on_exit=new_on_exit,
                ephemeral=self._policy.ephemeral,
            )
        return self.status_dict()

    def purge_now(self, *, reason: str = "manual") -> dict[str, Any]:
        counts = self._purge_callback(reason)
        now_wall = time.time()
        with self._lock:
            self._last_purge_at = now_wall
            self._purge_count += 1
        return {"reason": reason, "purged": counts, **self.status_dict()}

    def on_session_end(self) -> dict[str, int] | None:
        with self._lock:
            should_purge = self._policy.purge_on_exit or self._policy.ephemeral
        if not should_purge:
            return None
        return self._purge_callback("session_end")

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "purge_on_exit": self._policy.purge_on_exit,
                "ephemeral": self._policy.ephemeral,
                "zero_trace": self._policy.ephemeral,
                "purge_count": self._purge_count,
                "last_purge_at": self._last_purge_at,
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
    tls_dir: Path | None = None,
    extra_paths: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """Remove all local Slider trace artifacts (cache, session/logs, trust store, TLS CA, prefs)."""
    cache_target = deck_cache_dir or default_deck_cache_dir()
    state_target = state_dir or default_state_dir()
    trust_target = trust_store_path or default_trust_store_path()
    prefs_target = prefs_path or default_prefs_path()
    tls_target = tls_dir or default_tls_dir()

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
    _safe_remove_path(tls_target, removed, errors)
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
