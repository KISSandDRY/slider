"""Opt-in live audience Q&A inbox with rate limiting, upvotes, and presenter moderation."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import re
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
MAX_TAGS_PER_ITEM = 3
MAX_TAG_LEN = 20
SUBMIT_COOLDOWN_S = 10.0
ROLE_SUBMIT_COOLDOWNS_S: dict[str, float] = {
    "viewer": 10.0,
    "presenter": 5.0,
    "moderator": 2.0,
    "admin": 2.0,
    "host": 2.0,
}
VALID_QA_STATUSES = frozenset({"pending", "approved", "declined"})
VALID_QA_SORTS = frozenset({"votes", "newest"})
_HASHTAG_RE = re.compile(r"(?:^|\s)#([A-Za-z0-9_\u00C0-\u024F\u0400-\u04FF\u0590-\u06FF-]{1,20})")
_CLEAN_TAG_RE = re.compile(r"[^a-z0-9_\u00C0-\u024F\u0400-\u04FF\u0590-\u06FF-]+")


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
    tags: list[str] = field(default_factory=list)
    slide_num: int | None = None
    merged_count: int = 0


class QaInbox:
    """Thread-safe audience Q&A queue allowing muted/viewer phones to submit & upvote."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        moderation_required: bool = False,
        anonymous_to_moderators: bool = False,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._wall_clock = wall_clock
        self._enabled = bool(enabled)
        self._moderation_required = bool(moderation_required)
        self._anonymous_to_moderators = bool(anonymous_to_moderators)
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

    @property
    def anonymous_to_moderators(self) -> bool:
        with self._lock:
            return self._anonymous_to_moderators

    def set_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._enabled = bool(enabled)
            return self._enabled

    def set_moderation_required(self, required: bool) -> bool:
        with self._lock:
            self._moderation_required = bool(required)
            return self._moderation_required

    def set_anonymous_to_moderators(self, anonymous: bool) -> bool:
        with self._lock:
            self._anonymous_to_moderators = bool(anonymous)
            return self._anonymous_to_moderators

    @staticmethod
    def _clean_text(raw: str, max_len: int) -> str:
        safe = sanitize_terminal_text(raw)
        collapsed = " ".join(safe.split())
        return collapsed[:max_len].strip()

    @classmethod
    def _extract_tags(cls, text: str, explicit: Sequence[str] = ()) -> list[str]:
        found: list[str] = []
        seen: set[str] = set()
        candidates = list(explicit) + _HASHTAG_RE.findall(text)
        for raw in candidates:
            norm = _CLEAN_TAG_RE.sub("", cls._clean_text(str(raw), MAX_TAG_LEN).lower().lstrip("#"))
            if norm and norm not in seen:
                seen.add(norm)
                found.append(norm[:MAX_TAG_LEN])
                if len(found) >= MAX_TAGS_PER_ITEM:
                    break
        return found

    def submit(
        self,
        text: str,
        *,
        client_id: str,
        author: str = "",
        auto_approve: bool = False,
        role: str = "viewer",
        tags: Sequence[str] = (),
        slide_num: int | None = None,
    ) -> dict[str, Any]:
        """Submit a new audience question with per-role cooldown, tags, and cap enforcement."""
        clean_text = self._clean_text(text, MAX_QUESTION_LEN)
        if not clean_text:
            raise ValueError("Question text must not be empty.")
        clean_author = self._clean_text(author, MAX_AUTHOR_LEN) if author else ""
        clean_tags = self._extract_tags(clean_text, tags)
        clean_slide = int(slide_num) if isinstance(slide_num, int) and slide_num >= 1 else None
        cid = client_id.strip() or "anonymous"
        cooldown = ROLE_SUBMIT_COOLDOWNS_S.get(role.strip().lower(), SUBMIT_COOLDOWN_S)
        now = float(self._clock())

        with self._lock:
            if not self._enabled:
                raise PermissionError("Live Q&A is currently disabled.")
            last_at = self._last_submit_by_client.get(cid)
            if cooldown > 0 and last_at is not None and (now - last_at) < cooldown:
                wait_s = max(1, int(cooldown - (now - last_at) + 0.99))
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
                tags=clean_tags,
                slide_num=clean_slide,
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
            return self._serialize_item(item, viewer_id=cid, include_client_id=False, anonymize=False)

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
                item.answered = False
                item.starred = False
            elif act in ("star", "pin"):
                if item.status == "declined":
                    raise ValueError("Cannot pin a declined question; approve it first.")
                item.starred = True
                if item.status == "pending":
                    item.status = "approved"
            elif act in ("unstar", "unpin"):
                item.starred = False
            elif act == "answer":
                if item.status == "declined":
                    raise ValueError("Cannot mark a declined question as answered; approve it first.")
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

    def merge(self, source_id: str, target_id: str) -> dict[str, Any]:
        """Merge duplicate question *source_id* into *target_id*, combining upvotes and tags."""
        src_id = source_id.strip()
        tgt_id = target_id.strip()
        if not src_id or not tgt_id or src_id == tgt_id:
            raise ValueError("Distinct source_id and target_id are required to merge questions.")
        with self._lock:
            src = self._items.get(src_id)
            tgt = self._items.get(tgt_id)
            if src is None or tgt is None:
                raise KeyError("One or both question IDs were not found.")
            combined_votes = tgt.upvotes | src.upvotes
            if len(combined_votes) > MAX_UPVOTES_PER_ITEM:
                tgt.upvotes = set(list(combined_votes)[:MAX_UPVOTES_PER_ITEM])
            else:
                tgt.upvotes = combined_votes
            for tag in src.tags:
                if tag not in tgt.tags and len(tgt.tags) < MAX_TAGS_PER_ITEM:
                    tgt.tags.append(tag)
            if src.starred:
                tgt.starred = True
            if tgt.slide_num is None and src.slide_num is not None:
                tgt.slide_num = src.slide_num
            tgt.merged_count += 1 + src.merged_count
            if tgt.status == "pending" and src.status == "approved":
                tgt.status = "approved"
            self._items.pop(src_id, None)
            return self._serialize_item(
                tgt,
                viewer_id="",
                include_client_id=not self._anonymous_to_moderators,
                anonymize=self._anonymous_to_moderators,
            )

    def delete_own(self, question_id: str, *, client_id: str) -> dict[str, Any]:
        """Allow the original submitting client to delete their own Q&A question."""
        qid = question_id.strip()
        cid = client_id.strip()
        if not qid:
            raise ValueError("Question ID is required.")
        with self._lock:
            if not self._enabled:
                raise PermissionError("Live Q&A is currently disabled.")
            item = self._items.get(qid)
            if item is None:
                raise KeyError(f"Question not found: {qid}")
            if not cid or item.client_id != cid:
                raise PermissionError("You can only delete your own questions.")
            removed = self._items.pop(qid)
            return self._serialize_item(removed, viewer_id=cid, include_client_id=False)

    @staticmethod
    def _serialize_item(
        item: _QaItem,
        *,
        viewer_id: str,
        include_client_id: bool,
        anonymize: bool = False,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": item.id,
            "text": item.text,
            "author": "Anonymous" if anonymize else item.author,
            "status": item.status,
            "upvotes": len(item.upvotes),
            "upvoted": bool(viewer_id and viewer_id in item.upvotes),
            "is_mine": bool(viewer_id and item.client_id == viewer_id),
            "starred": item.starred,
            "answered": item.answered,
            "tags": list(item.tags),
            "slide_num": item.slide_num,
            "merged_count": item.merged_count,
            "created_at": round(item.created_at, 1),
        }
        if include_client_id and not anonymize:
            data["client_id"] = item.client_id
        return data

    def snapshot(
        self,
        *,
        client_id: str = "",
        include_client_ids: bool = False,
        include_pending: bool = False,
        sort: str = "votes",
        tag: str = "",
        is_admin: bool = False,
    ) -> dict[str, Any]:
        """Return a prioritized Q&A snapshot supporting top-voted/newest sort & tag filter."""
        cid = client_id.strip()
        sort_mode = sort.strip().lower() if sort else "votes"
        if sort_mode not in VALID_QA_SORTS:
            sort_mode = "votes"
        tag_filter = tag.strip().lower().lstrip("#")
        with self._lock:
            enabled = self._enabled
            mod_required = self._moderation_required
            anon_mods = self._anonymous_to_moderators
            anonymize = anon_mods and not is_admin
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
            if tag_filter:
                visible = [it for it in visible if tag_filter in it.tags]
            status_rank = {"pending": 0, "approved": 1, "declined": 2}
            if sort_mode == "newest":
                visible.sort(
                    key=lambda it: (
                        status_rank.get(it.status, 1) if include_pending else 0,
                        1 if it.answered else 0,
                        0 if it.starred else 1,
                        -it.created_at,
                    )
                )
            else:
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
                self._serialize_item(
                    it,
                    viewer_id=cid,
                    include_client_id=include_client_ids,
                    anonymize=anonymize,
                )
                for it in visible
            ]
            open_count = sum(1 for it in all_items if it.status == "approved" and not it.answered)
            pending_count = sum(1 for it in all_items if it.status == "pending")
            starred_count = sum(
                1 for it in all_items if it.status == "approved" and it.starred and not it.answered
            )
            participants = (
                []
                if anonymize
                else sorted({it.author for it in all_items if it.status == "approved" and it.author})
            )
            available_tags = sorted({t for it in all_items if it.status == "approved" for t in it.tags})
        return {
            "enabled": enabled,
            "moderation_required": mod_required,
            "anonymous_to_moderators": anon_mods,
            "max_question_len": MAX_QUESTION_LEN,
            "sort": sort_mode,
            "available_tags": available_tags,
            "total": len(serialized),
            "open_count": open_count,
            "pending_count": pending_count,
            "starred_count": starred_count,
            "participants": participants,
            "items": serialized,
        }
