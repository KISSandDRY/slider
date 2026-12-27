"""TLS/HTTPS certificate helpers supporting custom PEM certs, persistent Local LAN CA, and zero-trace certs."""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
import contextlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import importlib.util
import ipaddress
import json
import logging
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
from typing import Any, cast

logger = logging.getLogger(__name__)


def default_tls_dir() -> Path:
    """Return the XDG/AppData directory for Slider's persistent Local LAN CA & cached leaf certs."""
    env_override = os.environ.get("SLIDER_TLS_DIR", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))).expanduser()
    return base / "slider" / "tls"


class TlsError(Exception):
    """Raised when TLS configuration or certificate generation fails."""


@dataclass(slots=True)
class TlsConfig:
    """Resolved TLS server configuration, parsed X.509 metadata, and optional ephemeral cleanup."""

    cert_path: Path
    key_path: Path
    is_self_signed: bool
    sha256_fingerprint: str
    tls_backend: str = "custom"
    ca_cert_path: Path | None = None
    is_local_ca: bool = False
    cert_info: dict[str, Any] = field(default_factory=dict)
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
        '  Remove: certutil -user -delstore Root "Slider Local CA"'
    )


def _inspect_with_cryptography(cert_path: Path) -> dict[str, Any] | None:
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa
    except ImportError:
        return None
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except Exception:
        return None
    sans: list[str] = []
    with contextlib.suppress(x509.ExtensionNotFound, Exception):
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        sans.extend(f"DNS:{dns}" for dns in ext.value.get_values_for_type(x509.DNSName))
        sans.extend(f"IP:{ip_addr}" for ip_addr in ext.value.get_values_for_type(x509.IPAddress))
    pub = cert.public_key()
    key_alg = type(pub).__name__
    key_bits: int | None = None
    if isinstance(pub, ec.EllipticCurvePublicKey):
        key_alg = f"ECDSA ({pub.curve.name})"
        key_bits = int(pub.key_size)
    elif isinstance(pub, rsa.RSAPublicKey):
        key_alg = "RSA"
        key_bits = int(pub.key_size)
    elif isinstance(pub, dsa.DSAPublicKey):
        key_alg = "DSA"
        key_bits = int(pub.key_size)
    elif isinstance(pub, ed25519.Ed25519PublicKey):
        key_alg = "Ed25519"
        key_bits = 256
    elif isinstance(pub, ed448.Ed448PublicKey):
        key_alg = "Ed448"
        key_bits = 448

    not_before = getattr(cert, "not_valid_before_utc", None) or cert.not_valid_before.replace(tzinfo=UTC)
    not_after = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=UTC)
    return {
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "sans": sans,
        "not_before": not_before.isoformat(),
        "not_after": not_after.isoformat(),
        "not_after_epoch": int(not_after.timestamp()),
        "key_algorithm": key_alg,
        "key_size": key_bits,
        "serial": format(cert.serial_number, "X"),
    }


