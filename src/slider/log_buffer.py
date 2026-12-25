"""Thread-safe bounded ring buffer + lock-free-read rotating disk spool for Slider logs."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
import contextlib
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
from typing import Any, BinaryIO, TypedDict
import weakref

from ._search import matches_query
from ._security import mask_token_in_text, sanitize_terminal_text

LOG_LEVEL_VALUES: dict[str, int] = {
    "ALL": logging.NOTSET,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "DEBUG": logging.DEBUG,
}
LOG_LEVELS: tuple[str, ...] = tuple(LOG_LEVEL_VALUES.keys())
LOG_LEVEL_BADGES: dict[str, str] = {
    "ALL": "ALL",
    "INFO": "INF",
    "WARNING": "WRN",
    "ERROR": "ERR",
    "DEBUG": "DBG",
}

DEFAULT_HOT_MAXLEN = 500
DEFAULT_SPOOL_MAX_BYTES = 8 * 1024 * 1024  # 8 MiB max total across two 4 MiB segments
_REVERSE_CHUNK_BYTES = 65536


class LogPage(TypedDict):
    entries: list[dict[str, Any]]
    latest_seq: int
    oldest_seq: int
    newest_seq: int
    total_count: int
    hot_count: int
    spooled_count: int
    spool_bytes: int
    has_older: bool
    has_newer: bool
    generation: int


def _cleanup_spool_resources(
    fp_box: list[BinaryIO | None], temp_dir: tempfile.TemporaryDirectory[str] | None
) -> None:
    """Close any open spool handle before removing the temp directory (Windows-safe)."""
    fp = fp_box[0] if fp_box else None
    if fp is not None:
        fp_box[0] = None
        with contextlib.suppress(OSError):
            fp.close()
    if temp_dir is not None:
        with contextlib.suppress(OSError, PermissionError):
            temp_dir.cleanup()


def _entry_matches(entry: dict[str, Any], threshold: int, query_cf: str, *, fuzzy: bool = False) -> bool:
    if int(entry.get("levelno", logging.NOTSET)) < threshold:
        return False
    if not query_cf:
        return True
    haystack = (
        f"{entry.get('ts', '')} {entry.get('level', '')} "
        f"{entry.get('logger', '')} {entry.get('message', '')}"
    )
    matched, _score = matches_query(query_cf, haystack, fuzzy=fuzzy)
    return matched


def _parse_json_line(raw_line: bytes) -> dict[str, Any] | None:
    stripped = raw_line.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _iter_jsonl_reverse(
    path: Path,
    *,
    max_bytes: int | None = None,
    chunk_size: int = _REVERSE_CHUNK_BYTES,
) -> Iterator[dict[str, Any]]:
    """Yield JSONL log objects from *path* newest-first up to *max_bytes* using O(chunk) RAM."""
    try:
        fp = path.open("rb")
    except OSError:
        return
    try:
        with fp:
            fp.seek(0, os.SEEK_END)
            file_len = fp.tell()
            pos = min(file_len, max_bytes) if max_bytes is not None else file_len
            carry = b""
            while pos > 0:
                read_sz = min(chunk_size, pos)
                pos -= read_sz
                fp.seek(pos, os.SEEK_SET)
                buf = fp.read(read_sz) + carry
                lines = buf.split(b"\n")
                carry = lines[0]
                for raw_line in reversed(lines[1:]):
                    parsed = _parse_json_line(raw_line)
                    if parsed is not None:
                        yield parsed
            if carry:
                parsed = _parse_json_line(carry)
                if parsed is not None:
                    yield parsed
    except OSError:
        return


def _iter_jsonl_forward(path: Path, *, max_bytes: int | None = None) -> Iterator[dict[str, Any]]:
    """Yield JSONL log objects from *path* oldest-first up to *max_bytes*."""
    try:
        fp = path.open("rb")
    except OSError:
        return
    try:
        with fp:
            read_so_far = 0
            for raw_line in fp:
                if max_bytes is not None and read_so_far + len(raw_line) > max_bytes:
                    break
                read_so_far += len(raw_line)
                parsed = _parse_json_line(raw_line)
                if parsed is not None:
                    yield parsed
    except OSError:
        return


class LogBufferHandler(logging.Handler):
    """Two-tier bounded log store: fast in-memory ring + rotating disk spillover spool."""

    def __init__(
        self,
        maxlen: int = DEFAULT_HOT_MAXLEN,
        *,
        enable_spool: bool = True,
        spool_max_bytes: int = DEFAULT_SPOOL_MAX_BYTES,
    ) -> None:
        super().__init__()
        self._hot_maxlen = max(1, maxlen)
        self._lock = threading.Lock()
        self._entries: deque[dict[str, Any]] = deque(maxlen=self._hot_maxlen)
        self._seq = 0
        self._generation = 0
        self._redacted_token = ""

        self._enable_spool = bool(enable_spool) and spool_max_bytes >= 2048
        self._spool_segment_bytes = max(1024, spool_max_bytes // 2)
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._fp_box: list[BinaryIO | None] = [None]
        self._next_seg_id = 0
        # List of (segment_path, byte_size, entry_count), oldest first, at most 2 active segments
        self._segments: list[tuple[Path, int, int]] = []
        self._active_readers = 0
        self._deferred_unlinks: list[Path] = []
        self._closed = False
        self._finalizer: weakref.finalize[..., Any] | None = None

    def set_redacted_token(self, token: str) -> None:
        """Configure a secret URL token to redact automatically in captured log messages."""
        with self._lock:
            self._redacted_token = token.strip()

    def _close_spool_fp_locked(self) -> None:
        fp = self._fp_box[0]
        if fp is not None:
            self._fp_box[0] = None
            try:
                with contextlib.suppress(OSError):
                    fp.flush()
            finally:
                with contextlib.suppress(OSError):
                    fp.close()

    def _flush_spool_locked(self) -> None:
        fp = self._fp_box[0]
        if fp is not None:
            with contextlib.suppress(OSError):
                fp.flush()

    def _retire_path_locked(self, path: Path) -> None:
        if self._active_readers > 0:
            self._deferred_unlinks.append(path)
        else:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    def _open_new_segment_locked(self) -> BinaryIO | None:
        if not self._enable_spool or self._closed:
            return None
        if self._temp_dir is None:
            try:
                self._temp_dir = tempfile.TemporaryDirectory(prefix="slider-logs-")
            except OSError:
                self._enable_spool = False
                return None
            self._finalizer = weakref.finalize(
                self, _cleanup_spool_resources, self._fp_box, self._temp_dir
            )
        self._close_spool_fp_locked()
        self._next_seg_id += 1
        seg_path = Path(self._temp_dir.name) / f"logs-{self._next_seg_id:06d}.jsonl"
        try:
            fp = seg_path.open("ab")
        except OSError:
            self._enable_spool = False
            return None
        self._fp_box[0] = fp
        self._segments.append((seg_path, 0, 0))
        while len(self._segments) > 2:
            old_path, _old_bytes, _old_cnt = self._segments.pop(0)
            self._retire_path_locked(old_path)
        return fp

    def _spill_entry_locked(self, entry: dict[str, Any]) -> None:
        if not self._enable_spool or self._closed:
            return
        raw = (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        fp = self._fp_box[0]
        if fp is None or not self._segments:
            fp = self._open_new_segment_locked()
        else:
            _cur_path, cur_bytes, _cur_cnt = self._segments[-1]
            if cur_bytes > 0 and (cur_bytes + len(raw)) > self._spool_segment_bytes:
                fp = self._open_new_segment_locked()
        if fp is None or not self._segments:
            return
        try:
            fp.write(raw)
        except OSError:
            self._close_spool_fp_locked()
            self._enable_spool = False
            return
        cur_path, cur_bytes, cur_cnt = self._segments[-1]
        self._segments[-1] = (cur_path, cur_bytes + len(raw), cur_cnt + 1)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:
            self.handleError(record)
            return
        ts = time.strftime("%H:%M:%S", time.localtime(record.created))
        short_name = sanitize_terminal_text(record.name.removeprefix("slider."))
        clean_msg = sanitize_terminal_text(msg)
        with self._lock:
            if self._redacted_token:
                clean_msg = mask_token_in_text(clean_msg, self._redacted_token)
            self._seq += 1
            entry: dict[str, Any] = {
                "seq": self._seq,
                "ts": ts,
                "level": record.levelname,
                "levelno": record.levelno,
                "logger": short_name,
                "message": clean_msg,
            }
            if len(self._entries) >= self._hot_maxlen:
                evicted = self._entries[0]
                self._spill_entry_locked(evicted)
            self._entries.append(entry)

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._entries) + sum(cnt for _p, _b, cnt in self._segments)

    @property
    def spool_bytes(self) -> int:
        with self._lock:
            return sum(b for _p, b, _c in self._segments)

    def _begin_read_snapshot(
        self,
    ) -> tuple[list[dict[str, Any]], list[tuple[Path, int]], int, int, int, int, int]:
        """Acquire a consistent read snapshot under lock; caller must call ``_end_read()``."""
        with self._lock:
            self._flush_spool_locked()
            self._active_readers += 1
            hot = list(self._entries)
            segs = [(p, b) for p, b, cnt in self._segments if cnt > 0]
            latest = self._seq
            spooled_count = sum(cnt for _p, _b, cnt in self._segments)
            total_spool_bytes = sum(b for _p, b, _c in self._segments)
            generation = self._generation
        return hot, segs, latest, len(hot), spooled_count, total_spool_bytes, generation

    def _end_read(self) -> None:
        to_remove: list[Path] = []
        with self._lock:
            self._active_readers = max(0, self._active_readers - 1)
            if self._active_readers == 0 and self._deferred_unlinks:
                to_remove = list(self._deferred_unlinks)
                self._deferred_unlinks.clear()
        for path in to_remove:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)

    @staticmethod
    def _iter_snapshot_reverse(
        hot: list[dict[str, Any]], segs: list[tuple[Path, int]]
    ) -> Iterator[dict[str, Any]]:
        yield from reversed(hot)
        for path, byte_limit in reversed(segs):
            yield from _iter_jsonl_reverse(path, max_bytes=byte_limit)

    @staticmethod
    def _iter_snapshot_forward(
        hot: list[dict[str, Any]], segs: list[tuple[Path, int]]
    ) -> Iterator[dict[str, Any]]:
        for path, byte_limit in segs:
            yield from _iter_jsonl_forward(path, max_bytes=byte_limit)
        yield from hot

    def iter_entries(
        self,
        *,
        min_level: str = "ALL",
        query: str = "",
        fuzzy: bool = False,
        max_seq: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream all matching hot and spooled entries oldest-first in a single O(N) pass."""
        threshold = LOG_LEVEL_VALUES.get(min_level.upper(), logging.NOTSET)
        query_cf = query.strip().lower()
        hot, segs, latest, _hc, _sc, _sb, _gen = self._begin_read_snapshot()
        seq_cap = latest if max_seq is None else min(latest, max_seq)
        try:
            for entry in self._iter_snapshot_forward(hot, segs):
                if int(entry.get("seq", 0)) > seq_cap:
                    break
                if _entry_matches(entry, threshold, query_cf, fuzzy=fuzzy):
                    yield entry
        finally:
            self._end_read()

    def _slice_from_start(
        self,
        hot: list[dict[str, Any]],
        segs: list[tuple[Path, int]],
        *,
        since: int,
        threshold: int,
        query_cf: str,
        fuzzy: bool,
        capped: int,
    ) -> tuple[list[dict[str, Any]], bool, bool]:
        need = capped + 1
        has_older = False
        collected: list[dict[str, Any]] = []
        for entry in self._iter_snapshot_forward(hot, segs):
            if not _entry_matches(entry, threshold, query_cf, fuzzy=fuzzy):
                continue
            if since > 0 and int(entry.get("seq", 0)) <= since:
                has_older = True
                continue
            collected.append(entry)
            if len(collected) >= need:
                break
        return collected[:capped], has_older, len(collected) > capped

    def _slice_before(
        self,
        hot: list[dict[str, Any]],
        segs: list[tuple[Path, int]],
        *,
        before: int,
        threshold: int,
        query_cf: str,
        fuzzy: bool,
        capped: int,
    ) -> tuple[list[dict[str, Any]], bool, bool]:
        need = capped + 1
        collected_rev: list[dict[str, Any]] = []
        newer_seen = False
        for entry in self._iter_snapshot_reverse(hot, segs):
            seq_val = int(entry.get("seq", 0))
            if seq_val >= before:
                if not newer_seen and _entry_matches(entry, threshold, query_cf, fuzzy=fuzzy):
                    newer_seen = True
                continue
            if _entry_matches(entry, threshold, query_cf, fuzzy=fuzzy):
                collected_rev.append(entry)
                if len(collected_rev) >= need:
                    break
        items = collected_rev[:capped]
        items.reverse()
        return items, len(collected_rev) > capped, newer_seen

    def _slice_tail(
        self,
        hot: list[dict[str, Any]],
        segs: list[tuple[Path, int]],
        *,
        since: int,
        min_hot_seq: int,
        spooled_count: int,
        threshold: int,
        query_cf: str,
        fuzzy: bool,
        capped: int,
    ) -> tuple[list[dict[str, Any]], bool, bool]:
        if since > 0 and since >= min_hot_seq - 1:
            matched_hot = [
                entry
                for entry in hot
                if int(entry["seq"]) > since and _entry_matches(entry, threshold, query_cf, fuzzy=fuzzy)
            ]
            if len(matched_hot) > capped:
                return matched_hot[-capped:], True, False
            has_older = any(
                int(e["seq"]) <= since and _entry_matches(e, threshold, query_cf, fuzzy=fuzzy)
                for e in hot
            ) or (spooled_count > 0)
            return matched_hot, has_older, False

        need = capped + 1
        has_older = False
        collected_rev: list[dict[str, Any]] = []
        for entry in self._iter_snapshot_reverse(hot, segs):
            seq_val = int(entry.get("seq", 0))
            if since > 0 and seq_val <= since:
                if _entry_matches(entry, threshold, query_cf, fuzzy=fuzzy):
                    has_older = True
                    break
                continue
            if _entry_matches(entry, threshold, query_cf, fuzzy=fuzzy):
                collected_rev.append(entry)
                if len(collected_rev) >= need:
                    has_older = True
                    break
        items = collected_rev[:capped]
        items.reverse()
        return items, has_older, False

    def snapshot_page(
        self,
        *,
        since: int = 0,
        before: int = 0,
        from_start: bool = False,
        min_level: str = "ALL",
        query: str = "",
        fuzzy: bool = False,
        limit: int = 250,
    ) -> LogPage:
        """Return a paginated, level/query-filtered slice of recent or historical logs."""
        threshold = LOG_LEVEL_VALUES.get(min_level.upper(), logging.NOTSET)
        query_cf = query.strip().lower()
        capped = max(1, min(1000, limit))

        hot, segs, latest, hot_count, spooled_count, total_spool_bytes, generation = (
            self._begin_read_snapshot()
        )
        total_count = hot_count + spooled_count
        min_hot_seq = int(hot[0]["seq"]) if hot else (latest + 1)

        try:
            if from_start:
                items, has_older, has_newer = self._slice_from_start(
                    hot,
                    segs,
                    since=since,
                    threshold=threshold,
                    query_cf=query_cf,
                    fuzzy=fuzzy,
                    capped=capped,
                )
            elif before > 0:
                items, has_older, has_newer = self._slice_before(
                    hot,
                    segs,
                    before=before,
                    threshold=threshold,
                    query_cf=query_cf,
                    fuzzy=fuzzy,
                    capped=capped,
                )
            else:
                items, has_older, has_newer = self._slice_tail(
                    hot,
                    segs,
                    since=since,
                    min_hot_seq=min_hot_seq,
                    spooled_count=spooled_count,
                    threshold=threshold,
                    query_cf=query_cf,
                    fuzzy=fuzzy,
                    capped=capped,
                )
        finally:
            self._end_read()

        return {
            "entries": items,
            "latest_seq": latest,
            "oldest_seq": int(items[0]["seq"]) if items else 0,
            "newest_seq": int(items[-1]["seq"]) if items else 0,
            "total_count": total_count,
            "hot_count": hot_count,
            "spooled_count": spooled_count,
            "spool_bytes": total_spool_bytes,
            "has_older": has_older,
            "has_newer": has_newer,
            "generation": generation,
        }

    def snapshot(
        self,
        *,
        since: int = 0,
        min_level: str = "ALL",
        limit: int = 200,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return buffered entries with ``seq > since`` meeting *min_level*, plus latest seq."""
        page = self.snapshot_page(since=since, min_level=min_level, limit=limit)
        return page["entries"], int(page["latest_seq"])

    def clear(self) -> int:
        """Remove all hot and spooled log entries and return how many were cleared."""
        with self._lock:
            cleared = len(self._entries) + sum(cnt for _p, _b, cnt in self._segments)
            self._entries.clear()
            self._close_spool_fp_locked()
            for seg_path, _b, _c in self._segments:
                self._retire_path_locked(seg_path)
            self._segments.clear()
            self._generation += 1
            return cleared

    def close(self) -> None:
        """Close open spool handles and clean up temporary spillover storage."""
        with self._lock:
            self._closed = True
            self._close_spool_fp_locked()
            self._segments.clear()
            self._deferred_unlinks.clear()
            temp_dir = self._temp_dir
            self._temp_dir = None
            finalizer = self._finalizer
            self._finalizer = None
        if finalizer is not None:
            finalizer()
        elif temp_dir is not None:
            with contextlib.suppress(OSError, PermissionError):
                shutil.rmtree(temp_dir.name, ignore_errors=True)
        super().close()
