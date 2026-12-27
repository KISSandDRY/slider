# Slider

A lightweight, secure, cross-platform Wi-Fi remote control that turns your phone's browser into a remote for presentations, media playback, touchpad mouse control, or custom keyboard shortcuts — built with the Python standard library so it works out of the box without installing extra packages.

## Features

- **Cross-platform out of the box:**
  - **Windows:** Uses native Win32 `SendInput` via Python `ctypes` (no extra packages needed).
  - **Linux (Wayland):** Uses `ydotool` and **automatically starts & cleans up `ydotoold`** in the background when no daemon is running — no extra terminal window required. Also supports `wtype` as an option.
  - **Linux (X11):** Uses `xdotool`.
  - **macOS:** Uses native CoreGraphics `CGEvent` via `ctypes` (with `osascript` fallback for media/volume keys).
- **Rich Presentation Mode (`presentation` mode):**
  - Displays the active presentation window title, mini app icon, **event-driven live slide preview** (`Preview` toggle + `↻` refresh when presenting; captured on slide/window changes via SSE + `ETag` caching using `grim` on Wayland, `import` on X11, built-in `BitBlt` on Windows, or `screencapture` on macOS, plus synced Black Screen state), and a dynamic slide counter (`Slide X` or `Slide X / Y` auto-discovered from LibreOffice, OnlyOffice, PowerPoint COM, PDF viewers, or browser titles). **Black Screen (`B`)** is intended for active fullscreen slideshows (PowerPoint, LibreOffice Impress, Keynote, Google Slides); when an editor window (`Deck Open`) is focused instead of a fullscreen slideshow, Slider automatically guards the button and suppresses `b` so it never types into your slides.
  - Swipe up (or tap **All Slides** / **Notes**) to open the unified **All Slides & Speaker Notes** drawer (automatically enlarged on tablets), swipe left/right between the 960px HD thumbnail grid and private `.pptx`/`.odp` speaker notes, swipe down on mobile touch devices to open the full-height visual-only **Laser Pointer** pad, or tap **`✎ Draw`** on any phone, tablet, or desktop to open fullscreen **Slide Paint** (live glowing on-screen Laser, Pen, and translucent Highlighter with visual size dots, swipe-down close handle, per-slide ink persistence, Undo, Clear Slide, and Clear All rendered through a click-through host screen overlay on Linux Wayland/X11 via GTK3/Cairo and Windows via native Win32/GDI+; pass `--no-overlay` to keep drawing browser-only).
  - **Opt-In Rehearsal Pacing & Live Audience Q&A:** Enable `--rehearsal` (with optional `--target-minutes N`) or toggle it live in Admin Console to track per-slide timing, real-time pace (`on_track`/`ahead`/`behind`), and export CSV/JSON analytics; enable `--qa` (or toggle in Admin Console) so audience devices — including unmuted `viewer` phones — can submit and upvote questions while presenters/moderators Star, Approve, Mark Answered, or Dismiss them live (muted clients are blocked from Q&A and reactions).
  - **Automatic Tablet / Landscape Presenter Stage:** On wide/tablet screens (`>= 768×520`), `presentation` mode automatically switches to a 3-pane cockpit showing **Current Slide**, **Next Slide**, and scrollable **Speaker Notes** side-by-side without affecting mobile layouts.
  - **Content-Addressed Deck Cache & Live Hot-Reload:** Rendered `.pptx`/`.odp`/`.pdf` 960px thumbnails and visual sync signatures are cached in a bounded LRU folder (`~/.cache/slider/decks` / `%LOCALAPPDATA%\slider\Cache\decks`) keyed by file path, mtime, size, and SHA-256 content digest. Editing and saving the same presentation file on disk (adding/removing/changing slides) automatically invalidates the cache and hot-reloads slides across all connected clients without restarting Slider, while the background watcher sleeps with zero wakeups when idle.
