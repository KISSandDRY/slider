# Changelog

All notable changes to **Slider** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (and PEP 440 for pre-releases).

## [Unreleased]

## [2.6.0] - 2026-12-28

### Added
- **Persistent Local LAN CA TLS by Default:** Enabled HTTPS/WSS by default via an auto-generated persistent Local LAN Certificate Authority (`tls.py`) with clickable TLS certificate/fingerprint inspection dialogs in the Qt 6 GUI and Web Admin Console, clear trust-store setup guidance, custom `--tls-cert`/`--tls-key` support, and `--no-tls` opt-out.
- **Native 60 FPS `QPainter` Telemetry Charts & Smooth Web Charts:** Replaced `pyqtgraph`/`numpy` in the Qt 6 Host GUI with zero-flicker custom `QPainter` smooth spline charts (`qt_gui/charts.py`) and upgraded Web Admin Console charts (`web/admin_charts.js`) with continuous right-to-left scrolling and non-wrapping metric readouts.
- **Stage & Pacing Video-Player Timeline & Ink Replay:** Reworked the Qt 6 **Stage** tab (`qt_gui/page_room.py`) into an integrated media-player experience featuring live slide preview, color-coded per-slide dwell segments, blended overtime indicators, target-duration markers, live playback scrubber, and recorded Slide Paint drawing replay alongside redesigned **Live Q&A** moderation cards and an interactive **Moderation** activity feed.
- **Reworked Clients, Settings & Search Across GUI, Web & TUI:**
  - Upgraded Qt 6 **Clients** to a clean full-width list with role-colored left accent borders, animated inline role/mute selectors, and multi-tag filtering; added `Ctrl+F` search focus across tabs and toggleable `Ctrl+K` Command Palette.
  - Added conditional dynamic Settings controls, file/folder browse pickers (replacing raw path inputs for decks, logs, and PEM certs), contextual rounded `(?)` help tooltips, and an optional auto-start server toggle.
  - Added word-aware smart FZF fuzzy search (`fuzzy_match`) with Web Admin log highlighting across Web, TUI, and Qt 6 GUI, plus Live Q&A search.
  - Added TUI Room Access & mode-contextual Controls with live search, and short memorable animal client names (`Fox`, `Otter`, `Hawk`, ...).
- **Web Remote, Slide Paint, Auto Tab Title & Full 7-Locale i18n:**
  - Added an **Eraser** brush, delta stroke streaming, per-client Miro-style live drawing labels (hidden for the drawing author), and a responsive Slide Paint moderation panel (side-by-side on tablets/desktops, vertical on phones) with unblocking support.
  - Added automatic browser tab title updates (`--auto-title`: `off | deck | slide | auto`) and live tab favicon badges for connection status and Q&A activity.
  - Reworked Web Admin **Server Overview** into organized semantic sub-blocks (`Live Session & Stage`, `Host & Network`, `Room & Moderation`), moved `Share QR` cleanly next to `← Remote`, and structured **LAN Diagnostics & Telemetry** into a clean 4-tile summary grid.
  - Completed comprehensive 7-locale i18n coverage (`en`, `uk`, `es`, `fr`, `de`, `ja`, `ar` RTL) across both the Web UI (`web/i18n.js`) and Qt 6 Host GUI (`qt_gui/i18n.py`).
- **Host-Authoritative RBAC & Daemon/GUI Lifecycle Sync:** Authorized Host CLI, TUI, Qt GUI, and Local Studio to ban, mute, or kick any remote client (including remote Admin); reworked `slider --gui -d` to launch the daemon quietly and attach the GUI; updated `slider stop` to transition the running Qt GUI cleanly into Standby instead of quitting it.

### Changed
- **Qt-Only System Tray & CLI Cleanup:** Consolidated the desktop system tray cleanly on PySide6 `QSystemTrayIcon` (removing legacy `pystray`/AppIndicator tray modules), removed the obsolete `--no-tui`/`--plain` flag, defaulted host audio streaming to active on clients when enabled by host, and defaulted Rehearsal mode to armed-before-start so presenters can configure target duration before timing starts.
- **README Overhaul & Real Screenshots:** Replaced the outdated, bloated `README.md` (removing all legacy "zero-dependency" claims) with a concise, scannable guide featuring genuine live screenshots captured directly from the running Qt 6 Host GUI and Chromium Web UI (`docs/screenshots/`).

