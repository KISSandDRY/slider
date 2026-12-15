"""TLS/HTTPS certificate helpers supporting custom PEM certs and ephemeral LAN HTTPS."""

from __future__ import annotations

import base64
from collections.abc import Callable
import contextlib
from dataclasses import dataclass
import hashlib
import ipaddress
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile


class TlsError(Exception):
    """Raised when TLS configuration or certificate generation fails."""


@dataclass(slots=True)
class TlsConfig:
    """Resolved TLS server configuration and optional ephemeral cert cleanup."""

    cert_path: Path
    key_path: Path
    is_self_signed: bool
    sha256_fingerprint: str
    _temp_dir: tempfile.TemporaryDirectory[str] | None = None

    def create_ssl_context(self) -> ssl.SSLContext:
        """Build a hardened ``ssl.SSLContext`` for ``PhoneSliderHTTPServer``."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if hasattr(ssl, "OP_NO_COMPRESSION"):
            ctx.options |= ssl.OP_NO_COMPRESSION
        try:
            ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))
        except (OSError, ssl.SSLError) as exc:
            raise TlsError(f"Failed to load TLS certificate/key: {exc}") from exc
        return ctx

    def cleanup(self) -> None:
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None


def compute_pem_sha256(cert_path: Path) -> str:
    """Compute a colon-separated SHA-256 fingerprint from the first certificate in a PEM file."""
    text = cert_path.read_text(encoding="utf-8", errors="replace")
    b64_lines: list[str] = []
    in_cert = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == "-----BEGIN CERTIFICATE-----":
            in_cert = True
            continue
        if stripped == "-----END CERTIFICATE-----":
            break
        if in_cert:
            b64_lines.append(stripped)
    if not b64_lines:
        raise TlsError(f"No X.509 certificate block found in {cert_path}.")
    try:
        der = base64.b64decode("".join(b64_lines), validate=True)
    except ValueError as exc:
        raise TlsError(f"Malformed PEM certificate in {cert_path}: {exc}") from exc
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def _san_entries(lan_ip: str) -> str:
    entries = ["IP:127.0.0.1", "DNS:localhost"]
    if lan_ip and lan_ip not in ("0.0.0.0", "::", "127.0.0.1"):
        try:
            addr = ipaddress.ip_address(lan_ip)
            entries.insert(0, f"IP:{addr}")
        except ValueError:
            if all(c.isalnum() or c in ".-" for c in lan_ip):
                entries.insert(0, f"DNS:{lan_ip}")
    return ",".join(entries)


def prepare_tls_config(
    *,
    tls_enabled: bool,
    tls_cert: str | None = None,
    tls_key: str | None = None,
    lan_ip: str = "127.0.0.1",
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> TlsConfig | None:
    """Validate explicit PEM certs or generate a temporary self-signed ECDSA LAN cert."""
    if tls_cert or tls_key:
        if not (tls_cert and tls_key):
            raise TlsError("Both --tls-cert and --tls-key must be provided together.")
        cert_path = Path(tls_cert)
        key_path = Path(tls_key)
        if not cert_path.is_file():
            raise TlsError(f"TLS certificate file not found: {cert_path}")
        if not key_path.is_file():
            raise TlsError(f"TLS private key file not found: {key_path}")
        fp = compute_pem_sha256(cert_path)
        cfg = TlsConfig(
            cert_path=cert_path,
            key_path=key_path,
            is_self_signed=False,
            sha256_fingerprint=fp,
        )
        cfg.create_ssl_context()
        return cfg

    if not tls_enabled:
        return None

    openssl_bin = which("openssl")
    if not openssl_bin:
        raise TlsError(
            "Automatic --tls requires 'openssl' in PATH (or supply --tls-cert and --tls-key)."
        )

    temp_dir = tempfile.TemporaryDirectory(prefix="phone_slider_tls_")
    try:
        cert_path = Path(temp_dir.name) / "cert.pem"
        key_path = Path(temp_dir.name) / "key.pem"
        san = _san_entries(lan_ip)
        res = run(
            [
                openssl_bin,
                "req",
                "-x509",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                "-nodes",
                "-keyout",
                str(key_path),
                "-out",
                str(cert_path),
                "-days",
                "7",
                "-subj",
                "/CN=Phone Slider LAN",
                "-addext",
                f"subjectAltName={san}",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10.0,
            check=False,
        )
        if res.returncode != 0 or not cert_path.is_file() or not key_path.is_file():
            err = (res.stderr or b"").decode(errors="replace").strip()
            raise TlsError(
                f"openssl failed to generate self-signed certificate: {err or res.returncode}"
            )
        with contextlib.suppress(OSError):
            os.chmod(key_path, 0o600)
        fp = compute_pem_sha256(cert_path)
        cfg = TlsConfig(
            cert_path=cert_path,
            key_path=key_path,
            is_self_signed=True,
            sha256_fingerprint=fp,
            _temp_dir=temp_dir,
        )
        cfg.create_ssl_context()
        return cfg
    except Exception:
        temp_dir.cleanup()
        raise


def wrap_server_socket(sock: socket.socket, tls_config: TlsConfig) -> ssl.SSLSocket:
    """Wrap a listening server socket with a configured TLS context."""
    ctx = tls_config.create_ssl_context()
    return ctx.wrap_socket(sock, server_side=True)
