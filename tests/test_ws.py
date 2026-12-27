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

from slider.backends.mock import MockBackend
from slider.config import RemoteConfig
from slider.preview import PreviewCache, encode_rgb24_bmp
from slider.server import create_server
from slider.window_info import WindowInfo
from slider.ws import (
    OP_BINARY,
    OP_CLOSE,
    OP_CONT,
    OP_PING,
    OP_PONG,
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

        # Fragmented client text frame with interleaved OP_PING control frame
        raw = (
            _client_ws_frame(OP_TEXT, b"Hello ", fin=False)
            + _client_ws_frame(OP_PING, b"hb", fin=True)
            + _client_ws_frame(OP_CONT, b"WS", fin=True)
        )
        msg = read_ws_frame(io.BytesIO(raw))
        self.assertEqual(msg, (OP_TEXT, b"Hello WS"))

        # Fragmented message interrupted by OP_CLOSE yields OP_CLOSE cleanly
        aborted = _client_ws_frame(OP_TEXT, b"Hello ", fin=False) + _client_ws_frame(OP_CLOSE, b"")
        self.assertEqual(read_ws_frame(io.BytesIO(aborted)), (OP_CLOSE, b""))

        # Unmasked client frames are rejected
        with self.assertRaises(WebSocketError):
            read_ws_frame(io.BytesIO(_client_ws_frame(OP_TEXT, b"bad", masked=False)))

        # Oversized frame rejected
        with self.assertRaises(WebSocketError):
            read_ws_frame(io.BytesIO(_client_ws_frame(OP_TEXT, b"x" * 32)), max_payload=16)

        encoded = encode_ws_frame(OP_TEXT, b"ok")
        self.assertEqual(encoded, b"\x81\x02ok")

        # 16-bit (126..65535) and 64-bit (>=65536) frame length encoding/decoding
        medium = b"a" * 300
        self.assertEqual(read_ws_frame(io.BytesIO(_client_ws_frame(OP_TEXT, medium))), (OP_TEXT, medium))
        med_srv = encode_ws_frame(OP_TEXT, medium)
        self.assertEqual(med_srv[1], 126)
        large_srv = encode_ws_frame(OP_TEXT, b"b" * 70000)
        self.assertEqual(large_srv[1], 127)

    def test_server_websocket_streaming_coalescing_and_unicode_typing(self) -> None:
        token = "ws-secret-tok"
        backend = MockBackend()
        cfg = RemoteConfig(host="127.0.0.1", port=0, token=token, mode="remote", lock_ip=False)
        server = create_server(cfg, backend)
        port = server.server_address[1]
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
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

            # Cross-origin WebSocket upgrade rejected (CSWSH guard)
            with socket.create_connection(("127.0.0.1", port), timeout=3) as evil_sock:
                evil_sock.sendall(
                    (
                        f"GET /{token}/ws HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{port}\r\n"
                        "Origin: https://evil.example\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n"
                    ).encode("ascii")
                )
                self.assertIn(b"403", evil_sock.recv(1024).split(b"\r\n", 1)[0])

            # WS errors (invalid JSON, empty text) and mute enforcement
            ws3 = connect_ws()
            try:
                ws3.sendall(_client_ws_frame(OP_PING, b"p"))
                ws3.sendall(_client_ws_frame(OP_TEXT, b"{not json"))
                ws3.sendall(_client_ws_frame(OP_TEXT, json.dumps({"t": "kt", "text": ""}).encode()))
                server.state.set_client_muted("127.0.0.2_unused", True)
                with server.state._ip_lock:
                    server.state._muted_ips.add("127.0.0.1")
                ws3.sendall(
                    _client_ws_frame(OP_TEXT, json.dumps({"t": "kt", "text": "blocked"}).encode())
                )
                ws3.sendall(_client_ws_frame(OP_CLOSE, b""))

                received = b""
                ws3.settimeout(1.0)
                while True:
                    try:
                        chunk = ws3.recv(4096)
                        if not chunk:
                            break
                        received += chunk
                    except OSError:
                        break
                self.assertIn(bytes([0x80 | OP_PONG]), received)
                self.assertIn(b"Invalid JSON message", received)
                self.assertIn(b"Input muted by admin", received)
                self.assertNotIn("blocked", backend.typed_texts)
            finally:
                ws3.close()

            # Banning an IP terminates its active WebSocket socket immediately
            ws4 = connect_ws()
            try:
                wait_reg = time.monotonic() + 1.0
                while time.monotonic() < wait_reg and not server.state._ws_sockets:
                    time.sleep(0.01)
                with server.state._ws_lock:
                    for sock in list(server.state._ws_sockets):
                        server.state._ws_sockets[sock] = "198.51.100.88"
                server.state.set_client_banned("198.51.100.88", True)
                ws4.settimeout(1.0)
                # Drain any preview frame already queued before ban took effect; must hit EOF promptly
                eof = False
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline:
                    chunk = ws4.recv(65536)
                    if chunk == b"":
                        eof = True
                        break
                self.assertTrue(eof, "Banned WebSocket connection was not closed promptly")
            finally:
                ws4.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_adaptive_binary_preview_stream_over_websocket(self) -> None:
        token = "ws-stream-tok"
        backend = MockBackend()
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=token,
            mode="remote",
            lock_ip=False,
        )
        # Generate two visually distinct 16x16 BMP frames so change detection triggers
        frame_a = encode_rgb24_bmp(16, 16, b"\x10\x10\x10" * (16 * 16))
        frame_b = encode_rgb24_bmp(16, 16, b"\xe0\xe0\xe0" * (16 * 16))
        capture_idx = {"n": 0}

        def capturer(_win: WindowInfo) -> tuple[bytes, str]:
            capture_idx["n"] += 1
            data = frame_a if capture_idx["n"] == 1 else frame_b
            return data, "image/bmp"

        preview_cache = PreviewCache(enabled=True, min_interval_seconds=0.0, capturer=capturer)
        server = create_server(cfg, backend, preview_cache=preview_cache)
        server.state.window_inspector.get_active_window = lambda force_refresh=False: WindowInfo(
            title="Editor", app_id="code", icon_key="editor", source="test"
        )
        port = server.server_address[1]
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=3) as ws:
                ws.sendall(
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
                    resp += ws.recv(4096)
                self.assertIn(b"101 Switching Protocols", resp)

                # Trigger pointer movement -> adaptive stream pushes OP_BINARY frame
                ws.sendall(
                    _client_ws_frame(OP_TEXT, json.dumps({"t": "m", "dx": 10, "dy": -4}).encode())
                )
                ws.settimeout(2.5)
                raw = b""
                deadline = time.monotonic() + 2.5
                while time.monotonic() < deadline and b"PSF2" not in raw and b"PSF1" not in raw:
                    try:
                        chunk = ws.recv(8192)
                        if not chunk:
                            break
                        raw += chunk
                    except OSError:
                        break
                self.assertIn(bytes([0x80 | OP_BINARY]), raw)
                self.assertTrue(
                    b"PSF2" in raw or b"PSF1\x02" in raw,
                    f"Expected PSF2 or PSF1 binary preview header in {raw[:64]!r}",
                )
                ws.sendall(_client_ws_frame(OP_CLOSE, b""))
        finally:
            server.state.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_ws_drag_auto_release_2d_scroll_zoom_and_annotations(self) -> None:
        token = "ws-gestures-tok"
        backend = MockBackend()
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=token,
            mode="remote",
            lock_ip=False,
            enable_overlay=False,
        )
        server = create_server(cfg, backend)
        port = server.server_address[1]
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        thread.start()
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=3) as ws:
                ws.sendall(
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
                    resp += ws.recv(4096)
                self.assertIn(b"101 Switching Protocols", resp)

                # Send drag down (without explicit mu!), 2D diagonal scroll, zoom, optical pinch, laser, and stroke
                for frame in (
                    {"t": "md", "button": "left"},
                    {"t": "s", "dx": -2, "dy": 3},
                    {"t": "z", "delta": 2},
                    {"t": "zp", "phase": "begin", "scale": 1.0},
                    {"t": "zp", "phase": "update", "scale": 1.6},
                    {"t": "lz", "active": True, "x": 0.4, "y": 0.6, "color": "#ef4444"},
                    {
                        "t": "an",
                        "op": "begin",
                        "id": "st1",
                        "tool": "pen",
                        "color": "#38bdf8",
                        "points": [[0.1, 0.2], [0.3, 0.4]],
                    },
                ):
                    ws.sendall(_client_ws_frame(OP_TEXT, json.dumps(frame).encode()))
                ws.sendall(_client_ws_frame(OP_CLOSE, b""))

            # Wait until WS handler cleanup auto-releases held button, active pinch, and laser
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if (
                    "left" in backend.mouse_downs
                    and "left" in backend.mouse_ups
                    and backend.zoom_deltas == [2]
                    and ("end", 1.0) in backend.pinch_events
                    and sum(dx for dx, _ in backend.mouse_scrolls_2d) == -2
                    and sum(dy for _, dy in backend.mouse_scrolls_2d) == 3
                    and not server.state.annotations.snapshot()["laser"]["active"]
                ):
                    break
                time.sleep(0.01)

            self.assertEqual(backend.mouse_downs, ["left"])
            self.assertEqual(backend.mouse_ups, ["left"])
            self.assertEqual(backend.zoom_deltas, [2])
            self.assertIn(("begin", 1.0), backend.pinch_events)
            self.assertIn(("update", 1.6), backend.pinch_events)
            self.assertEqual(backend.pinch_events[-1], ("end", 1.0))
            self.assertEqual(sum(dx for dx, _ in backend.mouse_scrolls_2d), -2)
            self.assertEqual(sum(dy for _, dy in backend.mouse_scrolls_2d), 3)
            snap = server.state.annotations.snapshot()
            self.assertFalse(snap["laser"]["active"])
            self.assertEqual(len(snap["strokes"]), 1)
            self.assertEqual(snap["strokes"][0]["id"], "st1")
        finally:
            server.state.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_tls_ws_wake_pipe_flushes_previews_immediately_and_tls_restart_notice(self) -> None:
        from collections import deque
        import types

        from slider.cli import _LiveRuntimeController
        from slider.ws_handler import _wait_tls_ws_readable

        # 1. TLS WS wake pipe drains queued previews in < 100ms instead of blocking 500ms
        sock_a, sock_b = socket.socketpair()
        wake_r, wake_w = socket.socketpair()
        try:
            wake_r.setblocking(False)
            wake_w.setblocking(False)
            sent_packets: list[bytes] = []
            lock = threading.Lock()
            q: deque[bytes] = deque(maxlen=2)
            fake_handler = types.SimpleNamespace(
                connection=sock_a,
                rfile=types.SimpleNamespace(),
            )
            fake_state = types.SimpleNamespace(mode_snapshot=types.SimpleNamespace(pointer_mode=True))

            def _trigger_soon() -> None:
                time.sleep(0.015)
                with lock:
                    q.append(b"PSF2_FAST")
                wake_w.send(b"\x01")

            t = threading.Thread(target=_trigger_soon, daemon=True)
            t.start()
            t0 = time.monotonic()
            status = _wait_tls_ws_readable(
                fake_handler,  # type: ignore[arg-type]
                state=fake_state,  # type: ignore[arg-type]
                tls_preview_lock=lock,
                tls_preview_queue=q,
                tls_wake_r=wake_r,
                send_frame=lambda _op, payload: sent_packets.append(payload),
            )
            elapsed = time.monotonic() - t0
            t.join(timeout=1.0)
            self.assertEqual(status, "timeout")
            self.assertEqual(sent_packets, [b"PSF2_FAST"])
            self.assertLess(elapsed, 0.25)
        finally:
            for s in (sock_a, sock_b, wake_r, wake_w):
                s.close()

        # 2. Toggling TLS live via hot_reload saves setting & reports restart_required cleanly
        cfg = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token="tls-reload-tok",
            mode="presentation",
            lock_ip=False,
            tls=True,
            enable_mdns=False,
            enable_preview=False,
            enable_overlay=False,
            ephemeral=True,
        )
        backend = MockBackend()
        server = create_server(cfg, backend)
        try:
            rt = _LiveRuntimeController(
                server=server,
                config=cfg,
                backend=backend,
                actual_port=server.server_address[1],
                display_ip="127.0.0.1",
                pid=999999,
                no_firewall_check=True,
            )
            res = rt.hot_reload({"tls": False})
            self.assertTrue(res["ok"])
            self.assertFalse(res["rebound"])
            self.assertTrue(res["restart_required"])
            self.assertFalse(cfg.tls)
            self.assertIn("Stop and start", res.get("restart_reason", ""))
        finally:
            server.state.close()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