- **Desktop Remote Mode (`remote` mode, alias `touchpad`):**
  - Turn your phone or tablet into a full wireless desktop remote with a multi-touch touchpad (low-latency WebSocket + direct kernel `/dev/uinput` mouse/touchpad streaming on Linux, **full-display HD live desktop preview with live mouse cursor** across Wayland `grim -c`, X11 `root`, Windows full-monitor `BitBlt` + `DrawIconEx`, and macOS `screencapture -C`, automatic **side-by-side Tablet Remote cockpit** at `>= 768×520`, cursor movement, tap-to-click, **double-tap-and-drag + 1-tap Drag lock button**, **2-finger omnidirectional scrolling**, **native optical pinch-to-zoom** via Linux `/dev/uinput` precision touchpad & Windows `InjectTouchInput`, 2-finger tap right-click, **Natural / Regular scroll toggle**, persisted cursor speed, toggleable physical mouse buttons via **Buttons**, and a **pop-out mobile keyboard** `⌨ Keys` for multilingual typing & shortcut chips like `Ctrl+C`/`Alt+Tab`).
- **Admin Console & Live Telemetry (`/<token>/admin`):**
  - Seamless in-page SPA switching between the Remote UI and Admin Console preserves fullscreen mode across routes, organized into five tabs: **Status** (Pending Q&A, Server Overview, live System Health & Telemetry charts), **Config** (mode-contextual Remote/Presentation tools, Room Access, Join Policy, Monitor, Live Preview Quality slider, Join Gate & Invites, Token Rotation, Reports), **Clients** (sortable cards with device icons, short random animal names, MAC/OUI vendor + help popover, Host moderation of Admin when viewing from host), **Logs** (unified filterable/searchable server logs with fuzzy search), and **About**.
  - **Two Admin Modes:** **Automatic first-join (default)** grants Admin Console access (Admin sliders button → `/<token>/admin`) only to the host (`127.0.0.1`) and the first connected device; or set `--admin-password <secret>` so every participant uses the main QR link while admins unlock `/<token>/admin` separately.
  - **Live Moderation & Trust Controls:** Switch modes live (`presentation`, `remote`, `media`, `navigation`, `simple`), toggle Rehearsal / Live Q&A / Host Audio Streaming (auto-enables client playback when toggled on), Mute/Unmute (blocks muted clients from Q&A, upvotes, and reactions too), Kick, or Ban IPs, set a **Default Join Policy** (`--join-policy allow|viewer|muted|reject`), auto-allow returning devices via a persistent MAC trust store (`--trust-store` / `--no-trust-store`) with both a **connected-devices quick-pick dropdown** and manual MAC entry, transfer Admin rights with a timed confirmation modal (`--transfer-password` / `--transfer-timeout`), or switch between Single-Client / Multi-Client Room Access.
- **LAN HTTPS/WSS On by Default (`--tls` / `--no-tls` / `--tls-cert` / `--tls-key`):**
  - HTTPS/WSS is **enabled by default** using a persistent user-local LAN CA (`~/.config/slider/tls/ca.pem` / `%APPDATA%\slider\tls\ca.pem`, `0o600`, skipped in `--zero-trace`) and cached 30-day leaf certificate so LAN traffic is encrypted out of the box without modifying your OS trust store. Optionally download the Local CA via `GET /<token>/api/tls/ca.crt` or inspect the certificate SHA-256 fingerprint via the GUI **TLS Lock** dialog; pass `--no-tls` for plain HTTP/WS, or pass `--tls-cert` & `--tls-key` for Let's Encrypt / `mkcert` certificates.
- **General & Customizable:**
  - Built-in modes: `presentation` (default), `remote` (alias `touchpad`), `simple`, `media`, and `navigation`.
  - Custom `.toml` or `.json` layouts with custom buttons, colors, icons, sizes, and key combinations (e.g. `["ctrl", "f5"]`).
- **Mobile-first Web UI:**
  - Responsive touch buttons, manual topbar Enter/Exit fullscreen toggle preserved across `/` ↔ `/admin` navigation, swipe left/right/up/down gestures, haptic vibration, connection status indicator, and screen wake lock.
- **Security & Privacy:**
  - Random per-session URL token verified with constant-time comparison (`secrets.compare_digest`), automatic first-device IP lock (optional `--no-ip-lock`), Origin-checked WebSockets, optional `--tls` HTTPS/WSS, and session-scoped firewall rules — see [SECURITY.md](SECURITY.md) for the full LAN threat model.
