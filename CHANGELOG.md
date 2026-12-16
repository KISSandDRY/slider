# Changelog

All notable changes to **Slider** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (and PEP 440 for pre-releases).

## [Unreleased]

## [1.1.0] - 2026-12-16

### Added
- Zero-dependency cross-platform Interactive Terminal UI (`tui.py`, auto-enabled on TTY with `--tui` / `--plain` / `--view`) with rounded/ASCII card framing, **Info/QR** side-by-side & compact layouts, filterable + `/`-searchable **Logs** (capturing early firewall/hotspot/TLS/startup messages cleanly), interactive **Clients**, confirmation dialogs on destructive actions (`q` quit, `x` ban/clear, `:stop`/`:unlock`/`:mute all`, bypassable with `!`), arrow/`Tab` + Vim navigation (`h`/`j`/`k`/`l`/`g`/`G`/`Ctrl-u`/`Ctrl-d`), and inline `:` host commands across Linux, macOS, and Windows.
- Detached background mode (`-d` / `--background`) with owner-only `session.json` + TLS-pinned loopback CLI control (`ctl.py`, `session_file.py`) supporting `status`, `qr`, `logs [-f]`, `clients`, `mode`, `mute`/`unmute`, `ban`/`unban`, `policy`, `unlock`, `attach`, and `stop` without consuming first-device IP lock.
- Fixed `Ctrl+C` exit and Wayland (`Sway`/`Waybar`) tray docking in `--tray` by detecting missing X11 `_NET_SYSTEM_TRAY` managers, running `pystray` cleanly in daemon threads, and bridging `AppIndicator3` via system Python when a virtualenv lacks `PyGObject`.
- Standalone single-file executable packaging via PyInstaller (`scripts/build_exe.py`, PEP 735 `build` dependency group, `_MEIPASS` resource/version resolution, and automated Windows `.exe` + Linux binary builds in `.github/workflows/release.yml`).
- Automatic responsive **Tablet / Landscape Presenter Stage** (`>= 768×520`) in `presentation` mode displaying Current Slide, Next Slide thumbnail preview, and scrollable Speaker Notes side-by-side without affecting mobile layouts.
- Optional desktop tray & QR control window via `--tray` (`pystray` + `Pillow` tray icon styled after `favicon.svg` + stdlib Tkinter QR card), keeping terminal logs, interactive TTY commands (`qr`, `open`, `admin`, `status`, `quit`), and `Ctrl+C` active, with clean headless/missing-package fallback.
- Optional `[project.optional-dependencies]` extras `preview = ["pillow>=11.0"]` (in-process C JPEG encoding/decoding in `preview.py`) and `tray = ["pystray>=0.19", "pillow>=11.0"]`.
- Optional `--random-port` flag (`random_port = true` in config) to bind a CSPRNG-selected unused high TCP port (`20000–65000`, with automatic busy/reserved-port retry and ephemeral `0` fallback) while updating the QR URL and temporary firewall rules seamlessly.
- Security policy & threat-model documentation in `SECURITY.md`.

### Changed
- Renamed the package, CLI entrypoint, logger namespace, state/cache paths, and branding from `phone_slider` / `phone-slider` / `Phone Slider` to `slider` / `Slider`, replaced `-p`/`--profile` (and `profile` APIs/config/docs) with `-m`/`--mode`, and upgraded GitHub Actions workflows to Node 24 actions.
- Centralized `LOG_LEVELS` / `LOG_LEVEL_BADGES` in `log_buffer.py`, tab registry `_TABS` in `tui.py`, JSON/error validation helpers in `admin_routes.py`, and module-owned structured logging in `firewall.py`, `hotspot.py`, and `tls.py` (removing hardcoded component prefixes and repetitive handler boilerplate).
- Modularized backend architecture cleanly across `deck_parsers.py`, `deck_discovery.py`, `admin_policy.py`, `presence.py`, `pointer_worker.py`, `admin_routes.py`, and `ws_handler.py`, keeping `ServerState`, `PresentationState`, and `RemoteRequestHandler` cohesive and backwards-compatible.
- Split frontend UI into `web/tokens.css`, `web/presenter.css`, `web/admin_status.js`, `web/admin_clients.js`, and `web/admin_logs.js` (removing duplicate CSS rules).

