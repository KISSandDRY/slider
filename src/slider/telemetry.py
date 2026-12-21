"""Lightweight live latency, dropped-frame, and transport telemetry tracker."""

from __future__ import annotations

from collections import deque
import threading
from typing import Any

MAX_RTT_SAMPLES = 128


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, round((pct / 100.0) * (len(sorted_vals) - 1))))
    return round(sorted_vals[idx], 1)


class TelemetryTracker:
    """Thread-safe collector for WS/HTTP RTT, transport fallbacks, and queue metrics."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rtt_ms: deque[float] = deque(maxlen=MAX_RTT_SAMPLES)
        self._last_rtt_ms: float | None = None
        self._ws_fallbacks = 0
        self._reconnects = 0
        self._client_dropped_frames = 0
        self._transport_counts: dict[str, int] = {"ws": 0, "sse": 0, "poll": 0}

    def record_rtt(self, rtt_ms: float, *, transport: str = "ws") -> None:
        if rtt_ms < 0 or rtt_ms > 60_000:
            return
        norm_t = transport.strip().lower()
        with self._lock:
            val = round(float(rtt_ms), 1)
            self._rtt_ms.append(val)
            self._last_rtt_ms = val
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
    ) -> None:
        with self._lock:
            if rtt_ms is not None and 0.0 <= rtt_ms <= 60_000.0:
                val = round(float(rtt_ms), 1)
                self._rtt_ms.append(val)
                self._last_rtt_ms = val
            if dropped_frames > 0:
                self._client_dropped_frames += min(10_000, int(dropped_frames))
            if fallback:
                self._ws_fallbacks += 1
            if reconnect:
                self._reconnects += 1
            norm_t = transport.strip().lower()
            if norm_t in self._transport_counts:
                self._transport_counts[norm_t] += 1

    def snapshot(self, *, queue_metrics: dict[str, int] | None = None) -> dict[str, Any]:
        with self._lock:
            samples = sorted(self._rtt_ms)
            last_rtt = self._last_rtt_ms
            avg_rtt = round(sum(samples) / len(samples), 1) if samples else None
            p50_rtt = _percentile(samples, 50) if samples else None
            p95_rtt = _percentile(samples, 95) if samples else None
            fallbacks = self._ws_fallbacks
            reconnects = self._reconnects
            client_dropped = self._client_dropped_frames
            transports = dict(self._transport_counts)

        qm = queue_metrics or {}
        server_dropped = int(qm.get("dropped_frames", 0))
        frames_sent = int(qm.get("frames_sent", 0))
        total_frames = frames_sent + server_dropped
        loss_pct = round((server_dropped / total_frames) * 100.0, 2) if total_frames > 0 else 0.0
        return {
            "rtt_ms": {
                "last": last_rtt,
                "avg": avg_rtt,
                "p50": p50_rtt,
                "p95": p95_rtt,
                "samples": len(samples),
            },
            "frames_sent": frames_sent,
            "dropped_frames": server_dropped + client_dropped,
            "server_dropped_frames": server_dropped,
            "client_dropped_frames": client_dropped,
            "packet_loss_pct": loss_pct,
            "queue_depth": int(qm.get("queue_depth", 0)),
            "max_queue_depth": int(qm.get("max_queue_depth", 0)),
            "ws_connections": int(qm.get("ws_connections", 0)),
            "sse_connections": int(qm.get("sse_connections", 0)),
            "ws_fallbacks": fallbacks,
            "reconnects": reconnects,
            "transports": transports,
        }
