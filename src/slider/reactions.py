"""Ephemeral audience reactions and confidence pulses with automatic decay."""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
import threading
import time
from typing import Any

VALID_REACTIONS = ("thumbs_up", "question", "speed_up", "slow_down")
REACTION_META: dict[str, dict[str, str]] = {
    "thumbs_up": {"emoji": "👍", "label": "Agree / Good"},
    "question": {"emoji": "❓", "label": "Question / Confused"},
    "speed_up": {"emoji": "⏩", "label": "Speed up"},
    "slow_down": {"emoji": "🐢", "label": "Slow down"},
}
DEFAULT_REACTION_TTL_S = 15.0
MAX_ACTIVE_PULSES = 512
MAX_COOLDOWN_CLIENTS = 512

ROLE_REACTION_COOLDOWNS_S: dict[str, float] = {
    "viewer": 2.0,
    "presenter": 1.0,
    "moderator": 0.5,
    "admin": 0.3,
    "host": 0.3,
}


class ReactionRateLimitError(RuntimeError):
    """Raised when a client sends reactions faster than their role cooldown."""


class ReactionHub:
    """Thread-safe ephemeral reaction pulse aggregator with automatic TTL decay."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        ttl_s: float = DEFAULT_REACTION_TTL_S,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._wall_clock = wall_clock
        self._enabled = bool(enabled)
        self._ttl_s = max(3.0, min(120.0, float(ttl_s)))
        self._pulses: deque[tuple[float, str, float]] = deque(maxlen=MAX_ACTIVE_PULSES)
        self._last_by_client: OrderedDict[str, float] = OrderedDict()
        self._version = 0

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._enabled = bool(enabled)
            if not self._enabled:
                self._pulses.clear()
            self._version += 1
            return self._enabled

    def _prune_locked(self, now: float) -> None:
        cutoff = now - self._ttl_s
        while self._pulses and self._pulses[0][0] < cutoff:
            self._pulses.popleft()

    def send(
        self,
        kind: str,
        *,
        client_id: str,
        role: str = "viewer",
    ) -> dict[str, Any]:
        """Record an ephemeral audience pulse enforcing per-role cooldowns."""
        norm_kind = kind.strip().lower()
        if norm_kind not in REACTION_META:
            raise ValueError(f"Unsupported reaction {kind!r}; expected one of {list(VALID_REACTIONS)}.")
        cid = client_id.strip() or "anonymous"
        cooldown = ROLE_REACTION_COOLDOWNS_S.get(role.strip().lower(), 2.0)
        now = float(self._clock())
        wall = float(self._wall_clock())

        with self._lock:
            if not self._enabled:
                raise PermissionError("Audience reactions are currently disabled.")
            self._prune_locked(now)
            last_at = self._last_by_client.get(cid)
            if cooldown > 0 and last_at is not None and (now - last_at) < cooldown:
                wait_s = max(1, int(cooldown - (now - last_at) + 0.99))
                raise ReactionRateLimitError(f"Please wait {wait_s}s before reacting again.")
            self._pulses.append((now, norm_kind, wall))
            self._last_by_client[cid] = now
            self._last_by_client.move_to_end(cid)
            while len(self._last_by_client) > MAX_COOLDOWN_CLIENTS:
                self._last_by_client.popitem(last=False)
            self._version += 1
            return self._snapshot_locked(now)

    def clear(self) -> None:
        with self._lock:
            self._pulses.clear()
            self._version += 1

    def _snapshot_locked(self, now: float) -> dict[str, Any]:
        self._prune_locked(now)
        counts = dict.fromkeys(VALID_REACTIONS, 0)
        for _ts, kind, _wall in self._pulses:
            counts[kind] = counts.get(kind, 0) + 1
        recent = [{"kind": kind, "ts": round(wall, 2)} for _ts, kind, wall in list(self._pulses)[-12:]]
        return {
            "enabled": self._enabled,
            "ttl_s": self._ttl_s,
            "counts": counts,
            "total": sum(counts.values()),
            "recent": recent,
            "version": self._version,
        }

    def snapshot(self) -> dict[str, Any]:
        now = float(self._clock())
        with self._lock:
            return self._snapshot_locked(now)
