"""Presenter handoff, co-presenter control queue, and live Next Speaker cue."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import threading
import time
from typing import Any

from ._security import sanitize_terminal_text

MAX_QUEUE_ENTRIES = 32
MAX_HANDOFF_NOTE_LEN = 80


@dataclass(slots=True)
class _QueueEntry:
    ip: str
    name: str
    note: str
    requested_at: float


class StageHandoffManager:
    """Thread-safe stage control baton, Request Control queue, and Next Speaker cue."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._lock = threading.Lock()
        self._enabled = bool(enabled)
        self._wall_clock = wall_clock
        self._active_ip: str | None = None
        self._active_name: str = ""
        self._next_ip: str | None = None
        self._next_name: str = ""
        self._queue: list[_QueueEntry] = []
        self._seq: int = 0

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._enabled = bool(enabled)
            if not self._enabled:
                self._active_ip = None
                self._active_name = ""
                self._next_ip = None
                self._next_name = ""
                self._queue.clear()
            self._seq += 1
            return self._enabled

    def blocking_holder_name(self, client_ip: str, *, is_admin: bool = False) -> str | None:
        """Return active presenter's name if *client_ip* is blocked by stage lock, else None."""
        if is_admin:
            return None
        ip = client_ip.strip()
        with self._lock:
            if not self._enabled or not self._active_ip or self._active_ip == ip:
                return None
            return self._active_name or self._active_ip

    @staticmethod
    def _clean(raw: str, max_len: int) -> str:
        cleaned = " ".join(sanitize_terminal_text(raw).split())
        return cleaned[:max_len].strip()

    def request_control(self, client_ip: str, name: str, *, note: str = "") -> dict[str, Any]:
        """Add or update a co-presenter's Request Control queue entry."""
        ip = client_ip.strip()
        if not ip:
            raise ValueError("Client IP is required.")
        clean_name = self._clean(name, 32) or ip
        clean_note = self._clean(note, MAX_HANDOFF_NOTE_LEN)
        now = float(self._wall_clock())
        with self._lock:
            if not self._enabled:
                raise PermissionError("Stage Handoff is currently disabled by the admin.")
            if self._active_ip == ip:
                return self._snapshot_locked()
            for entry in self._queue:
                if entry.ip == ip:
                    entry.name = clean_name
                    if clean_note:
                        entry.note = clean_note
                    self._seq += 1
                    return self._snapshot_locked()
            if len(self._queue) >= MAX_QUEUE_ENTRIES:
                raise ValueError("Presenter handoff queue is full.")
            self._queue.append(_QueueEntry(ip=ip, name=clean_name, note=clean_note, requested_at=now))
            if not self._next_ip:
                self._next_ip = ip
                self._next_name = clean_name
            self._seq += 1
            return self._snapshot_locked()

    def cancel_request(self, client_ip: str) -> dict[str, Any]:
        """Withdraw *client_ip* from the Request Control queue."""
        ip = client_ip.strip()
        with self._lock:
            before = len(self._queue)
            self._queue = [e for e in self._queue if e.ip != ip]
            if self._next_ip == ip:
                if self._queue:
                    self._next_ip = self._queue[0].ip
                    self._next_name = self._queue[0].name
                else:
                    self._next_ip = None
                    self._next_name = ""
            if len(self._queue) != before:
                self._seq += 1
            return self._snapshot_locked()

    def pass_control(
        self,
        from_ip: str,
        target_ip: str,
        *,
        target_name: str = "",
        is_admin: bool = False,
    ) -> dict[str, Any]:
        """Pass the active presenter baton to *target_ip* (and promote next in queue)."""
        tgt = target_ip.strip()
        if not tgt:
            raise ValueError("Target presenter IP is required.")
        src = from_ip.strip()
        with self._lock:
            if not self._enabled:
                raise PermissionError("Stage Handoff is currently disabled by the admin.")
            if not is_admin and self._active_ip is not None and self._active_ip != src:
                raise PermissionError("Only the active presenter or an Admin can pass stage control.")
            if not is_admin and src == tgt:
                raise ValueError("Cannot pass stage control to yourself.")
            resolved_name = self._clean(target_name, 32)
            if not resolved_name:
                for entry in self._queue:
                    if entry.ip == tgt:
                        resolved_name = entry.name
                        break
            if not resolved_name and self._next_ip == tgt:
                resolved_name = self._next_name
            self._active_ip = tgt
            self._active_name = resolved_name or tgt
            self._queue = [e for e in self._queue if e.ip != tgt]
            if self._next_ip == tgt:
                if self._queue:
                    self._next_ip = self._queue[0].ip
                    self._next_name = self._queue[0].name
                else:
                    self._next_ip = None
                    self._next_name = ""
            self._seq += 1
            return self._snapshot_locked()

    def claim_control(self, client_ip: str, *, name: str = "") -> dict[str, Any]:
        """Directly assign the active presenter baton (Admin/Host override)."""
        return self.pass_control(client_ip, client_ip, target_name=name, is_admin=True)

    def set_next_speaker(self, target_ip: str, *, target_name: str = "") -> dict[str, Any]:
        """Set (or clear when empty) the live Next Speaker cue."""
        tgt = target_ip.strip()
        with self._lock:
            if not tgt:
                self._next_ip = None
                self._next_name = ""
            else:
                self._next_ip = tgt
                self._next_name = self._clean(target_name, 32) or tgt
            self._seq += 1
            return self._snapshot_locked()

    def clear_client(self, client_ip: str) -> bool:
        """Remove *client_ip* from active/next/queue (called on kick/ban)."""
        ip = client_ip.strip()
        changed = False
        with self._lock:
            if self._active_ip == ip:
                self._active_ip = None
                self._active_name = ""
                changed = True
            if self._next_ip == ip:
                self._next_ip = None
                self._next_name = ""
                changed = True
            new_q = [e for e in self._queue if e.ip != ip]
            if len(new_q) != len(self._queue):
                self._queue = new_q
                changed = True
            if self._next_ip is None and self._queue:
                self._next_ip = self._queue[0].ip
                self._next_name = self._queue[0].name
                changed = True
            if changed:
                self._seq += 1
        return changed

    def update_display_name(self, client_ip: str, name: str) -> None:
        """Keep cached presenter names synced when a client renames/roams."""
        clean = self._clean(name, 32)
        if not clean:
            return
        with self._lock:
            if self._active_ip == client_ip:
                self._active_name = clean
            if self._next_ip == client_ip:
                self._next_name = clean
            for entry in self._queue:
                if entry.ip == client_ip:
                    entry.name = clean

    def _snapshot_locked(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "active_ip": self._active_ip,
            "active_name": self._active_name,
            "next_ip": self._next_ip,
            "next_name": self._next_name,
            "queue": [
                {
                    "ip": e.ip,
                    "name": e.name,
                    "note": e.note,
                    "requested_at": round(e.requested_at, 3),
                }
                for e in self._queue
            ],
            "seq": self._seq,
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()
