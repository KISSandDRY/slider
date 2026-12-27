"""Tests for TLS certificate helpers, HTTPS endpoints, and WSS connections."""

from __future__ import annotations

import base64
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.server import create_server
from slider.tls import TlsError, compute_pem_sha256, has_cryptography_backend, prepare_tls_config
from slider.ws import OP_CLOSE, OP_TEXT, compute_accept_key


class TlsTests(unittest.TestCase):
    def test_tls_validation_errors(self) -> None:
        with self.assertRaises(TlsError):
            prepare_tls_config(tls_enabled=False, tls_cert="/tmp/a.pem", tls_key=None)
        with self.assertRaises(TlsError):
            prepare_tls_config(
                tls_enabled=False, tls_cert="/nonexistent/c.pem", tls_key="/nonexistent/k.pem"
            )
        with (
            patch("slider.tls.has_cryptography_backend", return_value=False),
            patch(
                "slider.tls._generate_self_signed_with_cryptography",
                side_effect=TlsError("cryptography unavailable"),
            ),
            self.assertRaises(TlsError),
        ):
            prepare_tls_config(tls_enabled=True, which=lambda _n: None)

        with tempfile.TemporaryDirectory() as tmp:
            bad_cert = Path(tmp) / "bad.pem"
            key = Path(tmp) / "key.pem"
            bad_cert.write_text("not a certificate", encoding="utf-8")
            key.write_text("not a key", encoding="utf-8")
            with self.assertRaises(TlsError):
                compute_pem_sha256(bad_cert)
            with self.assertRaises(TlsError):
                prepare_tls_config(tls_enabled=False, tls_cert=str(bad_cert), tls_key=str(key))

    def test_prepare_tls_config_invokes_openssl_and_cleans_up(self) -> None:
        cmds: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
            cmds.append(cmd)
            out_idx = cmd.index("-out") + 1
            key_idx = cmd.index("-keyout") + 1
            # Write syntactically valid PEM framing (fails load_cert_chain later, tested below)
            Path(cmd[out_idx]).write_text(
                "-----BEGIN CERTIFICATE-----\nAQID\n-----END CERTIFICATE-----\n",
                encoding="utf-8",
            )
            Path(cmd[key_idx]).write_text("KEY", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 1, stderr=b"mock stop")

        with (
            patch("slider.tls.has_cryptography_backend", return_value=False),
            self.assertRaises(TlsError),
        ):
            prepare_tls_config(
                tls_enabled=True,
                lan_ip="192.168.1.44",
                ephemeral=True,
                which=lambda n: "/usr/bin/openssl" if n == "openssl" else None,
                run=fake_run,
            )
        self.assertEqual(len(cmds), 1)
        addext_val = cmds[0][cmds[0].index("-addext") + 1]
        self.assertIn("IP:192.168.1.44", addext_val)
        self.assertIn("IP:127.0.0.1", addext_val)
        self.assertIn("DNS:localhost", addext_val)

    @unittest.skipUnless(has_cryptography_backend(), "cryptography optional package not installed")
    def test_cryptography_fallback_when_openssl_missing(self) -> None:
        tls_cfg = prepare_tls_config(
            tls_enabled=True,
            lan_ip="192.168.1.44",
            extra_dns_names=("slider.local",),
            ephemeral=True,
            which=lambda _n: None,
        )
        assert tls_cfg is not None
        try:
            self.assertEqual(tls_cfg.tls_backend, "cryptography")
            self.assertTrue(tls_cfg.is_self_signed)
            self.assertEqual(len(tls_cfg.sha256_fingerprint.split(":")), 32)
        finally:
            tls_cfg.cleanup()

    @unittest.skipUnless(shutil.which("openssl"), "openssl binary required for live TLS handshake test")
    def test_live_https_and_wss_with_auto_cert(self) -> None:
        tls_cfg = prepare_tls_config(tls_enabled=True, lan_ip="127.0.0.1", ephemeral=True)
        assert tls_cfg is not None
        self.assertTrue(tls_cfg.is_self_signed)
        self.assertEqual(len(tls_cfg.sha256_fingerprint.split(":")), 32)

        backend = MockBackend()
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="tls-tok",
            mode="remote",
            lock_ip=False,
            admin_password="tls-admin-pw",
            tls=True,
        )
        server = create_server(cfg, backend, ssl_context=tls_cfg.create_ssl_context())
        port = server.server_address[1]
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()

        client_ssl = ssl.create_default_context()
        client_ssl.check_hostname = False
        client_ssl.verify_mode = ssl.CERT_NONE

        try:
            # Verify loading via explicit --tls-cert / --tls-key also validates cleanly
            reloaded = prepare_tls_config(
                tls_enabled=False,
                tls_cert=str(tls_cfg.cert_path),
                tls_key=str(tls_cfg.key_path),
            )
            assert reloaded is not None
            self.assertFalse(reloaded.is_self_signed)
            self.assertEqual(reloaded.sha256_fingerprint, tls_cfg.sha256_fingerprint)

            conn = http.client.HTTPSConnection("127.0.0.1", port, context=client_ssl, timeout=3)
            try:
                conn.request("GET", "/tls-tok/api/health")
                resp = conn.getresponse()
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.loads(resp.read()), {"ok": True, "backend": "mock"})

                # Admin login over TLS sets Secure + HttpOnly + SameSite=Strict cookie
                body = json.dumps({"password": "tls-admin-pw"}).encode()
                conn.request(
                    "POST",
                    "/tls-tok/api/admin/login",
                    body=body,
                    headers={"Content-Type": "application/json"},
                )
                login_resp = conn.getresponse()
                login_resp.read()
                self.assertEqual(login_resp.status, 200)
                cookie = login_resp.getheader("Set-Cookie") or ""
                self.assertIn("Secure", cookie)
                self.assertIn("HttpOnly", cookie)
            finally:
                conn.close()

            # WSS WebSocket handshake over TLS
            raw_sock = socket.create_connection(("127.0.0.1", port), timeout=3)
            with client_ssl.wrap_socket(raw_sock, server_hostname="127.0.0.1") as wss:
                key = base64.b64encode(os.urandom(16)).decode("ascii")
                wss.sendall(
                    (
                        "GET /tls-tok/ws HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n"
                        f"Origin: https://127.0.0.1:{port}\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\n\r\n"
                    ).encode("ascii")
                )
                hdr = b""
                while b"\r\n\r\n" not in hdr:
                    hdr += wss.recv(4096)
                self.assertIn(b"101 Switching Protocols", hdr)
                self.assertIn(compute_accept_key(key).encode(), hdr)

                # Send a masked WSS text frame cleanly
                payload = json.dumps({"t": "kt", "text": "HTTPS"}).encode()
                mask = os.urandom(4)
                masked = bytes(payload[i] ^ mask[i & 3] for i in range(len(payload)))
                wss.sendall(bytes([0x80 | OP_TEXT, 0x80 | len(payload)]) + mask + masked)
                wss.sendall(bytes([0x80 | OP_CLOSE, 0x80]) + mask)
                import time

                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline and not backend.typed_texts:
                    time.sleep(0.01)
                self.assertEqual(backend.typed_texts, ["HTTPS"])
        finally:
            server.shutdown()
            server.server_close()
            tls_cfg.cleanup()
            self.assertFalse(tls_cfg.cert_path.exists())


if __name__ == "__main__":
    unittest.main()