### Fixed
- **Performance & Streaming:** Fixed the 1 FPS TLS remote preview stall and WebSocket input unresponsiveness under sustained load, improved fast-stroke drawing smoothness, fixed Direct Touch tap-to-click cursor positioning, and eliminated zoomed minimap corner over-scrolling and preview-in-preview flicker.
- **Wayland Touchpad Inertia & Qt 6 Polish:** Fixed Wayland/Sway touchpad kinetic inertial scrolling (`ScrollBegin`/`ScrollUpdate`/`ScrollEnd` fling velocity tracking), fixed top menu bar clipping and submenu dismissal, fixed dimmed child dialogs, spinbox hover artifacts, accidental wheel changes on dropdowns, clipped input placeholders, tray green-dot status sync, and double-click launching from Linux file managers (Thunar).
- **Web UI & Security Hardening:** Blocked muted clients from submitting Q&A questions, upvotes, or reactions; deduplicated offline reconnect toasts; synced Paint availability and Admin role-transfer UI changes live without page reloads; remembered active Slides/Notes drawer tab; hid Paint when no presentation is open; made the mobile keyboard sheet swipe-to-close; and unified animated dropdown controls and preview quality slider styling across Admin and client views.

## [2.0.1] - 2026-12-26

### Fixed
- **Windows Instance Lock & TUI Command Parsing:** Fixed `SingleInstanceLock` (`instance_lock.py`) on Windows to use `os.lseek` at offset `1024` and unbuffered 32-byte reads in `holder_pid()` so the recorded PID remains readable under Win32 mandatory byte locking without `PermissionError`; fixed Windows path backslashes in TUI `:export`/`:report` commands (`shlex.split(..., posix=(os.name != "nt"))`); replaced hardcoded `"/dev/null"` with `os.devnull` in launch-mode tests.
- **Qt 6 GUI Shutdown & Optional-Dependency Resilience:** Added explicit `server.shutdown()` in `run_server_with_qt_gui` teardown (`gui_qt.py`) to eliminate Windows `WinError 10038` socket-close races; guarded mocked `QtGui` icon/QR helpers (`qt_gui/icons.py`), mocked PySide6 lifecycle tests, and Pillow-only unit tests so core CLI installations run cleanly without optional packages.
- **Minimal-Environment Type Checking & CI/Release Pipelines:** Resolved all `mypy` strict checks in both full (`slider[gui]`) and minimal (`--no-site-packages`) environments, and updated GitHub Actions CI & Release workflows to test both core CLI and full Qt 6 offscreen GUI coverage.

## [2.0.0] - 2026-12-26

### Added
- **Modern PySide6 (Qt 6) Host Desktop Cockpit (`--gui`, `slider[gui]`):** Built a modular Qt 6 host application (`src/slider/qt_gui/`) with `qtawesome` iconography, `pyqtgraph` + `numpy` live telemetry charts, `qrcode` + `Pillow` crisp QR cards, `httpx` + `packaging` GitHub Releases updater (with commit-ahead visibility for devs), 60fps smooth hover/slide animations, Wayland-safe animated floating dropdowns (`StyledComboBox`), VS Code-style `Ctrl+K` Command Palette, Standby Start/Stop server lifecycle, single-instance OS host lock (`instance_lock.py`) with automatic attach to running servers, and unified Dark Slate / Light / High Contrast themes with scalable UI typography (15px default).
  - **Home:** Compact horizontal role QR bar (`Remote`, `Admin`, `Co-Presenter`, `Moderator`, `Viewer`, `1-Use QR`), TLS status chip with direct **Enable TLS**, live mode/access/policy/monitor controls, and 4 deduplicated KPI cards.
  - **Stage:** Post-presentation & rehearsal review combining **Live Preview & Slide Ink Review** (composited pen & highlighter strokes + strictly read-only `◀`/`▶`/`Follow Live` slide scrubber) with **Rehearsal Pacing & Activity Summary**, Live Q&A triage, Analytics, Moderation audit log, and Scoped Reports.
  - **Clients:** Modern interactive card list with role-colored accent stripes, rounded status/role/transport/trusted pills, multi-tag + Regular/Fuzzy search, inline `Mute`/`Ban`/`Inspect` buttons, slide-out Inspector drawer, and persistent Trusted MACs manager.
  - **Settings:** Single-page scrollable outline workspace with automatic live validation, persistence, and hot-reload (no manual Apply or restart required).
  - **Dev Workbench (Dev Mode gated):** 4 streamlined tabs (`Live Telemetry`, unified `Logs` with `Trace SSE / WS` next to `Lock Latest`, rich 8-card auto-refreshing `Host Diagnostics`, and searchable redacted `Live Session State` + collapsed Raw JSON drawer); hides top-level `Diagnostics` menu and `View → Dev` when Dev Mode is off.