- **PySide6 (Qt 6) Host Desktop GUI & Native System Tray (`--gui`, `pip install "slider[gui]"`):**
  - Launches directly into **Home** with horizontal role-specific QR codes (`Remote`, `Admin`, `Co-Presenter`, `Moderator`, `Viewer`, `1-Use QR`), clickable **TLS Lock** certificate inspector & direct **Enable TLS** action, live mode/access/policy/monitor controls, deduplicated KPI tiles, **Detach** & **Stop Server** controls when attached to a background daemon, and one-click **Attach to Running Server**.
  - Includes **Stage** (read-only **Live Preview & Slide Ink Review** with variable-pressure pen/highlighter strokes + **Rehearsal Pacing & Activity Summary**, Live Q&A, Analytics, Moderation, and Scoped Reports), expandable in-place **Clients** cards with multi-tag, sort, fuzzy search, and Host moderation of Admin, single-page auto-saving **Settings** with 7-locale i18n (including RTL) & smooth scrolling, Dev-gated **Dev Workbench** (native 60fps `QPainter` smooth spline telemetry charts, unified **Logs** with `Trace SSE / WS`, auto-refreshing 8-card **Host Diagnostics**, redacted **Live Session State** & Raw JSON drawer), **`Ctrl+K` Command Palette**, **Dark Slate / Light / High Contrast** themes with zero-flicker animations & animated floating dropdowns, consolidated native Qt system tray (`QSystemTrayIcon`), and opt-in **GitHub Releases Updater** with SHA-256 verification.
- **Signed Local REST, Webhook & Plugin API (`/api/v1/local/*`, `--webhook`, `--webhook-secret`):**
  - Loopback-only (`127.0.0.1` / `::1`) strict HMAC-SHA256 authenticated automation endpoints (`status`, `action`, `webhooks`) plus a non-blocking signed outgoing webhook dispatcher (`on_slide_change`, `on_qa_approved`, `on_black_screen`, `on_mode_change`, `on_client_join`, `on_client_leave`, `on_rehearsal_overtime`) for Stream Deck, Home Assistant, OBS, and local scripts — see [docs/protocol.rst](docs/protocol.rst).
- **Zero-Dependency mDNS (`slider.local`) Discovery:**
  - Optional RFC 6762 mDNS responder (`--mdns`, off by default; customizable via `--mdns-name`) advertises `slider.local` on LAN sessions without leaking the secret URL token, shown alongside the direct LAN IP QR URL in the terminal banner, TUI Info card, and Admin Invite modal.
- **Terminal QR Code (Windows & Linux out of the box):**
  - Built-in pure-Python QR encoder ([qr.py](src/slider/qr.py)) works immediately on Windows PowerShell, Windows CMD (with automatic ASCII fallback for non-UTF-8 codepages), and Linux without extra packages — or uses optional `qrcode` / `qrencode` if installed.

## Web UI Modes

| `presentation` (default) | `simple` | `media` | `navigation` | `remote` (`touchpad`) | Admin Console (`/admin`) |
| :---: | :---: | :---: | :---: | :---: | :---: |
| ![Presentation Remote](docs/screenshots/presentation.png) | ![Simple Remote](docs/screenshots/simple.png) | ![Media Remote](docs/screenshots/media.png) | ![Navigation Remote](docs/screenshots/navigation.png) | ![Desktop Remote](docs/screenshots/remote.png) | ![Admin Console](docs/screenshots/admin.png) |
| `python main.py` | `python main.py -m simple` | `python main.py -m media` | `python main.py -m navigation` | `python main.py -m remote` | `/<token>/admin` |

## Quick Start & Dependency Management

### 1. Standalone Executables (No Python Required)

Download the pre-built single-file binaries from **GitHub Releases** (`slider-v*-windows-x86_64.exe` for Windows, `slider-v*-linux-x86_64` for Linux — bundled with `[qr,preview,tls,gui]`), or build one locally on your OS with [build_exe.py](scripts/build_exe.py):

