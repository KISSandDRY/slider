"""Thread-safe bounded ring buffer + rotating disk spool for Slider logs."""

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
from typing import Any, BinaryIO
import weakref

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


def _cleanup_temp_dir(temp_dir: tempfile.TemporaryDirectory[str] | None) -> None:
    if temp_dir is not None:
        with contextlib.suppress(OSError):
            temp_dir.cleanup()


def _entry_matches(entry: dict[str, Any], threshold: int, query_cf: str) -> bool:
    if int(entry.get("levelno", logging.NOTSET)) < threshold:
        return False
    if not query_cf:
        return True
    haystack = (
        f"{entry.get('ts', '')} {entry.get('level', '')} "
        f"{entry.get('logger', '')} {entry.get('message', '')}"
    ).lower()
    return query_cf in haystack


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
    path: Path, *, chunk_size: int = _REVERSE_CHUNK_BYTES
) -> Iterator[dict[str, Any]]:
    """Yield JSONL log objects from *path* in descending (newest-first) order using O(chunk) RAM."""
    if not path.is_file():
        return
    with path.open("rb") as fp:
        fp.seek(0, os.SEEK_END)
        pos = fp.tell()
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


def _iter_jsonl_forward(path: Path) -> Iterator[dict[str, Any]]:
    """Yield JSONL log objects from *path* in ascending (oldest-first) order."""
    if not path.is_file():
        return
    with path.open("rb") as fp:
        for raw_line in fp:
            parsed = _parse_json_line(raw_line)
            if parsed is not None:
                yield parsed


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

        self._enable_spool = bool(enable_spool) and spool_max_bytes >= 2048
        self._spool_segment_bytes = max(1024, spool_max_bytes // 2)
        self._temp_dir: tempfile.TemporaryDirectory[str] | None = None
        self._prev_path: Path | None = None
        self._curr_path: Path | None = None
        self._curr_fp: BinaryIO | None = None
        self._curr_bytes = 0
        self._curr_count = 0
        self._prev_count = 0
        self._prev_bytes = 0
        self._closed = False
        self._finalizer: weakref.finalize[..., Any] | None = None

    def _ensure_spool_open_locked(self) -> BinaryIO | None:
        if not self._enable_spool or self._closed:
            return None
        if self._temp_dir is None:
            try:
                self._temp_dir = tempfile.TemporaryDirectory(prefix="slider-logs-")
            except OSError:
                self._enable_spool = False
                return None
            base = Path(self._temp_dir.name)
            self._prev_path = base / "logs-prev.jsonl"
            self._curr_path = base / "logs-curr.jsonl"
            self._finalizer = weakref.finalize(self, _cleanup_temp_dir, self._temp_dir)
        if self._curr_fp is None and self._curr_path is not None:
            try:
                self._curr_fp = self._curr_path.open("ab")
            except OSError:
                return None
        return self._curr_fp

    def _close_spool_fp_locked(self) -> None:
        if self._curr_fp is not None:
            with contextlib.suppress(OSError):
                self._curr_fp.flush()
                self._curr_fp.close()
            self._curr_fp = None

    def _flush_spool_locked(self) -> None:
        if self._curr_fp is not None:
            with contextlib.suppress(OSError):
                self._curr_fp.flush()

    def _spill_entry_locked(self, entry: dict[str, Any]) -> None:
        if not self._enable_spool or self._closed:
            return
        fp = self._ensure_spool_open_locked()
        if fp is None or self._curr_path is None or self._prev_path is None:
            return
        raw = (json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if self._curr_bytes > 0 and (self._curr_bytes + len(raw)) > self._spool_segment_bytes:
            self._close_spool_fp_locked()
            with contextlib.suppress(OSError):
                os.replace(self._curr_path, self._prev_path)
                self._prev_bytes = self._curr_bytes
                self._prev_count = self._curr_count
                self._curr_bytes = 0
                self._curr_count = 0
            fp = self._ensure_spool_open_locked()
            if fp is None:
                return
        try:
            fp.write(raw)
        except OSError:
            return
        self._curr_bytes += len(raw)
        self._curr_count += 1

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:
            self.handleError(record)
            return
        ts = time.strftime("%H:%M:%S", time.localtime(record.created))
        short_name = record.name.removeprefix("slider.")
        entry_base = {
            "ts": ts,
            "level": record.levelname,
            "levelno": record.levelno,
            "logger": short_name,
            "message": msg,
        }
        with self._lock:
            self._seq += 1
            entry = {"seq": self._seq, **entry_base}
            if len(self._entries) >= self._hot_maxlen:
                evicted = self._entries[0]
                self._spill_entry_locked(evicted)
            self._entries.append(entry)

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._entries) + self._curr_count + self._prev_count

    @property
    def spool_bytes(self) -> int:
        with self._lock:
            return self._curr_bytes + self._prev_bytes

    def _iter_all_reverse_locked(self) -> Iterator[dict[str, Any]]:
        yield from reversed(self._entries)
        self._flush_spool_locked()
        if self._curr_path is not None and self._curr_count > 0:
            yield from _iter_jsonl_reverse(self._curr_path)
        if self._prev_path is not None and self._prev_count > 0:
            yield from _iter_jsonl_reverse(self._prev_path)

    def _iter_all_forward_locked(self) -> Iterator[dict[str, Any]]:
        self._flush_spool_locked()
        if self._prev_path is not None and self._prev_count > 0:
            yield from _iter_jsonl_forward(self._prev_path)
        if self._curr_path is not None and self._curr_count > 0:
            yield from _iter_jsonl_forward(self._curr_path)
        yield from self._entries

    def snapshot_page(
        self,
        *,
        since: int = 0,
        before: int = 0,
        from_start: bool = False,
        min_level: str = "ALL",
        query: str = "",
        limit: int = 250,
    ) -> dict[str, Any]:
        """Return a paginated, level/query-filtered slice of recent or historical logs."""
        threshold = LOG_LEVEL_VALUES.get(min_level.upper(), logging.NOTSET)
        query_cf = query.strip().lower()
        capped = max(1, min(1000, limit))
        need = capped + 1

        with self._lock:
            latest = self._seq
            hot_count = len(self._entries)
            spooled_count = self._curr_count + self._prev_count
            total_count = hot_count + spooled_count
            total_spool_bytes = self._curr_bytes + self._prev_bytes
            generation = self._generation
            min_hot_seq = self._entries[0]["seq"] if self._entries else (latest + 1)

            has_older = False
            has_newer = False

            if from_start:
                collected: list[dict[str, Any]] = []
                for entry in self._iter_all_forward_locked():
                    if not _entry_matches(entry, threshold, query_cf):
                        continue
                    if since > 0 and entry["seq"] <= since:
                        has_older = True
                        continue
                    collected.append(entry)
                    if len(collected) >= need:
                        break
                has_newer = len(collected) > capped
                items = collected[:capped]
            elif before > 0:
                collected_rev: list[dict[str, Any]] = []
                newer_seen = False
                for entry in self._iter_all_reverse_locked():
                    seq_val = int(entry.get("seq", 0))
                    if seq_val >= before:
                        if not newer_seen and _entry_matches(entry, threshold, query_cf):
                            newer_seen = True
                        continue
                    if _entry_matches(entry, threshold, query_cf):
                        collected_rev.append(entry)
                        if len(collected_rev) >= need:
                            break
                has_older = len(collected_rev) > capped
                items = collected_rev[:capped]
                items.reverse()
                has_newer = newer_seen
            elif since > 0 and since >= min_hot_seq - 1:
                matched_hot = [
                    entry
                    for entry in self._entries
                    if entry["seq"] > since and _entry_matches(entry, threshold, query_cf)
                ]
                if len(matched_hot) > capped:
                    items = matched_hot[-capped:]
                    has_older = True
                else:
                    items = matched_hot
                    has_older = False
                has_newer = False
            else:
                collected_rev = []
                for entry in self._iter_all_reverse_locked():
                    seq_val = int(entry.get("seq", 0))
                    if since > 0 and seq_val <= since:
                        break
                    if _entry_matches(entry, threshold, query_cf):
                        collected_rev.append(entry)
                        if len(collected_rev) >= need:
                            break
                has_older = len(collected_rev) > capped
                items = collected_rev[:capped]
                items.reverse()
                has_newer = False

        return {
            "entries": items,
            "latest_seq": latest,
            "oldest_seq": items[0]["seq"] if items else 0,
            "newest_seq": items[-1]["seq"] if items else 0,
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
            cleared = len(self._entries) + self._curr_count + self._prev_count
            self._entries.clear()
            self._close_spool_fp_locked()
            for path in (self._prev_path, self._curr_path):
                if path is not None and path.exists():
                    with contextlib.suppress(OSError):
                        path.unlink()
            self._curr_bytes = 0
            self._curr_count = 0
            self._prev_bytes = 0
            self._prev_count = 0
            self._generation += 1
            return cleared

    def close(self) -> None:
        """Close open spool handles and clean up temporary spillover storage."""
        with self._lock:
            self._closed = True
            self._close_spool_fp_locked()
            temp_dir = self._temp_dir
            self._temp_dir = None
            self._prev_path = None
            self._curr_path = None
            finalizer = self._finalizer
            self._finalizer = None
        if finalizer is not None:
            finalizer()
        elif temp_dir is not None:
            with contextlib.suppress(OSError, PermissionError):
                shutil.rmtree(temp_dir.name, ignore_errors=True)
        super().close()
