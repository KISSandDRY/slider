"""Opt-in presentation rehearsal pacing tracker and per-slide timing analytics."""

from __future__ import annotations

from collections.abc import Callable
import csv
import io
import threading
import time
from typing import Any

MAX_TIMELINE_ENTRIES = 500
MIN_TARGET_MINUTES = 0.5
MAX_TARGET_MINUTES = 360.0


def _csv_safe_cell(text: str) -> str:
    """Neutralize spreadsheet formula prefixes (``=``, ``+``, ``-``, ``@``) in CSV exports."""
    cleaned = text.replace("\r", " ").replace("\n", " ").strip()
    if cleaned and cleaned[0] in ("=", "+", "-", "@", "\t"):
        return "'" + cleaned
    return cleaned


class RehearsalTracker:
    """Thread-safe tracker measuring per-slide duration, visit counts, and pacing delta."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        target_minutes: float | None = None,
        initial_slide: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._enabled = bool(enabled)
        self._target_minutes = self._validate_target(target_minutes)
        self._running = bool(enabled)
        self._paused = False
        self._current_slide = max(1, int(initial_slide))
        self._slide_started_at: float | None = float(clock()) if self._running else None
        self._slide_times: dict[int, float] = {}
        self._slide_visits: dict[int, int] = {self._current_slide: 1} if self._running else {}
        self._slide_titles: dict[int, str] = {}
        self._timeline: list[dict[str, Any]] = []

    @staticmethod
    def _validate_target(minutes: float | None) -> float | None:
        if minutes is None:
            return None
        if isinstance(minutes, bool) or not isinstance(minutes, int | float):
            raise ValueError("target_minutes must be a positive number")
        val = float(minutes)
        if not (MIN_TARGET_MINUTES <= val <= MAX_TARGET_MINUTES):
            raise ValueError(
                f"target_minutes must be between {MIN_TARGET_MINUTES} and {MAX_TARGET_MINUTES}"
            )
        return round(val, 2)

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running and not self._paused

    def _commit_active_segment_locked(self, now: float) -> None:
        if not self._running or self._paused or self._slide_started_at is None:
            return
        delta = max(0.0, now - self._slide_started_at)
        self._slide_times[self._current_slide] = self._slide_times.get(self._current_slide, 0.0) + delta
        self._slide_started_at = now

    def start(
        self,
        *,
        target_minutes: float | None = None,
        current_slide: int | None = None,
        slide_title: str = "",
    ) -> dict[str, Any]:
        """Enable and start (or resume) rehearsal timing."""
        now = float(self._clock())
        with self._lock:
            if target_minutes is not None:
                self._target_minutes = self._validate_target(target_minutes)
            self._enabled = True
            if current_slide is not None and current_slide >= 1:
                self._current_slide = int(current_slide)
            if slide_title:
                self._slide_titles[self._current_slide] = slide_title[:120]
            if not self._running:
                self._running = True
                self._paused = False
                self._slide_started_at = now
                self._slide_visits[self._current_slide] = (
                    self._slide_visits.get(self._current_slide, 0) + 1
                )
            elif self._paused:
                self._paused = False
                self._slide_started_at = now
        return self.snapshot()

    def pause(self) -> dict[str, Any]:
        """Pause the rehearsal timer while preserving collected per-slide stats."""
        now = float(self._clock())
        with self._lock:
            if self._running and not self._paused:
                self._commit_active_segment_locked(now)
                self._paused = True
                self._slide_started_at = None
        return self.snapshot()

    def resume(self) -> dict[str, Any]:
        """Resume a paused rehearsal timer."""
        now = float(self._clock())
        with self._lock:
            if self._enabled and self._running and self._paused:
                self._paused = False
                self._slide_started_at = now
            elif not self._running:
                self._enabled = True
                self._running = True
                self._paused = False
                self._slide_started_at = now
                self._slide_visits[self._current_slide] = (
                    self._slide_visits.get(self._current_slide, 0) + 1
                )
        return self.snapshot()

    def stop(self) -> dict[str, Any]:
        """Stop the rehearsal timer (keeping recorded data visible for review/export)."""
        now = float(self._clock())
        with self._lock:
            self._commit_active_segment_locked(now)
            self._running = False
            self._paused = False
            self._slide_started_at = None
        return self.snapshot()

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        """Toggle rehearsal mode visibility without losing recorded stats when stopping."""
        now = float(self._clock())
        with self._lock:
            if not enabled:
                self._commit_active_segment_locked(now)
                self._running = False
                self._paused = False
                self._slide_started_at = None
                self._enabled = False
            else:
                self._enabled = True
        return self.snapshot()

    def reset(self, *, current_slide: int | None = None, restart: bool = False) -> dict[str, Any]:
        """Clear all recorded per-slide durations and transition history."""
        now = float(self._clock())
        with self._lock:
            if current_slide is not None and current_slide >= 1:
                self._current_slide = int(current_slide)
            self._slide_times.clear()
            self._slide_visits.clear()
            self._timeline.clear()
            if restart:
                self._enabled = True
                self._running = True
                self._paused = False
                self._slide_started_at = now
                self._slide_visits[self._current_slide] = 1
            else:
                self._running = False
                self._paused = False
                self._slide_started_at = None
        return self.snapshot()

    def set_target_minutes(self, target_minutes: float | None) -> dict[str, Any]:
        """Update (or clear with ``None``) the target talk duration in minutes."""
        validated = self._validate_target(target_minutes)
        with self._lock:
            self._target_minutes = validated
        return self.snapshot()

    def on_slide_change(self, slide_num: int, *, title: str = "") -> bool:
        """Record a slide transition if rehearsal timing is active; return True if updated."""
        target = max(1, int(slide_num))
        now = float(self._clock())
        with self._lock:
            if title:
                self._slide_titles[target] = title[:120]
            if target == self._current_slide:
                return False
            if self._running and not self._paused:
                prev_slide = self._current_slide
                prev_elapsed = (
                    max(0.0, now - self._slide_started_at) if self._slide_started_at is not None else 0.0
                )
                self._commit_active_segment_locked(now)
                if len(self._timeline) >= MAX_TIMELINE_ENTRIES:
                    del self._timeline[0]
                self._timeline.append(
                    {
                        "from_slide": prev_slide,
                        "to_slide": target,
                        "duration_s": round(prev_elapsed, 2),
                    }
                )
                self._slide_visits[target] = self._slide_visits.get(target, 0) + 1
                self._slide_started_at = now
            self._current_slide = target
            return True

    def _compute_pacing(
        self,
        *,
        elapsed_s: float,
        current_slide: int,
        total_slides: int | None,
        target_s: float | None,
    ) -> tuple[str, float | None, float | None]:
        if target_s is None or target_s <= 0 or not total_slides or total_slides < 2:
            if target_s is not None and elapsed_s > target_s:
                return ("behind", round(elapsed_s - target_s, 1), None)
            return ("on_track" if elapsed_s > 0 else "idle", None, None)

        progress = min(1.0, max(0.0, (current_slide - 1) / float(total_slides)))
        expected_elapsed = progress * target_s
        expected_slide = min(
            float(total_slides), max(1.0, 1.0 + (elapsed_s / target_s) * float(total_slides))
        )
        # Positive delta = behind schedule (spent more time than budgeted so far).
        delta_s = elapsed_s - expected_elapsed
        tolerance = max(15.0, target_s * 0.05)
        if delta_s > tolerance:
            status = "behind"
        elif delta_s < -tolerance:
            status = "ahead"
        else:
            status = "on_track"
        return (status, round(delta_s, 1), round(expected_slide, 1))

    def snapshot(self, *, total_slides: int | None = None) -> dict[str, Any]:
        """Return a thread-safe analytics summary including the live current-slide segment."""
        now = float(self._clock())
        with self._lock:
            times = dict(self._slide_times)
            visits = dict(self._slide_visits)
            titles = dict(self._slide_titles)
            live_seg = 0.0
            if self._running and not self._paused and self._slide_started_at is not None:
                live_seg = max(0.0, now - self._slide_started_at)
                times[self._current_slide] = times.get(self._current_slide, 0.0) + live_seg
            elapsed_s = sum(times.values())
            cur_slide = self._current_slide
            cur_slide_total = times.get(cur_slide, 0.0)
            target_min = self._target_minutes
            target_s = (target_min * 60.0) if target_min is not None else None
            enabled = self._enabled
            running = self._running
            paused = self._paused
            transitions = len(self._timeline)

        all_slides = sorted(set(times.keys()) | set(visits.keys()))
        rows: list[dict[str, Any]] = []
        for s_num in all_slides:
            sec = round(times.get(s_num, 0.0), 1)
            pct = round((sec / elapsed_s) * 100.0, 1) if elapsed_s > 0 else 0.0
            rows.append(
                {
                    "slide": s_num,
                    "title": titles.get(s_num, ""),
                    "seconds": sec,
                    "visits": visits.get(s_num, 0),
                    "share_pct": pct,
                }
            )
        slowest = max(rows, key=lambda r: r["seconds"]) if rows else None
        visited_count = len([r for r in rows if r["visits"] > 0 or r["seconds"] > 0])
        avg_s = round(elapsed_s / visited_count, 1) if visited_count > 0 else 0.0
        pace_status, pace_delta_s, expected_slide = self._compute_pacing(
            elapsed_s=elapsed_s,
            current_slide=cur_slide,
            total_slides=total_slides,
            target_s=target_s,
        )
        return {
            "enabled": enabled,
            "running": running,
            "paused": paused,
            "current_slide": cur_slide,
            "total_slides": total_slides,
            "elapsed_s": round(elapsed_s, 1),
            "current_slide_elapsed_s": round(cur_slide_total, 1),
            "current_segment_s": round(live_seg, 1),
            "target_minutes": target_min,
            "target_s": round(target_s, 1) if target_s is not None else None,
            "pace_status": pace_status,
            "pace_delta_s": pace_delta_s,
            "expected_slide": expected_slide,
            "visited_slides": visited_count,
            "avg_seconds_per_slide": avg_s,
            "slowest_slide": slowest,
            "transitions": transitions,
            "slides": rows,
        }

    def export_csv(self, *, total_slides: int | None = None) -> str:
        """Render recorded per-slide rehearsal analytics as a safe UTF-8 CSV document."""
        snap = self.snapshot(total_slides=total_slides)
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(["slide", "title", "seconds", "visits", "share_pct"])
        for row in snap["slides"]:
            writer.writerow(
                [
                    row["slide"],
                    _csv_safe_cell(str(row["title"])),
                    f"{row['seconds']:.1f}",
                    row["visits"],
                    f"{row['share_pct']:.1f}",
                ]
            )
        return buf.getvalue()
