"""TLS/HTTPS certificate helpers supporting custom PEM certs and ephemeral LAN HTTPS."""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import importlib.util
import ipaddress
import logging
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile

logger = logging.getLogger(__name__)


class TlsError(Exception):
    """Raised when TLS configuration or certificate generation fails."""


@dataclass(slots=True)
class TlsConfig:
    """Resolved TLS server configuration and optional ephemeral cert cleanup."""

    cert_path: Path
    key_path: Path
    is_self_signed: bool
    sha256_fingerprint: str
    tls_backend: str = "custom"
    _temp_dir: tempfile.TemporaryDirectory[str] | None = None

    def create_ssl_context(self) -> ssl.SSLContext:
        """Build a hardened ``ssl.SSLContext`` for ``SliderHTTPServer``."""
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


def has_cryptography_backend() -> bool:
    """Return True if the ``cryptography`` library is importable for in-process TLS certs."""
    return importlib.util.find_spec("cryptography") is not None


def format_windows_trust_instructions(cert_path: Path) -> str:
    """Return copy-pasteable Windows CurrentUser Root trust import/removal commands."""
    return (
        "Windows trust-store (optional, to silence local browser warnings):\n"
        f'  Import: certutil -user -addstore Root "{cert_path}"\n'
        '  Remove: certutil -user -delstore Root "Slider LAN"'
    )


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


def _collect_san_lists(
    lan_ip: str, extra_dns_names: Sequence[str] = ()
) -> tuple[list[ipaddress.IPv4Address | ipaddress.IPv6Address], list[str]]:
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    dns_names: list[str] = []

    def _add_ip(raw: str) -> None:
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            return
        if addr not in ips:
            ips.append(addr)

    def _add_dns(raw: str) -> None:
        clean = raw.strip().rstrip(".")
        if clean and all(c.isalnum() or c in ".-" for c in clean) and clean not in dns_names:
            dns_names.append(clean)

    if lan_ip and lan_ip not in ("0.0.0.0", "::", "127.0.0.1", "::1"):
        try:
            _add_ip(str(ipaddress.ip_address(lan_ip)))
        except ValueError:
            _add_dns(lan_ip)
    _add_ip("127.0.0.1")
    _add_ip("::1")
    _add_dns("localhost")
    for name in extra_dns_names:
        _add_dns(name)
    return ips, dns_names


def _san_entries(lan_ip: str, extra_dns_names: Sequence[str] = ()) -> str:
    ips, dns_names = _collect_san_lists(lan_ip, extra_dns_names)
    entries = [f"IP:{addr}" for addr in ips] + [f"DNS:{name}" for name in dns_names]
    return ",".join(entries)


def _generate_self_signed_with_cryptography(
    cert_path: Path,
    key_path: Path,
    lan_ip: str,
    extra_dns_names: Sequence[str] = (),
) -> None:
    """Generate an ephemeral P-256 self-signed X.509 v3 cert in-process via ``cryptography``."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    except ImportError as exc:
        raise TlsError(
            "Automatic --tls requires 'openssl' in PATH or the 'cryptography' Python package "
            '(install with: pip install "slider[tls]" or supply --tls-cert and --tls-key).'
        ) from exc

    ips, dns_names = _collect_san_lists(lan_ip, extra_dns_names)
    san_items: list[x509.GeneralName] = [
        *(x509.IPAddress(addr) for addr in ips),
        *(x509.DNSName(name) for name in dns_names),
    ]
    now = datetime.now(UTC)
    key = ec.generate_private_key(ec.SECP256R1())
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Slider LAN")])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=7))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName(san_items), critical=False)
    )
    cert = builder.sign(private_key=key, algorithm=hashes.SHA256())
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_path.write_bytes(cert_pem)
    key_path.write_bytes(key_pem)
    with contextlib.suppress(OSError):
        os.chmod(key_path, 0o600)


def _generate_self_signed_with_openssl(
    openssl_bin: str,
    cert_path: Path,
    key_path: Path,
    lan_ip: str,
    extra_dns_names: Sequence[str],
    run: Callable[..., subprocess.CompletedProcess[bytes]],
) -> None:
    san = _san_entries(lan_ip, extra_dns_names)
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
            "/CN=Slider LAN",
            "-addext",
            f"subjectAltName={san}",
            "-addext",
            "basicConstraints=critical,CA:FALSE",
            "-addext",
            "keyUsage=critical,digitalSignature,keyEncipherment",
            "-addext",
            "extendedKeyUsage=serverAuth",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=10.0,
        check=False,
    )
    if res.returncode != 0 or not cert_path.is_file() or not key_path.is_file():
        err = (res.stderr or b"").decode(errors="replace").strip()
        raise TlsError(f"openssl failed to generate self-signed certificate: {err or res.returncode}")
    with contextlib.suppress(OSError):
        os.chmod(key_path, 0o600)


def prepare_tls_config(
    *,
    tls_enabled: bool,
    tls_cert: str | None = None,
    tls_key: str | None = None,
    lan_ip: str = "127.0.0.1",
    extra_dns_names: Sequence[str] = (),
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
            tls_backend="custom",
        )
        cfg.create_ssl_context()
        logger.info("TLS enabled (custom PEM) SHA-256=%s", fp)
        return cfg

    if not tls_enabled:
        return None

    openssl_bin = which("openssl")
    temp_dir = tempfile.TemporaryDirectory(prefix="slider_tls_")
    try:
        cert_path = Path(temp_dir.name) / "cert.pem"
        key_path = Path(temp_dir.name) / "key.pem"
        backend_used = "openssl"
        if openssl_bin:
            try:
                _generate_self_signed_with_openssl(
                    openssl_bin, cert_path, key_path, lan_ip, extra_dns_names, run
                )
            except (TlsError, OSError, subprocess.SubprocessError) as exc:
                if has_cryptography_backend():
                    logger.debug(
                        "openssl cert generation failed (%s); falling back to cryptography", exc
                    )
                    _generate_self_signed_with_cryptography(cert_path, key_path, lan_ip, extra_dns_names)
                    backend_used = "cryptography"
                else:
                    raise
        else:
            _generate_self_signed_with_cryptography(cert_path, key_path, lan_ip, extra_dns_names)
            backend_used = "cryptography"

        fp = compute_pem_sha256(cert_path)
        cfg = TlsConfig(
            cert_path=cert_path,
            key_path=key_path,
            is_self_signed=True,
            sha256_fingerprint=fp,
            tls_backend=backend_used,
            _temp_dir=temp_dir,
        )
        cfg.create_ssl_context()
        logger.info("TLS enabled (ephemeral self-signed via %s) SHA-256=%s", backend_used, fp)
        return cfg
    except Exception:
        temp_dir.cleanup()
        raise
