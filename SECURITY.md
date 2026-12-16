# Security Policy & LAN Threat Model

## Threat Model & Trust Boundaries

**Slider** exposes an HTTP/WebSocket remote control server on a local network (`0.0.0.0:41458` by default) that translates browser actions into desktop mouse, keyboard, and media events on the host machine.

- **Intended environment:** Trusted local Wi-Fi networks, peer-to-peer phone hotspots, or the built-in temporary `--hotspot` network.
- **Not designed for direct public-internet exposure:** Do not port-forward Slider to the public internet without a reverse proxy/VPN and `--tls-cert`/`--tls-key`.

## Built-in Security Controls

1. **Per-session URL token (`secrets.compare_digest`):**
   - Every server session generates a cryptographically random URL token unless explicitly overridden via `--token`, and `--random-port` optionally binds a randomized unused high TCP port instead of default `41458`.
   - Path verification uses constant-time comparison (`secrets.compare_digest`), and raw tokens are masked as `/<token>` in logs and omitted from unauthenticated endpoints.
   - Repeated invalid token attempts from an IP are temporarily rate-limited with `HTTP 429`.

2. **First-device IP Lock & Default Join Policy:**
   - By default (`lock_ip = true`), the server automatically locks to the **first non-loopback device** that opens the valid URL, rejecting other LAN devices unless `--no-ip-lock` is enabled or unlocked by the Admin Console.
   - In multi-device sessions (`--no-ip-lock`), `--join-policy` (`allow`, `muted`, `reject`) lets presenters keep newcomers view-only or reject extra devices completely, while `TrustStore` optionally allowlists verified MAC addresses (`--trust-store` / `--no-trust-store`).

3. **Transport Encryption (`--tls` / `--tls-cert` / `--tls-key`):**
   - Pass `--tls` on untrusted Wi-Fi networks to wrap HTTP, SSE, and WebSockets in HTTPS/WSS using an ephemeral ECDSA self-signed certificate generated via `openssl` (displaying its SHA-256 fingerprint on startup for visual verification).
   - For trusted CA certificates (e.g., Let's Encrypt or `mkcert`), pass `--tls-cert <fullchain.pem>` and `--tls-key <privkey.pem>`.

4. **Admin Console Isolation (`/<token>/admin` & `/api/admin/*`):**
   - `--admin-mode first` (default): grants Admin Console control only to loopback (`127.0.0.1`/`::1`) and the first connected device; timed role transfers include optional `--transfer-password` verification and automatic expiry/cancellation if the target leaves.
   - `--admin-mode password` (`--admin-password`): requires explicit password authentication via `HttpOnly; SameSite=Strict` cookies (plus `Secure` under TLS) backed by bounded TTL sessions and `HTTP 429` brute-force lockouts.

5. **Browser & Cross-Origin Hardening:**
   - All served pages enforce `Content-Security-Policy` (`default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'`), `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, and `Cache-Control: no-store`.
   - `POST` requests and WebSocket upgrades validate `Origin` / `Sec-Fetch-Site` against the active `Host` and TLS scheme to block Cross-Site WebSocket Hijacking (CSWSH) and CSRF.

6. **Session-Scoped Firewall & Outbound Silence:**
   - Firewall integrations only add **temporary, session-scoped rules** (never `--permanent`) and clean them up on exit.
   - LAN IP discovery inspects `/proc/net/route` and interface addresses on Linux before making any socket probes so outbound application firewalls (such as OpenSnitch) are not triggered.

7. **Safe Document Parsing & Speaker Privacy:**
   - `.pptx` and `.odp` archive parsers enforce uncompressed XML size caps (`16 MiB`), compression-ratio zip-bomb guards, and external-entity-safe parsing (`xml.etree.ElementTree`).
   - Speaker notes are served only to authorized clients and never injected onto the host display.

## Reporting a Vulnerability

If you discover a security issue (for example: auth bypass, path traversal, privilege escalation, WebSocket origin bypass, or command injection):

1. Do **not** open a public issue containing exploit details or captured secrets/tokens.
2. Report it privately through GitHub's **Security Advisories** (**Security → Advisories → Report a vulnerability**) on the repository, including affected OS/version, reproduction steps, and potential impact.