- **Strict HMAC-SHA256 Local REST, Webhook & Plugin API (`/api/v1/local/*`):** Added loopback-only (`127.0.0.1` / `::1`) automation endpoints (`status`, `action`, `webhooks`) authenticated strictly via HMAC-SHA256 (`X-Slider-Timestamp` + `X-Slider-Signature: sha256=<hex>` with ±60s replay protection) plus a non-blocking signed outgoing `WebhookDispatcher` (`webhooks.py`, `--webhook`, `--webhook-secret`) for Stream Deck, Home Assistant, OBS, and local scripts (`on_slide_change`, `on_qa_approved`, `on_black_screen`, `on_mode_change`, `on_client_join`, `on_client_leave`, `on_rehearsal_overtime`).
- **Single-Admin Security, Join PIN, Token Rotation, Role QR Invites & 4-Tier RBAC:** Enforced strict Single-Admin mode with 1-use Admin QR (5-minute continuous offline auto-release + Host Reset Admin), Join PIN gating with per-IP exponential backoff before first-join admission/IP-lock, token rotation with grace window & `kick_guests`, short-lived/role-specific QR switchers across Web, TUI, and Qt GUI, 4-tier RBAC (`Admin`, Q&A-only `Moderator`, `Presenter`, `Viewer`), persistent MAC trust with offline IEEE OUI vendor lookup (`mac_oui.py`), and explicit MAC limitation notices.
- **Direct Touch, Zoom Minimap, Stylus Pressure, Global OLED, Host Audio & Web Telemetry:** Made combined Preview + Touchpad the Remote mode default with **Direct Touch** tap-to-click, double-tap right-click, drag, zoomed viewport minimap (Remote & Paint), desktop client mouse/wheel support, opt-in host desktop audio streaming (`audio_stream.py`), sticky keyboard modifiers + configurable shortcuts, stylus pressure toggle, global OLED theme, 7-locale i18n/RTL, live SVG telemetry charts, opt-in Preview Debug HUD, and Regular/Fuzzy search across Web Admin, TUI, and Qt GUI.
- **TUI Interactive Controls Tab, Scoped Reports, Ephemeral Zero-Trace & Sphinx Docs:** Added interactive TUI **Controls** tab + visible multi-role QR bar + fuzzy search + `:export`/`:report` parity, unified Markdown/JSON/CSV scoped reports (`combined`, `qa`, `rehearsal`, `moderation`) with PII redaction, loopback **Host Local Studio**, explicit multi-monitor targeting (`--monitor`), global overlay panic-clear, timed retention & `--ephemeral`/`--zero-trace` + `slider purge-traces`, per-client RTT/EWMA jitter & encoder histograms (`telemetry.py`), and Sphinx codebase documentation (`docs/`).

