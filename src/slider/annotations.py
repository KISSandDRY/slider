"""Thread-safe per-slide annotation strokes and live visual laser pointer state."""

from __future__ import annotations

from collections.abc import Sequence
import math
import re
import threading
import time
from typing import Any
import uuid

MAX_STROKES_PER_SLIDE = 200
MAX_POINTS_PER_STROKE = 1000
MAX_SLIDES_STORED = 80
MAX_TOTAL_POINTS = 50_000
MAX_BATCH_POINTS = 128
LASER_IDLE_TIMEOUT_S = 1.5
ACTIVE_DRAWER_TTL_S = 1.8
MAX_LASER_TRAIL_POINTS = 16
MAX_LASER_TRAIL_MS = 900
DEFAULT_LASER_TRAIL_MS = 350
DEFAULT_LASER_SIZE = 1.0
MAX_ACTIVE_LASERS = 8
VALID_TOOLS = frozenset({"pen", "highlighter"})
DEFAULT_PEN_COLOR = "#ef4444"
DEFAULT_HIGHLIGHTER_COLOR = "#facc15"
DEFAULT_LASER_COLOR = "#ef4444"
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
VALID_STROKE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")


def clamp_coord(value: Any) -> float:
    """Validate and clamp a normalized canvas coordinate into ``[0.0, 1.0]``."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"Coordinate must be numeric, got {value!r}")
    val = float(value)
    if not math.isfinite(val):
        raise ValueError("Coordinate must be finite")
    return min(1.0, max(0.0, round(val, 5)))


def normalize_color(raw: Any, default: str = DEFAULT_PEN_COLOR) -> str:
    """Return a validated ``#rrggbb`` color string or *default*."""
    if isinstance(raw, str):
        candidate = raw.strip()
        if HEX_COLOR_RE.fullmatch(candidate):
            return candidate.lower()
    return default


def normalize_width(raw: Any, tool: str) -> float:
    """Validate and clamp normalized stroke width relative to canvas height."""
    default = 0.028 if tool == "highlighter" else 0.005
    min_w = 0.008 if tool == "highlighter" else 0.0015
    max_w = 0.065 if tool == "highlighter" else 0.025
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return default
    val = float(raw)
    if not math.isfinite(val):
        return default
    return min(max_w, max(min_w, round(val, 5)))


def sanitize_points(raw_points: Any, *, limit: int = MAX_BATCH_POINTS) -> list[list[float]]:
    """Parse and clamp ``[x, y]`` or ``[x, y, pressure]`` normalized points."""
    if not isinstance(raw_points, list | tuple):
        return []
    out: list[list[float]] = []
    for item in raw_points[:limit]:
        if not isinstance(item, list | tuple) or len(item) < 2:
            continue
        try:
            x = clamp_coord(item[0])
            y = clamp_coord(item[1])
        except ValueError:
            continue
        if (
            len(item) >= 3
            and not isinstance(item[2], bool)
            and isinstance(item[2], int | float)
            and math.isfinite(float(item[2]))
        ):
            p = round(min(2.0, max(0.15, float(item[2]))), 3)
            out.append([x, y, p])
        else:
            out.append([x, y])
    return out


def make_slide_key(deck_id: int, slide_number: int) -> str:
    """Build a stable per-slide annotation storage key."""
    safe_deck = max(0, int(deck_id))
    safe_slide = max(1, int(slide_number))
    return f"{safe_deck}:{safe_slide}"