```bash
# Install package + optional QR/Pillow/TLS/GUI extras + PyInstaller build group
pip install -e ".[qr,preview,tls,gui]" --group build

# Build a single-file executable into dist/
python scripts/build_exe.py
```

### 2. Running with Python 3.11+ (`pip` & `pyproject.toml`)

This project uses modern `pyproject.toml` packaging (PEP 621 + PEP 735 `[dependency-groups]`). Core CLI runtime stays lightweight (zero mandatory third-party packages on Linux/macOS; Windows includes `cryptography` and `pillow` so default HTTPS/TLS and fast previews work out of the box), with optional feature extras for GUI/tray, TLS, and previews.

```bash
# Direct checkout run (zero extra installs)
python main.py

# Recommended isolated virtual environment for installing extras or developing:
python -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1

# Editable install (core CLI `slider` only)
pip install -e .

# Optional user feature extras:
pip install -e ".[gui]"              # PySide6 Qt 6 Desktop GUI + native Qt tray, smooth QPainter telemetry charts, qtawesome icons, httpx updater
pip install -e ".[preview]"          # Pillow C-speed JPEG encode/decode in preview.py
pip install -e ".[tls]"              # cryptography in-process Local LAN CA TLS when openssl is unavailable
pip install -e ".[full]"             # All optional desktop GUI, tray, preview, QR, and TLS features

# Developer & build dependency groups (PEP 735; requires pip >= 25.1 or uv):
pip install -e . --group dev                       # ruff, mypy, pytest, coverage
pip install -e ".[qr,preview,tls,gui]" --group build  # pyinstaller standalone exe builder
# Or with uv:
uv sync --extra qr --extra preview --extra tls --extra gui --group dev
```

#### How `pillow`, `PySide6`, and `pyproject.toml` Work Together

- **`preview` (`pillow`):** In [preview.py](src/slider/preview.py), `_load_pil_image()` checks for `PIL.Image` lazily. When present, slide visual matching decodes & resizes JPEGs in-process at C speed instead of spawning `djpeg`/`ffmpeg` subprocesses per frame, and Windows `StretchBlt` captures compress directly to JPEG instead of raw BMP.
- **`gui` (`PySide6` + `qtawesome` + `pillow`):** Provides both the Desktop Control GUI (`--gui`, auto-launched when opened from a file manager or app shortcut) and the consolidated native OS system tray (`QSystemTrayIcon` in [qt_gui/tray.py](src/slider/qt_gui/tray.py)).
- **`[dependency-groups]` (`dev`, `build`):** Unlike `[project].dependencies` or `[project.optional-dependencies]`, `dev` (`ruff`, `mypy`, `pytest`, `coverage`) and `build` (`pyinstaller`) are strictly development/packaging tools and are never installed on normal end-user `pip install slider` runs.

## Usage Examples