### Changed
- **mDNS Off by Default:** Changed `enable_mdns` default to `false` (`--mdns` opt-in while keeping `--no-mdns` and live toggles) so LAN multicast discovery only activates when requested.
- **Pragmatic Packaging & Feature Cleanup:** Replaced the strict zero-dependency policy with explicit Windows defaults (`cryptography`, `pillow`) and rich optional extras (`slider[gui]`, `slider[tls]`, `slider[preview]`, `slider[tray]`, `slider[qr]`, `slider[full]`); moved experimental Linux hotspot support to the dedicated `feature/hotspot` branch; removed obsolete `--slides`, unreliable "Return to presentation", automatic fullscreen on connect (now manual), and laser trails.
- **Web UI/UX Rework:** Standardized semantic dark/light/OLED theme tokens (`tokens.css`), added animated sliding segmented controls and custom floating dropdowns, removed redundant modal Close buttons, hid deck host file paths from client metadata views, and defaulted Preview Debug HUD to off.

### Performance
- Eliminated the 11× Wayland software scaling bottleneck (`grim -t ppm -` + Pillow C resize), added zero-decode `PreviewFrame.rgb_image`, `diff_gray.getbbox()` dirty-tile culling, `PSF2` delta streaming, sustained video FPS in Remote mode, steady-state keyframe skipping, and queue-pressure adaptive pacing (`312.8ms -> 28.4ms` capture+encode, `0 KB` static screen bandwidth, `0.97 KB` active cursor deltas).

### Fixed
- Fixed Windows `--tls` via in-process `cryptography` fallback + `certutil` trust instructions, abrupt console-close cleanup (`CTRL_CLOSE_EVENT` / `SIGHUP`), LibreOffice Impress profile lock in All Slides thumbnail rendering, tablet slide-advance bounce-back during media/animations, remote preview dark-flash flicker, Black Screen safety outside fullscreen slideshows, single-pass offscreen highlighter blending, light-theme & OLED contrast bugs, toast swipe-exit jitter, and `QPushButton#FilterChip` / `QHeaderView` corner rendering in Qt 6.

## [1.3.1] - 2026-12-21

### Fixed
- Fixed the CI and release smoke tests asserting a non-existent top-level `platform` key in `slider --doctor --json` output (the key is `os.platform`), which failed the Linux CI job and would have failed the release wheel smoke test.
- Fixed `is_unix_socket_alive()` (`backends/linux_ydotool.py`) raising `AttributeError` on Windows Python builds that lack `socket.AF_UNIX`; it now returns `False`, and the ydotool lifecycle test runs cleanly on Windows.

## [1.3.0] - 2026-12-21