### Fixed
- Fixed `remote` mode displaying the mobile-only touchpad (`#pointer-panel`) and keyboard toggle on non-touch desktop browsers; desktops now keep live preview and a clean 2×3 remote action grid while touch devices retain the touchpad and keyboard drawer.
- Fixed TUI log rendering silently clipping long module names (`backends.linux_ydotool`) and long messages by adding display-cell word wrapping (on by default, toggled with `w` / `:wrap`) and horizontal panning (`[` / `]`).
- Redesigned `/<token>/admin` responsive desktop/laptop CSS layout (`>= 768px` / `>= 1024px` centered `1200px` workspace, compact segmented tabs, 2-column overview & Clients+Trusted workbench, crisp aligned log columns) while keeping the phone layout untouched.
- Fixed host-local connections (`127.0.0.1` or the host machine's own LAN/AP interface IP) claiming `authorized_ip` or `admin_ip` when opened before scanning the phone QR code, which previously caused phones to receive `403 Forbidden`.
- Fixed 2-column TUI right-edge overflow and Unicode East Asian / wide-character border shifts (`.help`, top tab arrows, and right card borders) across terminal emulators.

### Performance
- Added bounded LRU disk cache for rendered `.pptx`/`.odp`/`.pdf` slide thumbnails and visual signatures under XDG Cache / `LOCALAPPDATA` keyed by `(path, mtime_ns, size)`.
- Switched `_desktop_watcher_loop` to zero-wakeup idle waiting via `EventBus.wait_for_subscribers()` when no SSE browser tab is open or the active mode does not need desktop polling.
- Cached live capture tool resolution (`grim` / `import` / `screencapture`) and added optional Pillow in-process decode/encode paths in `preview.py`.

## [1.0.0] - 2026-12-16

### Added
- Cross-platform mobile web remote modes (`presentation`, `remote`/`touchpad`, `simple`, `media`, `navigation`) plus custom `.toml`/`.json` layouts.
- Native OS input backends for Linux Wayland (`ydotool` + auto-managed `ydotoold`, `wtype`), Linux X11 (`xdotool`), Windows (`ctypes` `SendInput`), macOS (`ctypes` CoreGraphics `CGEvent` + `osascript`), and `mock` dry-run mode.
- Presentation HUD with auto-discovery (`.pptx`, `.odp`, `.pdf`, Windows PowerPoint COM, Linux `/proc` & Firefox/Chrome tabs), event-driven live window previews (`grim`, `import`, Win32 `BitBlt`/`StretchBlt`, `screencapture`) with `ETag` caching and synced black-screen state.
- Swipeable unified **All Slides & Speaker Notes** drawer and mobile swipe-down **Laser Pointer** overlay.
- Desktop Remote (`remote` mode) with WebSocket coalesced mouse/scroll streaming, adaptive binary preview frames during active gestures, natural/regular scroll toggle, persisted cursor speed, and multilingual mobile keyboard (`⌨ Keys`) with clipboard fallback.
- Dedicated Admin Console (`/<token>/admin`) with `first` and password auth modes, live mode switching (`presentation`, `remote`, `media`, `navigation`, `simple`) synced in real time to connected phones, client identity telemetry (hostname, MAC, online/left presence), Mute/Mute-All/Ban moderation, timed admin transfer dialog, persistent MAC trust store, join policies (`allow`, `muted`, `reject`), Share QR modal, and searchable server log export.
- Optional LAN HTTPS/WSS (`--tls` auto self-signed ECDSA cert or custom `--tls-cert`/`--tls-key` PEM files), temporary hotspot with internet passthrough (`--hotspot`), session-scoped firewall port helpers (`firewalld`, `ufw`, `nftables`, `iptables`, Windows Defender Firewall), and pure-Python terminal QR encoder.
- Single-source-of-truth versioning loaded from `pyproject.toml` / installed metadata, automated GitHub Releases workflow on `v*` tags, pre-compressed/gzip static assets, `touch_fast()` authorization hot path for enriched clients, background thumbnail signature pre-warming, and optimized BMP/grayscale frame matching.
