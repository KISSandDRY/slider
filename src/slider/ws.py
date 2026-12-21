"""Minimal pure-Python RFC 6455 WebSocket framing helpers for Slider."""

from __future__ import annotations

import base64
import hashlib
import struct
import time
from typing import Protocol


class _ReadableStream(Protocol):
    def read(self, size: int = -1, /) -> bytes: ...


WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

MAX_WS_CONTROL_PAYLOAD = 125
MAX_WS_FRAGMENTS = 32

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WebSocketError(Exception):
    """Raised when a client violates WebSocket framing or payload limits."""


def compute_accept_key(sec_websocket_key: str) -> str:
    """Compute the RFC 6455 ``Sec-WebSocket-Accept`` header value."""
    digest = hashlib.sha1(
        (sec_websocket_key.strip() + WS_MAGIC).encode("ascii"),
        usedforsecurity=False,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def encode_ws_frame(opcode: int, payload: bytes = b"") -> bytes:
    """Encode an unmasked server-to-client WebSocket frame."""
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    return bytes(header) + payload


def _read_exact(
    rfile: _ReadableStream,
    count: int,
    *,
    allow_initial_timeout: bool = False,
    mid_frame_deadline_s: float = 10.0,
) -> bytes | None:
    if count == 0:
        return b""
    buf = bytearray()
    started: float | None = None
    while len(buf) < count:
        try:
            chunk = rfile.read(count - len(buf))
        except TimeoutError:
            if not buf and allow_initial_timeout:
                raise
            if started is None or (time.monotonic() - started) >= mid_frame_deadline_s:
                raise
            continue
        if not chunk:
            return None
        if started is None:
            started = time.monotonic()
        buf.extend(chunk)
    return bytes(buf)


def _read_raw_frame(
    rfile: _ReadableStream,
    *,
    max_payload: int,
    allow_initial_timeout: bool = False,
) -> tuple[bool, int, bytes] | None:
    head = _read_exact(rfile, 2, allow_initial_timeout=allow_initial_timeout)
    if head is None:
        return None
    b1, b2 = head
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    if not masked:
        raise WebSocketError("Client WebSocket frames must be masked.")

    length = b2 & 0x7F
    if length == 126:
        ext = _read_exact(rfile, 2)
        if ext is None:
            return None
        (length,) = struct.unpack("!H", ext)
    elif length == 127:
        ext = _read_exact(rfile, 8)
        if ext is None:
            return None
        (length,) = struct.unpack("!Q", ext)

    if opcode >= 0x8 and length > MAX_WS_CONTROL_PAYLOAD:
        raise WebSocketError(f"WebSocket control frame too large ({length} > {MAX_WS_CONTROL_PAYLOAD}).")
    if length > max_payload:
        raise WebSocketError(f"WebSocket payload too large ({length} > {max_payload}).")

    mask = _read_exact(rfile, 4)
    if mask is None:
        return None
    raw = _read_exact(rfile, length)
    if raw is None:
        return None
    if length:
        full_mask = (mask * ((length + 3) // 4))[:length]
        unmasked = (int.from_bytes(raw, "big") ^ int.from_bytes(full_mask, "big")).to_bytes(
            length, "big"
        )
    else:
        unmasked = b""
    return fin, opcode, unmasked


def read_ws_frame(
    rfile: _ReadableStream,
    *,
    max_payload: int = 8192,
) -> tuple[int, bytes] | None:
    """Read a complete WebSocket message (reassembling continuations up to *max_payload*)."""
    first = _read_raw_frame(rfile, max_payload=max_payload, allow_initial_timeout=True)
    if first is None:
        return None
    fin, opcode, payload = first
    if fin or opcode >= 0x8:
        return opcode, payload

    fragments = bytearray(payload)
    frag_count = 1
    while True:
        nxt = _read_raw_frame(rfile, max_payload=max_payload)
        if nxt is None:
            return None
        n_fin, n_opcode, n_payload = nxt
        if n_opcode >= 0x8:
            # Control frames (e.g. ping/close) may arrive mid-fragmented message.
            if n_opcode == OP_CLOSE:
                return OP_CLOSE, n_payload
            continue
        if n_opcode != OP_CONT:
            raise WebSocketError("Expected WebSocket continuation frame.")
        frag_count += 1
        if frag_count > MAX_WS_FRAGMENTS:
            raise WebSocketError("Too many WebSocket continuation fragments.")
        if len(fragments) + len(n_payload) > max_payload:
            raise WebSocketError("Fragmented WebSocket message exceeds max_payload.")
        fragments.extend(n_payload)
        if n_fin:
            return opcode, bytes(fragments)
