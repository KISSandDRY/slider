# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

- **Primary users:** Presenters (speakers, lecturers, engineers) running slides, PDFs, or desktop apps on a laptop/workstation who want fast, reliable remote control from a phone on the same Wi-Fi or a temporary hotspot.
- **Secondary users:** Co-presenters sharing a single host session (`--no-ip-lock`), desktop/couch users controlling media playback or cursor movement (`media`, `navigation`, `remote`), and technical users authoring custom `.toml`/`.json` key-binding remotes.

## Product Purpose

**Slider** turns any phone browser into a local Wi-Fi remote for presentations, media, cursor input, and custom keyboard shortcuts—paired with a cross-platform Python 3.11+ CLI host. Success means scanning a terminal QR code and controlling a presentation within seconds without installing a phone app, creating an account, leaking telemetry, or leaving permanent firewall changes behind.

## Positioning

Unlike commercial phone remotes that require paired mobile apps, cloud relays, accounts, or heavy dependencies, Slider runs locally out of the box using the Python 3.11+ standard library, generates its own terminal QR code, manages Wayland `ydotoold` automatically, discovers live slide/window state across LibreOffice Impress/PowerPoint COM/OnlyOffice/PDF viewers/browsers, and can spin up a temporary `--hotspot` when institutional Wi-Fi blocks peer devices.

## Operating Context

- **Primary setting:** Lecture halls, conference stages, meeting rooms, classrooms, and dimmed presentation venues where the host runs Linux (Wayland/X11), Windows, or macOS and the presenter holds a phone in one hand.
- **Desktop targets:** Presentation software (PowerPoint, LibreOffice Impress, OnlyOffice, Google Slides/browsers, Okular/Evince/Zathura PDF readers) as well as general media players and desktop cursor control.
- **Startup ritual:** `slider` (or `python main.py`) opens the Interactive Terminal UI with connection URL, QR code, live logs, and client moderation, with `-d`/`--background`, `--tray`, and `--doctor` diagnostics built in.

## Capabilities and Constraints

- **Built-in modes:** `presentation` (default; active window HUD, dynamic `Slide X / Y` tracking, Jump to Slide & 960px All Slides/Speaker Notes drawer, automatic 3-pane Tablet Presenter Stage, content-hashed deck cache with live same-file hot-reload, visual on-screen Laser Pointer & fullscreen per-slide Slide Paint overlay, opt-in Rehearsal pacing & Live Audience Q&A), `simple`, `media`, `navigation`, and `remote` (alias `touchpad`; full-display + live cursor desktop preview, side-by-side Tablet Remote cockpit, multi-touch trackpad with double-tap/lock drag, 2-finger omnidirectional scroll, native optical pinch-to-zoom, natural/regular scroll toggle, toggleable click buttons, and pop-out multilingual mobile keyboard).
- **Custom layouts:** User-defined `.toml` / `.json` action buttons, colors, sizes, and key combinations (`--config`).
- **Event-driven sync & discovery:** Fullscreen-preserving SPA (`/` ↔ `/admin`), SSE event stream (`/<token>/api/events`), zero-wakeup idle desktop watcher, dirty-flag/ETag preview cache, per-client bounded WebSocket preview queues, and zero-dependency `slider.local` mDNS discovery.
- **Dependency discipline:** Prefer the Python 3.11+ standard library (`dependencies = []` in `pyproject.toml`); only add third-party runtime dependencies when clearly justified, keeping optional extras (`[qr]`, `[preview]`, `[tray]`) and dev tools graceful when absent.
- **Security & firewall invariants:** Constant-time token verification (`secrets.compare_digest`), optional first-IP lock with `HttpOnly` roaming cookies (`--no-ip-lock` disables), dedicated Admin Console (`/<token>/admin`) in `first` or `password` mode, strict response headers (`no-store`, `nosniff`, `no-referrer`, CSP), session-scoped temporary firewall rules only (no `--permanent`), and silent OpenSnitch-friendly network detection.

## Brand Commitments

- **Product name:** Slider (`slider`), licensed under GPL-3.0-or-later.
- **Existing identity asset:** Split blue/green dual-arrow SVG app icon at `src/slider/web/favicon.svg`.
- **Voice:** Direct, utility-first, technical clarity with plain-language diagnostics and explicit error messages.

## Evidence on Hand

- Product documentation and CLI guide: `README.md`, `CONTRIBUTING.md`, `AGENTS.md`
- Web application surface: `src/slider/web/index.html`, `src/slider/web/style.css`, `src/slider/web/app.js`, `src/slider/web/favicon.svg`
- Reference mode screenshots: `docs/screenshots/presentation.png`, `docs/screenshots/simple.png`, `docs/screenshots/media.png`, `docs/screenshots/navigation.png`, `docs/screenshots/remote.png`, `docs/screenshots/admin.png`
- Runnable diagnostics command: `python main.py --doctor`

## Product Principles

1. **Zero-install phone access:** Never require a native mobile app, account, or internet connection to control slides on a local network.
2. **Stage-ready reliability:** Optimize for instant first interaction, clear action feedback, and non-blocking host execution so slide transitions never hitch.
3. **Ephemeral security by default:** Treat every session as untrusted-network exposed—require random URL tokens, isolate debug/host telemetry by default, and leave zero permanent firewall or daemon side effects on exit.
4. **Cross-platform parity & stdlib resilience:** Keep core workflows working smoothly across Linux (Wayland/X11), Windows, and macOS without external runtime dependencies.

## Accessibility & Inclusion

- Preserve reliable one-handed portrait operation and generous, unambiguous touch targets suitable for dimmed rooms and high-pressure speaking environments.
- Maintain clear ARIA labels, live status updates, dialog/close semantics, and readable control contrast across all built-in remote modes.
