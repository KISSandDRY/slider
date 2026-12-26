# Slider — Agent & Contributor Guidelines

This document describes the architecture, invariants, and coding standards for **Slider** (`slider`). Future agents and contributors should follow these rules when modifying the repository.

## Architecture Overview

```text
main.py                         # Root wrapper adding src/ to sys.path -> slider.cli.main
pyproject.toml                  # Single-source version & PEP 621/735 metadata, Ruff/Mypy/Coverage
CHANGELOG.md                    # Keep a Changelog history synced with v* release tags
CONTRIBUTING.md                 # Developer setup, lint/type/test & release guide
SECURITY.md                     # LAN threat model, token/TLS/Admin defenses & vulnerability policy
.github/workflows/ci.yml        # Cross-platform Linux/Windows CI matrix
.github/workflows/release.yml   # Tag-triggered v* wheel/sdist + standalone exe Release pipeline
scripts/
├── build_exe.py                # Cross-platform PyInstaller builder (Qt6 plugin lock + smoke-test)
├── check_cli_docs.py           # CI check verifying cli_args.py flags stay synced with README.md
├── generate_sbom.py            # Zero-dep CycloneDX 1.5 JSON SBOM generator
└── lint_js.mjs                 # Zero-dep JS syntax, XSS/hygiene & asset-registration linter
src/slider/
├── _priv.py                    # Shared privilege-elevation helpers (root/Admin/Polkit/pkexec/sudo)
├── _security.py                # Constant-time UTF-8 compare, ANSI sanitization, token masking & atomic JSON
├── admin_policy.py             # Admin cookies, brute-force throttles, timed role transfers
├── admin_routes.py             # /api/admin/* HTTP GET/POST route handlers (incl. Q&A, reports, debug-bundle)
├── annotations.py              # Thread-safe per-slide ink strokes & transient visual laser state
├── cli.py                      # Lifecycle server runner, signal handling, clean error boundary & subcommands
├── cli_args.py                 # Argparse CLI option definitions (--doctor, --gui/--no-gui, --ephemeral, etc.)
├── cli_completions.py          # Shell completion script generator (bash, zsh, fish, PowerShell)
├── cli_doctor.py               # --doctor [--json] diagnostics & sanitized debug-bundle ZIP export
├── client_access.py            # Client admission, roaming cookies, RBAC, ban/mute, join policies & trust
├── client_info.py              # Bounded LRU cache for IP -> hostname, MAC, display name & User-Agent
├── config.py                   # ActionConfig/RemoteConfig, built-in modes, schema guard & TOML/JSON loader
├── config_lint.py              # Line-level TOML/JSON config linter and automatic .bak schema migrator
├── ctl.py                      # Background daemon launcher & TLS-pinned loopback CLI control client
├── deck_discovery.py           # OS process / COM / browser / recently-used deck auto-discovery
├── deck_parsers.py             # .pptx/.odp/.pdf parsers, slide content hashes, diff & LRU disk cache
├── desktop_watcher.py          # Zero-idle desktop watcher, adaptive pointer stream & visual slide sync
├── errors.py                   # Clean user-facing error formatting, SchemaVersionError & recovery steps
├── events.py                   # Thread-safe EventBus pub/sub with idle subscriber signaling & trace hook
├── firewall.py                 # Cross-distro Linux, Windows & macOS firewall advisor
├── gui_qt.py                   # Lazy public facade for optional PySide6 (Qt 6) Desktop Cockpit
├── instance_lock.py            # Cross-platform OS exclusive host lock (fcntl/msvcrt) preventing duplicate servers
├── qt_gui/                     # Modular Qt 6 Cockpit (theme/QSS, qtawesome icons, 60fps animations, pyqtgraph charts, bridge, models, pages, VS Code palette, Standby Start/Stop, Auto-Apply, updater, tray)
├── join_security.py            # Join PIN + per-IP backoff, token rotation grace window & 1-use QR invites
├── launch_mode.py              # Smart terminal vs desktop-launcher detection for CLI vs Qt GUI startup
├── local_api.py                # Strict HMAC-SHA256 loopback Local REST automation API (/api/v1/local/*)
├── log_buffer.py               # Rotating disk-spooled (or memory-only ephemeral) paged log buffer
├── mac_oui.py                  # Offline IEEE MAC OUI vendor lookup & randomized-MAC detection
├── mdns.py                     # Built-in dual-stack IPv4/IPv6 + Avahi RFC 6762 mDNS responder w/ conflict rename
├── network.py                  # Default interface/LAN IP detection (/proc/net/route + fallbacks) & QR
├── overlay.py                  # Cross-platform lazy 60 Hz click-through screen overlay controller
├── overlay_linux.py            # Hardened python -I GTK3 + GtkLayerShell/X11 + Cairo screen overlay
├── overlay_win32.py            # Pure-ctypes Win32 layered window + GDI+ screen overlay (64-bit safe)
├── pointer_worker.py           # Background 2D mouse/scroll/drag/optical-pinch coalescing & held-button safety
├── presence.py                 # WS/SSE/HTTP presence hub & per-client bounded WS preview queues
├── presentation.py             # PresentationState HUD, visual NCC slide matching & hot-reload slide diff
├── preview.py                  # Event-driven preview capture, Pillow fast path & PSF2 dirty-tile delta encoder
├── privacy_guard.py            # Host desktop audio mute & Do-Not-Disturb guardrails with restore on exit
├── qa.py                       # Opt-in rate-limited audience Q&A inbox with moderation, tags & duplicate merge
├── qr.py                       # Pure-Python ISO/IEC 18004 QR encoder (Versions 1-9, Unicode/ASCII/SVG)
├── reactions.py                # Decaying audience quick reactions & confidence pulses
├── rehearsal.py                # Opt-in per-slide rehearsal timing, pacing gauge, overtime & safe CSV export
├── reports.py                  # Schema-versioned scoped Q&A/Rehearsal/Moderation exports (MD/JSON/CSV) w/ PII redaction
├── retention.py                # Timed auto-purge worker & zero-trace ephemeral public-PC cleanup
├── server.py                   # ThreadingHTTPServer (HTTP/HTTPS), static/API routing & shutdown hardening
├── session_file.py             # Schema-guarded owner-only session.json persistence & Win32/POSIX PID checks
├── stage_handoff.py            # Co-presenter "Request Control" / "Pass Control" queue & Next Speaker cue
├── state.py                    # Thread-safe ServerState coordinator composing focused collaborators
├── telemetry.py                # Per-client RTT/jitter, encoder/diff histograms, backpressure & rate-limit telemetry
├── tls.py                      # Custom PEM & ephemeral openssl/cryptography self-signed LAN TLS helpers
├── tray.py                     # Optional pystray + Pillow desktop tray coordinator & TTY commands
├── tray_appindicator.py        # Hardened standalone Linux AppIndicator bridge launched with python -I
├── tray_qr.py                  # Tkinter QR popup card, tray icon renderer & clipboard helper
├── trust_store.py              # Schema-guarded atomic XDG/AppData JSON persistence for trusted MACs
├── tui.py                      # Zero-dep cross-platform Interactive Terminal UI controller
├── tui_console.py              # ANSI display-cell helpers, card drawing & raw POSIX/Win32 console I/O
├── tui_logs.py                 # Bidirectional paged log window state for TUI Logs tab
├── tui_source.py               # TuiDataSource protocol & direct ServerState adapter
├── tui_views.py                # Info/QR, Logs, Clients, footer & confirmation dialog renderers
├── updates.py                  # Opt-in HTTPS GitHub Releases version checker & preference helper
├── webhooks.py                 # Non-blocking HMAC-SHA256 outgoing webhook dispatcher & signature helpers
├── window_info.py              # Cross-platform active window title/app/slide inspector
├── ws.py                       # Pure-Python RFC 6455 WebSocket framing codec
├── ws_handler.py               # WebSocket upgrade handshake, Origin check, trace & frame dispatch
├── backends/
│   ├── base.py                 # InputBackend ABC, BackendError, key normalization, run_input_command
│   ├── factory.py              # OS / display-server auto-detection
│   ├── windows.py              # Pure ctypes Win32 SendInput (KEYBDINPUT/INPUT union)
│   ├── macos.py                # Pure ctypes CoreGraphics CGEvent + osascript media keys
│   ├── linux_ydotool.py        # Wayland/universal ydotool + auto-managed ydotoold daemon
│   ├── linux_xdotool.py        # X11 xdotool
│   ├── linux_wtype.py          # Wayland wtype
│   └── mock.py                 # In-memory dry-run backend for testing
└── web/                        # Modular CSS (tokens/style/presenter/admin), SPA routing, fullscreen/dom utils & ES modules + SVG favicon
docs/                           # Sphinx documentation (architecture, config schema v2, CLI, protocol, telemetry)
tests/                          # Domain-organized unittest + performance suite & tests/js/ node --test frontend suite
```