def _inspect_with_openssl(
    cert_path: Path,
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, Any] | None:
    openssl_bin = which("openssl")
    if not openssl_bin:
        return None
    try:
        res = run(
            [
                openssl_bin,
                "x509",
                "-in",
                str(cert_path),
                "-noout",
                "-subject",
                "-issuer",
                "-dates",
                "-serial",
                "-ext",
                "subjectAltName",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    out = (res.stdout or b"").decode(errors="replace")
    subject = ""
    issuer = ""
    serial = ""
    not_before = ""
    not_after = ""
    not_after_epoch: int | None = None
    sans: list[str] = []
    for raw_line in out.splitlines():
        line = raw_line.strip()
        if line.startswith("subject="):
            subject = line.split("=", 1)[1].strip()
        elif line.startswith("issuer="):
            issuer = line.split("=", 1)[1].strip()
        elif line.startswith("serial="):
            serial = line.split("=", 1)[1].strip()
        elif line.startswith("notBefore="):
            not_before = line.split("=", 1)[1].strip()
        elif line.startswith("notAfter="):
            not_after = line.split("=", 1)[1].strip()
            with contextlib.suppress(ValueError):
                dt = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
                not_after = dt.isoformat()
                not_after_epoch = int(dt.timestamp())
        elif "DNS:" in line or "IP Address:" in line or "IP:" in line:
            for item in line.split(","):
                tok = item.strip().replace("IP Address:", "IP:")
                if tok.startswith(("DNS:", "IP:")) and tok not in sans:
                    sans.append(tok)
    return {
        "subject": subject or "CN=Slider LAN",
        "issuer": issuer or subject or "CN=Slider LAN",
        "sans": sans,
        "not_before": not_before,
        "not_after": not_after,
        "not_after_epoch": not_after_epoch,
        "key_algorithm": "ECDSA (secp256r1)",
        "key_size": 256,
        "serial": serial,
    }


def inspect_pem_certificate(
    cert_path: Path,
    *,
    sha256: str | None = None,
    is_self_signed: bool = False,
    is_local_ca: bool = False,
    tls_backend: str = "custom",
    ca_cert_path: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, Any]:
    """Parse X.509 certificate metadata for UI certificate inspection dialogs & status APIs."""
    fp = sha256 or compute_pem_sha256(cert_path)
    parsed = _inspect_with_cryptography(cert_path) or _inspect_with_openssl(
        cert_path, which=which, run=run
    )
    info: dict[str, Any] = {
        "subject": "CN=Slider LAN",
        "issuer": "CN=Slider Local CA" if is_local_ca else "CN=Slider LAN",
        "sans": [],
        "not_before": "",
        "not_after": "",
        "not_after_epoch": None,
        "key_algorithm": "ECDSA (secp256r1)",
        "key_size": 256,
        "serial": "",
    }
    if parsed:
        info.update({k: v for k, v in parsed.items() if v is not None})
    info["sha256"] = fp
    info["is_self_signed"] = bool(is_self_signed)
    info["is_local_ca"] = bool(is_local_ca)
    info["tls_backend"] = tls_backend
    info["ca_available"] = bool(ca_cert_path and ca_cert_path.is_file())
    if info.get("not_after_epoch") is not None:
        rem_s = max(0, int(info["not_after_epoch"]) - int(datetime.now(UTC).timestamp()))
        info["days_remaining"] = round(rem_s / 86400.0, 1)
    else:
        info["days_remaining"] = None
    return info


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


def _ensure_local_ca_cryptography(ca_cert_path: Path, ca_key_path: Path) -> None:
    """Generate a persistent local Root CA (ECDSA P-256, 10-year validity) if missing."""
    if ca_cert_path.is_file() and ca_key_path.is_file():
        return
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Slider"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Slider Local CA"),
        ]
    )
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(private_key=ca_key, algorithm=hashes.SHA256())
    )
    ca_cert_path.parent.mkdir(parents=True, exist_ok=True)
    ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    ca_key_path.write_bytes(
        ca_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    with contextlib.suppress(OSError):
        os.chmod(ca_key_path, 0o600)


def _generate_leaf_from_ca_cryptography(
    ca_cert_path: Path,
    ca_key_path: Path,
    cert_path: Path,
    key_path: Path,
    lan_ip: str,
    extra_dns_names: Sequence[str] = (),
) -> None:
    """Sign a 30-day LAN leaf certificate with Slider's Local CA using ``cryptography``."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    _ensure_local_ca_cryptography(ca_cert_path, ca_key_path)
    ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
    ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)

    ips, dns_names = _collect_san_lists(lan_ip, extra_dns_names)
    san_items: list[x509.GeneralName] = [
        *(x509.IPAddress(addr) for addr in ips),
        *(x509.DNSName(name) for name in dns_names),
    ]
    now = datetime.now(UTC)
    leaf_key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Slider LAN ({lan_ip})")])
    ca_key_any: Any = cast(Any, ca_key)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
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
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key_any.public_key()),
            critical=False,
        )
    )
    leaf_cert = builder.sign(private_key=ca_key_any, algorithm=hashes.SHA256())
    cert_path.write_bytes(
        leaf_cert.public_bytes(serialization.Encoding.PEM)
        + ca_cert.public_bytes(serialization.Encoding.PEM)
    )
    key_path.write_bytes(
        leaf_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    with contextlib.suppress(OSError):
        os.chmod(key_path, 0o600)


def _generate_leaf_from_ca_openssl(
    openssl_bin: str,
    ca_cert_path: Path,
    ca_key_path: Path,
    cert_path: Path,
    key_path: Path,
    lan_ip: str,
    extra_dns_names: Sequence[str],
    run: Callable[..., subprocess.CompletedProcess[bytes]],
) -> None:
    """Ensure a persistent Local CA and sign a 30-day leaf cert via ``openssl``."""
    ca_cert_path.parent.mkdir(parents=True, exist_ok=True)
    if not (ca_cert_path.is_file() and ca_key_path.is_file()):
        ca_res = run(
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
                str(ca_key_path),
                "-out",
                str(ca_cert_path),
                "-days",
                "3650",
                "-subj",
                "/O=Slider/CN=Slider Local CA",
                "-addext",
                "basicConstraints=critical,CA:TRUE,pathlen:0",
                "-addext",
                "keyUsage=critical,digitalSignature,keyCertSign,cRLSign",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10.0,
            check=False,
        )
        if ca_res.returncode != 0 or not ca_cert_path.is_file() or not ca_key_path.is_file():
            err = (ca_res.stderr or b"").decode(errors="replace").strip()
            raise TlsError(f"openssl failed to generate Local CA: {err or ca_res.returncode}")
        with contextlib.suppress(OSError):
            os.chmod(ca_key_path, 0o600)

    san = _san_entries(lan_ip, extra_dns_names)
    with tempfile.TemporaryDirectory(prefix="slider_csr_") as csr_tmp:
        csr_path = Path(csr_tmp) / "leaf.csr"
        ext_path = Path(csr_tmp) / "leaf.ext"
        leaf_only = Path(csr_tmp) / "leaf.pem"
        ext_path.write_text(
            f"basicConstraints=critical,CA:FALSE\n"
            f"keyUsage=critical,digitalSignature,keyEncipherment\n"
            f"extendedKeyUsage=serverAuth\n"
            f"subjectAltName={san}\n",
            encoding="utf-8",
        )
        csr_res = run(
            [
                openssl_bin,
                "req",
                "-new",
                "-newkey",
                "ec",
                "-pkeyopt",
                "ec_paramgen_curve:prime256v1",
                "-nodes",
                "-keyout",
                str(key_path),
                "-out",
                str(csr_path),
                "-subj",
                f"/CN=Slider LAN ({lan_ip})",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10.0,
            check=False,
        )
        if csr_res.returncode != 0 or not csr_path.is_file():
            err = (csr_res.stderr or b"").decode(errors="replace").strip()
            raise TlsError(f"openssl failed to create CSR: {err or csr_res.returncode}")
        sign_res = run(
            [
                openssl_bin,
                "x509",
                "-req",
                "-in",
                str(csr_path),
                "-CA",
                str(ca_cert_path),
                "-CAkey",
                str(ca_key_path),
                "-CAcreateserial",
                "-out",
                str(leaf_only),
                "-days",
                "30",
                "-sha256",
                "-extfile",
                str(ext_path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=10.0,
            check=False,
        )
        if sign_res.returncode != 0 or not leaf_only.is_file():
            err = (sign_res.stderr or b"").decode(errors="replace").strip()
            raise TlsError(f"openssl failed to sign leaf cert: {err or sign_res.returncode}")
        cert_path.write_bytes(leaf_only.read_bytes() + ca_cert_path.read_bytes())
        with contextlib.suppress(OSError):
            os.chmod(key_path, 0o600)


def _cached_leaf_valid(
    cert_path: Path,
    key_path: Path,
    meta_path: Path,
    expected_san: str,
) -> bool:
    if not (cert_path.is_file() and key_path.is_file() and meta_path.is_file()):
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if str(meta.get("san") or "") != expected_san:
            return False
        exp = float(meta.get("expires_at") or 0.0)
        # Re-sign when fewer than 7 days remain
        if exp - datetime.now(UTC).timestamp() < 7 * 86400:
            return False
    except (OSError, ValueError, TypeError):
        return False
    return True


def _sign_persistent_leaf(
    *,
    ca_cert_path: Path,
    ca_key_path: Path,
    cert_path: Path,
    key_path: Path,
    meta_path: Path,
    lan_ip: str,
    extra_dns_names: Sequence[str],
    expected_san: str,
    openssl_bin: str | None,
    run: Callable[..., subprocess.CompletedProcess[bytes]],
) -> str:
    if has_cryptography_backend():
        _generate_leaf_from_ca_cryptography(
            ca_cert_path, ca_key_path, cert_path, key_path, lan_ip, extra_dns_names
        )
        backend_used = "cryptography"
    elif openssl_bin:
        _generate_leaf_from_ca_openssl(
            openssl_bin,
            ca_cert_path,
            ca_key_path,
            cert_path,
            key_path,
            lan_ip,
            extra_dns_names,
            run,
        )
        backend_used = "openssl"
    else:
        raise TlsError(
            "Automatic TLS requires 'openssl' in PATH or the 'cryptography' package "
            '(install with: pip install "slider[tls]", or pass --no-tls for HTTP).'
        )
    meta_path.write_text(
        json.dumps(
            {
                "san": expected_san,
                "expires_at": int((datetime.now(UTC) + timedelta(days=30)).timestamp()),
                "backend": backend_used,
            }
        ),
        encoding="utf-8",
    )
    return backend_used


def _prepare_persistent_local_ca_tls(
    *,
    store_dir: Path,
    lan_ip: str,
    extra_dns_names: Sequence[str],
    expected_san: str,
    openssl_bin: str | None,
    which: Callable[[str], str | None],
    run: Callable[..., subprocess.CompletedProcess[bytes]],
) -> TlsConfig:
    ca_cert_path = store_dir / "ca-cert.pem"
    ca_key_path = store_dir / "ca-key.pem"
    cert_path = store_dir / "server-cert.pem"
    key_path = store_dir / "server-key.pem"
    meta_path = store_dir / "server-meta.json"
    store_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(store_dir, 0o700)

    if not _cached_leaf_valid(cert_path, key_path, meta_path, expected_san):
        backend_used = _sign_persistent_leaf(
            ca_cert_path=ca_cert_path,
            ca_key_path=ca_key_path,
            cert_path=cert_path,
            key_path=key_path,
            meta_path=meta_path,
            lan_ip=lan_ip,
            extra_dns_names=extra_dns_names,
            expected_san=expected_san,
            openssl_bin=openssl_bin,
            run=run,
        )
    else:
        backend_used = "cached"
        with contextlib.suppress(Exception):
            backend_used = str(
                json.loads(meta_path.read_text(encoding="utf-8")).get("backend") or "cached"
            )

    def _build_cfg(backend_label: str) -> TlsConfig:
        fp = compute_pem_sha256(cert_path)
        info = inspect_pem_certificate(
            cert_path,
            sha256=fp,
            is_self_signed=True,
            is_local_ca=True,
            tls_backend=backend_label,
            ca_cert_path=ca_cert_path if ca_cert_path.is_file() else None,
            which=which,
            run=run,
        )
        return TlsConfig(
            cert_path=cert_path,
            key_path=key_path,
            is_self_signed=True,
            sha256_fingerprint=fp,
            tls_backend=backend_label,
            ca_cert_path=ca_cert_path if ca_cert_path.is_file() else None,
            is_local_ca=True,
            cert_info=info,
        )

    cfg = _build_cfg(backend_used)
    try:
        cfg.create_ssl_context()
    except TlsError:
        for stale in (ca_cert_path, ca_key_path, cert_path, key_path, meta_path):
            with contextlib.suppress(OSError):
                stale.unlink(missing_ok=True)
        backend_used = _sign_persistent_leaf(
            ca_cert_path=ca_cert_path,
            ca_key_path=ca_key_path,
            cert_path=cert_path,
            key_path=key_path,
            meta_path=meta_path,
            lan_ip=lan_ip,
            extra_dns_names=extra_dns_names,
            expected_san=expected_san,
            openssl_bin=openssl_bin,
            run=run,
        )
        cfg = _build_cfg(backend_used)
        cfg.create_ssl_context()
    logger.info(
        "TLS enabled (persistent Local CA via %s) SHA-256=%s", backend_used, cfg.sha256_fingerprint
    )
    return cfg


def prepare_tls_config(
    *,
    tls_enabled: bool,
    tls_cert: str | None = None,
    tls_key: str | None = None,
    lan_ip: str = "127.0.0.1",
    extra_dns_names: Sequence[str] = (),
    ephemeral: bool = False,
    tls_dir: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> TlsConfig | None:
    """Validate explicit PEM certs, or prepare persistent Local CA / ephemeral self-signed LAN certs."""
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
        info = inspect_pem_certificate(
            cert_path,
            sha256=fp,
            is_self_signed=False,
            is_local_ca=False,
            tls_backend="custom",
            which=which,
            run=run,
        )
        cfg = TlsConfig(
            cert_path=cert_path,
            key_path=key_path,
            is_self_signed=False,
            sha256_fingerprint=fp,
            tls_backend="custom",
            cert_info=info,
        )
        cfg.create_ssl_context()
        logger.info("TLS enabled (custom PEM) SHA-256=%s", fp)
        return cfg

    if not tls_enabled:
        return None

    openssl_bin = which("openssl")
    expected_san = _san_entries(lan_ip, extra_dns_names)

    # Persistent Local CA mode (default when not in --zero-trace / ephemeral mode):
    # browsers remember a one-time exception or optional CA trust across restarts!
    if not ephemeral:
        try:
            return _prepare_persistent_local_ca_tls(
                store_dir=tls_dir or default_tls_dir(),
                lan_ip=lan_ip,
                extra_dns_names=extra_dns_names,
                expected_san=expected_san,
                openssl_bin=openssl_bin,
                which=which,
                run=run,
            )
        except TlsError:
            raise
        except OSError as exc:
            logger.debug("Persistent TLS dir unavailable (%s); falling back to ephemeral cert", exc)

    # Ephemeral / --zero-trace fallback: nothing written to user config dirs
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
        info = inspect_pem_certificate(
            cert_path,
            sha256=fp,
            is_self_signed=True,
            is_local_ca=False,
            tls_backend=backend_used,
            which=which,
            run=run,
        )
        cfg = TlsConfig(
            cert_path=cert_path,
            key_path=key_path,
            is_self_signed=True,
            sha256_fingerprint=fp,
            tls_backend=backend_used,
            cert_info=info,
            _temp_dir=temp_dir,
        )
        cfg.create_ssl_context()
        logger.info("TLS enabled (ephemeral self-signed via %s) SHA-256=%s", backend_used, fp)
        return cfg
    except Exception:
        temp_dir.cleanup()
        raise
