"""Active WebSocket, SSE, and HTTP client presence hub with binary WS preview streaming."""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
import contextlib
import socket
import threading
import time

from .events import Subscription
from .preview import PreviewFrame, normalize_preview_tier
from .ws import OP_BINARY

HTTP_PRESENCE_TTL_S = 8.0
MAX_HTTP_PRESENCE_IPS = 512
MAX_WS_CONNECTIONS = 32
MAX_WS_PER_IP = 8
MAX_SSE_CONNECTIONS = 64
MAX_SSE_PER_IP = 8
MAX_WS_PREVIEW_QUEUE = 2

_BINARY_PREVIEW_MAGIC = b"PSF1"
_MIME_TO_BINARY_CODE: dict[str, int] = {
    "image/jpeg": 1,
    "image/bmp": 2,
}


def encode_binary_preview_packet(frame: PreviewFrame) -> bytes:
    """Encode a ``PreviewFrame`` into a compact binary WebSocket payload."""
    code = _MIME_TO_BINARY_CODE.get(frame.content_type, 0)
    return _BINARY_PREVIEW_MAGIC + bytes([code]) + int(frame.version).to_bytes(4, "big") + frame.data


class _WsPreviewSender:
    """Per-client bounded async queue isolating slow WebSockets from preview broadcasts."""

    __slots__ = (
        "_closed",
        "_cond",
        "_dropped",
        "_needs_keyframe",
        "_preview_tier",
        "_queue",
        "_send_frame",
        "_sent",
        "_worker_started",
    )

    def __init__(self, send_frame: Callable[[int, bytes], None], *, preview_tier: str = "med") -> None:
        self._send_frame = send_frame
        self._cond = threading.Condition()
        self._queue: deque[bytes] = deque(maxlen=MAX_WS_PREVIEW_QUEUE)
        self._closed = False
        self._worker_started = False
        self._needs_keyframe = True
        self._preview_tier = normalize_preview_tier(preview_tier)
        self._dropped = 0
        self._sent = 0

    @property
    def preview_tier(self) -> str:
        with self._cond:
            return self._preview_tier

    def set_preview_tier(self, tier: str) -> bool:
        norm = normalize_preview_tier(tier)
        with self._cond:
            if norm == self._preview_tier:
                return False
            self._preview_tier = norm
            self._needs_keyframe = True
            return True

    def enqueue(self, packet: bytes, *, keyframe_packet: bytes | None = None) -> bool:
        """Queue *packet* without blocking; auto-upgrade to keyframe on join or queue drop."""
        start_worker = False
        with self._cond:
            if self._closed:
                return False
            chosen = packet
            if self._needs_keyframe and keyframe_packet:
                chosen = keyframe_packet
                self._needs_keyframe = False
            if len(self._queue) >= MAX_WS_PREVIEW_QUEUE:
                self._dropped += 1
                if keyframe_packet:
                    self._queue.clear()
                    chosen = keyframe_packet
                    self._needs_keyframe = False
            self._queue.append(chosen)
            if not self._worker_started:
                self._worker_started = True
                start_worker = True
            self._cond.notify()
        if start_worker:
            threading.Thread(
                target=self._run,
                name="slider-ws-preview",
                daemon=True,
            ).start()
        return True

    def needs_keyframe(self) -> bool:
        with self._cond:
            return self._needs_keyframe

    def mark_needs_keyframe(self) -> None:
        with self._cond:
            self._needs_keyframe = True

    def stats(self) -> tuple[int, int, int]:
        with self._cond:
            return len(self._queue), self._sent, self._dropped

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._closed:
                    self._cond.wait()
                if self._closed:
                    return
                packet = self._queue.popleft()
            try:
                self._send_frame(OP_BINARY, packet)
                with self._cond:
                    self._sent += 1
            except (OSError, ValueError):
                with self._cond:
                    self._closed = True
                    self._queue.clear()
                return

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._queue.clear()
            self._cond.notify_all()