### Added
- **Multi-Touch Gestures & Tablet Remote Cockpit (Cross-Platform):** Upgraded the `remote` mode touchpad with **double-tap-and-drag**, a 1-tap **Drag** lock button (with automatic release on disconnect/mute/ban/blur/shutdown), **2-finger omnidirectional scrolling**, **native continuous optical pinch-to-zoom** (via virtual `/dev/uinput` precision touchpad emitting native Wayland `zwp_pointer_gesture_pinch` on Linux and pure-`ctypes` Win32 `InjectTouchInput` 2-finger pinch on Windows, with automatic `Ctrl+Wheel` / `Cmd+=/−` fallback), a persisted **Buttons** toggle to hide/show physical click buttons, **full-display + live cursor Remote previews** (Wayland `grim -c [-o <output>]`, X11 `root` + cursor overlay, Windows full monitor `rcMonitor` + `DrawIconEx` cursor, macOS `screencapture -C`), and an automatic side-by-side **Tablet Remote Layout** (`>= 768×520`) pairing a full-height uncropped live desktop preview with an ergonomic trackpad.
- **Fullscreen Web UI, SPA Navigation & Admin Polish:** Added automatic fullscreen entry on connect/first tap (`fullscreen.js`, plus iOS/Android standalone meta tags) with a compact topbar Enter/Exit fullscreen toggle and seamless SPA routing between `/` and `/admin` so fullscreen persists across route changes; removed the top `Swipe ◀ / ▶` pill and obsolete manual slide-total setter from the Slides drawer; enlarged the swipe-up Slides/Notes drawer and thumbnail grid on tablets; tightened segmented control containers (`All Slides | Notes`, `New Joiners`, `Remote Mode`); added a confirmation dialog before clearing server logs, clear (`✕`) buttons on Admin search inputs, and a connected-devices quick-pick dropdown in the Trusted MACs form alongside manual MAC entry; unified rounded sheet corners across all modals; extracted shared safe DOM/storage/tablist helpers (`dom_utils.js`); and refreshed all README screenshots.
- **Content-Addressed Deck Cache & Live Same-File Hot-Reload:** Upgraded `deck_cache_key()` (`deck_parsers.py`) to include a fast SHA-256 content digest alongside path/mtime/size, and updated `PresentationState` (`presentation.py`) to detect edits to an already-loaded presentation file (same filename, added/removed/edited slides) and hot-reload its slides, titles, speaker notes, and 960px thumbnails automatically across connected clients.
- **Visual On-Screen Laser Pointer & Fullscreen Per-Slide Slide Paint Overlay (`✎ Draw`):** Added a fullscreen interactive phone/tablet/desktop annotation canvas (`presenter_annotate.js`, `annotations.py`) with top swipe-down grab handle, live glowing **Laser**, **Pen**, and translucent **Highlighter** tools, 5-color palette, visual dot stroke-size selector, **Undo**, **Clear Slide**, **Clear All**, and per-slide ink persistence across slide switches, backed by click-through host screen overlays for Linux Wayland/X11 (`overlay_linux.py` via isolated `python -I` GTK3 + `GtkLayerShell`/Cairo) and Windows (`overlay_win32.py` via pure-`ctypes` 64-bit `UpdateLayeredWindow` + `gdiplus.dll`). Upgraded Presentation mode's slide-down **Laser** drawer to a full-height, pure visual-laser pointer pad (no OS cursor/clicks/scroll) and boosted slide thumbnails & live window previews to crisp 960px HD for tablets.
- **Opt-In Rehearsal Mode & Live Audience Q&A:** Added `--rehearsal` / `--target-minutes` (`rehearsal.py`) for per-slide timing, visit counts, live pacing gauge (`on_track`/`ahead`/`behind`), per-slide analytics modal, and CSV/JSON export; added `--qa` (`qa.py`) and live Admin Console toggles allowing even muted/view-only audience phones to submit rate-limited questions & upvote while presenters/admins Star, Mark Answered, Dismiss, or Clear questions in real time.
- **Zero-Dependency mDNS (`slider.local`) Discovery:** Added a built-in dual-stack IPv4/IPv6 RFC 6762 / DNS-SD multicast responder (`mdns.py`, on by default on LAN; `--no-mdns` / `--mdns-name`) with `AAAA`/`NSEC` negative-cache replies, §6.7 legacy unicast support, and Linux `avahi-publish` integration—never exposing the URL token—surfaced alongside the primary LAN IP URL in the plain banner, TUI Info card, `--doctor`, and Admin Invite modal.
- **Diagnostics & Frontend Verification Tooling:** Added machine-readable `--doctor --json` diagnostics, `slider debug-bundle` (exports a sanitized `0o600` bug-report ZIP with `doctor.json`, token-redacted server state, and logs), `--trace-events` (SSE/WS frame tracing that never logs raw typed text), a zero-dependency `node --test` frontend ES module unit test suite (`tests/js/*.test.mjs`, 30 tests), a JS static/security/asset-parity linter (`scripts/lint_js.mjs`), and `biome.json` configuration.

