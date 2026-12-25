Monitoring, Debugging & Telemetry
=================================

Built-In Observability
----------------------

* **Per-Client LAN RTT & Jitter** (``slider.telemetry.TelemetryTracker``): tracks global RTT percentiles (``p50``, ``p95``, ``avg``, ``last``), RFC 3550-style EWMA jitter, and bounded per-client RTT/jitter histories (automatically anonymized to ``client-N`` for non-admin callers and sanitized debug bundles).
* **Remote Encoder & Diff Histograms**: records per-frame PSF2 diff/encode latency (``p50``, ``p95``, ``avg``, histogram buckets ``<5ms``, ``5-15ms``, ``15-30ms``, ``30-60ms``, ``>60ms``), keyframe vs. delta vs. identical-skip counts, and average compressed packet KB.
* **WS Frame Drop & Backpressure Counters**: tracks per-sender bounded WS queue depth, server-side and client-side dropped preview frames, packet loss percentage, backpressure events, WS-to-SSE fallbacks, and reconnect counts.
* **Dropped-Stroke & Rate-Limit Counters**: tracks rejected paint strokes (e.g., disabled client paint) and rate-limit events (Join PIN lockout, token brute-force throttling).
* **Client Intelligence** (``slider.client_info`` & ``slider.mac_oui``): resolves hostname, User-Agent device hint, ARP MAC address, IEEE 3-byte OUI hardware vendor (Apple, Intel, Samsung, Google, etc.), locally-administered/randomized MAC detection, and explicit MAC unavailability reasons (routed subnet / OS ARP limits).
* **Structured Logs & Moderation Audit Log** (``slider.log_buffer`` & ``slider.reports.ModerationAuditLog``): disk-spooled (or RAM-only ephemeral) paged structured log buffer plus bounded moderation event history exported in Markdown, JSON, and CSV with IP/MAC redaction.
* **Sanitized Diagnostics & Event Trace**: ``slider --doctor --json``, ``slider debug-bundle`` (``0o600`` sanitized ZIP with tokens, PINs, invites, and client IPs redacted), Qt GUI **Copy Debug**, Admin **About** tab, and ``--trace-events``.

Future Optional Extensions
--------------------------

1. **Prometheus / OpenMetrics Loopback Endpoint (Opt-In):** Expose ``/metrics`` on loopback only when ``--metrics`` is enabled for AV-booth dashboards monitoring multi-room conferences.
2. **Network Roaming & Flap Detector:** Surface an explicit badge when a client reconnects repeatedly (> 5×/min) across weak venue Wi-Fi AP handoffs.