class _InlinePreviewTarget:
    """Adapter wrapping a caller-owned single-threaded preview enqueue callback (e.g. TLS WS)."""

    __slots__ = ("_closed", "_dropped", "_enqueue", "_needs_keyframe", "_preview_tier", "_sent")

    def __init__(self, enqueue: Callable[[bytes], bool], *, preview_tier: str = "med") -> None:
        self._enqueue = enqueue
        self._closed = False
        self._needs_keyframe = True
        self._preview_tier = normalize_preview_tier(preview_tier)
        self._sent = 0
        self._dropped = 0

    @property
    def preview_tier(self) -> str:
        return self._preview_tier

    def set_preview_tier(self, tier: str) -> bool:
        norm = normalize_preview_tier(tier)
        if norm == self._preview_tier:
            return False
        self._preview_tier = norm
        self._needs_keyframe = True
        return True

    def enqueue(self, packet: bytes, *, keyframe_packet: bytes | None = None) -> bool:
        if self._closed:
            return False
        chosen = keyframe_packet if (self._needs_keyframe and keyframe_packet) else packet
        ok = self._enqueue(chosen)
        if ok:
            self._needs_keyframe = False
            self._sent += 1
        else:
            self._needs_keyframe = True
            self._dropped += 1
        return ok

    def needs_keyframe(self) -> bool:
        return self._needs_keyframe

    def mark_needs_keyframe(self) -> None:
        self._needs_keyframe = True

    def stats(self) -> tuple[int, int, int]:
        return 0, self._sent, self._dropped

    def close(self) -> None:
        self._closed = True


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
        self._ws_frame_senders: dict[socket.socket, _WsPreviewSender | _InlinePreviewTarget] = {}
        self._sse_clients: dict[int, str] = {}
        self._sse_entries: dict[int, tuple[Subscription, socket.socket | None]] = {}
        self._stream_started_seq: dict[int, int] = {}
        self._http_last_seen: OrderedDict[str, tuple[float, int]] = OrderedDict()
        self._presence_seq = 0
        self._left_ips: OrderedDict[str, None] = OrderedDict()

    def _mark_left_locked(self, ip: str) -> None:
        if not ip:
            return
        if ip in self._left_ips:
            self._left_ips.move_to_end(ip)
            return
        while len(self._left_ips) >= MAX_HTTP_PRESENCE_IPS:
            self._left_ips.popitem(last=False)
        self._left_ips[ip] = None

    def can_accept_ws(self, client_ip: str = "") -> bool:
        with self._ws_lock:
            if len(self._ws_sockets) >= MAX_WS_CONNECTIONS:
                return False
            if client_ip:
                per_ip = sum(1 for ip in self._ws_sockets.values() if ip == client_ip)
                if per_ip >= MAX_WS_PER_IP:
                    return False
            return True

    def can_accept_sse(self, client_ip: str = "") -> bool:
        with self._ws_lock:
            if len(self._sse_clients) >= MAX_SSE_CONNECTIONS:
                return False
            if client_ip:
                per_ip = sum(1 for ip in self._sse_clients.values() if ip == client_ip)
                if per_ip >= MAX_SSE_PER_IP:
                    return False
            return True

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
                self._mark_left_locked(ip)
        return socket_live | http_live

    def is_online(self, ip: str) -> bool:
        if not ip:
            return False
        with self._ws_lock:
            return ip in self.live_ips_locked()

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
            left_snapshot = set(self._left_ips.keys())
        return ws_count, ws_ips, live_ips, left_snapshot

    def record_client_activity(self, client_ip: str) -> None:
        if not client_ip:
            return
        now = time.monotonic()
        with self._ws_lock:
            was_left = client_ip in self._left_ips
            self._presence_seq += 1
            if client_ip in self._http_last_seen:
                self._http_last_seen.move_to_end(client_ip)
            elif len(self._http_last_seen) >= MAX_HTTP_PRESENCE_IPS:
                self._http_last_seen.popitem(last=False)
            self._http_last_seen[client_ip] = (now, self._presence_seq)
            self._left_ips.pop(client_ip, None)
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
        self._mark_left_locked(c_ip)
        return c_ip

    def register_ws(
        self,
        sock: socket.socket,
        client_ip: str = "",
        send_frame: Callable[[int, bytes], None] | None = None,
        enqueue_preview: Callable[[bytes], bool] | None = None,
    ) -> None:
        prev_sender: _WsPreviewSender | _InlinePreviewTarget | None = None
        with self._ws_lock:
            self._ws_sockets[sock] = client_ip
            self._presence_seq += 1
            self._stream_started_seq[id(sock)] = self._presence_seq
            if enqueue_preview is not None:
                prev_sender = self._ws_frame_senders.get(sock)
                self._ws_frame_senders[sock] = _InlinePreviewTarget(enqueue_preview)
            elif send_frame is not None:
                prev_sender = self._ws_frame_senders.get(sock)
                self._ws_frame_senders[sock] = _WsPreviewSender(send_frame)
            if client_ip:
                self._left_ips.pop(client_ip, None)
        if prev_sender is not None:
            prev_sender.close()
        self._on_notify()

    def broadcast_ws_preview(
        self,
        frame: PreviewFrame,
        *,
        delta_packet: bytes | None = None,
        keyframe_packet: bytes | None = None,
        tier: str | None = None,
    ) -> int:
        norm_tier = normalize_preview_tier(tier) if tier is not None else None
        with self._ws_lock:
            targets = [
                sender
                for sender in self._ws_frame_senders.values()
                if norm_tier is None or sender.preview_tier == norm_tier
            ]
        if not targets:
            return 0
        if delta_packet is not None:
            pkt = delta_packet
            kf = keyframe_packet or delta_packet
        else:
            pkt = encode_binary_preview_packet(frame)
            kf = pkt
        delivered = 0
        for sender in targets:
            if sender.enqueue(pkt, keyframe_packet=kf):
                delivered += 1
        return delivered

    def has_ws_clients(self) -> bool:
        with self._ws_lock:
            return bool(self._ws_sockets)

    def active_ws_tiers(self) -> list[str]:
        """Return deduplicated active preview tiers across connected WS preview clients."""
        with self._ws_lock:
            tiers = {sender.preview_tier for sender in self._ws_frame_senders.values()}
        order = ("high", "med", "low")
        return [t for t in order if t in tiers]

    def set_ws_preview_tier(self, sock: socket.socket, tier: str) -> bool:
        """Update a WS client's preview tier and mark it needing a keyframe if changed."""
        with self._ws_lock:
            sender = self._ws_frame_senders.get(sock)
            if sender is None:
                return False
            return sender.set_preview_tier(tier)

    def needs_any_ws_keyframe(self, *, tier: str | None = None) -> bool:
        """Return True when at least one connected WS preview client (in *tier*) needs a keyframe."""
        norm_tier = normalize_preview_tier(tier) if tier is not None else None
        with self._ws_lock:
            senders = [
                s
                for s in self._ws_frame_senders.values()
                if norm_tier is None or s.preview_tier == norm_tier
            ]
        return any(s.needs_keyframe() for s in senders)

    def ws_queue_pressure(self, *, tier: str | None = None) -> tuple[int, int]:
        """Return ``(max_queue_depth, total_dropped_frames)`` across active WS preview senders."""
        norm_tier = normalize_preview_tier(tier) if tier is not None else None
        with self._ws_lock:
            senders = [
                s
                for s in self._ws_frame_senders.values()
                if norm_tier is None or s.preview_tier == norm_tier
            ]
        max_q = 0
        total_drop = 0
        for s in senders:
            q_len, _sent, dropped = s.stats()
            if q_len > max_q:
                max_q = q_len
            total_drop += dropped
        return max_q, total_drop

    def request_keyframe_for_ws(self, sock: socket.socket) -> bool:
        """Mark *sock* as needing a fresh keyframe on the very next broadcast."""
        with self._ws_lock:
            sender = self._ws_frame_senders.get(sock)
            if sender is None:
                return False
            sender.mark_needs_keyframe()
            return True

    def request_keyframe_all(self) -> None:
        """Mark every active WS client as needing a fresh keyframe."""
        with self._ws_lock:
            for sender in self._ws_frame_senders.values():
                sender.mark_needs_keyframe()

    def unregister_ws(self, sock: socket.socket) -> None:
        now = time.monotonic()
        with self._ws_lock:
            c_ip = self._ws_sockets.pop(sock, "")
            sender = self._ws_frame_senders.pop(sock, None)
            became_offline_ip = self._mark_stream_disconnected_locked(id(sock), c_ip, now)
        if sender is not None:
            sender.close()
        if became_offline_ip:
            self._on_client_offline(became_offline_ip)
        elif c_ip:
            self._on_notify()

    def register_sse(
        self, sub: Subscription, client_ip: str, *, sock: socket.socket | None = None
    ) -> None:
        key = id(sub)
        with self._ws_lock:
            self._sse_clients[key] = client_ip
            self._sse_entries[key] = (sub, sock)
            self._presence_seq += 1
            self._stream_started_seq[key] = self._presence_seq
            if client_ip:
                self._left_ips.pop(client_ip, None)
        self._on_notify()

    def unregister_sse(self, sub: Subscription) -> None:
        now = time.monotonic()
        key = id(sub)
        with self._ws_lock:
            c_ip = self._sse_clients.pop(key, "")
            self._sse_entries.pop(key, None)
            became_offline_ip = self._mark_stream_disconnected_locked(key, c_ip, now)
        if became_offline_ip:
            self._on_client_offline(became_offline_ip)
        elif c_ip:
            self._on_notify()

    def drop_ws_for_ip(self, target_ip: str) -> int:
        with self._ws_lock:
            victims = [sock for sock, s_ip in self._ws_sockets.items() if s_ip == target_ip]
        for sock in victims:
            # Shutdown only (do not close from another thread); the owning WS handler closes it.
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        return len(victims)

    def drop_sse_for_ip(self, target_ip: str) -> int:
        with self._ws_lock:
            victims = [
                self._sse_entries[key]
                for key, s_ip in self._sse_clients.items()
                if s_ip == target_ip and key in self._sse_entries
            ]
        for sub, sock in victims:
            sub.push(None)
            sub.close()
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
        return len(victims)

    def remove_client_ip(self, target_ip: str) -> None:
        """Purge stale presence entries for *target_ip* after a client roams to a new IP."""
        with self._ws_lock:
            self._http_last_seen.pop(target_ip, None)
            self._left_ips.pop(target_ip, None)

    def retire_roamed_ip(self, target_ip: str) -> None:
        """Atomically detach and tear down old streams for *target_ip* without marking it offline.

        Clearing the IP binding before shutting down sockets guarantees that when the old
        WS/SSE handler threads wake up and call ``unregister_ws`` / ``unregister_sse``, they
        never re-insert *target_ip* into ``_left_ips`` or fire ``_on_client_offline`` (which
        would otherwise re-create a ghost client row under the old IP).
        """
        if not target_ip:
            return
        with self._ws_lock:
            ws_victims: list[socket.socket] = []
            for sock, s_ip in list(self._ws_sockets.items()):
                if s_ip == target_ip:
                    self._ws_sockets[sock] = ""
                    ws_victims.append(sock)
            sse_victims: list[tuple[Subscription, socket.socket | None]] = []
            for key, s_ip in list(self._sse_clients.items()):
                if s_ip == target_ip:
                    self._sse_clients[key] = ""
                    entry = self._sse_entries.get(key)
                    if entry is not None:
                        sse_victims.append(entry)
            self._http_last_seen.pop(target_ip, None)
            self._left_ips.pop(target_ip, None)
        for sock in ws_victims:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        for sub, sse_sock in sse_victims:
            sub.push(None)
            sub.close()
            if sse_sock is not None:
                with contextlib.suppress(OSError):
                    sse_sock.shutdown(socket.SHUT_RDWR)

    def queue_metrics(self) -> dict[str, int]:
        """Return lightweight WS/SSE connection, queue depth, and dropped-frame counters."""
        with self._ws_lock:
            ws_count = len(self._ws_sockets)
            sse_count = len(self._sse_clients)
            senders = list(self._ws_frame_senders.values())
        q_depth = 0
        max_q = 0
        sent = 0
        dropped = 0
        for sender in senders:
            depth, s_cnt, d_cnt = sender.stats()
            q_depth += depth
            if depth > max_q:
                max_q = depth
            sent += s_cnt
            dropped += d_cnt
        return {
            "ws_connections": ws_count,
            "sse_connections": sse_count,
            "queue_depth": q_depth,
            "max_queue_depth": max_q,
            "frames_sent": sent,
            "dropped_frames": dropped,
        }

    def close(self) -> None:
        with self._ws_lock:
            sockets = list(self._ws_sockets.keys())
            ws_senders = list(self._ws_frame_senders.values())
            sse_entries = list(self._sse_entries.values())
            self._ws_sockets.clear()
            self._ws_frame_senders.clear()
            self._sse_clients.clear()
            self._sse_entries.clear()
            self._stream_started_seq.clear()
            self._http_last_seen.clear()
            self._left_ips.clear()
        for sender in ws_senders:
            sender.close()
        for sub, sock in sse_entries:
            sub.push(None)
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)
        for sock in sockets:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
