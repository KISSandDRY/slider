# Security Policy & LAN Threat Model

## Threat Model & Trust Boundaries

**Slider** exposes an HTTP/WebSocket remote control server on a local network (`0.0.0.0:41458` by default) that translates browser actions into desktop mouse, keyboard, and media events on the host machine.

- **Intended environment:** Trusted local Wi-Fi networks or peer-to-peer phone hotspots.
- **Not designed for direct public-internet exposure:** Do not port-forward Slider to the public internet without a reverse proxy/VPN and `--tls-cert`/`--tls-key`.

## Built-in Security Controls

1. **Per-session URL token (`const_eq` / `secrets.compare_digest`):**
   - Every server session generates a cryptographically random URL token unless explicitly overridden via `--token` (validated to safe URL/cookie characters `[A-Za-z0-9._~-]{1,128}`), and `--random-port` optionally binds a randomized unused high TCP port instead of default `41458`.
   - Path verification uses UTF-8-safe constant-time comparison (`const_eq`), and raw tokens are masked as `/<token>` in logs, CLI banners/buffers, debug bundles, and omitted from unauthenticated endpoints and mDNS TXT/SRV/PTR records.
   - Repeated invalid token attempts from an IP are temporarily rate-limited with `HTTP 429`.
   - Detached background launches pass `--token`, `--admin-password`, and `--transfer-password` via child environment variables rather than `argv` so secrets do not appear in process tables.
   - The Linux GTK3 screen overlay (`overlay_linux.py`) runs as a standalone module under isolated mode (`python -I`).

2. **First-device IP Lock, Roaming & Default Join Policy:**
   - By default (`lock_ip = true`), the server automatically locks to the **first non-loopback device** that opens the valid URL, rejecting other LAN devices unless `--no-ip-lock` is enabled or unlocked by the Admin Console. Re-enabling IP lock pins the active remote admin (when unset) and immediately disconnects non-authorized remote WebSocket/SSE streams.
   - Remote browsers receive a session-scoped `HttpOnly` `slider_client` cookie so legitimate phones can roam across DHCP/Wi-Fi IP changes without losing control; MAC-only fallback roaming is restricted strictly to `ip_lock` (`authorized_ip`) when the previous IP is offline and never migrates `admin_ip` or hijacks session cookies.
   - In multi-device sessions (`--no-ip-lock`), `--join-policy` (`allow`, `viewer`, `muted`, `reject`) lets presenters keep newcomers view-only or reject extra devices completely, while `TrustStore` optionally allowlists verified MAC addresses (`--trust-store` / `--no-trust-store`).
   - **MAC Address Discovery & Non-Authentication Boundary:** Hardware MAC addresses and IEEE OUI vendor decoding (`mac_oui.py`) are strictly best-effort L2 LAN-segment diagnostic hints. MAC addresses are unavailable across routed subnets, VPNs, IPv6/loopback interfaces, or OS-restricted ARP tables, and modern iOS/Android devices routinely emit locally administered randomized MACs. Slider **never** treats a MAC address as an authentication credential, authorization boundary, or unique security identity (URL tokens, Join PINs, and `HttpOnly` session cookies enforce access), and exported reports strip IP/MAC addresses whenever PII redaction is enabled.

