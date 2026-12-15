# Phone Slider — Agent & Contributor Guidelines

This document describes the architecture, invariants, and coding standards for **Phone Slider** (`phone-slider`). Future agents and contributors should follow these rules when modifying the repository.

## Architecture Overview

```text
main.py                         # Root wrapper adding src/ to sys.path -> phone_slider.cli.main
pyproject.toml                  # PEP 621/735 package & dependency metadata, GPL-3.0-or-later, zero runtime deps
src/phone_slider/
├── _priv.py                    # Shared privilege-elevation helpers (root/Admin/Polkit/pkexec/sudo)
├── cli.py                      # Argparse CLI, logging setup, --doctor diagnostics, lifecycle
├── client_info.py              # Non-blocking IP -> hostname, MAC & User-Agent cache
├── config.py                   # ActionConfig/RemoteConfig, built-in profiles, TOML/JSON loader
├── firewall.py                 # Cross-distro Linux, Windows & macOS firewall advisor
├── hotspot.py                  # Temporary Wi-Fi hotspot w/ internet passthrough & capability checks
├── network.py                  # Default interface/LAN IP detection (/proc/net/route + fallbacks) & QR
├── presentation.py             # .pptx/.odp/.pdf deck parser, auto-discovery, thumbnails & jump state
├── preview.py                  # Cross-platform live active-window slide preview capture & cache
├── qr.py                       # Pure-Python ISO/IEC 18004 QR encoder (Versions 1-9, Unicode/ASCII)
├── server.py                   # ThreadingHTTPServer, constant-time auth, IP lock, API & web assets
├── window_info.py              # Active window title/app/slide inspector (Linux/Windows/macOS)
├── backends/
│   ├── base.py                 # InputBackend ABC, BackendError, key normalization, run_input_command
│   ├── factory.py              # OS / display-server auto-detection
│   ├── windows.py              # Pure ctypes Win32 SendInput (KEYBDINPUT/INPUT union)
│   ├── macos.py                # Pure ctypes CoreGraphics CGEvent + osascript media keys
│   ├── linux_ydotool.py        # Wayland/universal ydotool + auto-managed ydotoold daemon
│   ├── linux_xdotool.py        # X11 xdotool
│   ├── linux_wtype.py          # Wayland wtype
│   └── mock.py                 # In-memory dry-run backend for testing
└── web/                        # Static HTML/CSS/JS loaded via importlib.resources
tests/                          # Standard-library unittest suite (zero external test deps required)
```

## Core Engineering Rules

1. **Zero mandatory runtime dependencies (`pyproject.toml`):** Core functionality (HTTP server, Win32 `SendInput`, built-in QR code generation, TOML/JSON config, Linux route/IP discovery, unit tests) must run using only the Python 3.11+ standard library (`dependencies = []` in `pyproject.toml`). Declare optional user features under `[project.optional-dependencies]` and developer tooling under PEP 735 `[dependency-groups]` in `pyproject.toml` (avoid legacy `requirements.txt` duplication), ensuring optional packages degrade gracefully when absent.
2. **DRY & shallow nesting:**
   - Share common command execution, key normalization, and key tables in `backends/base.py` instead of duplicating subprocess error handling across backends.
   - Keep functions single-purpose with early returns. Extract shared helpers rather than duplicating privilege-elevation or HTTP response logic.
3. **Explicit domain errors:** Raise `ConfigError` for invalid user configuration and `BackendError` for input-dispatch or daemon failures. Never swallow backend errors silently or return HTTP 2xx when key injection fails.
4. **Thread safety:** `ServerState` serves concurrent requests under `ThreadingHTTPServer`. Protect `authorized_ip` updates with `_ip_lock` and serialize OS input injection with `_input_lock`.
5. **Cross-platform parity:** Keep canonical key names in `backends/base.py` consistent across Windows (`windows.py`), macOS (`macos.py`), and Linux (`linux_ydotool.py`, `linux_xdotool.py`, `linux_wtype.py`). Verify Win32 `ctypes` `INPUT` struct sizes (`40` bytes on 64-bit, `28` bytes on 32-bit) in tests.
6. **Non-blocking request hot path:** Never run slow synchronous DNS (`gethostbyaddr`) or heavy IPC synchronously inside `do_POST` without caching/TTL. `ClientResolver` enriches hostnames in a background thread and `WindowInspector` caches for `0.5s`.

## Security, Privacy & Firewall Invariants

- **Token security:** Compare URL path tokens with `secrets.compare_digest`, never substring checks (`in`). Never log the secret token or expose it in `/api/config` or `/api/health`.
- **HTTP hardening:** Include `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Content-Security-Policy` headers on served responses. Validate `ActionConfig.id` and `ActionConfig.color`.
- **OpenSnitch / outbound silence:** On Linux, `detect_local_ip()` must inspect `/proc/net/route` + `SIOCGIFADDR` before attempting any UDP `connect()` probe so outbound firewalls (e.g. OpenSnitch) are not triggered at startup.
- **No permanent firewall rules:** `firewall.py` must only create or suggest **temporary, session-scoped** rules (`firewall-cmd --zone=<zone> --add-port=...` without `--permanent`) and must clean them up on exit.
- **No Polkit surprises in `--doctor` or short timeouts:** Read-only diagnostics (`--doctor`, `detect_firewall_advice`) must never invoke Polkit-gated commands like `firewall-cmd --query-port` or `ufw status` (when unprivileged). Interactive privilege elevation (`TemporaryFirewallPort.open`) must only run during live server startup with a generous timeout (`120s` for GUI Polkit) and fall back cleanly to printed CLI commands on failure/cancellation.

## Verification

Always run the full test suite and diagnostics check after making changes:

```bash
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python main.py --doctor
```
