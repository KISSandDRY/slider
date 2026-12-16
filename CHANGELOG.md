# Changelog

All notable changes to **Phone Slider** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (and PEP 440 for pre-releases).

## [Unreleased]

## [1.0.0] - 2026-12-16

### Added
- Cross-platform mobile web remote profiles (`presentation`, `remote`/`touchpad`, `simple`, `media`, `navigation`) plus custom `.toml`/`.json` layouts.
- Native OS input backends for Linux Wayland (`ydotool` + auto-managed `ydotoold`, `wtype`), Linux X11 (`xdotool`), Windows (`ctypes` `SendInput`), macOS (`ctypes` CoreGraphics `CGEvent` + `osascript`), and `mock` dry-run mode.
- Presentation HUD with auto-discovery (`.pptx`, `.odp`, `.pdf`, Windows PowerPoint COM, Linux `/proc` & Firefox/Chrome tabs), event-driven live window previews (`grim`, `import`, Win32 `BitBlt`/`StretchBlt`, `screencapture`) with `ETag` caching and synced black-screen state.
- Swipeable unified **All Slides & Speaker Notes** drawer and mobile swipe-down **Laser Pointer** overlay.
- Desktop Remote (`remote` profile) with WebSocket coalesced mouse/scroll streaming, adaptive binary preview frames during active gestures, natural/regular scroll toggle, persisted cursor speed, and multilingual mobile keyboard (`⌨ Keys`) with clipboard fallback.
- Dedicated Admin Console (`/<token>/admin`) with `first` and password auth modes, live profile switching (`presentation`, `remote`, `media`, `navigation`, `simple`) synced in real time to connected phones, client identity telemetry (hostname, MAC, online/left presence), Mute/Mute-All/Ban moderation, timed admin transfer dialog, persistent MAC trust store, join policies (`allow`, `muted`, `reject`), Share QR modal, and searchable server log export.
- Optional LAN HTTPS/WSS (`--tls` auto self-signed ECDSA cert or custom `--tls-cert`/`--tls-key` PEM files), temporary hotspot with internet passthrough (`--hotspot`), session-scoped firewall port helpers (`firewalld`, `ufw`, `nftables`, `iptables`, Windows Defender Firewall), and pure-Python terminal QR encoder.
- Single-source-of-truth versioning loaded from `pyproject.toml` / installed metadata, automated GitHub Releases workflow on `v*` tags, pre-compressed/gzip static assets, `touch_fast()` authorization hot path for enriched clients, background thumbnail signature pre-warming, and optimized BMP/grayscale frame matching.