## Core Engineering Rules

1. **Pragmatic dependency policy (`pyproject.toml`):** Prefer the Python 3.11+ standard library and avoid unnecessary runtime dependencies; only add a third-party runtime dependency when there is a clear, well-justified technical need. Declare optional user features under `[project.optional-dependencies]` and developer tooling (`ruff`, `mypy`, `pytest`, `coverage`) under PEP 735 `[dependency-groups]` in `pyproject.toml`, ensuring optional packages degrade gracefully when absent.
2. **DRY & shallow nesting:**
   - Share common command execution, key normalization, and key tables in `backends/base.py` instead of duplicating subprocess error handling across backends.
   - Keep functions single-purpose with early returns. Extract shared helpers rather than duplicating privilege-elevation or HTTP response logic.
3. **Explicit domain errors:** Raise `ConfigError` for invalid user configuration and `BackendError` for input-dispatch or daemon failures. Never swallow backend errors silently or return HTTP 2xx when key injection fails.
4. **Thread safety:** `ServerState` serves concurrent requests under `ThreadingHTTPServer`. Protect `authorized_ip` updates with `_ip_lock` and serialize OS input injection with `_input_lock`.
5. **Cross-platform parity:** Keep canonical key names in `backends/base.py` consistent across Windows (`windows.py`), macOS (`macos.py`), and Linux (`linux_ydotool.py`, `linux_xdotool.py`, `linux_wtype.py`). Verify Win32 `ctypes` `INPUT` struct sizes (`40` bytes on 64-bit, `28` bytes on 32-bit) and bind explicit `.argtypes`/`.restype` on all Win32 `ctypes` handles/functions (`HWND`/`HANDLE`/`HDC`/`HBITMAP`) to prevent 64-bit truncation.
6. **Non-blocking request hot path:** Never run slow synchronous DNS (`gethostbyaddr`) or heavy IPC synchronously inside `do_POST` without caching/TTL. `ClientResolver` enriches hostnames in a background thread and `WindowInspector` caches for `0.5s`.

