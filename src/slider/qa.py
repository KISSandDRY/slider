"""Opt-in live audience Q&A inbox with rate limiting, upvotes, and presenter moderation."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
import threading
import time
from typing import Any
import uuid

from ._security import sanitize_terminal_text

MAX_QUESTION_LEN = 1024
MAX_AUTHOR_LEN = 20
MAX_QUESTIONS = 150
MAX_ACTIVE_PER_CLIENT = 5
MAX_UPVOTES_PER_ITEM = 2048
MAX_COOLDOWN_ENTRIES = 512
SUBMIT_COOLDOWN_S = 10.0
VALID_QA_STATUSES = frozenset({"pending", "approved", "declined"})


class QaRateLimitError(RuntimeError):
    """Raised when a client exceeds Q&A submission rate or active-question limits."""


@dataclass(slots=True)
class _QaItem:
    id: str
    text: str
    author: str
    client_id: str
    created_at: float
    upvotes: set[str] = field(default_factory=set)
    starred: bool = False
    answered: bool = False
    status: str = "approved"


class QaInbox:
    """Thread-safe audience Q&A queue allowing muted/viewer phones to submit & upvote."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        moderation_required: bool = False,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._wall_clock = wall_clock
        self._enabled = bool(enabled)
        self._moderation_required = bool(moderation_required)
        self._items: dict[str, _QaItem] = {}
        self._last_submit_by_client: OrderedDict[str, float] = OrderedDict()

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def moderation_required(self) -> bool:
        with self._lock:
            return self._moderation_required

    def set_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._enabled = bool(enabled)
            return self._enabled

    def set_moderation_required(self, required: bool) -> bool:
        with self._lock:
            self._moderation_required = bool(required)
            return self._moderation_required

    @staticmethod
    def _clean_text(raw: str, max_len: int) -> str:
        safe = sanitize_terminal_text(raw)
        collapsed = " ".join(safe.split())
        return collapsed[:max_len].strip()

    def submit(
        self,
        text: str,
        *,
        client_id: str,
        author: str = "",
        auto_approve: bool = False,
    ) -> dict[str, Any]:
        """Submit a new audience question with per-client cooldown and cap enforcement."""
        clean_text = self._clean_text(text, MAX_QUESTION_LEN)
        if not clean_text:
            raise ValueError("Question text must not be empty.")
        clean_author = self._clean_text(author, MAX_AUTHOR_LEN) if author else ""
        cid = client_id.strip() or "anonymous"
        now = float(self._clock())

        with self._lock:
            if not self._enabled:
                raise PermissionError("Live Q&A is currently disabled.")
            last_at = self._last_submit_by_client.get(cid)
            if last_at is not None and (now - last_at) < SUBMIT_COOLDOWN_S:
                wait_s = max(1, int(SUBMIT_COOLDOWN_S - (now - last_at) + 0.99))
                raise QaRateLimitError(f"Please wait {wait_s}s before sending another question.")
            active_by_client = sum(
                1
                for item in self._items.values()
                if item.client_id == cid and not item.answered and item.status != "declined"
            )
            if active_by_client >= MAX_ACTIVE_PER_CLIENT:
                raise QaRateLimitError(
                    f"You already have {MAX_ACTIVE_PER_CLIENT} open questions in the queue."
                )
            if len(self._items) >= MAX_QUESTIONS:
                # Prefer evicting oldest declined/answered item before rejecting.
                evictable = [it for it in self._items.values() if it.answered or it.status == "declined"]
                if evictable:
                    oldest = min(evictable, key=lambda it: it.created_at)
                    self._items.pop(oldest.id, None)
                else:
                    raise QaRateLimitError("Q&A queue is full.")

            qid = uuid.uuid4().hex[:10]
            initial_status = (
                "pending" if (self._moderation_required and not auto_approve) else "approved"
            )
            item = _QaItem(
                id=qid,
                text=clean_text,
                author=clean_author,
                client_id=cid,
                created_at=float(self._wall_clock()),
                upvotes={cid},
                status=initial_status,
            )
            self._items[qid] = item
            self._last_submit_by_client[cid] = now
            self._last_submit_by_client.move_to_end(cid)
            if len(self._last_submit_by_client) > MAX_COOLDOWN_ENTRIES:
                expired = [
                    k for k, ts in self._last_submit_by_client.items() if (now - ts) >= SUBMIT_COOLDOWN_S
                ]
                for k in expired:
                    self._last_submit_by_client.pop(k, None)
                while len(self._last_submit_by_client) > MAX_COOLDOWN_ENTRIES:
                    self._last_submit_by_client.popitem(last=False)
            return self._serialize_item(item, viewer_id=cid, include_client_id=False)

    def upvote(self, question_id: str, *, client_id: str) -> dict[str, Any]:
        """Toggle a deduplicated upvote from *client_id* on *question_id*."""
        cid = client_id.strip() or "anonymous"
        with self._lock:
            if not self._enabled:
                raise PermissionError("Live Q&A is currently disabled.")
            item = self._items.get(question_id)
            if item is None or item.status != "approved":
                raise KeyError(f"Unknown question id: {question_id!r}")
            if cid in item.upvotes:
                item.upvotes.discard(cid)
            elif len(item.upvotes) < MAX_UPVOTES_PER_ITEM:
                item.upvotes.add(cid)
            return self._serialize_item(item, viewer_id=cid, include_client_id=False)

    def moderate(self, question_id: str, *, action: str) -> dict[str, Any] | None:
        """Apply presenter/admin moderation: approve, decline, star, unstar, answer, reopen, dismiss."""
        act = action.strip().lower()
        with self._lock:
            item = self._items.get(question_id)
            if item is None:
                raise KeyError(f"Unknown question id: {question_id!r}")
            if act == "approve":
                item.status = "approved"
            elif act == "decline":
                item.status = "declined"
                item.starred = False
            elif act == "star":
                item.starred = True
                if item.status == "pending":
                    item.status = "approved"
            elif act == "unstar":
                item.starred = False
            elif act == "answer":
                item.answered = True
            elif act == "reopen":
                item.answered = False
            elif act == "dismiss":
                self._items.pop(question_id, None)
                return None
            else:
                raise ValueError(f"Unsupported Q&A action: {action!r}")
            return self._serialize_item(item, viewer_id="", include_client_id=True)

    def clear(self, *, answered_only: bool = False) -> int:
        """Remove answered/declined questions or the entire queue; return count removed."""
        with self._lock:
            if not answered_only:
                removed = len(self._items)
                self._items.clear()
                self._last_submit_by_client.clear()
                return removed
            to_drop = [qid for qid, it in self._items.items() if it.answered or it.status == "declined"]
            for qid in to_drop:
                self._items.pop(qid, None)
            return len(to_drop)

    @staticmethod
    def _serialize_item(item: _QaItem, *, viewer_id: str, include_client_id: bool) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": item.id,
            "text": item.text,
            "author": item.author,
            "status": item.status,
            "upvotes": len(item.upvotes),
            "upvoted": bool(viewer_id and viewer_id in item.upvotes),
            "starred": item.starred,
            "answered": item.answered,
            "created_at": round(item.created_at, 1),
        }
        if include_client_id:
            data["client_id"] = item.client_id
        return data

    def snapshot(
        self,
        *,
        client_id: str = "",
        include_client_ids: bool = False,
        include_pending: bool = False,
    ) -> dict[str, Any]:
        """Return a prioritized Q&A snapshot (pending for admins -> starred -> open -> answered)."""
        cid = client_id.strip()
        with self._lock:
            enabled = self._enabled
            mod_required = self._moderation_required
            all_items = list(self._items.values())
            if include_pending:
                visible = list(all_items)
            else:
                visible = [
                    it
                    for it in all_items
                    if it.status == "approved"
                    or (cid and it.client_id == cid and it.status == "pending")
                ]
            status_rank = {"pending": 0, "approved": 1, "declined": 2}
            visible.sort(
                key=lambda it: (
                    status_rank.get(it.status, 1) if include_pending else 0,
                    1 if it.answered else 0,
                    0 if it.starred else 1,
                    -len(it.upvotes),
                    it.created_at,
                )
            )
            serialized = [
                self._serialize_item(it, viewer_id=cid, include_client_id=include_client_ids)
                for it in visible
            ]
            open_count = sum(1 for it in all_items if it.status == "approved" and not it.answered)
            pending_count = sum(1 for it in all_items if it.status == "pending")
            starred_count = sum(
                1 for it in all_items if it.status == "approved" and it.starred and not it.answered
            )
            participants = sorted(
                {it.author for it in all_items if it.status == "approved" and it.author}
            )
        return {
            "enabled": enabled,
            "moderation_required": mod_required,
            "max_question_len": MAX_QUESTION_LEN,
            "total": len(serialized),
            "open_count": open_count,
            "pending_count": pending_count,
            "starred_count": starred_count,
            "participants": participants,
            "items": serialized,
        }
