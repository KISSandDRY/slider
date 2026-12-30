"""WebSocket upgrade handshake and input message dispatch for Slider."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
import contextlib
from http import HTTPStatus
import json
import logging
import math
import select
import socket
import ssl
import threading
import time
from typing import TYPE_CHECKING, Any, TypeGuard

from ._security import MAX_TYPE_TEXT_LEN, sanitize_terminal_text
from .backends.base import BackendError
from .presence import MAX_WS_PREVIEW_QUEUE
from .ws import (
    OP_BINARY,
    OP_CLOSE,
    OP_PING,
    OP_PONG,
    OP_TEXT,
    WebSocketError,
    compute_accept_key,
    encode_ws_frame,
    read_ws_frame,
)

if TYPE_CHECKING:
    from .server import RemoteRequestHandler
    from .state import ServerState

logger = logging.getLogger(__name__)
trace_logger = logging.getLogger("slider.trace")


def is_strict_int(value: object) -> TypeGuard[int]:
    """Return True if *value* is an ``int`` and not a ``bool``."""
    return isinstance(value, int) and not isinstance(value, bool)


def validate_keyboard_keys(raw_keys: object) -> list[str] | None:
    """Validate and strip a 1..4 non-empty key-name list from JSON input."""
    if (
        not isinstance(raw_keys, list)
        or not raw_keys
        or len(raw_keys) > 4
        or not all(isinstance(k, str) and k.strip() for k in raw_keys)
    ):
        return None
    return [k.strip() for k in raw_keys]


def _dispatch_ws_annotation(
    state: ServerState,
    kind: object,
    msg: dict[str, Any],
    client_ip: str,
    cookie_header: str,
    send_json: Callable[[dict[str, Any]], None],
) -> bool:
    """Handle visual laser (``lz``) and stroke annotation (``an``) WS frames."""
    try:
        if kind == "lz":
            state.set_visual_laser(
                active=bool(msg.get("active", False)),
                x=msg.get("x"),
                y=msg.get("y"),
                color=msg.get("color") if isinstance(msg.get("color"), str) else None,
                size=msg.get("size"),
                trail_ms=msg.get("trail_ms"),
                client_ip=client_ip,
            )
            return True
        if kind == "an":
            state.handle_annotation_action(
                msg, client_ip=client_ip, cookie_header=cookie_header, need_snapshot=False
            )
            return True
    except (ValueError, PermissionError) as exc:
        send_json({"t": "err", "error": str(exc)})
        return True
    return False


def _dispatch_ws_mouse(
    state: ServerState,
    kind: object,
    msg: dict[str, Any],
    client_ip: str,
    user_agent: str,
) -> bool:
    """Dispatch pointer/scroll/drag/zoom/pinch WebSocket frames; return True if matched."""
    if kind == "m":
        dx, dy = msg.get("dx", 0), msg.get("dy", 0)
        if is_strict_int(dx) and is_strict_int(dy):
            state.queue_mouse_move(dx, dy, client_ip=client_ip, user_agent=user_agent)
        return True
    if kind == "ma":
        rx, ry = msg.get("x"), msg.get("y")
        if (
            not isinstance(rx, bool)
            and not isinstance(ry, bool)
            and isinstance(rx, int | float)
            and isinstance(ry, int | float)
            and math.isfinite(float(rx))
            and math.isfinite(float(ry))
        ):
            state.move_mouse_abs(float(rx), float(ry), client_ip=client_ip, user_agent=user_agent)
        return True
    if kind == "tc":
        rx, ry = msg.get("x"), msg.get("y")
        if (
            not isinstance(rx, bool)
            and not isinstance(ry, bool)
            and isinstance(rx, int | float)
            and isinstance(ry, int | float)
            and math.isfinite(float(rx))
            and math.isfinite(float(ry))
        ):
            state.tap_click_mouse(
                float(rx),
                float(ry),
                str(msg.get("button", "left")),
                client_ip=client_ip,
                user_agent=user_agent,
            )
        return True
    if kind == "s":
        dy, dx = msg.get("dy", 0), msg.get("dx", 0)
        if is_strict_int(dy) and is_strict_int(dx):
            state.queue_mouse_scroll(dy, dx, client_ip=client_ip, user_agent=user_agent)
        return True
    if kind == "c":
        state.click_mouse(str(msg.get("button", "left")), client_ip=client_ip, user_agent=user_agent)
        return True
    if kind == "md":
        state.mouse_down(str(msg.get("button", "left")), client_ip=client_ip, user_agent=user_agent)
        return True
    if kind == "mu":
        state.mouse_up(str(msg.get("button", "left")), client_ip=client_ip, user_agent=user_agent)
        return True
    if kind == "z":
        delta = msg.get("delta", 0)
        if is_strict_int(delta):
            state.zoom_view(delta, client_ip=client_ip, user_agent=user_agent)
        return True
    if kind == "zp":
        phase = str(msg.get("phase", ""))
        raw_scale = msg.get("scale", 1.0)
        if (
            phase in ("begin", "update", "end")
            and not isinstance(raw_scale, bool)
            and isinstance(raw_scale, int | float)
            and math.isfinite(float(raw_scale))
        ):
            state.pinch_zoom(phase, float(raw_scale), client_ip=client_ip, user_agent=user_agent)
        return True
    return False


def dispatch_ws_message(
    state: ServerState,
    msg: dict[str, Any],
    client_ip: str,
    user_agent: str,
    send_json: Callable[[dict[str, Any]], None],
    *,
    cookie_header: str = "",
) -> None:
    """Dispatch a single decoded WebSocket JSON message to ``ServerState``."""
    kind = msg.get("t")
    if _dispatch_ws_annotation(state, kind, msg, client_ip, cookie_header, send_json):
        return
    try:
        if _dispatch_ws_mouse(state, kind, msg, client_ip, user_agent):
            return
        if kind == "kt":
            raw_text = msg.get("text")
            if isinstance(raw_text, str) and 1 <= len(raw_text) <= MAX_TYPE_TEXT_LEN:
                state.type_text(raw_text, client_ip=client_ip, user_agent=user_agent)
            else:
                send_json({"t": "err", "error": f"'text' must be 1..{MAX_TYPE_TEXT_LEN} characters"})
            return
        if kind == "kk":
            keys = validate_keyboard_keys(msg.get("keys"))
            if keys is not None:
                state.press_keyboard_combo(keys, client_ip=client_ip, user_agent=user_agent)
            else:
                send_json({"t": "err", "error": "'keys' must be 1..4 non-empty strings"})
            return
        if kind == "med":
            media_action = str(msg.get("action") or "").strip().lower()
            try:
                state.trigger_media_action(media_action, client_ip=client_ip, user_agent=user_agent)
            except ValueError as exc:
                send_json({"t": "err", "error": str(exc)})
            return
        if kind == "ping":
            raw_rtt = msg.get("rtt_ms")
            if (
                raw_rtt is not None
                and not isinstance(raw_rtt, bool)
                and isinstance(raw_rtt, int | float)
            ):
                state.telemetry.record_rtt(float(raw_rtt), transport="ws", client_ip=client_ip)
            pong: dict[str, Any] = {"t": "pong", "protocol_version": 2, "epoch": state.boot_epoch}
            if "ts" in msg and not isinstance(msg["ts"], bool) and isinstance(msg["ts"], int | float):
                pong["ts"] = msg["ts"]
            send_json(pong)
            return
    except BackendError as exc:
        send_json({"t": "err", "error": str(exc)})


def _validate_ws_upgrade(handler: RemoteRequestHandler) -> str | None:
    upgrade = (handler.headers.get("Upgrade") or "").strip().lower()
    conn_hdr = (handler.headers.get("Connection") or "").lower()
    ws_key = (handler.headers.get("Sec-WebSocket-Key") or "").strip()
    if upgrade != "websocket" or "upgrade" not in conn_hdr or not ws_key:
        logger.warning(
            "Rejected invalid WebSocket headers from %s (upgrade=%r, conn=%r)",
            handler.client_address[0],
            upgrade,
            conn_hdr,
        )
        handler._send_json(
            HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Expected WebSocket upgrade request"}
        )
        return None
    if not handler.is_same_origin():
        logger.warning(
            "Rejected WebSocket from %s due to Origin/Host mismatch (origin=%r, host=%r)",
            handler.client_address[0],
            sanitize_terminal_text(handler.headers.get("Origin", "")),
            sanitize_terminal_text(handler.headers.get("Host", "")),
        )
        handler.send_json(
            HTTPStatus.FORBIDDEN, {"ok": False, "error": "Cross-origin WebSocket rejected"}
        )
        return None
    if not handler.server.state.can_accept_ws(handler.client_address[0]):
        handler.send_json(
            HTTPStatus.SERVICE_UNAVAILABLE,
            {"ok": False, "error": "Too many active WebSocket connections"},
        )
        return None
    return ws_key


def _process_ws_text_payload(
    state: ServerState,
    payload: bytes,
    *,
    client_ip: str,
    user_agent: str,
    cookie_header: str,
    last_mute_warn: float,
    send_json: Callable[[dict[str, Any]], None],
    sock: Any = None,
) -> float:
    try:
        msg = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        send_json({"t": "err", "error": "Invalid JSON message"})
        return last_mute_warn
    if not isinstance(msg, dict):
        return last_mute_warn
    kind = msg.get("t")
    if trace_logger.isEnabledFor(logging.INFO):
        trace_logger.info(
            "WS recv client=%s type=%s bytes=%d",
            client_ip,
            sanitize_terminal_text(str(kind or "")),
            len(payload),
        )
    if kind == "kf":
        if sock is not None:
            state.request_ws_keyframe(sock)
        return last_mute_warn
    if kind == "vp":
        if sock is not None:
            raw_tier = msg.get("tier")
            state.update_ws_viewport(
                sock,
                width=msg.get("w"),
                height=msg.get("h"),
                dpr=msg.get("dpr"),
                zoom=msg.get("zoom"),
                tier=str(raw_tier) if isinstance(raw_tier, str) else None,
            )
        return last_mute_warn
    if kind in (
        "m",
        "ma",
        "tc",
        "s",
        "c",
        "md",
        "mu",
        "z",
        "zp",
        "kt",
        "kk",
        "an",
        "lz",
        "med",
    ):
        if state.is_client_muted(client_ip, cookie_header):
            now = time.monotonic()
            if now - last_mute_warn > 2.0 or kind in ("c", "md", "z", "kt", "kk", "an", "med"):
                last_mute_warn = now
                send_json({"t": "err", "error": "Input muted by admin"})
            return last_mute_warn
        holder = state.stage_handoff_blocker(client_ip, cookie_header)
        if holder is not None:
            now = time.monotonic()
            if now - last_mute_warn > 2.0 or kind in ("c", "md", "z", "kt", "kk", "an", "med"):
                last_mute_warn = now
                send_json({"t": "err", "error": f"Stage control is currently held by {holder}"})
            return last_mute_warn
    dispatch_ws_message(state, msg, client_ip, user_agent, send_json, cookie_header=cookie_header)
    return last_mute_warn


class _WsSocketReader:
    """Explicit bytearray-backed WebSocket reader that never hides bytes inside C BufferedReader."""

    __slots__ = ("_buf", "_sock")

    def __init__(self, sock: socket.socket, initial: bytes = b"") -> None:
        self._sock = sock
        self._buf = bytearray(initial)

    def has_buffered(self) -> bool:
        if self._buf:
            return True
        pending_fn = getattr(self._sock, "pending", None)
        if callable(pending_fn):
            with contextlib.suppress(OSError, ssl.SSLError):
                if int(pending_fn()) > 0:
                    return True
        return False

    def read(self, size: int = -1, /) -> bytes:
        if size == 0:
            return b""
        if not self._buf:
            chunk = self._sock.recv(8192 if size < 0 else max(4096, size))
            if not chunk:
                return b""
            self._buf.extend(chunk)
        if size < 0 or size >= len(self._buf):
            out = bytes(self._buf)
            self._buf.clear()
            return out
        out = bytes(self._buf[:size])
        del self._buf[:size]
        return out


def _drain_rfile_prefetched(rfile: Any) -> bytes:
    """Extract any already-buffered bytes from ``rfile`` without blocking on the socket."""
    buf = getattr(rfile, "_read_buf", None)
    if isinstance(buf, bytes | bytearray) and buf:
        return bytes(buf)
    # Python's C BufferedReader has peek(); only call if raw is non-blocking, never block.
    return b""


def _drain_inline_previews(
    preview_lock: threading.Lock,
    preview_queue: deque[bytes],
    send_frame: Callable[[int, bytes], None],
    *,
    max_packets: int = 1,
) -> float:
    """Send up to *max_packets* queued preview packets; return elapsed write seconds."""
    sent = 0
    elapsed = 0.0
    while sent < max_packets:
        with preview_lock:
            if not preview_queue:
                return elapsed
            # If multiple frames accumulated, skip stale intermediate ones to avoid input lag.
            if len(preview_queue) > 1 and max_packets == 1:
                packet = preview_queue.pop()
                preview_queue.clear()
            else:
                packet = preview_queue.popleft()
        t0 = time.monotonic()
        send_frame(OP_BINARY, packet)
        elapsed += time.monotonic() - t0
        sent += 1
        if elapsed >= 0.035:
            # Socket backpressure detected: drop any remaining queued previews so input stays crisp.
            with preview_lock:
                preview_queue.clear()
            return elapsed
    return elapsed


def _wait_tls_ws_readable(
    handler: RemoteRequestHandler,
    reader: _WsSocketReader | None = None,
    *,
    state: ServerState,
    tls_preview_lock: threading.Lock,
    tls_preview_queue: deque[bytes],
    tls_wake_r: socket.socket | None,
    send_frame: Callable[[int, bytes], None],
) -> str:
    """Wait until the TLS WS socket has readable data, giving input priority over previews.

    Returns ``'read'`` (socket ready to read), ``'timeout'`` (no socket data yet), or ``'close'``.
    """
    if reader is not None and reader.has_buffered():
        return "read"
    sock = handler.connection
    # Always prioritize immediately-readable input frames before pushing a preview frame.
    try:
        r_now, _, _ = select.select([sock], [], [], 0.0)
        if sock in r_now:
            return "read"
    except (OSError, ValueError):
        return "close"

    with contextlib.suppress(OSError):
        sock.settimeout(0.35)
    _drain_inline_previews(tls_preview_lock, tls_preview_queue, send_frame, max_packets=1)
    if reader is not None and reader.has_buffered():
        return "read"

    wait_s = 0.5 if tls_wake_r is not None else (0.012 if state.mode_snapshot.pointer_mode else 0.15)
    watch = [sock, tls_wake_r] if tls_wake_r is not None else [sock]
    try:
        readable, _, _ = select.select(watch, [], [], wait_s)
    except (OSError, ValueError):
        return "close"
    if sock in readable:
        if tls_wake_r is not None and tls_wake_r in readable:
            with contextlib.suppress(OSError):
                tls_wake_r.recv(256)
        return "read"
    if tls_wake_r is not None and tls_wake_r in readable:
        with contextlib.suppress(OSError):
            tls_wake_r.recv(256)
        with contextlib.suppress(OSError):
            sock.settimeout(0.35)
        _drain_inline_previews(tls_preview_lock, tls_preview_queue, send_frame, max_packets=1)
    return "timeout"


def _run_ws_frame_loop(
    handler: RemoteRequestHandler,
    *,
    reader: _WsSocketReader,
    state: ServerState,
    client_ip: str,
    user_agent: str,
    cookie_header: str,
    is_tls: bool,
    tls_preview_lock: threading.Lock,
    tls_preview_queue: deque[bytes],
    tls_wake_r: socket.socket | None,
    send_frame: Callable[[int, bytes], None],
    send_json: Callable[[dict[str, Any]], None],
) -> None:
    last_mute_warn = 0.0
    missed_pings = 0
    last_activity = time.monotonic()
    while not state.is_stopping():
        if not state.is_ip_lock_allowed(client_ip):
            with contextlib.suppress(OSError, ValueError):
                send_frame(OP_CLOSE, b"")
            return
        if is_tls:
            status = _wait_tls_ws_readable(
                handler,
                reader,
                state=state,
                tls_preview_lock=tls_preview_lock,
                tls_preview_queue=tls_preview_queue,
                tls_wake_r=tls_wake_r,
                send_frame=send_frame,
            )
            if status == "close":
                return
            if status == "timeout":
                if (time.monotonic() - last_activity) >= 45.0:
                    missed_pings += 1
                    if missed_pings >= 2:
                        return
                    last_activity = time.monotonic()
                    send_frame(OP_PING, b"hb")
                continue
            with contextlib.suppress(OSError):
                handler.connection.settimeout(10.0)
        try:
            msg_frame = read_ws_frame(reader)
        except TimeoutError:
            if is_tls:
                with contextlib.suppress(OSError):
                    handler.connection.settimeout(0.35)
                _drain_inline_previews(tls_preview_lock, tls_preview_queue, send_frame, max_packets=1)
                if (time.monotonic() - last_activity) < 45.0:
                    continue
            missed_pings += 1
            if missed_pings >= 2:
                return
            last_activity = time.monotonic()
            send_frame(OP_PING, b"hb")
            continue
        missed_pings = 0
        last_activity = time.monotonic()
        if msg_frame is None:
            return
        opcode, payload = msg_frame
        if opcode == OP_CLOSE:
            with contextlib.suppress(OSError, ValueError):
                send_frame(OP_CLOSE, b"")
            return
        if opcode == OP_PING:
            send_frame(OP_PONG, payload)
            continue
        if opcode == OP_TEXT:
            last_mute_warn = _process_ws_text_payload(
                state,
                payload,
                client_ip=client_ip,
                user_agent=user_agent,
                cookie_header=cookie_header,
                last_mute_warn=last_mute_warn,
                send_json=send_json,
                sock=handler.connection,
            )


def handle_websocket(handler: RemoteRequestHandler) -> None:
    """Upgrade an HTTP/1.1 connection to RFC 6455 WebSocket and process frames."""
    ws_key = _validate_ws_upgrade(handler)
    if ws_key is None:
        return

    client_ip = handler.client_address[0]
    user_agent = handler.headers.get("User-Agent", "")
    state = handler.server.state
    handler.close_connection = True
    is_tls = isinstance(handler.connection, ssl.SSLSocket)
    with contextlib.suppress(OSError):
        handler.connection.settimeout(0.1 if is_tls else 45.0)
        handler.connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    try:
        handler.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.send_header("Sec-WebSocket-Accept", compute_accept_key(ws_key))
        handler.end_headers()
        handler.wfile.flush()
    except OSError:
        return

    send_lock = threading.Lock()
    cookie_header = handler.headers.get("Cookie", "")

    def send_frame(opcode: int, payload: bytes = b"") -> None:
        if trace_logger.isEnabledFor(logging.INFO):
            trace_logger.info("WS send client=%s opcode=0x%x bytes=%d", client_ip, opcode, len(payload))
        frame = encode_ws_frame(opcode, payload)
        with send_lock:
            handler.wfile.write(frame)
            handler.wfile.flush()

    def send_json(data: dict[str, Any]) -> None:
        send_frame(OP_TEXT, json.dumps(data).encode("utf-8"))

    # TLS SSLSockets are not thread-safe for concurrent SSL_read/SSL_write, so drain
    # binary preview packets inline on the WS handler thread woken immediately via socketpair.
    tls_preview_lock = threading.Lock()
    tls_preview_queue: deque[bytes] = deque(maxlen=MAX_WS_PREVIEW_QUEUE)
    tls_wake_r: socket.socket | None = None
    tls_wake_w: socket.socket | None = None
    if is_tls:
        with contextlib.suppress(OSError):
            tls_wake_r, tls_wake_w = socket.socketpair()
            tls_wake_r.setblocking(False)
            tls_wake_w.setblocking(False)

    def enqueue_tls_preview(packet: bytes) -> bool:
        with tls_preview_lock:
            tls_preview_queue.append(packet)
        if tls_wake_w is not None:
            with contextlib.suppress(OSError):
                tls_wake_w.send(b"\x01")
        return True

    if is_tls:
        state.register_ws(handler.connection, client_ip, enqueue_preview=enqueue_tls_preview)
    else:
        state.register_ws(handler.connection, client_ip, send_frame=send_frame)

    if state.mode_snapshot.pointer_mode:
        state.ensure_desktop_watcher()
    logger.info(
        "WebSocket connected from %s (%s)",
        client_ip,
        sanitize_terminal_text(user_agent) or "browser",
    )
    reader = _WsSocketReader(handler.connection, initial=_drain_rfile_prefetched(handler.rfile))
    try:
        _run_ws_frame_loop(
            handler,
            reader=reader,
            state=state,
            client_ip=client_ip,
            user_agent=user_agent,
            cookie_header=cookie_header,
            is_tls=is_tls,
            tls_preview_lock=tls_preview_lock,
            tls_preview_queue=tls_preview_queue,
            tls_wake_r=tls_wake_r,
            send_frame=send_frame,
            send_json=send_json,
        )
    except (
        WebSocketError,
        BrokenPipeError,
        ConnectionResetError,
        TimeoutError,
        ssl.SSLError,
        OSError,
        ValueError,
    ):
        logger.debug("WebSocket disconnected (%s)", client_ip)
    finally:
        for wake_sock in (tls_wake_r, tls_wake_w):
            if wake_sock is not None:
                with contextlib.suppress(OSError):
                    wake_sock.close()
        state.release_held_buttons(client_ip)
        state.clear_laser_if_owner(client_ip)
        state.unregister_ws(handler.connection)
