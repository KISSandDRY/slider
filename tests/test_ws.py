"""Tests for pure-Python WebSocket framing, upgrade auth, and coalesced streaming."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import socket
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from phone_slider.backends.mock import MockBackend
from phone_slider.config import RemoteConfig
from phone_slider.server import create_server
from phone_slider.ws import (
    OP_CLOSE,
    OP_CONT,
    OP_TEXT,
    WebSocketError,
    compute_accept_key,
    encode_ws_frame,
    read_ws_frame,
)


def _client_ws_frame(opcode: int, payload: bytes, *, fin: bool = True, masked: bool = True) -> bytes:
    mask = os.urandom(4) if masked else b""
    b1 = (0x80 if fin else 0x00) | (opcode & 0x0F)
    length = len(payload)
    mask_bit = 0x80 if masked else 0x00
    header = bytearray([b1])
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))
    if masked:
        header.extend(mask)
        body = bytes(payload[i] ^ mask[i & 3] for i in range(length))
    else:
        body = payload
    return bytes(header) + body


class WebSocketTests(unittest.TestCase):
    def test_rfc6455_accept_key_and_frame_codec(self) -> None:
        # RFC 6455 section 1.3 example key
        self.assertEqual(
            compute_accept_key("dGhlIHNhbXBsZSBub25jZQ=="),
            "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=",
        )

        # Fragmented client text frame reassembles cleanly
        raw = _client_ws_frame(OP_TEXT, b"Hello ", fin=False) + _client_ws_frame(
            OP_CONT, b"WS", fin=True
        )
        msg = read_ws_frame(io.BytesIO(raw))
        self.assertEqual(msg, (OP_TEXT, b"Hello WS"))

        # Unmasked client frames are rejected
        with self.assertRaises(WebSocketError):
            read_ws_frame(io.BytesIO(_client_ws_frame(OP_TEXT, b"bad", masked=False)))

        # Oversized frame rejected
        with self.assertRaises(WebSocketError):
            read_ws_frame(io.BytesIO(_client_ws_frame(OP_TEXT, b"x" * 32)), max_payload=16)

        encoded = encode_ws_frame(OP_TEXT, b"ok")
        self.assertEqual(encoded, b"\x81\x02ok")

    def test_server_websocket_streaming_coalescing_and_unicode_typing(self) -> None:
        token = "ws-secret-tok"
        backend = MockBackend()
        cfg = RemoteConfig(host="127.0.0.1", port=0, token=token, profile="remote", lock_ip=False)
        server = create_server(cfg, backend)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            # Unauthorized token returns 403
            with socket.create_connection(("127.0.0.1", port), timeout=3) as bad_sock:
                bad_sock.sendall(
                    (
                        "GET /wrong-token/ws HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n"
                    ).encode("ascii")
                )
                status_line = bad_sock.recv(1024).split(b"\r\n", 1)[0]
                self.assertIn(b"403", status_line)

            # Authorized dual WebSockets simulate multi-user input
            def connect_ws() -> socket.socket:
                sock = socket.create_connection(("127.0.0.1", port), timeout=3)
                sock.sendall(
                    (
                        f"GET /{token}/ws HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                        "Sec-WebSocket-Version: 13\r\n\r\n"
                    ).encode("ascii")
                )
                resp = b""
                while b"\r\n\r\n" not in resp:
                    resp += sock.recv(4096)
                self.assertIn(b"101 Switching Protocols", resp)
                self.assertIn(b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=", resp)
                return sock

            ws1 = connect_ws()
            ws2 = connect_ws()
            try:
                ws1.sendall(_client_ws_frame(OP_TEXT, json.dumps({"t": "m", "dx": 5, "dy": 3}).encode()))
                ws2.sendall(
                    _client_ws_frame(OP_TEXT, json.dumps({"t": "m", "dx": 7, "dy": -1}).encode())
                )
                # Clicking flushes any pending coalesced deltas before firing click
                ws1.sendall(_client_ws_frame(OP_TEXT, json.dumps({"t": "c", "button": "left"}).encode()))
                ws2.sendall(
                    _client_ws_frame(OP_TEXT, json.dumps({"t": "kt", "text": "Привіт"}).encode())
                )
                ws1.sendall(
                    _client_ws_frame(OP_TEXT, json.dumps({"t": "kk", "keys": ["ctrl", "c"]}).encode())
                )
                ws1.sendall(_client_ws_frame(OP_CLOSE, b""))
                ws2.sendall(_client_ws_frame(OP_CLOSE, b""))

                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    total_dx = sum(x for x, _ in backend.mouse_moves)
                    total_dy = sum(y for _, y in backend.mouse_moves)
                    if (
                        total_dx == 12
                        and total_dy == 2
                        and backend.mouse_clicks == ["left"]
                        and backend.typed_texts == ["Привіт"]
                        and ["ctrl", "c"] in backend.history
                    ):
                        break
                    time.sleep(0.01)

                self.assertEqual(sum(x for x, _ in backend.mouse_moves), 12)
                self.assertEqual(sum(y for _, y in backend.mouse_moves), 2)
                self.assertEqual(backend.mouse_clicks, ["left"])
                self.assertEqual(backend.typed_texts, ["Привіт"])
                self.assertIn(["ctrl", "c"], backend.history)
            finally:
                ws1.close()
                ws2.close()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