### Security
- Moved Linux `nmcli` hotspot WPA passphrases out of process `argv` by piping them via `stdin` to `nmcli connection edit` in `hotspot.py` (with `input_text` support in `_priv.py`).
- Replaced the inline `python -c` Linux AppIndicator helper with a standalone hardened module (`tray_appindicator.py`) launched via `python -I` with `0o700`/`0o600` temporary icon permissions and allowlisted stdout action commands.
- Hardened client roaming, IP lock, and moderation boundaries (`client_access.py`, `server.py`, `ws_handler.py`): restricted MAC-only roaming strictly to `ip_lock` (`authorized_ip`) when the previous IP is offline (never migrating `admin_ip` or hijacking session cookies), pinned active remote `admin_ip` and immediately evicted other remote WS/SSE sockets when re-enabling IP lock, derived Live Q&A client identities from server-bound `HttpOnly` cookies rather than caller-forged `Cookie` headers, redacted private speaker notes and ignored `force=1` preview bypasses for muted clients, blocked muted WebSocket `mu`/`zp`/`lz` frames, and enforced `math.isfinite` validation on pointer/pinch payloads.
- Hardened host-boundary, protocol, and packaging defenses: added RFC 6762 §6 1-second multicast throttling, per-source unicast caps, and LAN-source validation in `mdns.py`; scrubbed URL tokens, hotspot passphrases, and QR blocks from `daemon_server.log` and stripped `qa.items[*].client_id` in `slider debug-bundle` even when the server is stopped; extended `mask_token_in_text()` to redact bare tokens; enforced cumulative PPTX XML budgets across speaker-note parts, bounded Q&A upvote/cooldown structures, global annotation limits (`50,000` points / `80` slides), Linux `/tmp/.ydotool_socket` UID ownership checks, macOS `osascript` `--` argument termination, and explicit `WEB_ASSET_FILES` bundling in `scripts/build_exe.py` and `pyproject.toml`.
- Pinned all GitHub Actions in `ci.yml` and `release.yml` to verified commit SHAs, added `pip-audit` dependency auditing in CI and release workflows, added `CHANGELOG.md` entry checks on release tags, and added SLSA build provenance attestations (`actions/attest-build-provenance`) for release wheels, sdists, and standalone binaries.

### Fixed
- Fixed a shutdown race where already-open HTTP/1.1 keep-alive connections from connected phones could still trigger actions while the host awaited a Polkit firewall cleanup dialog: `SliderHTTPServer`, `RemoteRequestHandler`, and `ServerState` now reject requests with `503` and forcibly close active client sockets the instant shutdown begins.
- Fixed TLS WebSocket binary preview concurrency by draining per-client preview queues on the WebSocket handler's owning thread instead of performing concurrent cross-thread `SSL_write`/`SSL_read`, and replaced cross-thread `sock.close()` calls with `sock.shutdown(SHUT_RDWR)` (`presence.py`, `ws_handler.py`, `ws.py`).
- Fixed frozen PyInstaller Linux interpreter discovery and dual-pipe stdout/stderr draining in `overlay_linux.py` and `tray_appindicator.py`, bound 64-bit Win32 overlay APIs (`RegisterClassExW`/`UnregisterClassW`/message loop) with clean class unregistration in `overlay_win32.py`, and added null-pointer guards in Win32 GDI capture (`preview.py`).
- Fixed backend edge cases across deck, access, and CLI modules: clamped slide bounds (`1..9999`) with 10-second negative-cache backoff on unmatched windows (`presentation.py`), preserved banned client cookies across unbans (`client_access.py`), protected `WindowInspector` and mode snapshots with dedicated locks (`window_info.py`, `state.py`), suppressed plaintext banners/QR in `--_daemon-child` and closed decks on backend startup failure (`cli.py`), preserved `--hotspot-ifname` in Linux teardown (`hotspot.py`), and synced `_VALUE_TAKING_FLAGS` in `ctl.py`.
- Fixed frontend SPA, collaboration, and accessibility bugs: prevented `/` SSE state updates from leaking into `/admin` HUD/pills/timers; fixed Slide Paint SSE `begin` self-echo truncating active local strokes and Q&A broadcasts wiping local `upvoted` state; closed stale Admin modals and cleared sensitive DOM on `403` admin revocation or live mode switches; handled `expires_in_s === 0` and Escape dismissal cleanly in the Admin Transfer modal; coalesced quiet HTTP laser fallback; fixed tablet `#stage-notes-body` swipe conflicts, `.text-pill` icon spacing, `container-type: size` Slide Paint stage scaling, WCAG AA contrast on answered Q&A cards, roving tabindex and modal focus trapping/restoration (`getFocusableElements`), `aria-current="true"` on active slides, and dynamic `aria-labelledby` on the Slides/Notes drawer.