3. **Transport Encryption (On by Default; `--tls` / `--no-tls` / `--tls-cert` / `--tls-key`):**
   - HTTPS/WSS is enabled by default using a persistent user-local LAN CA (`~/.config/slider/tls/ca.pem` / `%APPDATA%\slider\tls\ca.pem`, `0o600`, bypassed in `--zero-trace`) that signs a cached 30-day leaf certificate (displaying its SHA-256 fingerprint on startup and in the GUI TLS Lock dialog for visual verification). Slider never modifies the host OS trust store silently; users can optionally download the CA via `GET /<token>/api/tls/ca.crt` or opt out to plain HTTP/WS via `--no-tls`.
   - For trusted CA certificates (e.g., Let's Encrypt or `mkcert`), pass `--tls-cert <fullchain.pem>` and `--tls-key <privkey.pem>`.

4. **Admin Console Isolation (`/<token>/admin` & `/api/admin/*`):**
   - `--admin-mode first` (default): grants Admin Console control only to loopback (`127.0.0.1`/`::1`) and the first connected device; timed role transfers include optional `--transfer-password` verification and automatic expiry/cancellation if the target leaves.
   - `--admin-mode password` (`--admin-password`): requires explicit password authentication via `HttpOnly; SameSite=Strict` cookies (plus `Secure` under TLS) backed by bounded TTL sessions and `HTTP 429` brute-force lockouts.

5. **Browser, Transport & Cross-Origin Hardening:**
   - All served pages enforce `Content-Security-Policy` (`default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self' ws: wss:; base-uri 'none'; form-action 'self'; object-src 'none'; frame-ancestors 'none'`), `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, and `Cache-Control: no-store`.
   - `POST` requests and WebSocket upgrades validate `Origin` and `Sec-Fetch-Site` against the active `Host` and TLS scheme to block Cross-Site WebSocket Hijacking (CSWSH) and CSRF.
   - Concurrent HTTP/TLS connections, SSE streams, and WebSockets enforce bounded caps, TLS handshake timeouts, RFC 6455 control/fragmentation limits, and terminal escape-sequence sanitization for client-supplied metadata.

6. **Session-Scoped Firewall & Outbound Silence:**
   - `firewalld` and `iptables` integrations create **session-scoped runtime rules** (never `--permanent`) and clean them up on exit; note that `ufw` and Windows Defender Firewall rules are added and explicitly deleted on clean shutdown (if the host crashes or loses power abruptly, remove the rule manually via the printed command).
   - LAN IP discovery inspects `/proc/net/route` and kernel interface enumeration (`getifaddrs`) on POSIX before any socket probes so outbound application firewalls (such as OpenSnitch) are not triggered and `ip_nonlocal_bind` cannot spoof local host identity.

7. **Safe Document Parsing, Speaker Privacy, Live Q&A, Screen Overlay & mDNS:**
   - `.pptx` and `.odp` archive parsers enforce per-entry and cumulative uncompressed XML size caps (including speaker-note parts), streaming read limits, compression-ratio zip-bomb guards, and Expat `DOCTYPE`/entity rejection.
   - Speaker notes are served only to authorized, unmuted clients (redacted for muted/view-only phones) and never injected onto the host display; muted clients are also blocked from `force=1` preview bypasses and WebSocket pointer/pinch/laser input frames.
   - Opt-in Live Q&A (`--qa`) derives per-client identity from server-bound `HttpOnly` cookies (never raw caller-forged `Cookie` headers), allows unmuted `viewer` clients holding a valid session token to submit and upvote questions while explicitly blocking **muted** clients (`423`) from Q&A submissions, upvotes, and reactions. It enforces per-client cooldowns (`10s`, bounded tracking), per-client active caps (`5`), total queue caps (`150`), per-item upvote caps (`2,048`), text length/control-char sanitization, and admin/moderator triage. Rehearsal CSV exports neutralize spreadsheet formula prefixes (`=`, `+`, `-`, `@`).
   - Screen overlay coordinates and stroke batches are strictly clamped (`[0.0, 1.0]`), finite-validated, color-validated (`#rrggbb`), and bounded (`200` strokes/slide, `600` points/stroke, `80` slides, `50,000` total points); held mouse buttons and active laser dots auto-release on WebSocket disconnect, mute, ban, or shutdown.
   - Zero-dependency mDNS (`mdns.py`) enforces RFC 1035 compression-pointer cycle/bounds guards, RFC 6762 §6 per-second multicast throttling, per-source unicast caps, LAN-source checks on incoming UDP packets, and automatic `.local` collision resolution (`slider.local` → `slider-2.local` .. `slider-9.local`), never runs during `--doctor`, and never advertises URL tokens over multicast.
   - **RFC 6762 LAN Spoofing & Enterprise Trade-offs:** Multicast DNS is unauthenticated by design — any peer on the same broadcast domain can observe that a Slider host is active or answer `.local` lookups with a spoofed IP. As of v2.0.0, mDNS is **off by default** (`enable_mdns = false`); opt in via `--mdns`, `enable_mdns = true`, or the runtime **mDNS** toggle. URL tokens are never included in mDNS packets, and pairing `--tls` (verifying the SHA-256 certificate fingerprint) blocks MITM impersonation.
   - **Role-Based Access & Host Supremacy:** Slider enforces a strict **Single-Admin** model with a 1-use Admin QR invite (2nd scan rejected with `admin_already_claimed` until Host Reset Admin or >= 5 minutes of continuous Admin offline disconnect). Local **Host** surfaces (CLI, TUI, Qt GUI, and loopback Web Admin) hold supremacy and can mute, kick, ban, demote, or block drawing for any remote client including the active remote Admin. Capabilities are separated across `admin` (full control, exempt from Join PIN kick when enabling/updating PIN), `moderator` (strictly Q&A approval/decline/triage only — never client mute/ban/kick, paint wipe, server, mode, token, trust, or role-transfer controls), `presenter` (live deck, pointer, media, laser, rehearsal, notes, handoff), and `viewer` (read-only stage + Q&A + reactions, no speaker notes). Role invite URLs (`/<token>/join/<code>`) use per-session opaque secrets verified in constant time (`const_eq`) and never accept unauthenticated `?role=` privilege escalation.
   - `slider debug-bundle` writes `0o600` archives, strips `qa.items[*].client_id` and active Join PINs, includes a `RECOVERY.txt` checklist, and scrubs URL tokens, hotspot passphrases, and QR blocks from `daemon_server.log` even when the server is stopped.
   - **Auto-Purge & Zero-Trace Public-PC Mode (`--purge-on-exit` / `--zero-trace`):** Use `--purge-on-exit` to wipe Q&A items, ink strokes, and buffered logs automatically on shutdown. On shared/public room computers, pass `--zero-trace` to disable disk thumbnail caching, persistent TLS CA writes, `session.json`, log disk spools, persistent trust stores, and GUI preferences, and wipe all session data on exit; run `slider purge-traces` anytime to remove any prior local Slider files.
   - **Opt-In Update Checks:** The PySide6 Desktop GUI includes an opt-in **Check GitHub Releases** toggle that is **disabled by default** and never initiates outbound internet traffic unless explicitly enabled or clicked by the user (strictly HTTPS to `api.github.com`).

8. **Strict HMAC-SHA256 Local REST & Outgoing Webhooks (`/api/v1/local/*`):**
   - Local automation endpoints (`status`, `action`, `webhooks`) are restricted exclusively to loopback (`127.0.0.1` / `::1`; non-loopback callers receive `403 loopback_only`) and require strict HMAC-SHA256 request signatures (`X-Slider-Timestamp` within `±60s` + `X-Slider-Signature: sha256=<hex>` over `<timestamp>.<METHOD>.<path>.<body>`) using `--webhook-secret` (or the session `ctl_secret` when unset). Unsigned requests — including requests carrying only `X-Slider-Ctl` — are rejected with `401 invalid_signature`.
   - Outgoing webhook URLs are validated strictly to `http://`/`https://` without control characters, delivered asynchronously off the request hot path with bounded queues and short timeouts, and signed with `X-Slider-Signature: sha256=<hex>`. Detached background launches pass `--webhook-secret` via the `SLIDER_WEBHOOK_SECRET` environment variable rather than `argv`.

## Signed Installers, Notarization & Release Integrity Verification

Every tagged GitHub Release publishes:
- `SHA256SUMS.txt` and `release-manifest.json` (SHA-256 digests and sizes for every wheel, tarball, standalone binary, and SBOM).
- `sbom-cyclonedx.json` (CycloneDX 1.5 Software Bill of Materials) alongside `pip-audit` vulnerability scans in CI.
- Signed GitHub **SLSA Build Provenance Attestations** (`actions/attest-build-provenance`).

### Verifying Release Downloads

```bash
# Verify SHA-256 checksums (Linux/macOS; on Windows PowerShell use Get-FileHash)
sha256sum -c SHA256SUMS.txt

# Verify GitHub build provenance attestation (requires GitHub CLI `gh`)
gh attestation verify slider-v*.exe --repo KISSandDRY/slider
```

### Code Signing Guidance for Custom/Enterprise Distributions

- **Windows (Authenticode):** Sign the built `.exe` with an EV/OV code-signing certificate and RFC 3161 timestamp server before distributing:
  ```powershell
  signtool.exe sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /a dist\slider-v*.exe
  signtool.exe verify /pa /v dist\slider-v*.exe
  ```
- **macOS (Developer ID & Notarization):** Sign with Hardened Runtime (`--options runtime`) and notarize via `xcrun notarytool`:
  ```bash
  codesign --force --deep --options runtime --timestamp --sign "Developer ID Application: <Org>" dist/slider-v*-macos-*
  ditto -c -k --keepParent dist/slider-v*-macos-* slider-macos.zip
  xcrun notarytool submit slider-macos.zip --keychain-profile "AC_PASSWORD" --wait
  ```

## Reporting a Vulnerability

If you discover a security issue (for example: auth bypass, path traversal, privilege escalation, WebSocket origin bypass, or command injection):

1. Do **not** open a public issue containing exploit details or captured secrets/tokens.
2. Report it privately through GitHub's **Security Advisories** (**Security → Advisories → Report a vulnerability**) on the repository, including affected OS/version, reproduction steps, and potential impact.
