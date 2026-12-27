"""Lightweight live latency, jitter, encoder histogram, backpressure, and rate-limit telemetry."""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
import threading
import time
from typing import Any

MAX_RTT_SAMPLES = 128
MAX_ENCODE_SAMPLES = 256
MAX_TRACKED_CLIENTS = 64
MAX_HISTORY_POINTS = 60
HISTORY_SAMPLE_INTERVAL_S = 1.0
FPS_WINDOW_S = 3.0


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, round((pct / 100.0) * (len(sorted_vals) - 1))))
    return round(sorted_vals[idx], 1)


def _encode_bucket(duration_ms: float) -> str:
    if duration_ms < 5.0:
        return "lt_5ms"
    if duration_ms < 15.0:
        return "5_15ms"
    if duration_ms < 30.0:
        return "15_30ms"
    if duration_ms < 60.0:
        return "30_60ms"
    return "gt_60ms"


@dataclass(slots=True)
class _ClientRttStats:
    last_ms: float
    avg_ms: float
    jitter_ms: float = 0.0
    samples: int = 1
    transport: str = "ws"

    def observe(self, val_ms: float, transport: str) -> None:
        diff = abs(val_ms - self.last_ms)
        self.jitter_ms += (diff - self.jitter_ms) / 16.0
        self.samples += 1
        # Running EWMA average (alpha=0.2) stays responsive to Wi-Fi handoffs without unbounded storage.
        self.avg_ms = (self.avg_ms * 0.8) + (val_ms * 0.2)
        self.last_ms = val_ms
        if transport:
            self.transport = transport