### Performance
- Accelerated RFC 6455 WebSocket payload unmasking using C-speed big-integer XOR (`ws.py`), cached persistent Win32 DIB/HDC/GDI+ surfaces across 60 Hz overlay frames (`overlay_win32.py`), and hoisted Win32 `ctypes` capture structs (`preview.py`).
- Eliminated redundant per-request ARP/MAC probing and unrecognized-UA fast-path misses (`client_access.py`, `client_info.py`), merged desktop-watcher capture and grayscale decoding into a single pass (`desktop_watcher.py`), added `force=1` preview cooldowns, and cached frontend canvas/laser bounding rects with `requestAnimationFrame` draw batching.

### Changed
- Modularized large backend and frontend files into focused collaborators while preserving full backwards compatibility:
  - `state.py` → `client_access.py`, `desktop_watcher.py`, `state.py`
  - `tui.py` → `tui_source.py`, `tui_logs.py`, `tui_views.py`, `tui.py`
  - `tray.py` → `tray_qr.py`, `tray_appindicator.py`, `tray.py`
  - `cli.py` → `cli_args.py`, `cli_doctor.py`, `cli.py`
  - `web/presenter.js` → `web/presenter_stage.js`, `web/presenter_drawer.js`, `web/presenter.js`
  - `web/admin.js` → `web/admin_log_panel.js`, `web/admin_modals.js`, `web/admin.js`
- Isolated WebSocket binary preview broadcasts in `presence.py` behind per-client bounded async send queues (`maxlen=2`) so one slow mobile client cannot stall frames for other connected phones.
- Simplified high-complexity functions, removed dead backend/frontend/test code, and enabled Ruff `C90` McCabe complexity budgets (`max-complexity = 18`) in `pyproject.toml`.
- Split monolithic `tests/test_server.py` into `test_server_http.py`, `test_server_auth.py`, `test_server_admin.py`, and `test_server_presentation.py` backed by shared fast helpers (`_server_helpers.py`), reduced full test-suite runtime ~7× (from ~29s to ~4s), expanded the suite to 283 Python + 30 JS tests (81% branch/statement coverage) including dedicated security and UI regression suites (`test_audit_regressions.py`, `tests/js/audit_regressions.test.mjs`), and bumped CI coverage threshold to 78%.

## [1.2.2] - 2026-12-16

### Fixed
- Fixed Wi-Fi IP roaming lockouts in IP-lock and first-join Admin modes: remote browsers now receive a session-scoped `HttpOnly` `slider_client` cookie (with same-MAC fallback) so if a phone switches Wi-Fi/DHCP IP mid-presentation, `authorized_ip` and first-join `admin_ip` migrate automatically while keeping unauthorized devices blocked and preventing banned clients from evading bans by changing IP.
- Added automatic `EventSource` backoff reconnection on `EventSource.CLOSED` and `window` `online` recovery in the Web UI (`presenter.js` / `app.js`) so the connection status dot recovers automatically after temporary Wi-Fi drops.

## [1.2.1] - 2026-12-16

### Fixed
- Fixed missing slide thumbnails and loading animations on Windows `.pptx` and `.pdf` decks (where `pdftoppm` is absent): added native PowerPoint COM slide JPEG export (`Slide.Export`) for `.pptx`, built-in Windows 10/11 WinRT `PdfDocument` rendering for `.pdf`/LibreOffice fallback, race-free `on_thumbs_ready` callback wiring in `load_deck()`, `thumbs_loading` SSE propagation, and loading spinner `z-index` layering in `presenter.css`.

## [1.2.0] - 2026-12-16

### Added
- Display Git commit hash alongside semantic version (`1.2.0 (<sha>)`) in `--version`, `--doctor`, startup banner, TUI header, Tray QR window, `slider status`, Web Admin Console, `/api/admin/state`, and PyInstaller standalone binaries (via bundled `_build_info.json` and pure-Python `.git/HEAD` reader).

