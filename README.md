# Slider

**Cross-platform LAN remote control for presentations, desktop touchpads, media playback, and audience interaction — no mobile app required.**

Start Slider on your Linux, Windows, or macOS host, scan the QR code from any phone, tablet, or laptop on the same Wi-Fi network, and control slides, live desktop previews, on-screen laser/ink overlays, audience Q&A, media playback, and rehearsal pacing straight from the browser.

[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab.svg)](pyproject.toml)
[![Changelog](https://img.shields.io/badge/changelog-v2.7.0-10b981.svg)](CHANGELOG.md)
[![Security](https://img.shields.io/badge/security-LAN%20threat%20model-6366f1.svg)](SECURITY.md)

---

## Screenshots

Captured directly from a live Slider v2.7.0 session (PySide6 Qt 6 Host Cockpit and Chromium Web UI).

### Host Desktop Cockpit (Qt 6)

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/screenshots/gui_home.png" alt="Slider Qt 6 Host Cockpit — Quick Setup & Role QR" /><br/>
      <sub><b>Setup Cockpit</b> — Simple/Advanced layout profiles, mode icons &amp; hover previews, unified QR &amp; collapsible Session Actions</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/screenshots/gui_stage.png" alt="Slider Qt 6 Host Cockpit — Stage Rehearsal Player" /><br/>
      <sub><b>Stage &amp; Rehearsal</b> — Split Live / Rehearsal / Live Q&amp;A / Reports tabs, ink replay &amp; YouTube-style pacing timeline</sub>
    </td>
  </tr>
</table>

### Phone, Tablet & Admin Web UI

<table>
  <tr>
    <td width="27%" align="center">
      <img src="docs/screenshots/presentation.png" alt="Slider Presentation Remote on mobile" /><br/>
      <sub><b>Presentation Remote</b> — Live slide preview, Q&amp;A, timer, personal notes &amp; Slide Paint</sub>
    </td>
    <td width="38%" align="center">
      <img src="docs/screenshots/remote.png" alt="Slider Desktop Remote on tablet" /><br/>
      <sub><b>Desktop Remote</b> — Adaptive PSF2 desktop preview, Direct Touch, trackpad, compact Media Deck &amp; keyboard</sub>
    </td>
    <td width="35%" align="center">
      <img src="docs/screenshots/admin.png" alt="Slider Web Admin Console" /><br/>
      <sub><b>Web Admin Console</b> — Grouped Server Overview, dynamic Config with goo quality slider, RBAC &amp; live telemetry</sub>
    </td>
  </tr>
</table>

---

## What Slider Does

- **Presentation & Deck HUD (`presentation`):** Auto-detects active PowerPoint, LibreOffice Impress, Keynote, PDF, and browser decks; serves adaptive per-client slide previews, All Slides thumbnails, speaker notes, **Viewer personal presentation & per-slide notes**, slide jump, slideshow-aware blackout, and **click-through desktop laser + per-slide Slide Paint** (pen, highlighter, eraser, pinch-to-zoom, and live per-client moderation).
- **Desktop Remote (`remote`):** Low-latency dirty-tile (`PSF2`) live desktop streaming with combined preview + trackpad, Direct Touch tap-to-click, 2-finger scroll, pinch-to-zoom, zoomed viewport minimap, compact inline Media Deck bar, sticky-modifier keyboard, optional host audio streaming, and admin clipboard sync.
- **Media, Navigation & Simple Modes:** Built-in `media` mode (draggable host volume slider with >60% ear-safety guard, output sink indicator, live audio spectrogram when streaming), `navigation` mode (D-pad or switchable **Joystick** control), and `simple` mode (minimal prev/next) — all switchable live without restarting.
- **Host Desktop Cockpit & CLI/TUI:** Choose the **PySide6 Qt 6 Desktop GUI** (`--gui`) with **Simple / Advanced UI Layout Profiles**, split Stage (`Live` / `Rehearsal` / `Live Q&A` / `Reports`), Linux/Windows/macOS System theme auto-detection, morphing transport controls, and native Qt tray; or use the **Interactive TUI** (`--tui`) or headless background daemon (`-d`) controlled via `slider status | qr | clients | logs | mode | attach | stop`.
- **Audience & Rehearsal Tools:** Opt-in moderated **Live Q&A** with upvoting, pinning, client self-delete, and host notifications; quick audience reactions; **Stage Handoff** control queue; **Rehearsal Pacing** timeline, status legend & analytics; and scoped Markdown/JSON/CSV report exports with PII redaction.
- **LAN Security & Roles:** HTTPS/WSS enabled by default via persistent Local LAN CA (or custom `--tls-cert`/`--tls-key`), unguessable URL tokens with live rotation & optional non-admin eviction, optional Join PIN with exponential backoff, IP lock or multi-client 4-tier RBAC (`Admin`, `Moderator`, `Presenter`, `Viewer`), role-specific & single-use QR invites, MAC trust store with offline OUI vendor lookup, and `--zero-trace` public-PC mode.
- **7-Locale i18n & Automation:** Full Web + Qt GUI localization (`en`, `uk`, `es`, `fr`, `de`, `ja`, `ar` RTL) and HMAC-SHA256 loopback REST/webhook endpoints (`/api/v1/local/*`) for OBS, Stream Deck, and Home Assistant.

---

## Installation

### Option 1: Standalone Binaries (No Python Required)

Download prebuilt executables for **Linux** and **Windows** (with SHA-256 checksums and SLSA provenance) from [GitHub Releases](https://github.com/KISSandDRY/slider/releases). Double-clicking the binary from your file manager launches the Qt 6 Desktop GUI; running it from a terminal launches the interactive CLI/TUI.

### Option 2: Install with `pip` (Python 3.11+)

Slider keeps the core CLI lightweight while offering explicit optional extras for the desktop GUI, fast image thumbnails, and in-process TLS certificates (Windows installs `cryptography` and `pillow` automatically):

```bash
git clone https://github.com/KISSandDRY/slider.git
cd slider

# Core CLI + Web UI + TUI
pip install .

# Recommended: Full PySide6 Qt 6 Desktop GUI, tray, Pillow previews & TLS
pip install ".[full]"

# Or pick individual optional extras:
#   pip install ".[gui]"      # PySide6 Qt 6 Desktop Cockpit, tray, qtawesome, qrcode, httpx
#   pip install ".[tls]"      # In-process cryptography TLS/CA generation (no openssl binary needed)
#   pip install ".[preview]"  # Pillow fast image capture, thumbnails & PSF2 delta encoding
#   pip install ".[qr]"       # qrcode image generation
```

---

## Quick Start

```bash
# Start Presentation mode in the terminal (prints scannable QR + HTTPS URL)
slider

# Launch the PySide6 Qt 6 Host Desktop Cockpit
slider --gui

# Start quietly in the background and attach the Desktop GUI
slider --gui -d

# Present a deck with Live Q&A and 15-minute rehearsal pacing
slider --deck talk.pptx --qa --rehearsal --target-minutes 15

# Full Desktop Remote (live screen + touchpad + keyboard)
slider --mode remote

# Public computer / shared podium (no disk writes, auto-purge on exit)
slider --zero-trace --join-pin 4829

# Plain HTTP mode (when HTTPS/TLS is not needed on a private network)
slider --no-tls
```

### Controlling a Running Server

```bash
slider status                        # Show URL, mode, uptime, and connected clients
slider qr                            # Print the active session QR code
slider clients                       # List connected devices, roles, and OUI vendors
slider mode remote                   # Switch mode live (presentation|remote|media|navigation|simple)
slider logs -f                       # Follow redacted server logs
slider attach                        # Attach interactive TUI to a background daemon
slider stop                          # Stop the running server (moves Qt GUI to Standby)
slider --doctor                      # Diagnose OS backend, firewall, TLS, overlay, and display server
slider --doctor --json               # Emit machine-readable diagnostics JSON
slider config lint remote.toml       # Validate or migrate a TOML/JSON config file
slider purge-traces                  # Remove all local Slider caches, session files, and logs
```

---

## CLI Flags Reference

All public flags supported by `slider` (run `slider --help` for live defaults):

| Category | Flags |
| --- | --- |
| **General & Launch** | `--version`, `--doctor`, `--json`, `-c` / `--config`, `-m` / `--mode`, `-b` / `--backend`, `--gui`, `--no-gui`, `--tui`, `-d` / `--background`, `--no-qr`, `--no-auto-daemon` |
| **Presentation & Display** | `--deck`, `--slide`, `--monitor`, `--jump-mode`, `--no-preview`, `--no-overlay`, `--title`, `--auto-title` |
| **Rehearsal & Q&A** | `--rehearsal`, `--target-minutes`, `--qa` |
| **Network & TLS** | `--host`, `--port`, `--random-port`, `--tls`, `--no-tls`, `--tls-cert`, `--tls-key`, `--mdns`, `--no-mdns`, `--mdns-name`, `--no-firewall-check`, `--trust-proxy` |
| **Security & Access** | `--token`, `--no-ip-lock`, `--admin-mode`, `--admin-password`, `--join-policy`, `--join-pin`, `--require-pin`, `--transfer-password`, `--transfer-timeout`, `--trust-store`, `--no-trust-store`, `--purge-on-exit`, `--zero-trace` |
| **Automation & Logging** | `--webhook`, `--webhook-secret`, `--log-level`, `--log-file`, `--trace-events`, `-v` / `--verbose` |

---

## Configuration (`remote.toml`)

Any CLI flag can be persisted in a TOML or JSON file (`slider --config remote.toml`):

```toml
schema_version = 2
title = "Conference Talk"
mode = "presentation"
port = 41458
lock_ip = false
join_policy = "viewer"
admin_mode = "first"
tls = true
enable_mdns = false
qa_enabled = true
rehearsal_mode = true
target_minutes = 15.0
auto_title_mode = "auto"
```

See [docs/config.rst](docs/config.rst) for the full v2 config schema and custom button layouts, and [docs/protocol.rst](docs/protocol.rst) for the WebSocket/SSE and `/api/v1/local/*` HMAC automation API.

---

## Platform Notes

- **Linux (Wayland & X11):** Uses `ydotool` (auto-starting `ydotoold` if needed), `wtype`, or `xdotool`; previews use `grim` (Wayland) or X11 root capture. If `firewalld` or `ufw` is active, Slider requests a **session-scoped temporary port rule** and removes it cleanly on exit (notifying you in the GUI if Polkit is declined; skip with `--no-firewall-check`).
- **Windows:** Uses native Win32 `SendInput` and `InjectTouchInput` (pinch-to-zoom), PowerPoint COM / WinRT slide thumbnail export, and in-process `cryptography` TLS certificates (no `openssl.exe` required). Approve the Windows Firewall prompt for Private networks when prompted.
- **macOS:** Uses CoreGraphics `CGEvent` and `screencapture`. Grant **Accessibility** (and **Screen Recording** for live previews) to your terminal or Slider app in *System Settings → Privacy & Security*.
- **HTTPS / Local LAN CA:** Slider enables HTTPS by default using a persistent local CA generated on your machine (`~/.config/slider/` or `%APPDATA%\slider\`). Click the TLS lock icon in the Qt GUI header or Admin Console for one-step certificate trust instructions, or pass `--tls-cert` / `--tls-key` for an existing certificate (`mkcert`, Let's Encrypt).
- **Locked-Down Conference Wi-Fi:** If venue Wi-Fi enforces client isolation (AP isolation), tether your laptop to your phone's mobile hotspot so both devices share a direct private subnet.

---

## Development & Documentation

```bash
# Install dev dependencies
pip install -e ".[full]" --group dev

# Run full verification suite
python -m unittest discover -s tests -v
ruff check src tests scripts main.py
ruff format --check src tests scripts main.py
mypy src scripts
node scripts/lint_js.mjs
node --test tests/js/*.test.mjs
python scripts/check_cli_docs.py
```

- Architecture & contributor rules: [CONTRIBUTING.md](CONTRIBUTING.md) · [AGENTS.md](AGENTS.md)
- Threat model & vulnerability reporting: [SECURITY.md](SECURITY.md)
- Release history: [CHANGELOG.md](CHANGELOG.md)
- Sphinx technical docs: [docs/](docs/)

Licensed under the **GNU General Public License v3.0 or later** ([LICENSE](LICENSE)).