class TelemetryTracker:
    """Thread-safe collector for RTT/jitter, encoder histograms, backpressure, and rate-limit metrics."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rtt_ms: deque[float] = deque(maxlen=MAX_RTT_SAMPLES)
        self._last_rtt_ms: float | None = None
        self._global_jitter_ms: float = 0.0
        self._client_rtt: OrderedDict[str, _ClientRttStats] = OrderedDict()
        self._ws_fallbacks = 0
        self._reconnects = 0
        self._client_dropped_frames = 0
        self._backpressure_events = 0
        self._transport_counts: dict[str, int] = {"ws": 0, "sse": 0, "poll": 0}
        self._encode_ms: deque[float] = deque(maxlen=MAX_ENCODE_SAMPLES)
        self._encode_buckets: dict[str, int] = {
            "lt_5ms": 0,
            "5_15ms": 0,
            "15_30ms": 0,
            "30_60ms": 0,
            "gt_60ms": 0,
        }
        self._encode_keyframes = 0
        self._encode_deltas = 0
        self._encode_skipped = 0
        self._encode_bytes_total = 0
        self._encode_packets_total = 0
        self._encode_frame_times: deque[float] = deque(maxlen=180)
        self._encode_byte_events: deque[tuple[float, int]] = deque(maxlen=180)
        self._history: deque[dict[str, Any]] = deque(maxlen=MAX_HISTORY_POINTS)
        self._last_history_mono: float = 0.0
        self._last_rtt_mono: float = 0.0
        self._last_encode_mono: float = 0.0
        self._dropped_strokes: dict[str, int] = {}
        self._rate_limits: dict[str, int] = {}

    def _observe_rtt_locked(self, val: float, norm_t: str, client_ip: str) -> None:
        if self._last_rtt_ms is not None:
            diff = abs(val - self._last_rtt_ms)
            self._global_jitter_ms += (diff - self._global_jitter_ms) / 16.0
        self._rtt_ms.append(val)
        self._last_rtt_ms = val
        self._last_rtt_mono = time.monotonic()
        if client_ip:
            stats = self._client_rtt.get(client_ip)
            if stats is not None:
                stats.observe(val, norm_t)
                self._client_rtt.move_to_end(client_ip)
            else:
                while len(self._client_rtt) >= MAX_TRACKED_CLIENTS:
                    self._client_rtt.popitem(last=False)
                self._client_rtt[client_ip] = _ClientRttStats(
                    last_ms=val, avg_ms=val, transport=norm_t or "ws"
                )

    def record_rtt(self, rtt_ms: float, *, transport: str = "ws", client_ip: str = "") -> None:
        if rtt_ms < 0 or rtt_ms > 60_000:
            return
        norm_t = transport.strip().lower()
        clean_ip = client_ip.strip()
        with self._lock:
            val = round(float(rtt_ms), 1)
            self._observe_rtt_locked(val, norm_t, clean_ip)
            if norm_t in self._transport_counts:
                self._transport_counts[norm_t] += 1

    def record_client_report(
        self,
        *,
        rtt_ms: float | None = None,
        dropped_frames: int = 0,
        transport: str = "ws",
        fallback: bool = False,
        reconnect: bool = False,
        client_ip: str = "",
    ) -> None:
        norm_t = transport.strip().lower()
        clean_ip = client_ip.strip()
        with self._lock:
            if rtt_ms is not None and 0.0 <= rtt_ms <= 60_000.0:
                val = round(float(rtt_ms), 1)
                self._observe_rtt_locked(val, norm_t, clean_ip)
            if dropped_frames > 0:
                self._client_dropped_frames += min(10_000, int(dropped_frames))
            if fallback:
                self._ws_fallbacks += 1
            if reconnect:
                self._reconnects += 1
            if norm_t in self._transport_counts:
                self._transport_counts[norm_t] += 1

    def record_encode(
        self,
        duration_ms: float,
        *,
        is_keyframe: bool = False,
        skipped: bool = False,
        packet_bytes: int = 0,
    ) -> None:
        """Record remote preview diff/encode latency, bucket, and encoded payload size."""
        if duration_ms < 0 or duration_ms > 60_000:
            return
        val = round(float(duration_ms), 2)
        bucket = _encode_bucket(val)
        with self._lock:
            self._encode_ms.append(val)
            self._encode_buckets[bucket] += 1
            now_mono = time.monotonic()
            self._last_encode_mono = now_mono
            if skipped:
                self._encode_skipped += 1
            elif is_keyframe:
                self._encode_keyframes += 1
                self._encode_frame_times.append(now_mono)
            else:
                self._encode_deltas += 1
                self._encode_frame_times.append(now_mono)
            if packet_bytes > 0:
                self._encode_bytes_total += int(packet_bytes)
                self._encode_packets_total += 1
                self._encode_byte_events.append((now_mono, int(packet_bytes)))
            self._maybe_append_history_locked(now_mono)

    def record_backpressure(self, count: int = 1) -> None:
        if count <= 0:
            return
        with self._lock:
            self._backpressure_events += int(count)

    def record_dropped_stroke(self, reason: str = "limit") -> None:
        key = (reason or "limit").strip().lower()[:24] or "limit"
        with self._lock:
            self._dropped_strokes[key] = self._dropped_strokes.get(key, 0) + 1

    def record_rate_limit(self, kind: str = "generic") -> None:
        key = (kind or "generic").strip().lower()[:24] or "generic"
        with self._lock:
            self._rate_limits[key] = self._rate_limits.get(key, 0) + 1

    def _live_fps_and_kbps_locked(self, now_mono: float) -> tuple[float, float]:
        cutoff = now_mono - FPS_WINDOW_S
        while self._encode_frame_times and self._encode_frame_times[0] < cutoff:
            self._encode_frame_times.popleft()
        while self._encode_byte_events and self._encode_byte_events[0][0] < cutoff:
            self._encode_byte_events.popleft()
        live_fps = round(len(self._encode_frame_times) / FPS_WINDOW_S, 1)
        window_bytes = sum(b for _, b in self._encode_byte_events)
        live_kbps = round((window_bytes / 1024.0) / FPS_WINDOW_S, 1)
        return live_fps, live_kbps

    def _maybe_append_history_locked(
        self,
        now_mono: float,
        *,
        queue_depth: int = 0,
        server_dropped: int = 0,
    ) -> None:
        if self._history and (now_mono - self._last_history_mono) < HISTORY_SAMPLE_INTERVAL_S:
            return
        self._last_history_mono = now_mono
        live_fps, live_kbps = self._live_fps_and_kbps_locked(now_mono)
        rtt_fresh = self._last_rtt_mono > 0.0 and (now_mono - self._last_rtt_mono) <= 15.0
        enc_fresh = self._last_encode_mono > 0.0 and (now_mono - self._last_encode_mono) <= 3.0
        self._history.append(
            {
                "ts": int(time.time() * 1000),
                "fps": live_fps,
                "rtt_ms": self._last_rtt_ms if rtt_fresh else None,
                "jitter_ms": (
                    round(self._global_jitter_ms, 1) if (rtt_fresh and len(self._rtt_ms) >= 2) else 0.0
                ),
                "encode_ms": self._encode_ms[-1] if (enc_fresh and self._encode_ms) else 0.0,
                "kbps": live_kbps,
                "dropped": server_dropped + self._client_dropped_frames,
                "queue_depth": queue_depth,
            }
        )

    def snapshot(
        self,
        *,
        queue_metrics: dict[str, int] | None = None,
        include_client_ips: bool = True,
    ) -> dict[str, Any]:
        qm = queue_metrics or {}
        server_dropped = int(qm.get("dropped_frames", 0))
        frames_sent = int(qm.get("frames_sent", 0))
        q_depth = int(qm.get("queue_depth", 0))
        with self._lock:
            now_mono = time.monotonic()
            self._maybe_append_history_locked(
                now_mono, queue_depth=q_depth, server_dropped=server_dropped
            )
            samples = sorted(self._rtt_ms)
            last_rtt = self._last_rtt_ms
            avg_rtt = round(sum(samples) / len(samples), 1) if samples else None
            p50_rtt = _percentile(samples, 50) if samples else None
            p95_rtt = _percentile(samples, 95) if samples else None
            jitter = round(self._global_jitter_ms, 1) if len(samples) >= 2 else 0.0
            per_client: dict[str, dict[str, Any]] = {}
            for idx, (ip, st) in enumerate(self._client_rtt.items(), start=1):
                key = ip if include_client_ips else f"client-{idx}"
                per_client[key] = {
                    "last_ms": round(st.last_ms, 1),
                    "avg_ms": round(st.avg_ms, 1),
                    "jitter_ms": round(st.jitter_ms, 1),
                    "samples": st.samples,
                    "transport": st.transport,
                }
            fallbacks = self._ws_fallbacks
            reconnects = self._reconnects
            client_dropped = self._client_dropped_frames
            backpressure = self._backpressure_events
            transports = dict(self._transport_counts)

            enc_samples = sorted(self._encode_ms)
            enc_last = self._encode_ms[-1] if self._encode_ms else None
            enc_avg = round(sum(enc_samples) / len(enc_samples), 2) if enc_samples else None
            enc_p50 = _percentile(enc_samples, 50) if enc_samples else None
            enc_p95 = _percentile(enc_samples, 95) if enc_samples else None
            enc_buckets = dict(self._encode_buckets)
            enc_kf = self._encode_keyframes
            enc_delta = self._encode_deltas
            enc_skip = self._encode_skipped
            live_fps, live_kbps = self._live_fps_and_kbps_locked(now_mono)
            avg_kb = (
                round((self._encode_bytes_total / self._encode_packets_total) / 1024.0, 2)
                if self._encode_packets_total > 0
                else 0.0
            )
            dropped_strokes = dict(self._dropped_strokes)
            rate_limits = dict(self._rate_limits)
            history = list(self._history)

        total_frames = frames_sent + server_dropped
        loss_pct = round((server_dropped / total_frames) * 100.0, 2) if total_frames > 0 else 0.0
        return {
            "rtt_ms": {
                "last": last_rtt,
                "avg": avg_rtt,
                "p50": p50_rtt,
                "p95": p95_rtt,
                "jitter": jitter,
                "samples": len(samples),
            },
            "per_client_rtt": per_client,
            "encode_ms": {
                "last": enc_last,
                "avg": enc_avg,
                "p50": enc_p50,
                "p95": enc_p95,
                "fps": live_fps,
                "kbps": live_kbps,
                "samples": len(enc_samples),
                "buckets": enc_buckets,
                "keyframes": enc_kf,
                "deltas": enc_delta,
                "skipped_identical": enc_skip,
                "avg_kb": avg_kb,
            },
            "history": history,
            "frames_sent": frames_sent,
            "dropped_frames": server_dropped + client_dropped,
            "server_dropped_frames": server_dropped,
            "client_dropped_frames": client_dropped,
            "backpressure_events": backpressure + server_dropped,
            "packet_loss_pct": loss_pct,
            "queue_depth": int(qm.get("queue_depth", 0)),
            "max_queue_depth": int(qm.get("max_queue_depth", 0)),
            "ws_connections": int(qm.get("ws_connections", 0)),
            "sse_connections": int(qm.get("sse_connections", 0)),
            "ws_fallbacks": fallbacks,
            "reconnects": reconnects,
            "transports": transports,
            "dropped_strokes": {
                "total": sum(dropped_strokes.values()),
                "by_reason": dropped_strokes,
            },
            "rate_limits": {
                "total": sum(rate_limits.values()),
                "by_kind": rate_limits,
            },
        }