### Security
- Replaced the `sock.bind()` local-host check in `network.py` with kernel interface enumeration (`getifaddrs` / `getaddrinfo`), preventing `net.ipv4.ip_nonlocal_bind=1` from spoofing local host status.
- Added shared `_security.py` utilities: UTF-8-safe constant-time comparison (`const_eq`), ANSI/OSC/CSI terminal escape sanitization across TUI/CLI/logs, `TokenRedactingFilter` on logger/handlers plus token redaction (`/<token>`) in `cli.py`, `server.py`, `tray.py`, and `log_buffer.py`, IPv6 URL bracketing, and shared atomic `0o600` JSON writes.
- Hardened HTTP, SSE, and WebSocket servers with global and per-IP concurrent connection caps (`MAX_CONCURRENT_CONNECTIONS`, `MAX_CONCURRENT_PER_IP`, `MAX_WS_PER_IP`, `MAX_SSE_PER_IP`), TLS handshake timeouts (`10s`), `Sec-Fetch-Site` cross-site rejection, `Transfer-Encoding` rejection on JSON endpoints, `base-uri 'none'; form-action 'self'` CSP, RFC 6455 control-frame/fragmentation bounds, WebSocket `OP_PING` liveness checks, and `slider_admin` cookie naming (with legacy `ps_admin` read compatibility).
- Revoked explicit unmute exemptions (and restored `muted` join policy where applicable) when untrusting a client MAC in `ServerState.trust_client()`.
- Hardened `.pptx`/`.odp` deck XML parsing against XXE/DOCTYPE expansion and streaming ZIP bombs, required pinned TLS SHA-256 fingerprints in `ctl.py`, moved detached daemon secret flags to child environment variables, opened `--log-file` and daemon `server.log` with `0o600` (`O_NOFOLLOW`), and made `_priv.py` fail fast if `pkexec`/`sudo` is missing.

### Fixed
- Fixed `LogBufferHandler` lock-free rotating spool files, $O(N)$ streaming log export, Windows temp-dir finalizer cleanup, and `Subscription.push(None)` shutdown delivery under full queues.
- Fixed `ServerState.authorize()` first-admin/join-policy TOCTOU race, ban-time SSE disconnection and pending transfer cancellation, unmuting individually muted clients under global mute, atomic `_ModeSnapshot` live mode switching, `PointerCoalescer` click-before-move ordering, `PreviewCache` concurrent capture coalescing and matched ETag `304` responses, and `PresentationState` parsed slide preservation and close/load races.
- Fixed Admin Console log race conditions (`AbortController` + request sequence + **Load newer** paging), stale `"Loading..."` text node in Clients list reconciliation (`childNodes`), `403` revocation handling, lazy raw JSON formatting, authoritative `is_blacked` sync, `WakeLockSentinel` tracking/release, modal Back-button history sync, coarse touch targets (`>= 44px`), and iOS input auto-zoom prevention.
- Fixed Linux `ydotoold` stderr pipe drain and GNOME/KDE Wayland non-ASCII clipboard fallback, macOS HID `NSSystemDefined` media keys and UTF-16 surrogate pair chunking, `_SystemAppIndicatorTray` startup cleanup and monotonic status refresh, Windows pre-existing hotspot preservation, `--log-file` `FileHandler` cleanup on CLI exit (`WinError 32`), Windows `\\?\` symlink normalization in deck discovery, POSIX split escape/UTF-8 buffering in TUI (`tui_console.py`), and runtime `assert` statements for `python -O` safety.

### Changed
- Extracted `src/slider/_security.py` and `src/slider/tui_console.py`, removed dead code (`_was_in_presentation`, `_count_pdf_pages`, `exportLogsToBlob`), tightened Ruff (`PERF`, `S`) and Mypy (`disallow_untyped_defs`, `warn_return_any`), added `Makefile` + `tests/conftest.py`, and upgraded GitHub Actions with least-privilege permissions, pip caching, `mypy src scripts`, `python -O` tests, and `twine check`.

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