class AnnotationState:
    """Thread-safe store for per-slide ink strokes and the transient visual laser dot."""

    def __init__(self, *, clock: Any = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._active_slide_key = "0:1"
        self._slides: dict[str, list[dict[str, Any]]] = {}
        self._laser: dict[str, Any] = {
            "active": False,
            "x": 0.5,
            "y": 0.5,
            "color": DEFAULT_LASER_COLOR,
            "size": DEFAULT_LASER_SIZE,
            "trail_ms": DEFAULT_LASER_TRAIL_MS,
            "trail": [],
            "updated_at": 0.0,
        }
        self._lasers_by_client: dict[str, dict[str, Any]] = {}
        self._active_drawer: dict[str, Any] = {
            "client_id": "",
            "client_name": "",
            "updated_at": 0.0,
        }
        self._active_drawers: dict[str, dict[str, Any]] = {}
        self._version = 0
        self._strokes_version = 0
        self._total_points = 0

    @property
    def active_slide_key(self) -> str:
        with self._lock:
            return self._active_slide_key

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    @property
    def strokes_version(self) -> int:
        with self._lock:
            return self._strokes_version

    def _resolve_slide_key(self, slide_key: str | None) -> str:
        if isinstance(slide_key, str) and slide_key.strip():
            return slide_key.strip()[:64]
        return self._active_slide_key

    def _drop_slide_locked(self, key: str) -> bool:
        removed = self._slides.pop(key, None)
        if not removed:
            return False
        dropped_pts = sum(len(s["points"]) for s in removed)
        self._total_points = max(0, self._total_points - dropped_pts)
        return True

    def _evict_oldest_slide_if_needed(self) -> None:
        while len(self._slides) >= MAX_SLIDES_STORED:
            oldest = next(iter(self._slides))
            if oldest == self._active_slide_key and len(self._slides) > 1:
                it = iter(self._slides)
                next(it)
                oldest = next(it)
            self._drop_slide_locked(oldest)

    def _enforce_point_budget_locked(self, needed: int, protect_key: str) -> None:
        while self._total_points + needed > MAX_TOTAL_POINTS and self._slides:
            victim = next((k for k in self._slides if k != protect_key), None)
            if victim is not None:
                self._drop_slide_locked(victim)
                continue
            cur_strokes = self._slides.get(protect_key)
            if not cur_strokes:
                break
            removed_stroke = cur_strokes.pop(0)
            self._total_points = max(0, self._total_points - len(removed_stroke["points"]))
            if not cur_strokes:
                self._slides.pop(protect_key, None)

    @staticmethod
    def _normalize_laser_size(raw: Any) -> float:
        if isinstance(raw, str):
            preset = {"small": 0.7, "medium": 1.0, "large": 1.5}.get(raw.strip().lower())
            if preset is not None:
                return preset
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            return DEFAULT_LASER_SIZE
        val = float(raw)
        if not math.isfinite(val):
            return DEFAULT_LASER_SIZE
        return min(2.2, max(0.5, round(val, 2)))

    @staticmethod
    def _normalize_trail_ms(raw: Any) -> int:
        if isinstance(raw, bool):
            return DEFAULT_LASER_TRAIL_MS if raw else 0
        if not isinstance(raw, int | float):
            return DEFAULT_LASER_TRAIL_MS
        val = float(raw)
        if not math.isfinite(val):
            return DEFAULT_LASER_TRAIL_MS
        return max(0, min(MAX_LASER_TRAIL_MS, round(val)))

    @staticmethod
    def _serialize_laser_entry(entry: dict[str, Any], now: float) -> dict[str, Any]:
        active = bool(entry["active"])
        if active and (now - float(entry["updated_at"])) > LASER_IDLE_TIMEOUT_S:
            entry["active"] = False
            active = False
        return {
            "active": active,
            "x": float(entry["x"]),
            "y": float(entry["y"]),
            "color": str(entry["color"]),
            "size": float(entry.get("size", DEFAULT_LASER_SIZE)),
            "client_id": str(entry.get("client_id", "")),
        }

    def _laser_public_locked(self) -> dict[str, Any]:
        now = float(self._clock())
        return self._serialize_laser_entry(self._laser, now)

    def _all_lasers_public_locked(self) -> list[dict[str, Any]]:
        now = float(self._clock())
        out: list[dict[str, Any]] = []
        stale: list[str] = []
        for cid, entry in self._lasers_by_client.items():
            ser = self._serialize_laser_entry(entry, now)
            if ser["active"]:
                out.append(ser)
            else:
                stale.append(cid)
        for cid in stale:
            self._lasers_by_client.pop(cid, None)
        return out

    def set_active_slide(self, slide_key: str) -> bool:
        """Switch active slide key (per-slide ink persists per key). Returns True on change."""
        normalized = slide_key.strip()[:64] if slide_key and slide_key.strip() else "0:1"
        with self._lock:
            if normalized == self._active_slide_key:
                return False
            self._active_slide_key = normalized
            self._version += 1
            self._strokes_version += 1
            return True

    def begin_stroke(
        self,
        *,
        slide_key: str | None = None,
        stroke_id: str | None = None,
        tool: str = "pen",
        color: str | None = None,
        width: float | None = None,
        points: Sequence[Sequence[float]] = (),
        client_id: str = "",
        client_name: str = "",
    ) -> dict[str, Any]:
        """Start a new pen or highlighter stroke on *slide_key* (default: active slide)."""
        clean_tool = tool if tool in VALID_TOOLS else "pen"
        default_col = DEFAULT_HIGHLIGHTER_COLOR if clean_tool == "highlighter" else DEFAULT_PEN_COLOR
        clean_color = normalize_color(color, default=default_col)
        clean_width = normalize_width(width, clean_tool)
        clean_points = sanitize_points(points, limit=MAX_POINTS_PER_STROKE)
        clean_cid = client_id.strip()[:64] if isinstance(client_id, str) else ""
        clean_cname = client_name.strip()[:20] if isinstance(client_name, str) else ""
        if isinstance(stroke_id, str) and VALID_STROKE_ID_RE.fullmatch(stroke_id):
            sid = stroke_id
        else:
            sid = uuid.uuid4().hex[:12]

        with self._lock:
            key = self._resolve_slide_key(slide_key)
            if key not in self._slides:
                self._evict_oldest_slide_if_needed()
                self._slides[key] = []
            strokes = self._slides[key]
            # Replace existing stroke if same id is re-sent.
            kept: list[dict[str, Any]] = []
            for s in strokes:
                if s["id"] == sid:
                    self._total_points = max(0, self._total_points - len(s["points"]))
                else:
                    kept.append(s)
            strokes[:] = kept
            if len(strokes) >= MAX_STROKES_PER_SLIDE:
                evicted = strokes.pop(0)
                self._total_points = max(0, self._total_points - len(evicted["points"]))
            self._enforce_point_budget_locked(len(clean_points), key)
            strokes = self._slides.setdefault(key, [])
            stroke: dict[str, Any] = {
                "id": sid,
                "tool": clean_tool,
                "color": clean_color,
                "width": clean_width,
                "points": clean_points,
                "client_id": clean_cid,
                "client_name": clean_cname,
            }
            strokes.append(stroke)
            self._total_points += len(clean_points)
            if clean_cid or clean_cname:
                now = float(self._clock())
                drawer_name = clean_cname or clean_cid
                self._active_drawer = {
                    "client_id": clean_cid,
                    "client_name": drawer_name,
                    "updated_at": now,
                }
                if clean_points:
                    tip = clean_points[-1]
                    dkey = clean_cid or drawer_name
                    self._active_drawers[dkey] = {
                        "client_id": clean_cid,
                        "client_name": drawer_name,
                        "color": clean_color,
                        "x": float(tip[0]),
                        "y": float(tip[1]),
                        "updated_at": now,
                    }
            self._version += 1
            self._strokes_version += 1
            return {
                "id": sid,
                "tool": clean_tool,
                "color": clean_color,
                "width": clean_width,
                "points": [pt[:] for pt in clean_points],
                "client_id": clean_cid,
                "client_name": clean_cname,
            }

    def append_points(
        self,
        *,
        stroke_id: str,
        points: Sequence[Sequence[float]],
        slide_key: str | None = None,
    ) -> bool:
        """Append normalized points to an existing stroke up to ``MAX_POINTS_PER_STROKE``."""
        clean_points = sanitize_points(points, limit=MAX_BATCH_POINTS)
        if not clean_points or not stroke_id:
            return False
        with self._lock:
            key = self._resolve_slide_key(slide_key)
            strokes = self._slides.get(key)
            if not strokes:
                return False
            for stroke in reversed(strokes):
                if stroke["id"] == stroke_id:
                    pts: list[list[float]] = stroke["points"]
                    room = MAX_POINTS_PER_STROKE - len(pts)
                    if room <= 0:
                        return False
                    to_add = clean_points[:room]
                    self._enforce_point_budget_locked(len(to_add), key)
                    pts.extend(to_add)
                    self._total_points += len(to_add)
                    if stroke.get("client_id") or stroke.get("client_name"):
                        now = float(self._clock())
                        dcid = str(stroke.get("client_id") or "")
                        dname = str(stroke.get("client_name") or dcid)
                        self._active_drawer = {
                            "client_id": dcid,
                            "client_name": dname,
                            "updated_at": now,
                        }
                        if to_add:
                            tip = to_add[-1]
                            dkey = dcid or dname
                            self._active_drawers[dkey] = {
                                "client_id": dcid,
                                "client_name": dname,
                                "color": str(stroke.get("color") or DEFAULT_PEN_COLOR),
                                "x": float(tip[0]),
                                "y": float(tip[1]),
                                "updated_at": now,
                            }
                    self._version += 1
                    self._strokes_version += 1
                    return True
            return False

    def undo(self, slide_key: str | None = None, *, client_id: str | None = None) -> bool:
        """Remove the most recent stroke (optionally scoped to *client_id*) on *slide_key*."""
        with self._lock:
            key = self._resolve_slide_key(slide_key)
            strokes = self._slides.get(key)
            if not strokes:
                return False
            if client_id is None:
                removed = strokes.pop()
            else:
                idx = -1
                for i in range(len(strokes) - 1, -1, -1):
                    if strokes[i].get("client_id") == client_id:
                        idx = i
                        break
                if idx < 0:
                    return False
                removed = strokes.pop(idx)
            self._total_points = max(0, self._total_points - len(removed["points"]))
            if not strokes:
                self._slides.pop(key, None)
            self._version += 1
            self._strokes_version += 1
            return True

    def delete_stroke(self, stroke_id: str, slide_key: str | None = None) -> bool:
        """Delete a specific stroke by ID from *slide_key* (or any slide if omitted)."""
        sid = stroke_id.strip()
        if not sid:
            return False
        with self._lock:
            keys_to_check = (
                [self._resolve_slide_key(slide_key)]
                if isinstance(slide_key, str) and slide_key.strip()
                else list(self._slides.keys())
            )
            for key in keys_to_check:
                strokes = self._slides.get(key)
                if not strokes:
                    continue
                for idx, stroke in enumerate(strokes):
                    if stroke.get("id") == sid:
                        removed = strokes.pop(idx)
                        self._total_points = max(0, self._total_points - len(removed["points"]))
                        if not strokes:
                            self._slides.pop(key, None)
                        self._version += 1
                        self._strokes_version += 1
                        return True
            return False

    @staticmethod
    def _point_hits_eraser(
        px: float,
        py: float,
        eraser_pts: list[list[float]],
        r_sq: float,
    ) -> bool:
        if len(eraser_pts) == 1:
            dx = px - eraser_pts[0][0]
            dy = py - eraser_pts[0][1]
            return (dx * dx + dy * dy) <= r_sq
        for i in range(len(eraser_pts) - 1):
            ax, ay = eraser_pts[i][0], eraser_pts[i][1]
            bx, by = eraser_pts[i + 1][0], eraser_pts[i + 1][1]
            abx = bx - ax
            aby = by - ay
            ab_len_sq = abx * abx + aby * aby
            if ab_len_sq <= 1e-12:
                dx = px - ax
                dy = py - ay
            else:
                t = max(0.0, min(1.0, ((px - ax) * abx + (py - ay) * aby) / ab_len_sq))
                dx = px - (ax + t * abx)
                dy = py - (ay + t * aby)
            if (dx * dx + dy * dy) <= r_sq:
                return True
        return False

    def erase_at(
        self,
        points: Sequence[Sequence[float]],
        *,
        radius: float = 0.032,
        slide_key: str | None = None,
        client_id: str | None = None,
    ) -> tuple[bool, int]:
        """Partially erase/split strokes intersecting the eraser polyline *points* within *radius*.

        When *client_id* is provided (non-admin caller), only strokes authored by that client
        are eligible to be erased. Returns ``(changed, affected_strokes)``.
        """
        eraser_pts = sanitize_points(points, limit=MAX_BATCH_POINTS)
        if not eraser_pts:
            return False, 0
        try:
            rad = float(radius)
        except (TypeError, ValueError):
            rad = 0.032
        if not math.isfinite(rad):
            rad = 0.032
        rad = min(0.08, max(0.008, rad))

        with self._lock:
            key = self._resolve_slide_key(slide_key)
            strokes = self._slides.get(key)
            if not strokes:
                return False, 0
            next_strokes: list[dict[str, Any]] = []
            affected = 0
            old_total = 0
            new_total = 0
            for stroke in strokes:
                pts: list[list[float]] = stroke["points"]
                old_total += len(pts)
                if client_id is not None and stroke.get("client_id") != client_id:
                    next_strokes.append(stroke)
                    new_total += len(pts)
                    continue
                eff_r = rad + float(stroke.get("width") or 0.005) * 0.5
                r_sq = eff_r * eff_r
                runs: list[list[list[float]]] = []
                cur_run: list[list[float]] = []
                any_hit = False
                for pt in pts:
                    if self._point_hits_eraser(float(pt[0]), float(pt[1]), eraser_pts, r_sq):
                        any_hit = True
                        if cur_run:
                            runs.append(cur_run)
                            cur_run = []
                    else:
                        cur_run.append(pt)
                if cur_run:
                    runs.append(cur_run)
                if not any_hit:
                    next_strokes.append(stroke)
                    new_total += len(pts)
                    continue
                affected += 1
                # Filter single-point scraps only when a multi-point stroke was eroded away
                surviving = [r for r in runs if len(r) >= 2 or len(pts) == 1]
                for idx_r, seg_pts in enumerate(surviving):
                    if len(next_strokes) >= MAX_STROKES_PER_SLIDE:
                        break
                    child = dict(stroke)
                    child["id"] = (
                        stroke["id"] if idx_r == 0 and len(surviving) == 1 else uuid.uuid4().hex[:12]
                    )
                    child["points"] = seg_pts
                    next_strokes.append(child)
                    new_total += len(seg_pts)

            if affected == 0:
                return False, 0
            self._total_points = max(0, self._total_points - old_total + new_total)
            if next_strokes:
                self._slides[key] = next_strokes
            else:
                self._slides.pop(key, None)
            self._version += 1
            self._strokes_version += 1
            return True, affected

    def clear_client(self, client_id: str, *, slide_key: str | None = None) -> int:
        """Wipe strokes authored by *client_id* (all slides, or scoped to *slide_key*)."""
        cid = client_id.strip()
        if not cid:
            return 0
        removed_count = 0
        with self._lock:
            target_keys = (
                [self._resolve_slide_key(slide_key)]
                if slide_key is not None
                else list(self._slides.keys())
            )
            empty_keys: list[str] = []
            for key in target_keys:
                strokes = self._slides.get(key)
                if not strokes:
                    continue
                kept: list[dict[str, Any]] = []
                for s in strokes:
                    if s.get("client_id") == cid:
                        removed_count += 1
                        self._total_points = max(0, self._total_points - len(s["points"]))
                    else:
                        kept.append(s)
                if kept:
                    strokes[:] = kept
                else:
                    empty_keys.append(key)
            for key in empty_keys:
                self._slides.pop(key, None)
            if slide_key is None or self._resolve_slide_key(slide_key) == self._active_slide_key:
                self._active_drawers.pop(cid, None)
            if removed_count > 0:
                self._version += 1
                self._strokes_version += 1
        return removed_count

    def stroke_counts_by_client(self) -> dict[str, int]:
        """Return total ink stroke count per ``client_id`` across all slides."""
        counts: dict[str, int] = {}
        with self._lock:
            for strokes in self._slides.values():
                for s in strokes:
                    cid = str(s.get("client_id") or "")
                    if cid:
                        counts[cid] = counts.get(cid, 0) + 1
        return counts

    def prune_invalid_slides(self, deck_prefix: str, max_slides: int) -> int:
        """Keep only strokes belonging to slides ``1..max_slides`` under *deck_prefix*."""
        prefix = f"{deck_prefix}:"
        removed = 0
        with self._lock:
            for key in list(self._slides):
                if not key.startswith(prefix):
                    continue
                tail = key[len(prefix) :]
                if (
                    not tail.isdigit() or not (1 <= int(tail) <= max_slides)
                ) and self._drop_slide_locked(key):
                    removed += 1
            if removed:
                self._version += 1
                self._strokes_version += 1
        return removed

    def migrate_deck_strokes(self, old_deck_id: int, new_deck_id: int, max_slides: int) -> int:
        """Preserve valid-slide strokes across same-file deck hot-reloads and drop out-of-range ones."""
        if old_deck_id <= 0 or new_deck_id <= 0 or old_deck_id == new_deck_id:
            return self.prune_invalid_slides(str(max(0, new_deck_id)), max_slides)
        old_prefix = f"{old_deck_id}:"
        migrated = 0
        with self._lock:
            for key in list(self._slides):
                if not key.startswith(old_prefix):
                    continue
                tail = key[len(old_prefix) :]
                strokes = self._slides.pop(key, [])
                if tail.isdigit() and 1 <= int(tail) <= max_slides:
                    new_key = f"{new_deck_id}:{int(tail)}"
                    self._slides[new_key] = strokes
                    migrated += len(strokes)
                else:
                    dropped_pts = sum(len(s["points"]) for s in strokes)
                    self._total_points = max(0, self._total_points - dropped_pts)
            if self._active_slide_key.startswith(old_prefix):
                tail = self._active_slide_key[len(old_prefix) :]
                if tail.isdigit():
                    clamped = max(1, min(int(tail), max(1, max_slides)))
                    self._active_slide_key = f"{new_deck_id}:{clamped}"
            self._version += 1
            self._strokes_version += 1
        return migrated

    def strokes_for_slide(
        self, slide_num: int, *, preferred_deck_id: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        """Return strokes for *slide_num*, preferring *preferred_deck_id* with deck-switch fallback."""
        target = max(1, int(slide_num))
        preferred_key = make_slide_key(preferred_deck_id, target)
        suffix = f":{target}"
        with self._lock:
            annotated_total = len(self._slides)
            items = self._slides.get(preferred_key)
            if not items:
                # Fallback if deck was closed/opened/reloaded (e.g. "1:7" vs "0:7")
                for key in reversed(list(self._slides.keys())):
                    if key.endswith(suffix) and self._slides[key]:
                        items = self._slides[key]
                        break
            if not items:
                return [], annotated_total
            return (
                [
                    {
                        "id": s["id"],
                        "tool": s["tool"],
                        "color": s["color"],
                        "width": s["width"],
                        "points": [pt[:] for pt in s["points"]],
                        "client_id": s.get("client_id", ""),
                        "client_name": s.get("client_name", ""),
                    }
                    for s in items
                ],
                annotated_total,
            )

    def clear_slide(self, slide_key: str | None = None) -> bool:
        """Clear all strokes on *slide_key* while preserving other slides' ink."""
        with self._lock:
            key = self._resolve_slide_key(slide_key)
            existed = self._drop_slide_locked(key)
            if existed:
                self._version += 1
                self._strokes_version += 1
            return existed

    def clear_all(self) -> bool:
        """Clear all strokes across all slides and hide any active laser dot."""
        with self._lock:
            had_anything = (
                bool(self._slides) or bool(self._laser["active"]) or bool(self._lasers_by_client)
            )
            self._slides.clear()
            self._total_points = 0
            self._laser["active"] = False
            self._laser["trail"] = []
            self._lasers_by_client.clear()
            self._active_drawers.clear()
            if had_anything:
                self._version += 1
                self._strokes_version += 1
            return had_anything

    def set_laser(
        self,
        *,
        active: bool,
        x: float | None = None,
        y: float | None = None,
        color: str | None = None,
        size: float | str | None = None,
        trail_ms: int | float | bool | None = None,
        client_id: str = "",
    ) -> dict[str, Any]:
        """Update live visual laser pointer coordinates, per-user styling, and fade trail."""
        now = float(self._clock())
        cid = client_id.strip()[:64] if isinstance(client_id, str) else ""
        with self._lock:
            entry = self._laser
            if cid:
                if (
                    cid not in self._lasers_by_client
                    and len(self._lasers_by_client) >= MAX_ACTIVE_LASERS
                ):
                    oldest = min(
                        self._lasers_by_client,
                        key=lambda k: float(self._lasers_by_client[k].get("updated_at", 0.0)),
                    )
                    self._lasers_by_client.pop(oldest, None)
                entry = self._lasers_by_client.setdefault(
                    cid,
                    {
                        "active": False,
                        "x": 0.5,
                        "y": 0.5,
                        "color": DEFAULT_LASER_COLOR,
                        "size": DEFAULT_LASER_SIZE,
                        "trail_ms": DEFAULT_LASER_TRAIL_MS,
                        "trail": [],
                        "updated_at": 0.0,
                        "client_id": cid,
                    },
                )
            for target in (entry, self._laser) if entry is not self._laser else (self._laser,):
                target["active"] = bool(active)
                if x is not None:
                    target["x"] = clamp_coord(x)
                if y is not None:
                    target["y"] = clamp_coord(y)
                if color is not None:
                    target["color"] = normalize_color(color, default=DEFAULT_LASER_COLOR)
                if size is not None:
                    target["size"] = self._normalize_laser_size(size)
                target["updated_at"] = now if active else 0.0
                target["trail"] = []
            if cid and not active:
                self._lasers_by_client.pop(cid, None)
            self._version += 1
            return self._serialize_laser_entry(entry, now)

    def has_active_content(self) -> bool:
        """Return True if the active slide has strokes or the laser pointer is live."""
        with self._lock:
            laser = self._laser_public_locked()
            return bool(laser["active"] or self._slides.get(self._active_slide_key))

    def active_drawers_snapshot(self) -> list[dict[str, Any]]:
        """Return currently active drawer pills without copying slide strokes."""
        with self._lock:
            now = float(self._clock())
            active_drawers: list[dict[str, Any]] = []
            stale_drawers: list[str] = []
            for dkey, dinfo in self._active_drawers.items():
                if (now - float(dinfo.get("updated_at", 0.0))) <= ACTIVE_DRAWER_TTL_S:
                    active_drawers.append(
                        {
                            "client_id": str(dinfo.get("client_id", "")),
                            "client_name": str(dinfo.get("client_name", "")),
                            "color": str(dinfo.get("color", DEFAULT_PEN_COLOR)),
                            "x": float(dinfo.get("x", 0.5)),
                            "y": float(dinfo.get("y", 0.5)),
                        }
                    )
                else:
                    stale_drawers.append(dkey)
            for dkey in stale_drawers:
                self._active_drawers.pop(dkey, None)
            return active_drawers

    def snapshot(self, slide_key: str | None = None) -> dict[str, Any]:
        """Return a thread-safe serializable snapshot for the requested or active slide."""
        with self._lock:
            key = self._resolve_slide_key(slide_key)
            raw_strokes = self._slides.get(key, ())
            strokes = [
                {
                    "id": s["id"],
                    "tool": s["tool"],
                    "color": s["color"],
                    "width": s["width"],
                    "points": [pt[:] for pt in s["points"]],
                    "client_id": s.get("client_id", ""),
                    "client_name": s.get("client_name", ""),
                }
                for s in raw_strokes
            ]
            now = float(self._clock())
            drawer = self._active_drawer
            active_drawer: dict[str, str] | None = None
            if (
                drawer.get("client_name")
                and (now - float(drawer.get("updated_at", 0.0))) <= ACTIVE_DRAWER_TTL_S
            ):
                active_drawer = {
                    "client_id": str(drawer.get("client_id", "")),
                    "client_name": str(drawer.get("client_name", "")),
                }
            active_drawers: list[dict[str, Any]] = []
            stale_drawers: list[str] = []
            for dkey, dinfo in self._active_drawers.items():
                if (now - float(dinfo.get("updated_at", 0.0))) <= ACTIVE_DRAWER_TTL_S:
                    active_drawers.append(
                        {
                            "client_id": str(dinfo.get("client_id", "")),
                            "client_name": str(dinfo.get("client_name", "")),
                            "color": str(dinfo.get("color", DEFAULT_PEN_COLOR)),
                            "x": float(dinfo.get("x", 0.5)),
                            "y": float(dinfo.get("y", 0.5)),
                        }
                    )
                else:
                    stale_drawers.append(dkey)
            for dkey in stale_drawers:
                self._active_drawers.pop(dkey, None)
            return {
                "slide_key": key,
                "active_slide_key": self._active_slide_key,
                "version": self._version,
                "strokes_version": self._strokes_version,
                "strokes": strokes,
                "laser": self._laser_public_locked(),
                "lasers": self._all_lasers_public_locked(),
                "active_drawer": active_drawer,
                "active_drawers": active_drawers,
                "annotated_slides": len(self._slides),
                "max_points_per_stroke": MAX_POINTS_PER_STROKE,
            }
