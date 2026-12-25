Monitoring, Debugging & Telemetry Roadmap
=========================================

Current Observability (Built-In)
--------------------------------

* **LAN Telemetry** (``slider.telemetry``): tracks WebSocket RTT samples, dropped preview frames, WS send queue depth, transport fallback (WS → SSE/HTTP), and reconnect counts.
* **Client Intelligence** (``slider.client_info`` & ``slider.mac_oui``): resolves hostname, User-Agent device hint, ARP MAC address, IEEE 3-byte OUI hardware vendor (Apple, Intel, Samsung, Google, etc.), and locally-administered/randomized MAC detection.
* **Structured Moderation Audit Log** (``slider.reports.ModerationAuditLog``): records bans, mutes, kicks, role changes, Q&A moderation, paint wipes, PIN changes, and token rotations with PII-redacted export in Markdown, JSON, and CSV.
* **Diagnostics & Event Trace**: ``slider --doctor --json``, ``slider debug-bundle`` (``0o600`` sanitized archive), and ``--trace-events``.

Recommended Next-Stage Monitoring & Debugging Additions
-------------------------------------------------------

1. **Per-Client Frame & Input Latency Histograms (p50/p95/p99):** Track capture time, PSF2 encode time, WS flush latency, and backend key-injection latency per client so LAN vs. host-capture bottlenecks are immediately distinguishable.
2. **Prometheus / OpenMetrics Loopback Endpoint (Opt-In):** Expose ``/metrics`` on loopback only when ``--metrics`` is enabled for AV-booth dashboards monitoring multi-room conferences.
3. **Structured JSONL Event Ring / Flight Recorder:** Keep an in-memory circular flight recorder of the last 500 state transitions (window switches, deck reloads, slide visual NCC scores, WS disconnects) included automatically in ``debug-bundle`` (with secrets redacted).
4. **Live Capture Pipeline Profiler:** Surface live FPS, dirty-tile hit ratio, average compressed frame KB, and capture backend name directly in the Admin About/Debug tab and Qt Dev Mode tab.
5. **Network Roaming & Flap Detector:** Flag clients whose IP changes repeatedly or whose WebSocket reconnects > 5×/min so presenters immediately spot weak venue Wi-Fi AP handoffs.