## Security, Privacy & Firewall Invariants

- **Token security:** Compare URL path tokens with `secrets.compare_digest`, never substring checks (`in`). Never log the secret token or expose it in `/api/config` or `/api/health`.
- **HTTP hardening:** Include `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Content-Security-Policy` headers on served responses. Validate `ActionConfig.id` and `ActionConfig.color`.
- **OpenSnitch / outbound silence:** On Linux, `detect_local_ip()` must inspect `/proc/net/route` + `SIOCGIFADDR` before attempting any UDP `connect()` probe so outbound firewalls (e.g. OpenSnitch) are not triggered at startup.
- **No permanent firewall rules:** `firewall.py` must only create or suggest **temporary, session-scoped** rules (`firewall-cmd --zone=<zone> --add-port=...` without `--permanent`) and must clean them up on exit.
- **No Polkit surprises in `--doctor` or short timeouts:** Read-only diagnostics (`--doctor`, `detect_firewall_advice`) must never invoke Polkit-gated commands like `firewall-cmd --query-port` or `ufw status` (when unprivileged). Interactive privilege elevation (`TemporaryFirewallPort.open`) must only run during live server startup with a generous timeout (`120s` for GUI Polkit) and fall back cleanly to printed CLI commands on failure/cancellation.

## Git Commit Conventions

Follow **Conventional Commits** (`<type>[optional scope]: <description>`) for every commit:

- **Allowed types:** `feat` (new feature), `fix` (bug fix), `refactor` (restructuring without behavior change), `perf` (performance/memory improvement), `docs` (documentation only), `test` (tests only), `ci` (CI/workflows), `chore` (tooling/maintenance).
- **Formatting:** Lowercase imperative mood after `type:` (e.g. `feat: add SSE preview sync`, `fix(firewall): detect active NM zone`), no trailing period, ideally **≤ 72 characters** in the subject line.
- **Hygiene:** Keep commits focused and atomic; run tests, `ruff`, `mypy`, and `--doctor` before committing; never commit tokens, credentials, local screenshots/scratch artifacts outside `docs/`, or unrelated files.
- **History safety:** Never force-push or rewrite already-pushed commits unless explicitly requested.

## Verification

Always run the full test suite and diagnostics check after making changes:

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -O -m unittest discover -s tests
.venv/bin/python main.py --doctor
.venv/bin/python main.py --doctor --json
.venv/bin/ruff check src tests scripts main.py
.venv/bin/ruff format --check src tests scripts main.py
.venv/bin/mypy src scripts
node scripts/lint_js.mjs
node --test tests/js/*.test.mjs
```