```bash
# Default presentation remote (Prev, Next, Black/B, Esc + live preview, All Slides grid & Speaker Notes)
python main.py

# Load slide titles & thumbnails from a deck file (.pptx, .odp, or .pdf)
python main.py --deck slides.pptx
python main.py --deck talk.pdf --jump-mode relative_steps

# Classic 2-button Left/Right layout
python main.py --mode simple

# Media remote (Play/Pause, Next, Prev, Volume)
python main.py --mode media

# Custom port or randomized unused high port, and allow multiple phones to connect
python main.py --port 8080 --no-ip-lock
python main.py --random-port

# Use a custom TOML config file
python main.py --config remote.toml

# Dry-run without pressing real OS keys
python main.py --backend mock -v

# Check environment, display server, input backend, and firewall status (text or machine-readable JSON)
python main.py --doctor
python main.py --doctor --json

# Export a sanitized diagnostic ZIP archive (doctor JSON + token-redacted state & logs) for bug reports
python main.py debug-bundle --output slider-debug.zip

# Trace SSE/WebSocket framing events (never logs raw typed text)
python main.py --trace-events -v

# Presentation rehearsal with 15-minute pacing target + live audience Q&A (muted phones can still ask questions)
python main.py --rehearsal --target-minutes 15 --qa --no-ip-lock --join-policy muted

# Opt in to mDNS (slider.local) discovery, or disable native host paint overlay
python main.py --mdns --mdns-name lecture-hall
python main.py --no-mdns --no-overlay

# Optional custom LAN port or randomized port
python main.py --random-port

# Desktop Remote (touchpad + desktop keyboard + pop-out phone keyboard + volume/media controls; alias: touchpad)
python main.py --mode remote

# Multi-user remote with password-protected Admin Console & join policy (HTTPS/TLS is on by default; pass --no-tls for HTTP)
python main.py --no-ip-lock --admin-password mysecret --join-policy muted
python main.py --no-tls

# Use an existing Let's Encrypt or mkcert PEM certificate chain
python main.py --tls-cert fullchain.pem --tls-key privkey.pem

# Write detailed debug logs to a file
python main.py --log-level debug --log-file slider.log

# Start background daemon quietly and attach the Qt 6 Desktop GUI + native Qt system tray
python main.py --gui -d

# Inspect effective configuration or install shell completions
python main.py config show
python main.py completions install

# Show version and Git commit hash
python main.py --version

# Detached background daemon + second-terminal CLI control (Linux & Windows)
python main.py -d --mode presentation     # Start in background, print URL + QR, return to shell
python main.py status                     # Inspect mode, URL, IP lock, and active clients
python main.py logs -f --level INFO       # Follow live server logs from any terminal
python main.py mode remote                # Switch mode live (or mute/unmute/kick/ban/policy/unlock)
python main.py attach                     # Re-attach the Interactive TUI (press 'd' to detach, 'S' to stop daemon)
python main.py stop                       # Gracefully stop the background server
```

### Key CLI Flags

| Category | Flags |
| --- | --- |
| **Network & TLS** | `--host`, `--port`, `--random-port`, `--token`, `--tls`, `--no-tls`, `--tls-cert`, `--tls-key`, `--trust-proxy`, `--mdns`, `--no-mdns`, `--mdns-name`, `--webhook`, `--webhook-secret`, `--no-firewall-check` |
| **Mode & Presentation** | `-m`/`--mode`, `-c`/`--config`, `--title`, `--auto-title`, `--deck`, `--slide`, `--monitor`, `--jump-mode`, `--no-preview`, `--no-overlay`, `--rehearsal`, `--target-minutes`, `--qa` |
| **Access & Admin** | `--no-ip-lock`, `--admin-mode first\|password`, `--admin-password`, `--join-pin`, `--require-pin`, `--join-policy allow\|viewer\|muted\|reject`, `--transfer-password`, `--transfer-timeout`, `--trust-store`, `--no-trust-store`, `--purge-on-exit`, `--zero-trace` |
| **Interface & Daemon** | `--gui` (PySide6 Qt 6 Desktop GUI + Qt tray; auto-starts when launched outside a terminal), `--no-gui`, `--tui`, `-d`/`--background`, `--no-qr`, `--version` |
| **Backend & Diagnostics** | `--backend`, `--no-auto-daemon`, `--doctor`, `--json` |
| **Logging & Debug** | `-v`/`--verbose`, `--log-level`, `--log-file`, `--trace-events`, `debug-bundle` |

## Configuration Files (`remote.toml` / `remote.json`)

Load a reusable session preset with `slider -c remote.toml` (CLI flags always override config file values). Validate or migrate legacy presets with:

```bash
slider config show
slider config lint remote.toml
slider config migrate remote.toml
```

Full Schema v2 reference and Sphinx developer docs live in [`docs/`](docs/index.rst) (`docs/config.rst`, `docs/architecture.rst`, `docs/protocol.rst`, `docs/cli.rst`). Build HTML docs locally with `pip install --group docs && sphinx-build -b html docs docs/_build/html`.

