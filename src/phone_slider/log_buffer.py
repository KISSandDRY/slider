"""Thread-safe bounded in-memory log ring buffer for the Admin Console."""

from __future__ import annotations

from collections import deque
import logging
import threading
import time
from typing import Any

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


class LogBufferHandler(logging.Handler):
    """Captures recent ``phone_slider`` log records for live inspection in the Admin Console."""

    def __init__(self, maxlen: int = 400) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._entries: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._seq = 0

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:
            self.handleError(record)
            return
        ts = time.strftime("%H:%M:%S", time.localtime(record.created))
        short_name = record.name.removeprefix("phone_slider.")
        with self._lock:
            self._seq += 1
            self._entries.append(
                {
                    "seq": self._seq,
                    "ts": ts,
                    "level": record.levelname,
                    "levelno": record.levelno,
                    "logger": short_name,
                    "message": msg,
                }
            )

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._entries)

    def snapshot(
        self,
        *,
        since: int = 0,
        min_level: str = "ALL",
        limit: int = 200,
    ) -> tuple[list[dict[str, Any]], int]:
        """Return buffered entries with ``seq > since`` meeting *min_level*, plus latest seq."""
        threshold = LOG_LEVEL_VALUES.get(min_level.upper(), logging.NOTSET)
        capped = max(1, min(400, limit))
        with self._lock:
            latest = self._seq
            items = [
                entry
                for entry in self._entries
                if entry["seq"] > since and entry["levelno"] >= threshold
            ]
        if len(items) > capped:
            items = items[-capped:]
        return items, latest

    def clear(self) -> int:
        """Remove all buffered log entries and return how many were cleared."""
        with self._lock:
            cleared = len(self._entries)
            self._entries.clear()
            return cleared
