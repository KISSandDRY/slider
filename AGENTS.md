# Slider — Contributor & Agent Guidelines

Concise architecture map, invariants, and workflow rules for **Slider** (`slider`).

## Repository Layout

| Path | Responsibility |
| --- | --- |
| `main.py`, `pyproject.toml` | Entrypoint wrapper; single-source version, optional extras, Ruff/Mypy/Coverage config |
| `src/slider/server.py`, `admin_routes.py`, `ws_handler.py`, `local_api.py` | Threading HTTP/HTTPS server, REST/Admin routes, RFC 6455 WebSocket handler, strict HMAC-SHA256 loopback automation API |
| `src/slider/state.py`, `client_access.py`, `admin_policy.py`, `join_security.py`, `presence.py` | Thread-safe session coordinator, 4-tier RBAC, Join PIN & token rotation, roaming cookies, WS/SSE presence |
| `src/slider/presentation.py`, `deck_parsers.py`, `deck_discovery.py`, `preview.py`, `desktop_watcher.py` | Deck parsing/hot-reload, visual slide sync, adaptive per-client preview tiers, Pillow/PSF2 dirty-tile streaming |
| `src/slider/annotations.py`, `overlay*.py`, `qa.py`, `reactions.py`, `rehearsal.py`, `reports.py`, `stage_handoff.py` | Click-through screen laser/ink overlays (Linux GTK3/Cairo, Win32 GDI+), Live Q&A, reactions, rehearsal timeline, PII-redacted reports |
| `src/slider/audio_control.py`, `audio_stream.py`, `privacy_guard.py`, `webhooks.py`, `telemetry.py` | Host volume/sink control & audio streaming, audio/DND guardrails, outgoing HMAC webhooks, RTT/encode telemetry |
| `src/slider/cli*.py`, `ctl.py`, `config*.py`, `firewall.py`, `tls.py`, `mdns.py`, `tui*.py` | CLI lifecycle, daemon control, TOML/JSON schema v2, temp firewall helper, Local LAN CA TLS, mDNS, interactive TUI |
| `src/slider/backends/` | Cross-platform input injection (`windows.py`, `macos.py`, `linux_ydotool.py`, `linux_xdotool.py`, `linux_wtype.py`, `mock.py`) + shared base |
| `src/slider/qt_gui/` | Optional PySide6 Qt 6 Desktop Cockpit & native tray (themes, `QPainter` charts, widgets, animations, pages, 7-locale i18n) |
| `src/slider/web/` | Responsive ES-module frontend (Presentation, Remote, Media Deck, Nav Joystick, Slide Paint, Admin Console, 7-locale i18n/RTL) |
| `scripts/`, `docs/`, `tests/` | `build_exe.py`, `check_cli_docs.py`, `generate_sbom.py`, `lint_js.mjs`; Sphinx docs & live screenshots; Python & Node tests |

## Core Engineering Rules

1. **Pragmatic dependencies (`pyproject.toml`):** Prefer Python 3.11+ stdlib; keep optional features under `[project.optional-dependencies]` (`gui`, `tls`, `preview`, `qr`, `full`) and dev/build/docs tools under `[dependency-groups]`. Every optional package must degrade gracefully when absent, and unit tests must guard optional imports cleanly.
2. **DRY & shallow nesting:** Keep functions focused with early returns. Share key tables/command execution in `backends/base.py`, privilege elevation in `_priv.py`, and security helpers in `_security.py`. Respect the Ruff McCabe budget (`C90`, max complexity 18).
3. **Explicit domain errors:** Raise `ConfigError` for invalid user config and `BackendError` for input/daemon failures. Never swallow backend errors or return HTTP 2xx when injection fails.
4. **Thread safety & hot path:** Protect shared state under `ThreadingHTTPServer` (`_ip_lock`, `_input_lock`, dedicated component locks). Never run slow DNS (`gethostbyaddr`) or heavy IPC synchronously inside request handlers without caching or background workers.
5. **Cross-platform parity:** Keep canonical key names in `backends/base.py` aligned across Windows, macOS, and Linux. Always bind explicit `.argtypes`/`.restype` on Win32 `ctypes` functions/handles (`HWND`/`HANDLE`/`HDC`/`HBITMAP`) and verify `INPUT` sizes (`40` bytes on 64-bit, `28` on 32-bit).
6. **Test isolation:** Pass `ephemeral=True` (or isolate config dirs) in GUI/persistence tests so local user preferences under `~/.config/slider/` are never modified.

## Security, Privacy & Firewall Invariants

- **Token & Admin safety:** Compare secrets/tokens with `secrets.compare_digest` (never substring checks). Never log tokens or expose them in `/api/config` or `/api/health`. Enforce host supremacy on local CLI/TUI/Qt/loopback callers and gate `/api/v1/local/*` strictly to loopback + HMAC-SHA256.
- **HTTP hardening:** Preserve `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Content-Security-Policy` headers on responses. Keep `WEB_ASSET_FILES` in `state.py` synced with `src/slider/web/`.
- **Outbound silence:** On Linux, `detect_local_ip()` must inspect `/proc/net/route` + `SIOCGIFADDR` before any UDP `connect()` probe so outbound firewalls (e.g., OpenSnitch) stay silent at startup.
- **Temporary firewall rules only:** `firewall.py` may only create or suggest session-scoped rules (never `--permanent`) and must clean them up on exit. Read-only diagnostics (`--doctor`) must never invoke Polkit-gated commands.

## Git & Release Conventions

- **Conventional Commits:** `<type>[optional scope]: <lowercase imperative subject>` (`feat`, `fix`, `refactor`, `perf`, `docs`, `test`, `ci`, `chore`), ≤ 72 chars, no trailing period.
- **Hygiene:** Keep commits atomic; never force-push already-pushed history; never commit tokens, credentials, build outputs, or stray media files.
- **Releases:** `pyproject.toml` `[project].version` is the single source of truth (`slider.__version__`). Every release tag `vX.Y.Z` requires a matching `## [X.Y.Z]` section in `CHANGELOG.md`.

## Verification

Run the full suite before committing or tagging:

```bash
.venv/bin/ruff check src tests scripts main.py
.venv/bin/ruff format --check src tests scripts main.py
.venv/bin/mypy src scripts
node scripts/lint_js.mjs
node --test tests/js/*.test.mjs
.venv/bin/python scripts/check_cli_docs.py
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
QT_QPA_PLATFORM=offscreen .venv/bin/python -O -m unittest discover -s tests
.venv/bin/python main.py --doctor
.venv/bin/python main.py --doctor --json
```