```toml
schema_version = 2
title = "Workshop Slides"
mode = "presentation"          # presentation | remote | media | navigation | simple
port = 41458
tls = true
lock_ip = false
admin_mode = "first"           # first | password
join_pin = "482910"            # Gates ALL non-host clients including first-join Admin
join_policy = "viewer"         # allow | viewer | muted | reject
target_monitor = "auto"        # auto | primary | monitor name
trusted_proxies = []           # Optional reverse-proxy IPs for X-Forwarded-*
client_paint_enabled = false
clipboard_enabled = false      # Admin-only even when enabled
qa_enabled = true
qa_moderation = true
rehearsal_mode = true
target_minutes = 15.0
purge_on_exit = false
zero_trace = false
swipe_left_action = "next"
swipe_right_action = "prev"

[[actions]]
id = "prev"
label = "Previous"
icon = "◀"
keys = ["left"]
color = "#1565c0"
size = "large"

[[actions]]
id = "next"
label = "Next"
icon = "▶"
keys = ["right"]
color = "#2e7d32"
size = "large"

[[actions]]
id = "present"
label = "Present"
keys = ["shift", "f5"]
color = "#37474f"
size = "compact"

# Optional custom Remote Mode keyboard shortcut chips (defaults to Ctrl+C, Ctrl+V, Alt+Tab, Space, Tab, Del)
[[keyboard_shortcuts]]
label = "Save"
keys = ["ctrl", "s"]

[[keyboard_shortcuts]]
label = "Undo"
keys = ["ctrl", "z"]
```

## Institutional / Isolated Wi-Fi

Campus, corporate, and conference Wi-Fi networks often enable **AP/Client Isolation**, blocking direct connections between your phone and laptop on the same Wi-Fi. The simplest 100% reliable workaround (zero admin rights, works on every OS) is to enable your **phone's Wi-Fi hotspot** (or USB tethering) and connect your laptop to it. *(The experimental laptop hotspot module is archived on the `feature/hotspot` git branch.)*

## Platform Notes

### Linux (Firewalls & Wayland)

- **Firewalls (`firewalld`, `ufw`, `nftables`, `iptables`, `OpenSnitch`):**
  On startup (unless `--no-firewall-check` is passed), Slider detects the active Linux firewall and **attempts to open the TCP port temporarily for the current session only** (via native Polkit for `firewalld`, `pkexec`, or interactive `sudo`) and **removes the rule automatically on exit** — never writing permanent rules.
  If authentication is cancelled or unavailable, it prints the exact manual fallback commands:
  - **`firewalld`** (Fedora, Arch, RHEL):
    ```bash
    # Temporary (automatically cleared on reload/reboot; pass --zone=<zone> e.g. --zone=home if not in default zone):
    sudo firewall-cmd --zone=home --add-port=41458/tcp

    # Or remove immediately after your presentation:
    sudo firewall-cmd --zone=home --remove-port=41458/tcp
    ```
  - **`ufw`** (Ubuntu, Debian, Mint):
    ```bash
    sudo ufw allow 41458/tcp
    # Remove when done:
    sudo ufw delete allow 41458/tcp
    ```
  - **`iptables`:**
    ```bash
    sudo iptables -I INPUT -p tcp --dport 41458 -j ACCEPT
    # Remove when done:
    sudo iptables -D INPUT -p tcp --dport 41458 -j ACCEPT
    ```
  - **`OpenSnitch`:** OpenSnitch filters **outbound** connections, whereas Slider only accepts **inbound** connections on your LAN. On Linux, Slider reads `/proc/net/route` instead of probing `8.8.8.8`, so OpenSnitch should not pop up an outbound prompt on startup.
- **Wayland input (`ydotool`):** Install `ydotool` (e.g. `sudo pacman -S ydotool` on Arch, `sudo apt install ydotool` on Debian/Ubuntu).
  - Slider automatically detects whether `ydotoold` is already running. If not, it launches a private `ydotoold` instance and stops it cleanly on exit.
  - Your user needs write permission on `/dev/uinput` (most distros grant this via the `input` group or udev rules). Alternatively, you can enable the systemd user service:
    ```bash
    systemctl --user enable --now ydotool
    ```
  - If you prefer `wtype` on wlroots compositors (Sway/Hyprland), run with `--backend wtype`.
  - **Media playback (`media` / `remote` modes):** Play/Pause, Next, and Previous automatically prefer **MPRIS D-Bus** (`playerctl` or `busctl --user`) when available so Firefox/Chrome YouTube and desktop players respond even on compositors without hardware media-key daemons.
  - **Keyboard typing (`⌨ Keys` in `remote` mode):** Uses `ydotool type` for ASCII and `wtype` or clipboard paste (`wl-copy` on Wayland, `xclip`/`xsel` on X11) for non-English/Unicode text.

