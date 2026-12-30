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
DEFAULT_WRAP_UP_SECONDS = 60.0
MIN_SLIDE_WARN_SECONDS = 10.0
MAX_SLIDE_WARN_SECONDS = 3600.0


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
        self._slide_warn_seconds: float | None = None
        self._wrap_up_seconds: float = DEFAULT_WRAP_UP_SECONDS
        self._freeze_during_qa: bool = False
        self._qa_frozen: bool = False
        self._running = bool(enabled)
        self._paused = False
        self._current_slide = max(1, int(initial_slide))
        self._slide_started_at: float | None = float(clock()) if self._running else None
        self._slide_times: dict[int, float] = {}
        self._slide_visits: dict[int, int] = {self._current_slide: 1} if self._running else {}
        self._slide_titles: dict[int, str] = {}
        self._timeline: list[dict[str, Any]] = []
        self._segments: list[dict[str, Any]] = []
        self._slide_strokes: dict[int, list[dict[str, Any]]] = {}
        self._segment_kind: str = "slide"
        self._segment_start_elapsed_s: float = 0.0
        self._total_running_s: float = 0.0

    @staticmethod
    def _validate_slide_warn(seconds: float | None) -> float | None:
        if seconds is None:
            return None
        if isinstance(seconds, bool) or not isinstance(seconds, int | float):
            raise ValueError("slide_warn_seconds must be a positive number")
        val = float(seconds)
        if not (MIN_SLIDE_WARN_SECONDS <= val <= MAX_SLIDE_WARN_SECONDS):
            raise ValueError(
                f"slide_warn_seconds must be between {int(MIN_SLIDE_WARN_SECONDS)} and {int(MAX_SLIDE_WARN_SECONDS)}"
            )
        return round(val, 1)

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

    def _commit_active_segment_locked(self, now: float, *, close_segment: bool = True) -> float:
        if not self._running or self._paused or self._slide_started_at is None:
            return 0.0
        delta = max(0.0, now - self._slide_started_at)
        self._total_running_s += delta
        if self._segment_kind == "slide":
            self._slide_times[self._current_slide] = (
                self._slide_times.get(self._current_slide, 0.0) + delta
            )
        if close_segment and delta >= 0.05:
            if len(self._segments) >= MAX_TIMELINE_ENTRIES:
                del self._segments[0]
            start_s = self._segment_start_elapsed_s
            end_s = start_s + delta
            self._segments.append(
                {
                    "slide": self._current_slide if self._segment_kind == "slide" else None,
                    "title": (
                        self._slide_titles.get(self._current_slide, "")
                        if self._segment_kind == "slide"
                        else "Not Presenting"
                    ),
                    "start_s": round(start_s, 2),
                    "end_s": round(end_s, 2),
                    "duration_s": round(delta, 2),
                    "kind": self._segment_kind,
                }
            )
            self._segment_start_elapsed_s = end_s
        self._slide_started_at = now
        return delta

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
            self._segments.clear()
            self._slide_strokes.clear()
            self._segment_kind = "slide"
            self._segment_start_elapsed_s = 0.0
            self._total_running_s = 0.0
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

    def record_slide_strokes(self, slide_num: int, strokes: list[dict[str, Any]]) -> None:
        """Archive a snapshot of drawings made on *slide_num* during rehearsal for Stage replay."""
        target = max(1, int(slide_num))
        copied = [dict(s) for s in strokes if isinstance(s, dict)]
        with self._lock:
            if copied:
                self._slide_strokes[target] = copied
            elif target in self._slide_strokes and not self._running:
                self._slide_strokes.pop(target, None)

    def get_slide_strokes(self, slide_num: int) -> list[dict[str, Any]]:
        """Return recorded rehearsal drawings for *slide_num*."""
        target = max(1, int(slide_num))
        with self._lock:
            return [dict(s) for s in self._slide_strokes.get(target, ())]

    def annotated_slide_count(self) -> int:
        with self._lock:
            return len(self._slide_strokes)

    def export_replay_dict(
        self,
        *,
        deck_name: str = "",
        total_slides: int | None = None,
        slide_thumbnails: dict[int, str] | None = None,
    ) -> dict[str, Any]:
        """Serialize a portable schema-versioned replay archive of segments, slides, and drawings."""
        snap = self.snapshot(total_slides=total_slides)
        with self._lock:
            strokes_map = {str(k): [dict(s) for s in v] for k, v in self._slide_strokes.items() if v}
            titles_map = {str(k): v for k, v in self._slide_titles.items()}
            times_map = {str(k): round(v, 2) for k, v in self._slide_times.items()}
            visits_map = {str(k): int(v) for k, v in self._slide_visits.items()}
        thumbs_map: dict[str, str] = {}
        if slide_thumbnails:
            for k, b64 in slide_thumbnails.items():
                if isinstance(b64, str) and b64:
                    thumbs_map[str(int(k))] = b64
        return {
            "schema_version": 1,
            "kind": "slider_rehearsal_replay",
            "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "deck_name": str(deck_name or ""),
            "total_slides": total_slides or snap.get("total_slides") or len(times_map) or 1,
            "target_minutes": snap.get("target_minutes"),
            "slide_warn_seconds": snap.get("slide_warn_seconds"),
            "wrap_up_seconds": snap.get("wrap_up_seconds", DEFAULT_WRAP_UP_SECONDS),
            "elapsed_s": snap.get("elapsed_s", 0.0),
            "timeline_total_s": snap.get("timeline_total_s", snap.get("elapsed_s", 0.0)),
            "segments": list(snap.get("segments") or []),
            "slides": list(snap.get("slides") or []),
            "slide_titles": titles_map,
            "slide_times": times_map,
            "slide_visits": visits_map,
            "slide_strokes": strokes_map,
            "slide_thumbnails": thumbs_map,
        }

    def load_replay_dict(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Validate and load a saved replay dictionary into this tracker (paused for review)."""
        if not isinstance(payload, dict) or payload.get("kind") != "slider_rehearsal_replay":
            raise ValueError("Invalid rehearsal replay file.")
        schema = int(payload.get("schema_version") or 0)
        if schema != 1:
            raise ValueError(f"Unsupported replay schema version: {schema}")
        raw_segments = payload.get("segments")
        if not isinstance(raw_segments, list):
            raise ValueError("Replay file is missing 'segments' list.")
        clean_segs: list[dict[str, Any]] = []
        end_s = 0.0
        for seg in raw_segments[:MAX_TIMELINE_ENTRIES]:
            if not isinstance(seg, dict):
                continue
            dur = max(0.0, float(seg.get("duration_s") or 0.0))
            s0 = max(0.0, float(seg.get("start_s", end_s)))
            s1 = max(s0, float(seg.get("end_s", s0 + dur)))
            slide_val = seg.get("slide")
            slide_num = int(slide_val) if isinstance(slide_val, int) and slide_val >= 1 else None
            kind = str(seg.get("kind") or ("slide" if slide_num is not None else "idle"))
            clean_segs.append(
                {
                    "slide": slide_num,
                    "title": str(seg.get("title") or "")[:120],
                    "start_s": round(s0, 2),
                    "end_s": round(s1, 2),
                    "duration_s": round(max(dur, s1 - s0), 2),
                    "kind": kind,
                }
            )
            end_s = max(end_s, s1)

        raw_titles_v = payload.get("slide_titles")
        raw_titles: dict[str, Any] = raw_titles_v if isinstance(raw_titles_v, dict) else {}
        raw_times_v = payload.get("slide_times")
        raw_times: dict[str, Any] = raw_times_v if isinstance(raw_times_v, dict) else {}
        raw_visits_v = payload.get("slide_visits")
        raw_visits: dict[str, Any] = raw_visits_v if isinstance(raw_visits_v, dict) else {}
        raw_strokes_v = payload.get("slide_strokes")
        raw_strokes: dict[str, Any] = raw_strokes_v if isinstance(raw_strokes_v, dict) else {}
        target_min = payload.get("target_minutes")
        validated_target = self._validate_target(target_min) if target_min is not None else None
        warn_s = payload.get("slide_warn_seconds")
        validated_warn = self._validate_slide_warn(warn_s) if warn_s is not None else None

        with self._lock:
            self._enabled = True
            self._running = False
            self._paused = False
            self._qa_frozen = False
            self._slide_started_at = None
            self._target_minutes = validated_target
            self._slide_warn_seconds = validated_warn
            self._segments = clean_segs
            self._segment_start_elapsed_s = end_s
            self._slide_titles = {
                int(k): str(v)[:120] for k, v in raw_titles.items() if str(k).isdigit()
            }
            self._slide_times = {
                int(k): max(0.0, float(v)) for k, v in raw_times.items() if str(k).isdigit()
            }
            self._total_running_s = max(end_s, sum(self._slide_times.values()))
            self._slide_visits = {
                int(k): max(1, int(v)) for k, v in raw_visits.items() if str(k).isdigit()
            }
            self._slide_strokes = {
                int(k): [dict(s) for s in v if isinstance(s, dict)]
                for k, v in raw_strokes.items()
                if str(k).isdigit() and isinstance(v, list)
            }
            first_slide = next((s["slide"] for s in clean_segs if s.get("slide")), 1)
            self._current_slide = int(first_slide or 1)
        return self.snapshot()

    def set_target_minutes(self, target_minutes: float | None) -> dict[str, Any]:
        """Update (or clear with ``None``) the target talk duration in minutes."""
        validated = self._validate_target(target_minutes)
        with self._lock:
            self._target_minutes = validated
        return self.snapshot()

    def set_slide_warn_seconds(self, seconds: float | None) -> dict[str, Any]:
        """Configure optional per-slide soft warning threshold in seconds."""
        validated = self._validate_slide_warn(seconds)
        with self._lock:
            self._slide_warn_seconds = validated
        return self.snapshot()

    def set_wrap_up_seconds(self, seconds: float) -> dict[str, Any]:
        """Configure how many seconds before target_minutes triggers the wrap-up flash."""
        if isinstance(seconds, bool) or not isinstance(seconds, int | float):
            raise ValueError("wrap_up_seconds must be numeric")
        val = max(10.0, min(600.0, float(seconds)))
        with self._lock:
            self._wrap_up_seconds = round(val, 1)
        return self.snapshot()

    def set_freeze_during_qa(self, enabled: bool) -> dict[str, Any]:
        """Enable or disable freezing timer accumulation while Q&A freeze is active."""
        now = float(self._clock())
        with self._lock:
            self._freeze_during_qa = bool(enabled)
            if not self._freeze_during_qa and self._qa_frozen:
                self._qa_frozen = False
                if self._running and not self._paused and self._slide_started_at is None:
                    self._slide_started_at = now
        return self.snapshot()

    def set_qa_frozen(self, frozen: bool) -> dict[str, Any]:
        """Freeze or unfreeze timer accumulation during Q&A without altering manual pause."""
        now = float(self._clock())
        with self._lock:
            want_freeze = bool(frozen) and self._freeze_during_qa
            if want_freeze and not self._qa_frozen:
                self._commit_active_segment_locked(now)
                self._qa_frozen = True
                self._slide_started_at = None
            elif not want_freeze and self._qa_frozen:
                self._qa_frozen = False
                if self._running and not self._paused:
                    self._slide_started_at = now
        return self.snapshot()

    def on_presentation_phase_change(
        self,
        presenting: bool,
        *,
        slide_num: int | None = None,
        title: str = "",
    ) -> bool:
        """Record transitions between presenting slides and non-presenting/idle gaps."""
        now = float(self._clock())
        target_kind = "slide" if presenting else "idle"
        with self._lock:
            if slide_num is not None and slide_num >= 1 and title:
                self._slide_titles[int(slide_num)] = title[:120]
            if not self._running or self._paused or self._qa_frozen:
                return False
            if target_kind == self._segment_kind:
                return False
            self._commit_active_segment_locked(now)
            self._segment_kind = target_kind
            if target_kind == "slide" and slide_num is not None and slide_num >= 1:
                self._current_slide = int(slide_num)
            self._slide_started_at = now
            return True

    def on_slide_change(self, slide_num: int, *, title: str = "") -> bool:
        """Record a slide transition if rehearsal timing is active; return True if updated."""
        target = max(1, int(slide_num))
        now = float(self._clock())
        with self._lock:
            if title:
                self._slide_titles[target] = title[:120]
            if target == self._current_slide and self._segment_kind == "slide":
                return False
            if self._running and not self._paused and not self._qa_frozen:
                prev_slide = self._current_slide
                prev_elapsed = self._commit_active_segment_locked(now)
                if self._segment_kind == "slide" and target != prev_slide:
                    if len(self._timeline) >= MAX_TIMELINE_ENTRIES:
                        del self._timeline[0]
                    self._timeline.append(
                        {
                            "from_slide": prev_slide,
                            "to_slide": target,
                            "duration_s": round(prev_elapsed, 2),
                        }
                    )
                self._segment_kind = "slide"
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
            segments = [dict(seg) for seg in self._segments]
            timeline_end_s = self._segment_start_elapsed_s
            if (
                self._running
                and not self._paused
                and not self._qa_frozen
                and self._slide_started_at is not None
            ):
                live_seg = max(0.0, now - self._slide_started_at)
                if self._segment_kind == "slide":
                    times[self._current_slide] = times.get(self._current_slide, 0.0) + live_seg
                if live_seg >= 0.05:
                    segments.append(
                        {
                            "slide": self._current_slide if self._segment_kind == "slide" else None,
                            "title": (
                                titles.get(self._current_slide, "")
                                if self._segment_kind == "slide"
                                else "Not Presenting"
                            ),
                            "start_s": round(timeline_end_s, 2),
                            "end_s": round(timeline_end_s + live_seg, 2),
                            "duration_s": round(live_seg, 2),
                            "kind": self._segment_kind,
                            "live": True,
                        }
                    )
                    timeline_end_s += live_seg
            total_running = self._total_running_s + live_seg
            elapsed_s = max(sum(times.values()), total_running)
            cur_slide = self._current_slide
            cur_slide_total = times.get(cur_slide, 0.0)
            target_min = self._target_minutes
            target_s = (target_min * 60.0) if target_min is not None else None
            slide_warn_s = self._slide_warn_seconds
            wrap_up_s = self._wrap_up_seconds
            freeze_during_qa = self._freeze_during_qa
            qa_frozen = self._qa_frozen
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
        remaining_s = round(target_s - elapsed_s, 1) if target_s is not None else None
        overtime_s = round(max(0.0, elapsed_s - target_s), 1) if target_s is not None else 0.0
        is_overtime = bool(target_s is not None and elapsed_s > target_s)
        wrap_up = bool(
            running
            and not paused
            and not qa_frozen
            and target_s is not None
            and (0.0 <= (target_s - elapsed_s) <= wrap_up_s or is_overtime)
        )
        slide_over_warn = bool(slide_warn_s is not None and cur_slide_total >= slide_warn_s)
        return {
            "enabled": enabled,
            "running": running,
            "paused": paused,
            "freeze_during_qa": freeze_during_qa,
            "qa_frozen": qa_frozen,
            "current_slide": cur_slide,
            "total_slides": total_slides,
            "elapsed_s": round(elapsed_s, 1),
            "remaining_s": remaining_s,
            "overtime_s": overtime_s,
            "is_overtime": is_overtime,
            "wrap_up": wrap_up,
            "wrap_up_seconds": wrap_up_s,
            "slide_warn_seconds": slide_warn_s,
            "slide_over_warn": slide_over_warn,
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
            "segments": segments,
            "timeline_total_s": round(max(timeline_end_s, elapsed_s), 2),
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
