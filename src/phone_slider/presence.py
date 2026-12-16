"""Active WebSocket, SSE, and HTTP client presence hub with binary WS preview streaming."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import socket
import threading
import time
from typing import Any

from .preview import PreviewFrame
from .ws import OP_BINARY

HTTP_PRESENCE_TTL_S = 8.0
MAX_HTTP_PRESENCE_IPS = 512

_BINARY_PREVIEW_MAGIC = b"PSF1"
_MIME_TO_BINARY_CODE: dict[str, int] = {
    "image/jpeg": 1,
    "image/bmp": 2,
}


def encode_binary_preview_packet(frame: PreviewFrame) -> bytes:
    """Encode a ``PreviewFrame`` into a compact binary WebSocket payload."""
    code = _MIME_TO_BINARY_CODE.get(frame.content_type, 0)
    return _BINARY_PREVIEW_MAGIC + bytes([code]) + int(frame.version).to_bytes(4, "big") + frame.data


class PresenceHub:
    """Thread-safe registry for WebSocket sockets, SSE streams, and recent HTTP presence."""

    def __init__(
        self,
        *,
        on_notify: Callable[[], None],
        on_client_offline: Callable[[str], None],
    ) -> None:
        self._on_notify = on_notify
        self._on_client_offline = on_client_offline
        self._ws_lock = threading.Lock()
        self._ws_sockets: dict[socket.socket, str] = {}
        self._ws_frame_senders: dict[socket.socket, Callable[[int, bytes], None]] = {}
        self._sse_clients: dict[int, str] = {}
        self._stream_started_seq: dict[int, int] = {}
        self._http_last_seen: dict[str, tuple[float, int]] = {}
        self._presence_seq = 0
        self._left_ips: set[str] = set()

    def has_listeners(self) -> bool:
        with self._ws_lock:
            return bool(self._ws_sockets or self._sse_clients)

    def live_ips_locked(self, now: float | None = None) -> set[str]:
        cur = time.monotonic() if now is None else now
        socket_live = {ip for ip in self._ws_sockets.values() if ip} | {
            ip for ip in self._sse_clients.values() if ip
        }
        http_live: set[str] = set()
        expired: list[str] = []
        for ip, (ts, _seq) in self._http_last_seen.items():
            if (cur - ts) < HTTP_PRESENCE_TTL_S:
                http_live.add(ip)
            else:
                expired.append(ip)
        for ip in expired:
            self._http_last_seen.pop(ip, None)
            if ip not in socket_live:
                self._left_ips.add(ip)
        return socket_live | http_live

    def is_ip_left_or_unknown(self, ip: str) -> tuple[bool, bool]:
        with self._ws_lock:
            live_ips = self.live_ips_locked()
            is_left = ip in self._left_ips and ip not in live_ips
            return is_left, ip in live_ips

    def snapshot(self, now: float | None = None) -> tuple[int, set[str], set[str], set[str]]:
        with self._ws_lock:
            ws_count = len(self._ws_sockets)
            ws_ips = {ip for ip in self._ws_sockets.values() if ip}
            live_ips = self.live_ips_locked(now)
            left_snapshot = set(self._left_ips)
        return ws_count, ws_ips, live_ips, left_snapshot

    def record_client_activity(self, client_ip: str) -> None:
        if not client_ip:
            return
        now = time.monotonic()
        with self._ws_lock:
            was_left = client_ip in self._left_ips
            self._presence_seq += 1
            if (
                client_ip not in self._http_last_seen
                and len(self._http_last_seen) >= MAX_HTTP_PRESENCE_IPS
            ):
                oldest = next(iter(self._http_last_seen))
                self._http_last_seen.pop(oldest, None)
            self._http_last_seen[client_ip] = (now, self._presence_seq)
            self._left_ips.discard(client_ip)
        if was_left:
            self._on_notify()

    def _mark_stream_disconnected_locked(self, key: int, c_ip: str, now: float) -> str:
        started_seq = self._stream_started_seq.pop(key, 0)
        if not c_ip:
            return ""
        if c_ip in self._ws_sockets.values() or c_ip in self._sse_clients.values():
            return ""
        entry = self._http_last_seen.get(c_ip)
        if entry is not None:
            last_ts, last_seq = entry
            if last_seq > started_seq and (now - last_ts) < HTTP_PRESENCE_TTL_S:
                return ""
            self._http_last_seen.pop(c_ip, None)
        self._left_ips.add(c_ip)
        return c_ip

    def register_ws(
        self,
        sock: socket.socket,
        client_ip: str = "",
        send_frame: Callable[[int, bytes], None] | None = None,
    ) -> None:
        with self._ws_lock:
            self._ws_sockets[sock] = client_ip
            self._presence_seq += 1
            self._stream_started_seq[id(sock)] = self._presence_seq
            if send_frame is not None:
                self._ws_frame_senders[sock] = send_frame
            if client_ip:
                self._left_ips.discard(client_ip)
        self._on_notify()

    def broadcast_ws_preview(self, frame: PreviewFrame) -> int:
        with self._ws_lock:
            targets = list(self._ws_frame_senders.items())
        if not targets:
            return 0
        packet = encode_binary_preview_packet(frame)
        delivered = 0
        for _sock, sender in targets:
            try:
                sender(OP_BINARY, packet)
                delivered += 1
            except OSError:
                continue
        return delivered

    def unregister_ws(self, sock: socket.socket) -> None:
        now = time.monotonic()
        with self._ws_lock:
            c_ip = self._ws_sockets.pop(sock, "")
            self._ws_frame_senders.pop(sock, None)
            became_offline_ip = self._mark_stream_disconnected_locked(id(sock), c_ip, now)
        if became_offline_ip:
            self._on_client_offline(became_offline_ip)
        elif c_ip:
            self._on_notify()

    def register_sse(self, sub: Any, client_ip: str) -> None:
        with self._ws_lock:
            self._sse_clients[id(sub)] = client_ip
            self._presence_seq += 1
            self._stream_started_seq[id(sub)] = self._presence_seq
            if client_ip:
                self._left_ips.discard(client_ip)
        self._on_notify()

    def unregister_sse(self, sub: Any) -> None:
        now = time.monotonic()
        with self._ws_lock:
            c_ip = self._sse_clients.pop(id(sub), "")
            became_offline_ip = self._mark_stream_disconnected_locked(id(sub), c_ip, now)
        if became_offline_ip:
            self._on_client_offline(became_offline_ip)
        elif c_ip:
            self._on_notify()

    def drop_ws_for_ip(self, target_ip: str) -> int:
        with self._ws_lock:
            victims = [sock for sock, s_ip in self._ws_sockets.items() if s_ip == target_ip]
        for sock in victims:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
        return len(victims)

    def close(self) -> None:
        with self._ws_lock:
            sockets = list(self._ws_sockets.keys())
            self._ws_sockets.clear()
            self._ws_frame_senders.clear()
            self._sse_clients.clear()
            self._stream_started_seq.clear()
            self._http_last_seen.clear()
        for sock in sockets:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()