### Windows

- Works with standard Python 3.11+ (`python main.py`) with no extra installations.
- **Presentations on Windows:** Supports live **PowerPoint COM** slide sync, file discovery, and native **`.pptx` slide thumbnail export** via PowerShell (plus Windows 10/11 WinRT PDF thumbnail rendering when `pdftoppm` is not installed), built-in `BitBlt`/`StretchBlt` DPI-aware active-window previews, and LibreOffice headless fallback (`soffice.exe` under `Program Files` or `PATH`).
- **Windows Defender Firewall:**
  1. Ensure your Wi-Fi network profile is set to **Private** (Windows Settings → Network & internet → Wi-Fi → Network profile type → **Private**). New Wi-Fi networks often default to **Public**, which blocks incoming LAN connections.
  2. When running from an Administrator terminal, Slider automatically adds a temporary inbound rule for the active port and removes it on exit. Otherwise, click **Allow access** in the Windows Security Alert dialog or run in an Administrator PowerShell:
     ```powershell
     New-NetFirewallRule -DisplayName "Slider (TCP 41458)" -Direction Inbound -Protocol TCP -LocalPort 41458 -Action Allow -Profile Private
     # Remove when done:
     Remove-NetFirewallRule -DisplayName "Slider (TCP 41458)"
     ```
- **UAC note:** Windows blocks `SendInput` from controlling elevated (Administrator) windows unless `python` is also running with the same privilege level.

### macOS

- Uses CoreGraphics `CGEvent` via Python `ctypes` (no extra installs needed), with `osascript` for media/volume keys.
- Grant **Accessibility** permission to your terminal/Python app in **System Settings → Privacy & Security → Accessibility**.
- Run `python3 main.py --doctor` to verify Accessibility and active window tracking (`System Events`).

## Project Structure

