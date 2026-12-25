"""Bounded sliding log window for constant-memory bidirectional paging in the TUI."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .tui import SliderTUI
    from .tui_source import TuiDataSource

TUI_LOG_WINDOW_SIZE = 500
TUI_LOG_PAGE_SIZE = 250


class _PagedLogWindow:
    """Bounded sliding log window that lazily pages older/newer history into constant TUI RAM."""

    def __init__(
        self,
        *,
        window_size: int = TUI_LOG_WINDOW_SIZE,
        page_size: int = TUI_LOG_PAGE_SIZE,
    ) -> None:
        self.window_size = max(20, window_size)
        self.page_size = max(10, min(self.window_size, page_size))
        self.entries: list[dict[str, Any]] = []
        self.has_older = False
        self.has_newer = False
        self.total_count = 0
        self.latest_seq = 0
        self.generation = -1
        self._level = ""
        self._query = ""
        self._fuzzy = False

    def _apply_reset_page(
        self, page: dict[str, Any], *, level: str, query: str, fuzzy: bool = False
    ) -> None:
        self.entries = list(page.get("entries") or [])[-self.window_size :]
        self.has_older = bool(page.get("has_older", False))
        self.has_newer = bool(page.get("has_newer", False))
        self.total_count = int(page.get("total_count", len(self.entries)))
        self.latest_seq = int(page.get("latest_seq", 0))
        self.generation = int(page.get("generation", 0))
        self._level = level
        self._query = query
        self._fuzzy = fuzzy

    def _page_older(
        self,
        page_fn: Callable[..., dict[str, Any]],
        tui: SliderTUI,
        *,
        level: str,
        query: str,
        fuzzy: bool,
    ) -> None:
        oldest_seq = int(self.entries[0].get("seq", 0))
        page = page_fn(
            before=oldest_seq, min_level=level, query=query, fuzzy=fuzzy, limit=self.page_size
        )
        older = list(page.get("entries") or [])
        self.has_older = bool(page.get("has_older", False))
        self.total_count = int(page.get("total_count", self.total_count))
        if not older:
            return
        self.entries = older + self.entries
        if len(self.entries) > self.window_size:
            dropped = self.entries[self.window_size :]
            self.entries = self.entries[: self.window_size]
            self.has_newer = True
            dropped_rows = sum(tui._last_entry_row_counts.get(int(e.get("seq", 0)), 1) for e in dropped)
            tui.log_scroll_offset = max(0, tui.log_scroll_offset - dropped_rows)

    def _page_newer(
        self,
        page_fn: Callable[..., dict[str, Any]],
        tui: SliderTUI,
        *,
        level: str,
        query: str,
        fuzzy: bool,
    ) -> None:
        newest_seq = int(self.entries[-1].get("seq", 0))
        page = page_fn(
            since=newest_seq,
            from_start=True,
            min_level=level,
            query=query,
            fuzzy=fuzzy,
            limit=self.page_size,
        )
        newer = list(page.get("entries") or [])
        self.has_newer = bool(page.get("has_newer", False))
        self.total_count = int(page.get("total_count", self.total_count))
        self.latest_seq = max(self.latest_seq, int(page.get("latest_seq", self.latest_seq)))
        if not newer:
            return
        added_rows = tui.count_entry_rows(newer)
        self.entries.extend(newer)
        tui.log_scroll_offset += added_rows
        if len(self.entries) > self.window_size:
            self.entries = self.entries[-self.window_size :]
            self.has_older = True

    def _poll_live_tail(
        self,
        page_fn: Callable[..., dict[str, Any]],
        tui: SliderTUI,
        *,
        level: str,
        query: str,
        fuzzy: bool,
    ) -> None:
        page = page_fn(
            since=self.latest_seq, min_level=level, query=query, fuzzy=fuzzy, limit=self.page_size
        )
        gen = int(page.get("generation", self.generation))
        if gen != self.generation:
            reset_page = page_fn(
                since=0, min_level=level, query=query, fuzzy=fuzzy, limit=self.page_size
            )
            self._apply_reset_page(reset_page, level=level, query=query, fuzzy=fuzzy)
            tui.log_scroll_offset = 0
            return
        last_seq = int(self.entries[-1].get("seq", 0)) if self.entries else 0
        new_entries = [e for e in (page.get("entries") or []) if int(e.get("seq", 0)) > last_seq]
        self.total_count = int(page.get("total_count", self.total_count))
        self.latest_seq = max(self.latest_seq, int(page.get("latest_seq", self.latest_seq)))
        if not new_entries:
            return
        if tui.log_scroll_offset > 0:
            tui.log_scroll_offset += tui.count_entry_rows(new_entries)
        self.entries.extend(new_entries)
        if len(self.entries) > self.window_size:
            self.entries = self.entries[-self.window_size :]
            self.has_older = True

    def sync(self, source: TuiDataSource, tui: SliderTUI) -> list[dict[str, Any]]:
        """Update bounded log slice for *tui* via incremental tailing or bidirectional paging."""
        page_fn = getattr(source, "get_logs_page", None)
        if not callable(page_fn):
            rows, _ = source.get_logs(since=0, min_level=tui.log_level, limit=self.window_size)
            self.entries = list(rows)[-self.window_size :]
            tui.log_has_older = False
            tui.log_has_newer = False
            tui.log_total_count = len(self.entries)
            return self.entries

        level = tui.log_level
        query = tui.log_query
        fuzzy = getattr(tui, "search_mode", "regular") == "fuzzy"
        nav = tui._log_nav_request
        tui._log_nav_request = None

        near_top = (
            self.has_older
            and bool(self.entries)
            and tui.log_scroll_offset > 0
            and (tui._last_log_total_rows - tui.log_scroll_offset - tui._last_log_list_rows) <= 15
        )
        if nav == "top":
            page = page_fn(
                from_start=True, min_level=level, query=query, fuzzy=fuzzy, limit=self.page_size
            )
            self._apply_reset_page(page, level=level, query=query, fuzzy=fuzzy)
            tui.log_scroll_offset = 10**9
        elif (
            nav == "live"
            or level != self._level
            or query != self._query
            or fuzzy != self._fuzzy
            or self.generation < 0
        ):
            page = page_fn(since=0, min_level=level, query=query, fuzzy=fuzzy, limit=self.page_size)
            self._apply_reset_page(page, level=level, query=query, fuzzy=fuzzy)
        elif near_top:
            self._page_older(page_fn, tui, level=level, query=query, fuzzy=fuzzy)
        elif self.has_newer and self.entries and tui.log_scroll_offset <= 15:
            self._page_newer(page_fn, tui, level=level, query=query, fuzzy=fuzzy)
        elif not self.has_newer:
            self._poll_live_tail(page_fn, tui, level=level, query=query, fuzzy=fuzzy)

        tui.log_has_older = self.has_older
        tui.log_has_newer = self.has_newer
        tui.log_total_count = self.total_count
        return self.entries