```text
slider/
├── main.py                     # Direct launcher wrapper
├── pyproject.toml              # Package metadata, optional extras & CLI script entry
├── SECURITY.md                 # LAN threat model, TLS/token/Admin security controls
├── scripts/
│   ├── build_exe.py            # PyInstaller builder for standalone Windows .exe & Linux binary
│   └── lint_js.mjs             # Zero-dep JS syntax, security & asset-registration linter
├── src/slider/
│   ├── _priv.py                # Shared privilege-elevation helpers
│   ├── _security.py            # Constant-time auth, ANSI sanitization, token masking & atomic JSON
│   ├── admin_policy.py         # Admin auth cookies, brute-force lockouts & role transfers
│   ├── admin_routes.py         # /api/admin/* GET/POST route handlers (incl. Q&A & rehearsal)
│   ├── annotations.py          # Thread-safe per-slide ink strokes & live visual laser state
│   ├── cli.py                  # Lifecycle runner, signal handling, --background & --gui routing
│   ├── cli_args.py             # CLI argument parser definitions
│   ├── cli_completions.py      # Shell completion generator & installer (bash/zsh/fish/PowerShell)
│   ├── cli_doctor.py           # --doctor [--json] diagnostics & sanitized debug-bundle ZIP export
│   ├── client_access.py        # Client admission, roaming cookies, ban/mute, join policy & trust
│   ├── client_info.py          # Bounded IP -> hostname, MAC, and User-Agent resolver
│   ├── config.py               # Built-in modes, validation, TOML/JSON loader
│   ├── ctl.py                  # Detached background launcher & loopback CLI control subcommands
│   ├── deck_discovery.py       # OS process, PowerPoint COM & browser deck auto-discovery
│   ├── deck_parsers.py         # .pptx/.odp/.pdf parsers, 960px renderer & content-hashed disk cache
│   ├── desktop_watcher.py      # Zero-idle desktop watcher, adaptive pointer stream & slide sync
│   ├── events.py               # Thread-safe EventBus pub/sub with idle wakeup signaling
│   ├── firewall.py             # Cross-distro Linux, Windows & macOS firewall advisor
│   ├── gui_qt.py               # Lazy public facade for optional PySide6 (Qt 6) Desktop GUI
│   ├── qt_gui/                 # Modular Qt 6 GUI & native Qt tray (cards, charts, i18n, Dev Workbench)
│   ├── local_api.py            # Strict HMAC-SHA256 loopback Local REST automation API (/api/v1/local/*)
│   ├── log_buffer.py           # Rotating disk-spooled paged log buffer with token redaction
│   ├── mdns.py                 # Zero-dep dual-stack IPv4/IPv6 + Avahi mDNS (slider.local) responder
│   ├── network.py              # Offline-safe LAN IP & QR helpers
│   ├── overlay.py              # Cross-platform lazy 60 Hz click-through screen overlay controller
│   ├── overlay_linux.py        # Hardened python -I GTK3 + GtkLayerShell/X11 + Cairo overlay
│   ├── overlay_win32.py        # Pure-ctypes Win32 UpdateLayeredWindow + GDI+ screen overlay
│   ├── pointer_worker.py       # Coalesced background mouse/scroll/drag/optical-pinch input worker
│   ├── presence.py             # WS/SSE/HTTP presence hub & per-client async preview queues
│   ├── presentation.py         # PresentationState HUD, visual slide matching & live deck hot-reload
│   ├── preview.py              # Event-driven live window & full-display+cursor preview capture
│   ├── qa.py                   # Opt-in rate-limited audience Q&A inbox (works for unmuted viewers)
│   ├── qr.py                   # Built-in pure-Python QR code encoder
│   ├── rehearsal.py            # Opt-in per-slide rehearsal timing, pacing gauge & CSV/JSON export
│   ├── server.py               # ThreadingHTTPServer (HTTP/HTTPS), routing & shutdown hardening
│   ├── session_file.py         # Atomic 0o600 local session metadata & OS PID supervision
│   ├── state.py                # Thread-safe ServerState coordinator
│   ├── tls.py                  # Custom PEM & persistent Local LAN CA / leaf certificate helpers
│   ├── trust_store.py          # Atomic XDG/AppData JSON persistence for trusted MAC addresses
│   ├── tui.py                  # Zero-dep cross-platform Interactive Terminal UI controller
│   ├── tui_console.py          # ANSI cell layout, box drawing & cross-platform raw console I/O
│   ├── tui_logs.py             # Bidirectional paged log window state for TUI Logs
│   ├── tui_source.py           # TuiDataSource protocol & ServerState adapter
│   ├── tui_views.py            # TUI Info/QR, Logs, Clients & confirmation dialog renderers
│   ├── webhooks.py             # Non-blocking HMAC-SHA256 outgoing webhook dispatcher & signer
│   ├── window_info.py          # Cross-platform active window title/icon inspector
│   ├── ws.py                   # Pure-Python RFC 6455 WebSocket framing helper
│   ├── ws_handler.py           # WebSocket upgrade handshake, Origin check & message dispatch
│   ├── backends/               # Windows SendInput, macOS CGEvent, Linux ydotool/xdotool/wtype, Mock
│   └── web/                    # Modular CSS (tokens/style/presenter/admin) & ES modules + favicon
├── docs/                       # Sphinx codebase documentation (architecture, config, CLI, protocol)
└── tests/                      # Automated Python unittest & Node (--test) frontend tests
```

## Running Tests & Quality Checks

```bash
python -m unittest discover -s tests -v
node scripts/lint_js.mjs
node --test tests/js/*.test.mjs

# With dev tooling installed (`pip install -e . --group dev`):
ruff check src tests scripts main.py
ruff format --check src tests scripts main.py
mypy src scripts
# Or run every local CI check (lint, typecheck, JS lint/tests, coverage, python -O, doctor):
make ci
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for contributor guidelines and CI details.

## License

Licensed under the **GNU General Public License v3.0 or later (GPLv3+)** — see [LICENSE](LICENSE) for the full text.
