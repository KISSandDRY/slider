"""HTTP server, SSE event stream, WebSocket transport, and API routing for Slider."""

from __future__ import annotations

from collections.abc import Callable, Iterable
import contextlib
import errno
import gzip
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
import queue
import secrets
import socket
import ssl
import sys
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ._security import (
    MAX_MOUSE_DELTA,
    MAX_SCROLL_DELTA,
    MAX_TYPE_TEXT_LEN,
    const_eq,
    extract_cookie_value,
    mask_token_in_text,
    sanitize_terminal_text,
)
from .admin_routes import handle_admin_get, handle_admin_post
from .backends.base import BackendError, InputBackend
from .client_info import ClientResolver
from .config import RANDOM_PORT_MAX, RANDOM_PORT_MIN, RemoteConfig
from .join_security import InviteTokenError, PinRateLimitError
from .local_api import handle_local_api_delete, handle_local_api_get, handle_local_api_post
from .log_buffer import LogBufferHandler
from .presentation import DeckError, PresentationState
from .preview import PreviewCache
from .qa import QaRateLimitError
from .reactions import ReactionRateLimitError
from .state import ServerState
from .trust_store import TrustStore
from .window_info import WindowInspector
from .ws_handler import handle_websocket, is_strict_int, validate_keyboard_keys

__all__ = [
    "LogBufferHandler",
    "RemoteRequestHandler",
    "ServerState",
    "SliderHTTPServer",
    "create_server",
]

logger = logging.getLogger(__name__)

STATIC_MIME_TYPES: dict[str, str] = {
    "tokens.css": "text/css; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "presenter.css": "text/css; charset=utf-8",
    "admin.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "dom_utils.js": "application/javascript; charset=utf-8",
    "search_utils.js": "application/javascript; charset=utf-8",
    "i18n.js": "application/javascript; charset=utf-8",
    "stage_ui.js": "application/javascript; charset=utf-8",
    "media_nav_ui.js": "application/javascript; charset=utf-8",
    "fullscreen.js": "application/javascript; charset=utf-8",
    "minimap.js": "application/javascript; charset=utf-8",
    "remote_pad.js": "application/javascript; charset=utf-8",
    "presenter.js": "application/javascript; charset=utf-8",
    "presenter_stage.js": "application/javascript; charset=utf-8",
    "presenter_drawer.js": "application/javascript; charset=utf-8",
    "presenter_annotate.js": "application/javascript; charset=utf-8",
    "presenter_qa_rehearsal.js": "application/javascript; charset=utf-8",
    "admin.js": "application/javascript; charset=utf-8",
    "admin_status.js": "application/javascript; charset=utf-8",
    "admin_charts.js": "application/javascript; charset=utf-8",
    "admin_clients.js": "application/javascript; charset=utf-8",
    "admin_logs.js": "application/javascript; charset=utf-8",
    "admin_log_panel.js": "application/javascript; charset=utf-8",
    "admin_modals.js": "application/javascript; charset=utf-8",
    "tab_meta.js": "application/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml; charset=utf-8",
    "sw.js": "application/javascript; charset=utf-8",
}

MAX_JSON_BODY_BYTES = 4096
MAX_ANNOTATE_BODY_BYTES = 32768
_MIN_GZIP_BYTES = 512
_GZIP_MIME_PREFIXES = (
    "text/",
    "application/javascript",
    "application/json",
    "image/svg+xml",
    "image/bmp",
)
_CSP_HEADER = (
    "default-src 'self'; style-src 'self'; script-src 'self'; "
    "img-src 'self' data: blob:; connect-src 'self' ws: wss:; "
    "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
MAX_CONCURRENT_CONNECTIONS = 96
MAX_CONCURRENT_PER_IP = 24
TLS_HANDSHAKE_TIMEOUT_S = 10.0


def _accepts_gzip(accept_encoding: str) -> bool:
    """Return True when HTTP ``Accept-Encoding`` allows ``gzip`` coding."""
    for item in accept_encoding.split(","):
        parts = [part.strip().lower() for part in item.split(";")]
        if parts[0] != "gzip":
            continue
        return not any(
            param.startswith("q=") and param[2:] in ("0", "0.0", "0.00", "0.000") for param in parts[1:]
        )
    return False


class SliderHTTPServer(ThreadingHTTPServer):
    """Multi-threaded HTTP/HTTPS server holding shared ``ServerState``."""

    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(
        self,
        server_address: tuple[str, int],
        state: ServerState,
        *,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self.state = state
        self.ssl_context = ssl_context
        self.is_tls = ssl_context is not None
        self._conn_sem = threading.BoundedSemaphore(MAX_CONCURRENT_CONNECTIONS)
        self._ip_conn_lock = threading.Lock()
        self._ip_conn_counts: dict[str, int] = {}
        self._active_sockets: set[socket.socket] = set()
        self._bound = False
        super().__init__(server_address, RemoteRequestHandler)
        self._bound = True

    @staticmethod
    def _client_ip_from_address(client_address: Any) -> str:
        if isinstance(client_address, tuple) and client_address:
            return str(client_address[0])
        return ""

    def _release_ip_slot(self, client_ip: str) -> None:
        if not client_ip:
            return
        with self._ip_conn_lock:
            cur = self._ip_conn_counts.get(client_ip, 0)
            if cur <= 1:
                self._ip_conn_counts.pop(client_ip, None)
            else:
                self._ip_conn_counts[client_ip] = cur - 1

    def process_request(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: Any
    ) -> None:
        if self.state.is_stopping():
            self.shutdown_request(request)
            return
        if not self._conn_sem.acquire(blocking=False):
            logger.warning(
                "Rejected connection from %s: max concurrent connections reached", client_address
            )
            self.shutdown_request(request)
            return
        client_ip = self._client_ip_from_address(client_address)
        if client_ip:
            with self._ip_conn_lock:
                cur = self._ip_conn_counts.get(client_ip, 0)
                if cur >= MAX_CONCURRENT_PER_IP:
                    self._conn_sem.release()
                    logger.warning(
                        "Rejected connection from %s: max concurrent per-IP connections (%d) reached",
                        client_address,
                        MAX_CONCURRENT_PER_IP,
                    )
                    self.shutdown_request(request)
                    return
                self._ip_conn_counts[client_ip] = cur + 1
        try:
            super().process_request(request, client_address)
        except Exception:
            self._release_ip_slot(client_ip)
            self._conn_sem.release()
            raise

    def process_request_thread(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: Any
    ) -> None:
        client_ip = self._client_ip_from_address(client_address)
        sock = request if isinstance(request, socket.socket) else None
        if sock is not None:
            with self._ip_conn_lock:
                self._active_sockets.add(sock)
        try:
            super().process_request_thread(request, client_address)
        finally:
            if sock is not None:
                with self._ip_conn_lock:
                    self._active_sockets.discard(sock)
            self._release_ip_slot(client_ip)
            self._conn_sem.release()

    def close_active_connections(self) -> None:
        """Forcibly unblock all open keep-alive client sockets during shutdown."""
        with self._ip_conn_lock:
            sockets = list(self._active_sockets)
            self._active_sockets.clear()
        for sock in sockets:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def finish_request(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: Any
    ) -> None:
        if self.ssl_context is not None and isinstance(request, socket.socket):
            try:
                request.settimeout(TLS_HANDSHAKE_TIMEOUT_S)
                wrapped = self.ssl_context.wrap_socket(request, server_side=True)
            except (ssl.SSLError, OSError, EOFError, TimeoutError) as exc:
                logger.debug("TLS handshake failed/aborted from %s: %s", client_address, exc)
                with contextlib.suppress(OSError):
                    request.close()
                return
            with self._ip_conn_lock:
                self._active_sockets.discard(request)
                self._active_sockets.add(wrapped)
            try:
                super().finish_request(wrapped, client_address)
            finally:
                with self._ip_conn_lock:
                    self._active_sockets.discard(wrapped)
                with contextlib.suppress(OSError):
                    wrapped.close()
            return
        super().finish_request(request, client_address)

    def handle_error(self, request: object, client_address: tuple[str, int] | object) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, ConnectionError | TimeoutError | ssl.SSLError | EOFError):
            logger.debug("Client socket disconnected (%s): %s", client_address, exc)
            return
        logger.debug("Unhandled socket error from %s", client_address, exc_info=True)

    def close_socket_only(self) -> None:
        """Close the listening socket and active client connections without closing shared ServerState."""
        self.close_active_connections()
        super().server_close()

    def server_close(self) -> None:
        if getattr(self, "_bound", True):
            self.state.close()
        self.close_active_connections()
        super().server_close()


class RemoteRequestHandler(BaseHTTPRequestHandler):
    """HTTP/1.1 handler serving the remote UI, SSE updates, WebSocket stream, and admin APIs."""

    server: SliderHTTPServer
    protocol_version = "HTTP/1.1"
    timeout = 15.0

    def setup(self) -> None:
        self._requests_handled = 0
        super().setup()
        with contextlib.suppress(OSError):
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def parse_request(self) -> bool:
        ok = super().parse_request()
        if ok:
            self._requests_handled += 1
        return ok

    def handle(self) -> None:
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError, TimeoutError, ssl.SSLError, OSError) as exc:
            self.close_connection = True
            logger.debug("Keep-alive connection closed (%s): %s", self.client_address[0], exc)

    def log_error(self, format: str, *args: object) -> None:
        if args and isinstance(args[0], TimeoutError):
            self.close_connection = True
            if self._requests_handled == 0:
                logger.debug("Idle client connection timed out (%s)", self.address_string())
            return
        self.log_message(format, *args)

    def _authorize_request(self, *, send_body: bool = True) -> list[str] | None:
        parsed_url = urlsplit(self.path)
        raw_path = parsed_url.path
        segments = [seg for seg in raw_path.split("/") if seg]
        client_ip = self.client_address[0]
        user_agent = self.headers.get("User-Agent", "")
        if self.server.state.is_token_rate_limited(client_ip):
            self.server.state.telemetry.record_rate_limit("token")
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"ok": False, "error": "Too many failed authorization attempts."},
                send_body=send_body,
            )
            return None
        if not segments:
            self.server.state.record_token_failure(client_ip)
            safe_path = sanitize_terminal_text(raw_path)
            logger.warning("Rejected unauthorized %s %s from %s", self.command, safe_path, client_ip)
            self._send_forbidden(send_body=send_body)
            return None
        self._pending_client_cookie = ""
        self._pending_pin_cookie = ""
        self._token_grace_remaining = 0
        cookie_hdr = self.headers.get("Cookie", "")
        role_invite_code = ""
        if len(segments) == 3 and segments[1] == "join":
            role_invite_code = segments[2]
        elif parsed_url.query:
            role_invite_code = parse_qs(parsed_url.query).get("role_key", [""])[0]
        tok_status, grace_rem = self.server.state.validate_url_token(segments[0])
        if not self.server.state.authorize(
            segments[0],
            client_ip,
            user_agent=user_agent,
            ctl_header=self.headers.get("X-Slider-Ctl", ""),
            cookie_header=cookie_hdr,
            role_invite_code=role_invite_code,
        ):
            if not self.server.state.has_valid_token(segments[0]):
                self.server.state.record_token_failure(client_ip)
            safe_path = sanitize_terminal_text(
                mask_token_in_text(raw_path, self.server.state.config.token)
            )
            logger.warning("Rejected unauthorized %s %s from %s", self.command, safe_path, client_ip)
            if len(segments) >= 2 and segments[1] == "api":
                code, msg = self.server.state.diagnose_rejection_reason(
                    segments[0],
                    client_ip,
                    cookie_header=cookie_hdr,
                    role_invite_code=role_invite_code,
                )
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error_code": code, "error": msg},
                    send_body=send_body,
                )
            else:
                self._send_forbidden(send_body=send_body)
            return None
        if tok_status == "grace" and grace_rem > 0:
            self._token_grace_remaining = grace_rem
        bound_cookie = self.server.state.get_client_cookie_for_ip(client_ip)
        if bound_cookie:
            incoming_cookie = extract_cookie_value(cookie_hdr, "slider_client")
            if not incoming_cookie or not const_eq(incoming_cookie, bound_cookie):
                self._pending_client_cookie = bound_cookie
        self.server.state.client_resolver.observe_client_hints(
            client_ip,
            ch_platform=self.headers.get("Sec-CH-UA-Platform", ""),
            ch_mobile=self.headers.get("Sec-CH-UA-Mobile", ""),
            ch_model=self.headers.get("Sec-CH-UA-Model", ""),
            user_agent=user_agent,
        )
        return segments[1:]

    def _read_json_body(self, *, max_bytes: int = MAX_JSON_BODY_BYTES) -> dict[str, Any] | None:
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return None
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            self.close_connection = True
            return None
        if length == 0:
            return {}
        if length < 0 or length > max_bytes:
            self.close_connection = True
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _client_cookie_header(self, cookie_value: str) -> str:
        parts = [f"slider_client={cookie_value}", "HttpOnly", "SameSite=Lax", "Path=/"]
        if not self.server.state.config.ephemeral:
            parts.append("Max-Age=604800")
        if self.server.is_tls:
            parts.append("Secure")
        return "; ".join(parts)

    def _pin_cookie_header(self, cookie_value: str) -> str:
        parts = [f"slider_pin={cookie_value}", "HttpOnly", "SameSite=Lax", "Path=/"]
        if self.server.is_tls:
            parts.append("Secure")
        return "; ".join(parts)

    def _send_security_headers(self) -> None:
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", _CSP_HEADER)
        grace_rem = getattr(self, "_token_grace_remaining", 0)
        if grace_rem > 0:
            self._token_grace_remaining = 0
            self.send_header("X-Slider-Token-Grace", str(grace_rem))
        pending_cookie = getattr(self, "_pending_client_cookie", "")
        if pending_cookie:
            self._pending_client_cookie = ""
            self.send_header("Set-Cookie", self._client_cookie_header(pending_cookie))
        pending_pin = getattr(self, "_pending_pin_cookie", "")
        if pending_pin:
            self._pending_pin_cookie = ""
            self.send_header("Set-Cookie", self._pin_cookie_header(pending_pin))

    def _send_bytes(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        *,
        send_body: bool = True,
        cache_control: str = "no-store",
        etag: str | None = None,
        extra_headers: dict[str, str] | None = None,
        gzip_body: bytes | None = None,
        allow_gzip: bool = True,
    ) -> None:
        compressible = allow_gzip and content_type.startswith(_GZIP_MIME_PREFIXES)
        out_body = body
        encoded_gzip = False
        if compressible and _accepts_gzip(self.headers.get("Accept-Encoding") or ""):
            candidate = (
                gzip_body
                if gzip_body is not None
                else (gzip.compress(body, compresslevel=5) if len(body) >= _MIN_GZIP_BYTES else None)
            )
            if candidate is not None and len(candidate) < len(body):
                out_body = candidate
                encoded_gzip = True
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(out_body)))
            self.send_header("Cache-Control", cache_control)
            if compressible:
                self.send_header("Vary", "Accept-Encoding")
            if encoded_gzip:
                self.send_header("Content-Encoding", "gzip")
            if etag is not None:
                self.send_header("ETag", etag)
            if extra_headers:
                for hdr_k, hdr_v in extra_headers.items():
                    self.send_header(hdr_k, hdr_v)
            self._send_security_headers()
            self.end_headers()
            if send_body and out_body:
                self.wfile.write(out_body)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            self.close_connection = True
            logger.debug("Client disconnected before response completed (%s)", self.client_address[0])

    def _send_chunked_text_stream(
        self,
        chunks: Iterable[bytes],
        *,
        content_type: str = "text/plain; charset=utf-8",
        content_disposition: str | None = None,
        send_body: bool = True,
    ) -> None:
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            if content_disposition:
                self.send_header("Content-Disposition", content_disposition)
            if send_body:
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.send_header("Content-Length", "0")
            self._send_security_headers()
            self.end_headers()
            if not send_body:
                return
            for chunk in chunks:
                if not chunk:
                    continue
                self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii"))
                self.wfile.write(chunk)
                self.wfile.write(b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            self.close_connection = True
            logger.debug("Client disconnected during log export (%s)", self.client_address[0])

    def _is_trusted_proxy(self) -> bool:
        proxies = self.server.state.config.trusted_proxies
        if not proxies:
            return False
        peer = self.client_address[0]
        return peer in proxies

    def is_same_origin(self) -> bool:
        sec_fetch = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch and sec_fetch not in ("same-origin", "none"):
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        host_hdr = (self.headers.get("Host") or "").strip()
        expected_scheme = "https" if self.server.is_tls else "http"
        if self._is_trusted_proxy():
            fwd_proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
            if fwd_proto in ("http", "https"):
                expected_scheme = fwd_proto
            fwd_host = (self.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
            if fwd_host:
                host_hdr = fwd_host
        parsed_origin = urlsplit(origin)
        return bool(
            host_hdr
            and parsed_origin.scheme.lower() == expected_scheme
            and parsed_origin.netloc.lower() == host_hdr.lower()
        )

    _is_same_origin = is_same_origin

    def _send_no_content(self) -> None:
        try:
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            self.close_connection = True

    def _send_not_modified(self, etag: str, *, cache_control: str = "no-store") -> None:
        try:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", cache_control)
            self._send_security_headers()
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            self.close_connection = True

    def send_json(
        self,
        status: HTTPStatus | int,
        payload: dict[str, Any],
        *,
        send_body: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self._send_bytes(
            HTTPStatus(status),
            encoded,
            "application/json; charset=utf-8",
            send_body=send_body,
            extra_headers=extra_headers,
        )

    _send_json = send_json

    def _send_forbidden(self, *, send_body: bool = True) -> None:
        self._send_bytes(
            HTTPStatus.FORBIDDEN,
            b"Forbidden",
            "text/plain; charset=utf-8",
            send_body=send_body,
        )

    def _require_admin(self, *, send_body: bool = True) -> bool:
        ctl_hdr = self.headers.get("X-Slider-Ctl", "")
        if self.server.state.is_admin_request(
            self.client_address[0],
            self.headers.get("Cookie", ""),
            ctl_hdr,
        ):
            return True
        self._send_json(
            HTTPStatus.FORBIDDEN,
            {"ok": False, "error": "Admin access required."},
            send_body=send_body,
        )
        return False

    def _admin_cookie_header(self, session_value: str, *, max_age: int | None = None) -> str:
        parts = [f"slider_admin={session_value}", "HttpOnly", "SameSite=Strict", "Path=/"]
        if self.server.is_tls:
            parts.append("Secure")
        if max_age is not None:
            parts.append(f"Max-Age={max_age}")
        return "; ".join(parts)

    def _handle_audio_stream_get(self, *, send_body: bool) -> None:
        """Stream live host loopback PCM audio (24kHz mono s16le) when enabled in Remote or Media mode."""
        self.close_connection = True
        streamer = self.server.state.audio_streamer
        mode_name = self.server.state.mode_snapshot.mode
        if not streamer.enabled or mode_name not in ("remote", "media"):
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error": "Host audio streaming is disabled."},
                send_body=send_body,
            )
            return
        sub_q = streamer.subscribe()
        if sub_q is None:
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error": "Host audio capture unavailable or listener limit reached."},
                send_body=send_body,
            )
            return
        with contextlib.suppress(OSError):
            self.connection.settimeout(15.0)
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "audio/pcm; rate=24000; channels=1")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self._send_security_headers()
            self.end_headers()
            if not send_body:
                return
            silence_keepalive = b"\x00" * 960  # 20ms silence keepalive prevents browser stall
            while not self.server.state.is_stopping() and streamer.enabled:
                try:
                    chunk = sub_q.get(timeout=1.5)
                except queue.Empty:
                    chunk = silence_keepalive
                if chunk is None:
                    break
                if not chunk:
                    continue
                header = f"{len(chunk):x}\r\n".encode("ascii")
                self.wfile.write(header + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, ssl.SSLError, OSError):
            logger.debug("Audio stream client disconnected (%s)", self.client_address[0])
        finally:
            streamer.unsubscribe(sub_q)

    def _handle_sse_events(self) -> None:
        self.close_connection = True
        client_ip = self.client_address[0]
        if not self.server.state.can_accept_sse(client_ip):
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error": "Too many active event streams"},
            )
            return
        with contextlib.suppress(OSError):
            self.connection.settimeout(10.0)
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        self.server.state.ensure_desktop_watcher()
        sub = self.server.state.event_bus.subscribe()
        self.server.state.register_sse(sub, client_ip, sock=self.connection)
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self._send_security_headers()
            self.end_headers()

            cookie_hdr = self.headers.get("Cookie", "")
            is_muted = self.server.state.is_client_muted(client_ip, cookie_hdr)
            initial = self.server.state.get_presentation_snapshot(
                client_ip=client_ip, include_notes=not is_muted
            )
            initial["client_muted"] = is_muted
            initial["client_mute_remaining_s"] = self.server.state.get_client_mute_remaining(client_ip)
            self.wfile.write(f"event: state\ndata: {json.dumps(initial)}\n\n".encode())
            self.wfile.flush()

            while True:
                try:
                    msg = sub.get(timeout=8.0)
                except queue.Empty:
                    self.server.state.prune_expired_access_timers()
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if msg is None:
                    break
                data_out = msg.data
                if msg.event == "state" and isinstance(data_out, dict):
                    data_out = dict(data_out)
                    data_out["client_muted"] = self.server.state.is_client_muted(client_ip, cookie_hdr)
                    data_out["client_mute_remaining_s"] = self.server.state.get_client_mute_remaining(
                        client_ip
                    )
                payload = json.dumps(data_out)
                self.wfile.write(f"event: {msg.event}\ndata: {payload}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, ssl.SSLError, OSError):
            logger.debug("SSE client disconnected (%s)", client_ip)
        finally:
            self.server.state.unregister_sse(sub)
            sub.close()

    def _handle_tls_ca_get(self, *, send_body: bool) -> None:
        ca_path = self.server.state.tls_ca_cert_path
        if ca_path is None or not ca_path.is_file():
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": "Local CA certificate not available."},
                send_body=send_body,
            )
            return
        try:
            ca_bytes = ca_path.read_bytes()
        except OSError:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": "Failed to read Local CA certificate."},
                send_body=send_body,
            )
            return
        self._send_bytes(
            HTTPStatus.OK,
            ca_bytes,
            "application/x-x509-ca-cert",
            send_body=send_body,
            extra_headers={"Content-Disposition": 'attachment; filename="slider-local-ca.crt"'},
        )

    def _handle_misc_api_get(self, subpath: list[str], query: str, *, send_body: bool) -> bool:
        if subpath == ["api", "ping"]:
            client_ip = self.client_address[0]
            allowed, retry_after = self.server.state.allow_ping_probe(client_ip)
            if not allowed:
                self._send_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    {
                        "ok": False,
                        "error": f"Connection test rate limited. Try again in {retry_after}s.",
                        "retry_after_s": retry_after,
                    },
                    send_body=send_body,
                    extra_headers={"Retry-After": str(retry_after)},
                )
                return True
            qs = parse_qs(query)
            pad_bytes = 0
            raw_pad = qs.get("bytes", ["0"])[0]
            if raw_pad.isdigit():
                pad_bytes = min(32768, max(0, int(raw_pad)))
            payload: dict[str, Any] = {
                "ok": True,
                "server_ts_ms": int(time.time() * 1000),
                "epoch": self.server.state.boot_epoch,
                "protocol_version": 2,
            }
            if pad_bytes > 0:
                payload["pad"] = "0" * pad_bytes
            self._send_json(HTTPStatus.OK, payload, send_body=send_body)
            return True
        if subpath == ["api", "telemetry"]:
            is_adm = self.server.state.is_admin_request(
                self.client_address[0],
                self.headers.get("Cookie", ""),
                self.headers.get("X-Slider-Ctl", ""),
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "telemetry": self.server.state.get_telemetry_snapshot(include_client_ips=is_adm),
                },
                send_body=send_body,
            )
            return True
        if subpath == ["api", "reactions"]:
            snap = self.server.state.reactions.snapshot()
            snap["ok"] = True
            self._send_json(HTTPStatus.OK, snap, send_body=send_body)
            return True
        if subpath == ["api", "audio", "stream"]:
            self._handle_audio_stream_get(send_body=send_body)
            return True
        if subpath == ["api", "media", "audio"]:
            status = self.server.state.get_host_audio_status()
            status["ok"] = True
            self._send_json(HTTPStatus.OK, status, send_body=send_body)
            return True
        if subpath == ["api", "tls", "ca.crt"]:
            self._handle_tls_ca_get(send_body=send_body)
            return True
        if subpath == ["api", "handoff"]:
            snap = self.server.state.stage_handoff.snapshot()
            snap["ok"] = True
            self._send_json(HTTPStatus.OK, snap, send_body=send_body)
            return True
        if subpath == ["api", "annotations"]:
            qs = parse_qs(query)
            req_key = qs.get("slide_key", [""])[0].strip() or None
            snap = self.server.state.get_annotations_snapshot(req_key)
            if self.server.state.is_admin_request(
                self.client_address[0],
                self.headers.get("Cookie", ""),
                self.headers.get("X-Slider-Ctl", ""),
            ):
                snap["paint_blocked_clients"] = self.server.state.get_paint_blocked_clients()
            snap["ok"] = True
            self._send_json(HTTPStatus.OK, snap, send_body=send_body)
            return True
        if subpath == ["api", "monitors"]:
            client_ip = self.client_address[0]
            if not self.server.state.is_admin_request(
                client_ip, self.headers.get("Cookie", ""), self.headers.get("X-Slider-Ctl", "")
            ):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error": "Monitor selection is restricted to Admin."},
                    send_body=send_body,
                )
                return True
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "selected": self.server.state.selected_monitor,
                    "monitors": self.server.state.list_monitors(),
                },
                send_body=send_body,
            )
            return True
        if subpath == ["api", "clipboard"]:
            client_ip = self.client_address[0]
            cookie_hdr = self.headers.get("Cookie", "")
            ctl_hdr = self.headers.get("X-Slider-Ctl", "")
            try:
                text = self.server.state.read_host_clipboard(client_ip, cookie_hdr, ctl_hdr)
            except PermissionError as exc:
                self._send_json(
                    HTTPStatus.FORBIDDEN, {"ok": False, "error": str(exc)}, send_body=send_body
                )
                return True
            except RuntimeError as exc:
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": str(exc)}, send_body=send_body
                )
                return True
            self._send_json(HTTPStatus.OK, {"ok": True, "text": text}, send_body=send_body)
            return True
        return False

    def _handle_config_get(self, *, send_body: bool) -> None:
        cookie_hdr = self.headers.get("Cookie", "")
        ctl_hdr = self.headers.get("X-Slider-Ctl", "")
        client_ip = self.client_address[0]
        pin_required = self.server.state.join_security.pin_required
        pin_verified = self.server.state.is_pin_verified(client_ip, cookie_hdr, ctl_hdr)
        if pin_required and not pin_verified:
            self._send_json(
                HTTPStatus.OK,
                {
                    "title": self.server.state.mode_snapshot.title or "Slider",
                    "mode": self.server.state.mode_snapshot.mode,
                    "pin_required": True,
                    "pin_verified": False,
                    "actions": [],
                    "protocol_version": 2,
                    "epoch": self.server.state.boot_epoch,
                },
                send_body=send_body,
            )
            return
        is_admin = self.server.state.is_admin_request(client_ip, cookie_hdr)
        payload = self.server.state.get_public_config(client_ip=client_ip, is_admin=is_admin)
        payload["pin_required"] = pin_required
        payload["pin_verified"] = pin_verified
        payload["client_ip"] = client_ip
        payload["client_name"] = self.server.state.get_client_display_name(client_ip)
        payload["client_role"] = self.server.state.get_client_role(client_ip, cookie_hdr)
        payload["client_capabilities"] = self.server.state.get_client_capabilities(client_ip, cookie_hdr)
        payload["client_muted"] = self.server.state.is_client_muted(client_ip, cookie_hdr)
        payload["client_mute_remaining_s"] = self.server.state.get_client_mute_remaining(client_ip)
        payload["client_explicitly_muted"] = self.server.state.is_client_explicitly_muted(
            client_ip, cookie_hdr
        )
        payload["can_paint"] = self.server.state.can_client_paint(client_ip, cookie_hdr)
        payload["client_paint_enabled"] = self.server.state.client_paint_enabled
        payload["client_paint_blocked"] = self.server.state.access.is_client_paint_blocked(
            self.client_address[0], self.headers.get("Cookie", "")
        )
        payload["lock_ip"] = bool(self.server.state.config.lock_ip)
        payload["single_client_mode"] = bool(self.server.state.config.lock_ip)
        payload["clipboard_enabled"] = self.server.state.clipboard_enabled
        payload["reactions_enabled"] = self.server.state.reactions.enabled
        payload["stage_handoff_enabled"] = self.server.state.stage_handoff.enabled
        payload["remote_audio"] = self.server.state.audio_streamer.status_dict()
        payload["keyboard_shortcuts"] = [
            {"label": item["label"], "keys": list(item["keys"])}
            for item in self.server.state.config.keyboard_shortcuts
        ]
        self._send_json(HTTPStatus.OK, payload, send_body=send_body)

    def _handle_preview_get(self, query: str, *, send_body: bool) -> None:
        cache = self.server.state.preview_cache
        if cache is None or not cache.enabled:
            self._send_json(
                HTTPStatus.NOT_FOUND, {"ok": False, "error": "Preview disabled"}, send_body=send_body
            )
            return
        qs = parse_qs(query)
        client_ip = self.client_address[0]
        cookie_hdr = self.headers.get("Cookie", "")
        is_muted = self.server.state.is_client_muted(client_ip, cookie_hdr)
        force = (not is_muted) and qs.get("force", ["0"])[0] in ("1", "true")
        is_remote = bool(self.server.state.mode_snapshot.pointer_mode)
        window = (
            self.server.state.window_inspector.get_active_window()
            if is_remote
            else self.server.state.get_presentation_window()
        )
        pres = self.server.state.presentation
        if not is_remote and pres is not None and not pres.is_in_slideshow(window):
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": "Slideshow not active"},
                send_body=send_body,
            )
            return
        raw_tier = qs.get("tier", [""])[0].strip().lower()
        req_tier: str | None = None
        if raw_tier in ("low", "med", "high"):
            req_tier = raw_tier
        elif any(k in qs for k in ("w", "h", "z", "dpr")):
            from .preview import classify_preview_tier

            def _qs_float(key: str, default: float) -> float:
                try:
                    return float(qs.get(key, [str(default)])[0])
                except (TypeError, ValueError):
                    return default

            req_tier = classify_preview_tier(
                width=_qs_float("w", 0.0),
                height=_qs_float("h", 0.0),
                dpr=_qs_float("dpr", 1.0),
                zoom=_qs_float("z", 1.0),
            )
        quality_override = (
            self.server.state.preview_quality
            if self.server.state.preview_quality_mode == "manual"
            else None
        )
        frame, not_modified, matched_etag = cache.get_preview_with_etag(
            window,
            force=force,
            if_none_match=self.headers.get("If-None-Match"),
            full_screen=is_remote,
            include_cursor=is_remote,
            tier=req_tier,
            quality_override=quality_override,
        )
        if not_modified:
            self._send_not_modified(matched_etag)
            return
        if frame is None:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": "Preview unavailable"},
                send_body=send_body,
            )
            return
        if (
            force
            and self.server.state.can_visual_sync(window)
            and self.server.state.presentation is not None
            and self.server.state.presentation.identify_slide_from_image(frame.data, frame.content_type)
        ):
            self.server.state.notify_state_changed(invalidate_preview=False)
        self._send_bytes(
            HTTPStatus.OK,
            frame.data,
            frame.content_type,
            send_body=send_body,
            etag=frame.etag,
        )

    def _handle_api_get(self, subpath: list[str], query: str, *, send_body: bool) -> None:
        if len(subpath) >= 3 and subpath[:3] == ["api", "v1", "local"]:
            handle_local_api_get(self, subpath[3:], send_body=send_body)
            return

        if subpath == ["api", "config"]:
            self._handle_config_get(send_body=send_body)
            return

        if subpath == ["api", "health"]:
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "backend": self.server.state.backend.name},
                send_body=send_body,
            )
            return

        if not self.server.state.is_pin_verified(
            self.client_address[0],
            self.headers.get("Cookie", ""),
            self.headers.get("X-Slider-Ctl", ""),
        ):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "pin_required": True, "error": "Join PIN required."},
                send_body=send_body,
            )
            return

        if subpath == ["api", "state"]:
            cookie_hdr = self.headers.get("Cookie", "")
            client_ip = self.client_address[0]
            caps = self.server.state.get_client_capabilities(client_ip, cookie_hdr)
            is_muted = self.server.state.is_client_muted(client_ip, cookie_hdr)
            snap = self.server.state.get_presentation_snapshot(
                client_ip=client_ip, include_notes=bool(caps["can_view_notes"] and not is_muted)
            )
            snap["client_ip"] = client_ip
            snap["client_name"] = self.server.state.get_client_display_name(client_ip)
            snap["client_role"] = self.server.state.get_client_role(client_ip, cookie_hdr)
            snap["client_capabilities"] = caps
            snap["client_muted"] = is_muted
            snap["client_mute_remaining_s"] = self.server.state.get_client_mute_remaining(client_ip)
            snap["can_paint"] = self.server.state.can_client_paint(client_ip, cookie_hdr)
            snap["is_admin"] = self.server.state.is_admin_request(client_ip, cookie_hdr)
            snap["admin_ip"] = self.server.state.get_admin_ip()
            self._send_json(HTTPStatus.OK, snap, send_body=send_body)
            return

        if subpath == ["api", "events"] and send_body:
            self._handle_sse_events()
            return

        if subpath in (["api", "rehearsal"], ["api", "rehearsal", "export"], ["api", "qa"]):
            self._handle_rehearsal_or_qa_get(subpath, query, send_body=send_body)
            return

        if self._handle_misc_api_get(subpath, query, send_body=send_body):
            return

        if subpath == ["api", "preview"]:
            self._handle_preview_get(query, send_body=send_body)
            return

        if handle_admin_get(self, subpath, query, send_body=send_body):
            return

        if (
            len(subpath) == 4
            and subpath[0] == "api"
            and subpath[1] == "slides"
            and subpath[3] == "thumb"
        ):
            try:
                slide_num = int(subpath[2])
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "Invalid slide number"},
                    send_body=send_body,
                )
                return
            pres = self.server.state.presentation
            qs_deck = parse_qs(query).get("d", [""])[0]
            req_deck_id = int(qs_deck) if qs_deck.isdigit() else None
            window = self.server.state.get_presentation_window()
            thumb_res = (
                pres.get_thumbnail_for_window(
                    slide_num,
                    requested_deck_id=req_deck_id,
                    window=window,
                )
                if pres is not None
                else None
            )
            if thumb_res is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "Thumbnail not available"},
                    send_body=send_body,
                )
                return
            thumb, etag = thumb_res
            if etag in (self.headers.get("If-None-Match") or ""):
                self._send_not_modified(etag, cache_control="private, max-age=300")
                return
            self._send_bytes(
                HTTPStatus.OK,
                thumb,
                "image/jpeg",
                send_body=send_body,
                cache_control="private, max-age=300",
                etag=etag,
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"}, send_body=send_body)

    def _handle_get_or_head(self, *, send_body: bool) -> None:
        if getattr(self.server.state, "is_standby", False):
            self.close_connection = True
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error_code": "server_standby", "error": "Server is in Standby mode"},
                send_body=send_body,
            )
            return
        if self.server.state.is_stopping():
            self.close_connection = True
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error": "Server is shutting down"},
                send_body=send_body,
            )
            return
        parsed = urlsplit(self.path)
        raw_path = parsed.path
        if raw_path == "/favicon.ico":
            self._send_no_content()
            return

        raw_segments = [seg for seg in raw_path.split("/") if seg]
        if len(raw_segments) == 2 and raw_segments[0] == "invite":
            self._handle_short_lived_invite_redeem(raw_segments[1], send_body=send_body)
            return

        subpath = self._authorize_request(send_body=send_body)
        if subpath is None:
            return

        if subpath == ["ws"] and send_body:
            if not self.server.state.is_pin_verified(
                self.client_address[0],
                self.headers.get("Cookie", ""),
                self.headers.get("X-Slider-Ctl", ""),
            ):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "pin_required": True, "error": "Join PIN required."},
                )
                return
            self._handle_websocket()
            return

        if not subpath:
            if not raw_path.endswith("/"):
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", f"/{self.server.state.config.token}/")
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self._send_security_headers()
                self.end_headers()
                return
            raw_html, gz_html = self.server.state.get_web_asset("index.html")
            self._send_bytes(
                HTTPStatus.OK,
                raw_html,
                "text/html; charset=utf-8",
                send_body=send_body,
                gzip_body=gz_html,
                extra_headers={"Accept-CH": "Sec-CH-UA-Platform, Sec-CH-UA-Mobile, Sec-CH-UA-Model"},
            )
            return

        if len(subpath) == 2 and subpath[0] == "join":
            invited_role = self.server.state.resolve_role_invite_code(subpath[1])
            if invited_role is None:
                self._send_forbidden(send_body=send_body)
                return
            dest_suffix = (
                "admin" if invited_role == "admin" else ("qa" if invited_role == "viewer" else "")
            )
            pin_ok = self.server.state.is_pin_verified(
                self.client_address[0],
                self.headers.get("Cookie", ""),
                self.headers.get("X-Slider-Ctl", ""),
            )
            query_suffix = "" if pin_ok else f"?role_key={subpath[1]}"
            loc = f"/{self.server.state.config.token}/{dest_suffix}{query_suffix}"
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            return

        if subpath in (["admin"], ["qa"], ["confidence"], ["captions"]):
            raw_html, gz_html = self.server.state.get_web_asset("index.html")
            self._send_bytes(
                HTTPStatus.OK,
                raw_html,
                "text/html; charset=utf-8",
                send_body=send_body,
                gzip_body=gz_html,
                extra_headers={"Accept-CH": "Sec-CH-UA-Platform, Sec-CH-UA-Mobile, Sec-CH-UA-Model"},
            )
            return

        if (
            len(subpath) == 2
            and subpath[0] in ("admin", "qa", "confidence", "captions")
            and subpath[1] in STATIC_MIME_TYPES
        ):
            self._send_static_asset(subpath[1], send_body=send_body)
            return

        if len(subpath) == 1 and subpath[0] in STATIC_MIME_TYPES:
            self._send_static_asset(subpath[0], send_body=send_body)
            return

        self._handle_api_get(subpath, parsed.query, send_body=send_body)

    def do_GET(self) -> None:
        self._handle_get_or_head(send_body=True)

    def do_HEAD(self) -> None:
        self._handle_get_or_head(send_body=False)

    def _handle_websocket(self) -> None:
        handle_websocket(self)

    def _handle_admin_post(self, tail: list[str], client_ip: str) -> None:
        handle_admin_post(self, tail, client_ip)

    def _handle_mouse_scroll_post(self, body: dict[str, Any], client_ip: str, user_agent: str) -> None:
        raw_dy = body.get("dy", 0)
        raw_dx = body.get("dx", 0)
        if not is_strict_int(raw_dy) or not is_strict_int(raw_dx):
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'dx' and 'dy' must be integers"}
            )
            return
        dy = max(-MAX_SCROLL_DELTA, min(MAX_SCROLL_DELTA, raw_dy))
        dx = max(-MAX_SCROLL_DELTA, min(MAX_SCROLL_DELTA, raw_dx))
        if body.get("q") is True:
            self.server.state.queue_mouse_scroll(dy, dx, client_ip=client_ip, user_agent=user_agent)
            if body.get("fast") is True:
                self._send_no_content()
                return
        else:
            self.server.state.scroll_mouse(dy, dx, client_ip=client_ip, user_agent=user_agent)
        self._send_json(HTTPStatus.OK, {"ok": True})

    def _handle_mouse_abs_post(
        self, endpoint: str, body: dict[str, Any], client_ip: str, user_agent: str
    ) -> None:
        rx, ry = body.get("x"), body.get("y")
        if (
            isinstance(rx, bool)
            or isinstance(ry, bool)
            or not isinstance(rx, int | float)
            or not isinstance(ry, int | float)
            or not math.isfinite(float(rx))
            or not math.isfinite(float(ry))
        ):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "'x' and 'y' must be finite numbers in [0, 1]"},
            )
            return
        if endpoint == "move_abs":
            self.server.state.move_mouse_abs(
                float(rx), float(ry), client_ip=client_ip, user_agent=user_agent
            )
            if body.get("fast") is True:
                self._send_no_content()
                return
            self._send_json(HTTPStatus.OK, {"ok": True})
            return
        button = str(body.get("button", "left"))
        self.server.state.tap_click_mouse(
            float(rx), float(ry), button, client_ip=client_ip, user_agent=user_agent
        )
        self._send_json(HTTPStatus.OK, {"ok": True, "button": button})

    def _handle_mouse_post(self, endpoint: str, client_ip: str, user_agent: str) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return

        try:
            if endpoint == "move":
                raw_dx, raw_dy = body.get("dx", 0), body.get("dy", 0)
                if not is_strict_int(raw_dx) or not is_strict_int(raw_dy):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'dx' and 'dy' must be integers"}
                    )
                    return
                dx = max(-MAX_MOUSE_DELTA, min(MAX_MOUSE_DELTA, raw_dx))
                dy = max(-MAX_MOUSE_DELTA, min(MAX_MOUSE_DELTA, raw_dy))
                if body.get("q") is True:
                    self.server.state.queue_mouse_move(
                        dx, dy, client_ip=client_ip, user_agent=user_agent
                    )
                    if body.get("fast") is True:
                        self._send_no_content()
                        return
                else:
                    self.server.state.move_mouse(dx, dy, client_ip=client_ip, user_agent=user_agent)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if endpoint in ("move_abs", "tap_click"):
                self._handle_mouse_abs_post(endpoint, body, client_ip, user_agent)
                return

            if endpoint in ("click", "down", "up"):
                button = str(body.get("button", "left"))
                if endpoint == "click":
                    self.server.state.click_mouse(button, client_ip=client_ip, user_agent=user_agent)
                elif endpoint == "down":
                    self.server.state.mouse_down(button, client_ip=client_ip, user_agent=user_agent)
                else:
                    self.server.state.mouse_up(button, client_ip=client_ip, user_agent=user_agent)
                self._send_json(HTTPStatus.OK, {"ok": True, "button": button})
                return

            if endpoint == "scroll":
                self._handle_mouse_scroll_post(body, client_ip, user_agent)
                return

            if endpoint == "zoom":
                raw_delta = body.get("delta", 0)
                if not is_strict_int(raw_delta):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'delta' must be an integer"}
                    )
                    return
                self.server.state.zoom_view(raw_delta, client_ip=client_ip, user_agent=user_agent)
                if body.get("fast") is True:
                    self._send_no_content()
                    return
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if endpoint == "pinch":
                phase = str(body.get("phase", ""))
                raw_scale = body.get("scale", 1.0)
                if (
                    phase not in ("begin", "update", "end")
                    or isinstance(raw_scale, bool)
                    or not isinstance(raw_scale, int | float)
                    or not math.isfinite(float(raw_scale))
                ):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "Expected phase in begin|update|end and numeric scale"},
                    )
                    return
                self.server.state.pinch_zoom(
                    phase, float(raw_scale), client_ip=client_ip, user_agent=user_agent
                )
                if body.get("fast") is True:
                    self._send_no_content()
                    return
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
        except BackendError as exc:
            status = (
                HTTPStatus.BAD_REQUEST
                if "Unsupported mouse button" in str(exc)
                else HTTPStatus.INTERNAL_SERVER_ERROR
            )
            self._send_json(status, {"ok": False, "error": str(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown mouse endpoint"})

    def _handle_keyboard_post(self, endpoint: str, client_ip: str, user_agent: str) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return

        try:
            if endpoint == "type":
                raw_text = body.get("text")
                if not isinstance(raw_text, str) or not raw_text:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "'text' must be a non-empty string"},
                    )
                    return
                if len(raw_text) > MAX_TYPE_TEXT_LEN:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": f"'text' exceeds {MAX_TYPE_TEXT_LEN} character limit"},
                    )
                    return
                self.server.state.type_text(raw_text, client_ip=client_ip, user_agent=user_agent)
                self._send_json(HTTPStatus.OK, {"ok": True, "length": len(raw_text)})
                return

            if endpoint == "key":
                keys = validate_keyboard_keys(body.get("keys"))
                if keys is None:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "'keys' must be a list of 1..4 non-empty strings"},
                    )
                    return
                self.server.state.press_keyboard_combo(
                    keys,
                    client_ip=client_ip,
                    user_agent=user_agent,
                )
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
        except BackendError as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown keyboard endpoint"})

    def _handle_jump_post(self, client_ip: str, user_agent: str) -> None:
        if (
            not self.server.state.mode_snapshot.presentation_hud
            or self.server.state.presentation is None
        ):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Slide jump is only available in presentation mode"},
            )
            return
        body = self._read_json_body()
        if body is None or "slide" not in body:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"slide": N}'})
            return
        raw_slide = body.get("slide")
        if not is_strict_int(raw_slide):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'slide' must be an integer"})
            return
        try:
            if "jump_mode" in body:
                requested_mode = str(body["jump_mode"])
                if requested_mode != self.server.state.presentation.jump_mode:
                    self.server.state.presentation.set_jump_mode(requested_mode, lock=True)
            new_slide = self.server.state.jump_to_slide(
                raw_slide,
                client_ip=client_ip,
                user_agent=user_agent,
            )
        except DeckError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        except BackendError as exc:
            logger.error("Backend error jumping to slide %s: %s", raw_slide, exc)
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
            return

        payload = self.server.state.get_presentation_snapshot(client_ip=client_ip)
        payload["ok"] = True
        payload["current_slide"] = new_slide
        self._send_json(HTTPStatus.OK, payload)

    def _handle_state_post(self, client_ip: str) -> None:
        pres = self.server.state.presentation
        if not self.server.state.mode_snapshot.presentation_hud or pres is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Slide settings are only available in presentation mode"},
            )
            return
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return
        try:
            cur = body.get("current_slide")
            tot = body.get("total_slides")
            if cur is not None and not is_strict_int(cur):
                raise DeckError("'current_slide' must be an integer.")
            if tot is not None and not is_strict_int(tot):
                raise DeckError("'total_slides' must be an integer.")
            pres.update_bounds(current_slide=cur, total_slides=tot)
            if "jump_mode" in body:
                pres.set_jump_mode(str(body["jump_mode"]))
        except DeckError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        self.server.state.notify_state_changed(invalidate_preview=False)
        payload = self.server.state.get_presentation_snapshot(client_ip=client_ip)
        payload["ok"] = True
        self._send_json(HTTPStatus.OK, payload)

    def _handle_annotate_post(self, client_ip: str) -> None:
        body = self._read_json_body(max_bytes=MAX_ANNOTATE_BODY_BYTES)
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return
        try:
            snap = self.server.state.handle_annotation_action(
                body,
                client_ip=client_ip,
                cookie_header=self.headers.get("Cookie", ""),
            )
        except PermissionError as exc:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": str(exc)})
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        if body.get("fast") is True:
            self._send_no_content()
            return
        snap["ok"] = True
        self._send_json(HTTPStatus.OK, snap)

    def _qa_client_id(self) -> str:
        # Derive Q&A client identity strictly from server-bound cookie (never raw forged Cookie header).
        client_ip = self.client_address[0]
        bound_cookie = self.server.state.get_client_cookie_for_ip(client_ip)
        if bound_cookie:
            return hashlib.sha256(bound_cookie.encode("utf-8")).hexdigest()[:16]
        return client_ip

    def _handle_rehearsal_or_qa_get(self, subpath: list[str], query: str, *, send_body: bool) -> None:
        if subpath == ["api", "rehearsal"]:
            snap = self.server.state.get_rehearsal_snapshot()
            snap["ok"] = True
            self._send_json(HTTPStatus.OK, snap, send_body=send_body)
            return
        if subpath == ["api", "rehearsal", "export"]:
            fmt = parse_qs(query).get("format", ["json"])[0].strip().lower()
            if fmt == "csv":
                csv_body = self.server.state.export_rehearsal_csv().encode("utf-8")
                self._send_bytes(
                    HTTPStatus.OK,
                    csv_body,
                    "text/csv; charset=utf-8",
                    send_body=send_body,
                    extra_headers={"Content-Disposition": 'attachment; filename="slider-rehearsal.csv"'},
                )
                return
            snap = self.server.state.get_rehearsal_snapshot()
            self._send_json(
                HTTPStatus.OK,
                snap,
                send_body=send_body,
                extra_headers={"Content-Disposition": 'attachment; filename="slider-rehearsal.json"'},
            )
            return
        client_ip = self.client_address[0]
        cookie_hdr = self.headers.get("Cookie", "")
        ctl_hdr = self.headers.get("X-Slider-Ctl", "")
        is_admin = self.server.state.is_admin_request(client_ip, cookie_hdr, ctl_hdr)
        is_mod = self.server.state.is_moderator_or_admin_request(client_ip, cookie_hdr, ctl_hdr)
        qs = parse_qs(query)
        sort_mode = qs.get("sort", ["votes"])[0]
        tag_filter = qs.get("tag", [""])[0]
        qa_snap = self.server.state.get_qa_snapshot(
            client_id=self._qa_client_id(),
            include_client_ids=is_admin,
            include_pending=is_mod,
            sort=sort_mode,
            tag=tag_filter,
            is_admin=is_admin,
        )
        qa_snap["ok"] = True
        self._send_json(HTTPStatus.OK, qa_snap, send_body=send_body)

    def _handle_rehearsal_post(self) -> None:
        body = self._read_json_body()
        if body is None or not isinstance(body.get("action"), str):
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"action": str}'}
            )
            return
        has_target = "target_minutes" in body
        raw_target = body.get("target_minutes")
        if has_target and raw_target is not None:
            if isinstance(raw_target, bool) or not isinstance(raw_target, int | float):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "'target_minutes' must be numeric or null"},
                )
                return
            target_val: float | None = float(raw_target)
        else:
            target_val = None
        has_warn = "slide_warn_seconds" in body
        raw_warn = body.get("slide_warn_seconds")
        warn_val: float | None = None
        if has_warn and raw_warn is not None:
            if isinstance(raw_warn, bool) or not isinstance(raw_warn, int | float):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "'slide_warn_seconds' must be numeric or null"},
                )
                return
            warn_val = float(raw_warn)
        raw_wrap = body.get("wrap_up_seconds")
        wrap_val = (
            float(raw_wrap)
            if raw_wrap is not None
            and not isinstance(raw_wrap, bool)
            and isinstance(raw_wrap, int | float)
            else None
        )
        freeze_qa = (
            body.get("freeze_during_qa") if isinstance(body.get("freeze_during_qa"), bool) else None
        )
        qa_frozen = body.get("qa_frozen") if isinstance(body.get("qa_frozen"), bool) else None
        try:
            snap = self.server.state.control_rehearsal(
                body["action"],
                target_minutes=target_val,
                has_target=has_target,
                slide_warn_seconds=warn_val,
                has_slide_warn=has_warn,
                wrap_up_seconds=wrap_val,
                freeze_during_qa=freeze_qa,
                qa_frozen=qa_frozen,
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        snap["ok"] = True
        self._send_json(HTTPStatus.OK, snap)

    def _handle_qa_post(self, endpoint: str) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return
        cid = self._qa_client_id()
        try:
            if endpoint == "submit":
                raw_text = body.get("text")
                if not isinstance(raw_text, str):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'text' must be a string"}
                    )
                    return
                client_ip = self.client_address[0]
                cookie_hdr = self.headers.get("Cookie", "")
                ctl_hdr = self.headers.get("X-Slider-Ctl", "")
                is_admin = self.server.state.is_admin_request(client_ip, cookie_hdr, ctl_hdr)
                is_mod = self.server.state.is_moderator_or_admin_request(client_ip, cookie_hdr, ctl_hdr)
                role = self.server.state.get_client_role(client_ip, cookie_hdr)
                author = self.server.state.get_client_display_name(client_ip)
                raw_tags = body.get("tags")
                tags = (
                    [str(t) for t in raw_tags if isinstance(t, str)]
                    if isinstance(raw_tags, list)
                    else []
                )
                item = self.server.state.submit_qa_question(
                    raw_text,
                    client_id=cid,
                    author=author,
                    auto_approve=is_mod,
                    role=role,
                    tags=tags,
                )
                snap = self.server.state.get_qa_snapshot(
                    client_id=cid, include_pending=is_mod, is_admin=is_admin
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "item": item, "qa": snap})
                return
            if endpoint == "upvote":
                raw_id = body.get("id")
                if not isinstance(raw_id, str) or not raw_id.strip():
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'id' must be a string"}
                    )
                    return
                item = self.server.state.upvote_qa_question(raw_id.strip(), client_id=cid)
                client_ip = self.client_address[0]
                cookie_hdr = self.headers.get("Cookie", "")
                ctl_hdr = self.headers.get("X-Slider-Ctl", "")
                is_admin = self.server.state.is_admin_request(client_ip, cookie_hdr, ctl_hdr)
                is_mod = self.server.state.is_moderator_or_admin_request(client_ip, cookie_hdr, ctl_hdr)
                snap = self.server.state.get_qa_snapshot(
                    client_id=cid, include_pending=is_mod, is_admin=is_admin
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "item": item, "qa": snap})
                return
            if endpoint == "delete":
                raw_id = body.get("id")
                if not isinstance(raw_id, str) or not raw_id.strip():
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'id' must be a string"}
                    )
                    return
                removed = self.server.state.delete_own_qa_question(raw_id.strip(), client_id=cid)
                client_ip = self.client_address[0]
                cookie_hdr = self.headers.get("Cookie", "")
                ctl_hdr = self.headers.get("X-Slider-Ctl", "")
                is_admin = self.server.state.is_admin_request(client_ip, cookie_hdr, ctl_hdr)
                is_mod = self.server.state.is_moderator_or_admin_request(client_ip, cookie_hdr, ctl_hdr)
                snap = self.server.state.get_qa_snapshot(
                    client_id=cid, include_pending=is_mod, is_admin=is_admin
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "deleted": removed["id"], "qa": snap})
                return
        except PermissionError as exc:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": str(exc)})
            return
        except QaRateLimitError as exc:
            self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"ok": False, "error": str(exc)})
            return
        except KeyError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)})
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown Q&A endpoint"})

    def _send_static_asset(self, filename: str, *, send_body: bool) -> None:
        etag = self.server.state.get_web_asset_etag(filename)
        inm = self.headers.get("If-None-Match") or ""
        cache_ctrl = "private, max-age=0, must-revalidate"
        if etag and etag in inm:
            self._send_not_modified(etag, cache_control=cache_ctrl)
            return
        raw_asset, gz_asset = self.server.state.get_web_asset(filename)
        extra = (
            {"Service-Worker-Allowed": f"/{self.server.state.config.token}/"}
            if filename == "sw.js"
            else None
        )
        self._send_bytes(
            HTTPStatus.OK,
            raw_asset,
            STATIC_MIME_TYPES[filename],
            send_body=send_body,
            gzip_body=gz_asset,
            cache_control=cache_ctrl,
            etag=etag or None,
            extra_headers=extra,
        )

    def _handle_media_post(self, client_ip: str, user_agent: str) -> None:
        payload = self._read_json_body()
        if payload is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return
        media_action = str(payload.get("action") or "").strip().lower()
        try:
            self.server.state.trigger_media_action(
                media_action, client_ip=client_ip, user_agent=user_agent
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        except BackendError as exc:
            logger.error("Backend error for media action %s: %s", media_action, exc)
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
            return
        self._send_json(HTTPStatus.OK, {"ok": True, "action": media_action})

    def _handle_media_audio_post(self, client_ip: str) -> None:
        cookie_hdr = self.headers.get("Cookie", "")
        if self.server.state.is_client_muted(client_ip, cookie_hdr):
            self._send_json(
                HTTPStatus.LOCKED,
                {"ok": False, "error": "Your device is muted by admin."},
            )
            return
        caps = self.server.state.get_client_capabilities(client_ip, cookie_hdr)
        if not caps.get("can_control_stage", False):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": "Read-only viewers cannot change host audio."},
            )
            return
        payload = self._read_json_body()
        if payload is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return
        vol_val: int | None = None
        if "volume" in payload and payload["volume"] is not None:
            raw_v = payload["volume"]
            if (
                isinstance(raw_v, bool)
                or not isinstance(raw_v, int | float)
                or not math.isfinite(float(raw_v))
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "'volume' must be a finite number between 0 and 100"},
                )
                return
            vol_val = max(0, min(100, round(float(raw_v))))
        muted_val: bool | None = None
        if "muted" in payload and payload["muted"] is not None:
            if not isinstance(payload["muted"], bool):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "'muted' must be a boolean"},
                )
                return
            muted_val = bool(payload["muted"])
        if vol_val is None and muted_val is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Provide 'volume' and/or 'muted'"},
            )
            return
        status = self.server.state.set_host_audio_volume(volume=vol_val, muted=muted_val)
        status["ok"] = True
        self._send_json(HTTPStatus.OK, status)

    def _handle_monitor_post(self, client_ip: str) -> None:
        if not self.server.state.is_admin_request(
            client_ip, self.headers.get("Cookie", ""), self.headers.get("X-Slider-Ctl", "")
        ):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": "Monitor selection is restricted to Admin."},
            )
            return
        payload = self._read_json_body()
        if payload is None or not isinstance(payload.get("monitor"), str):
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"monitor": str}'}
            )
            return
        selected = self.server.state.set_target_monitor(str(payload["monitor"]))
        self._send_json(HTTPStatus.OK, {"ok": True, "selected": selected})

    def _handle_clipboard_post(self, client_ip: str) -> None:
        payload = self._read_json_body()
        if payload is None or not isinstance(payload.get("text"), str):
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"text": str}'}
            )
            return
        try:
            self.server.state.write_host_clipboard(
                str(payload["text"]),
                client_ip,
                self.headers.get("Cookie", ""),
                self.headers.get("X-Slider-Ctl", ""),
                paste=bool(payload.get("paste")),
            )
        except PermissionError as exc:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": str(exc)})
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        except RuntimeError as exc:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": str(exc)})
            return
        self._send_json(HTTPStatus.OK, {"ok": True, "pasted": bool(payload.get("paste"))})

    def _handle_trigger_post(self, subpath: list[str], client_ip: str, user_agent: str) -> None:
        action_id: str | None = None
        legacy = False
        if len(subpath) == 3 and subpath[0] == "api" and subpath[1] == "trigger":
            action_id = subpath[2]
        elif len(subpath) == 1 and subpath[0] in ("next", "prev"):
            action_id = subpath[0]
            legacy = True

        if action_id is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown endpoint"})
            return

        action = self.server.state.get_action(action_id)
        if action is None:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": f"Unknown action: {action_id}"},
            )
            return

        try:
            self.server.state.trigger_action(
                action,
                client_ip=client_ip,
                user_agent=user_agent,
            )
        except BackendError as exc:
            logger.error("Backend error for action %s: %s", action_id, exc)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": str(exc)},
            )
            return

        if legacy:
            self._send_no_content()
            return

        response_payload: dict[str, Any] = {"ok": True, "action": action_id}
        if action_id == "play_pause":
            response_payload["media_playing"] = self.server.state.get_media_playing()
        if (
            self.server.state.mode_snapshot.presentation_hud
            and self.server.state.presentation is not None
        ):
            response_payload["current_slide"] = self.server.state.presentation.current_slide
            response_payload["total_slides"] = self.server.state.presentation.total_slides
            response_payload["is_blacked"] = self.server.state.presentation.is_blacked
            pres_win = self.server.state.get_presentation_window()
            if self.server.state.presentation.should_suppress_slideshow_action(action_id, pres_win):
                response_payload["suppressed"] = True
                if action_id == "blank":
                    response_payload["reason"] = (
                        "Black screen (B) only works in fullscreen slideshow mode (press F5 first)"
                    )
                else:
                    response_payload["reason"] = ""
        self._send_json(HTTPStatus.OK, response_payload)

    def _handle_reactions_post(self, client_ip: str) -> None:
        body = self._read_json_body()
        if body is None or not isinstance(body.get("kind"), str):
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"kind": str}'}
            )
            return
        try:
            snap = self.server.state.send_reaction(
                str(body["kind"]), client_ip=client_ip, cookie_header=self.headers.get("Cookie", "")
            )
        except PermissionError as exc:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": str(exc)})
            return
        except ReactionRateLimitError as exc:
            self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"ok": False, "error": str(exc)})
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        snap["ok"] = True
        self._send_json(HTTPStatus.OK, snap)

    def _handle_telemetry_post(self) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return
        raw_rtt = body.get("rtt_ms")
        rtt_val = (
            float(raw_rtt)
            if raw_rtt is not None and not isinstance(raw_rtt, bool) and isinstance(raw_rtt, int | float)
            else None
        )
        dropped = (
            int(body.get("dropped_frames", 0)) if is_strict_int(body.get("dropped_frames", 0)) else 0
        )
        transport = str(body.get("transport") or "ws")
        client_ip = self.client_address[0]
        is_adm = self.server.state.is_admin_request(
            client_ip,
            self.headers.get("Cookie", ""),
            self.headers.get("X-Slider-Ctl", ""),
        )
        self.server.state.telemetry.record_client_report(
            rtt_ms=rtt_val,
            dropped_frames=dropped,
            transport=transport,
            fallback=bool(body.get("fallback", False)),
            reconnect=bool(body.get("reconnect", False)),
            client_ip=client_ip,
        )
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "telemetry": self.server.state.get_telemetry_snapshot(include_client_ips=is_adm),
            },
        )

    def _handle_handoff_post(self, action: str, client_ip: str) -> None:
        body = self._read_json_body() or {}
        cookie_hdr = self.headers.get("Cookie", "")
        ctl_hdr = self.headers.get("X-Slider-Ctl", "")
        is_admin = self.server.state.is_admin_request(client_ip, cookie_hdr, ctl_hdr)
        try:
            if action == "request":
                snap = self.server.state.request_stage_control(
                    client_ip, note=str(body.get("note") or "")
                )
            elif action == "cancel":
                snap = self.server.state.cancel_stage_request(client_ip)
            elif action == "pass":
                target_ip = str(body.get("ip") or "")
                snap = self.server.state.pass_stage_control(client_ip, target_ip, is_admin=is_admin)
            elif action == "next":
                if (
                    not is_admin
                    and not self.server.state.get_client_capabilities(client_ip, cookie_hdr)[
                        "can_control_stage"
                    ]
                ):
                    raise PermissionError("Stage control permission required.")
                snap = self.server.state.set_next_speaker(
                    str(body.get("ip") or ""), target_name=str(body.get("name") or "")
                )
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown handoff endpoint"})
                return
        except PermissionError as exc:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": str(exc)})
            return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            return
        snap["ok"] = True
        self._send_json(HTTPStatus.OK, snap)

    def _dispatch_unmuted_post(self, subpath: list[str], client_ip: str, user_agent: str) -> None:
        cookie_hdr = self.headers.get("Cookie", "")
        ctl_hdr = self.headers.get("X-Slider-Ctl", "")
        if subpath == ["api", "monitor"]:
            self._handle_monitor_post(client_ip)
            return
        if subpath == ["api", "clipboard"]:
            self._handle_clipboard_post(client_ip)
            return
        if subpath in (["api", "state"], ["api", "rehearsal"]):
            is_admin = self.server.state.is_admin_request(client_ip, cookie_hdr, ctl_hdr)
            caps = self.server.state.get_client_capabilities(client_ip, cookie_hdr)
            if not is_admin and not caps.get("can_control_stage"):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error": "Presenter or Admin permission required."},
                )
                return
        if subpath == ["api", "state"]:
            self._handle_state_post(client_ip)
        elif len(subpath) == 3 and subpath[0] == "api" and subpath[1] == "handoff":
            self._handle_handoff_post(subpath[2], client_ip)
        elif len(subpath) == 3 and subpath[0] == "api" and subpath[1] == "mouse":
            self._handle_mouse_post(subpath[2], client_ip, user_agent)
        elif len(subpath) == 3 and subpath[0] == "api" and subpath[1] == "keyboard":
            self._handle_keyboard_post(subpath[2], client_ip, user_agent)
        elif subpath == ["api", "jump"]:
            self._handle_jump_post(client_ip, user_agent)
        elif subpath == ["api", "annotate"]:
            self._handle_annotate_post(client_ip)
        elif subpath == ["api", "rehearsal"]:
            self._handle_rehearsal_post()
        elif subpath == ["api", "media"]:
            self._handle_media_post(client_ip, user_agent)
        elif subpath == ["api", "media", "audio"]:
            self._handle_media_audio_post(client_ip)
        else:
            self._handle_trigger_post(subpath, client_ip, user_agent)

    def _handle_short_lived_invite_redeem(self, invite_token: str, *, send_body: bool) -> None:
        client_ip = self.client_address[0]
        user_agent = self.headers.get("User-Agent", "")
        if self.server.state.is_token_rate_limited(client_ip):
            self.server.state.telemetry.record_rate_limit("token")
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"ok": False, "error": "Too many failed authorization attempts."},
                send_body=send_body,
            )
            return
        try:
            inv, client_cookie, pin_cookie = self.server.state.redeem_short_lived_invite(
                invite_token,
                client_ip,
                user_agent=user_agent,
                cookie_header=self.headers.get("Cookie", ""),
            )
        except InviteTokenError as exc:
            if not exc.expired:
                self.server.state.record_token_failure(client_ip)
            status = HTTPStatus.GONE if exc.expired else HTTPStatus.FORBIDDEN
            self._send_bytes(
                status,
                str(exc).encode("utf-8"),
                "text/plain; charset=utf-8",
                send_body=send_body,
            )
            return
        except PermissionError as exc:
            self._send_bytes(
                HTTPStatus.FORBIDDEN,
                str(exc).encode("utf-8"),
                "text/plain; charset=utf-8",
                send_body=send_body,
            )
            return
        self._pending_client_cookie = client_cookie
        self._pending_pin_cookie = pin_cookie
        view_suffix = "" if inv.view == "presenter" else inv.view
        dest = f"/{self.server.state.config.token}/{view_suffix}"
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", dest)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self._send_security_headers()
        self.end_headers()

    def _handle_pin_verify_post(self, client_ip: str) -> None:
        body = self._read_json_body()
        if body is None or not isinstance(body.get("pin"), str):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"pin": str}'})
            return
        try:
            ok, val, rem_attempts = self.server.state.verify_join_pin(client_ip, body["pin"])
        except PinRateLimitError as exc:
            self.server.state.telemetry.record_rate_limit("pin")
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"ok": False, "error": str(exc), "retry_after_s": exc.retry_after_s},
                extra_headers={"Retry-After": str(exc.retry_after_s)},
            )
            return
        if not ok:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": val, "remaining_attempts": rem_attempts},
            )
            return
        self._pending_pin_cookie = val
        role_key = str(body.get("role_key") or "").strip()
        cookie_hdr = self.headers.get("Cookie", "")
        user_agent = self.headers.get("User-Agent", "")
        admitted = self.server.state.authorize(
            self.server.state.config.token,
            client_ip,
            user_agent=user_agent,
            ctl_header=self.headers.get("X-Slider-Ctl", ""),
            cookie_header=f"{cookie_hdr}; slider_pin={val}" if cookie_hdr else f"slider_pin={val}",
            role_invite_code=role_key,
        )
        if not admitted:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": "Access denied by session lock or join policy."},
            )
            return
        bound_cookie = self.server.state.get_client_cookie_for_ip(client_ip)
        if bound_cookie:
            self._pending_client_cookie = bound_cookie
        self._send_json(HTTPStatus.OK, {"ok": True, "pin_verified": True})

    def do_POST(self) -> None:
        if getattr(self.server.state, "is_standby", False):
            self.close_connection = True
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error_code": "server_standby", "error": "Server is in Standby mode"},
            )
            return
        if self.server.state.is_stopping():
            self.close_connection = True
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error": "Server is shutting down"},
            )
            return
        subpath = self._authorize_request()
        if subpath is None:
            return
        if not self._is_same_origin():
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Cross-origin POST rejected"})
            return

        if len(subpath) >= 3 and subpath[:3] == ["api", "v1", "local"]:
            handle_local_api_post(self, subpath[3:])
            return

        client_ip = self.client_address[0]
        user_agent = self.headers.get("User-Agent", "")

        if subpath == ["api", "pin", "verify"]:
            self._handle_pin_verify_post(client_ip)
            return

        if not self.server.state.is_pin_verified(
            client_ip, self.headers.get("Cookie", ""), self.headers.get("X-Slider-Ctl", "")
        ):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "pin_required": True, "error": "Join PIN required."},
            )
            return

        if len(subpath) >= 2 and subpath[0] == "api" and subpath[1] == "admin":
            self._handle_admin_post(subpath[2:], client_ip)
            return

        # Audience Q&A and Reactions allow unmuted Viewers/Moderators, but block explicitly muted clients.
        if len(subpath) == 3 and subpath[0] == "api" and subpath[1] == "qa":
            if self.server.state.is_client_explicitly_muted(client_ip, self.headers.get("Cookie", "")):
                self._send_json(
                    HTTPStatus.LOCKED,
                    {"ok": False, "error": "You are muted by admin"},
                )
                return
            self._handle_qa_post(subpath[2])
            return
        if subpath == ["api", "reactions"]:
            if self.server.state.is_client_explicitly_muted(client_ip, self.headers.get("Cookie", "")):
                self._send_json(
                    HTTPStatus.LOCKED,
                    {"ok": False, "error": "You are muted by admin"},
                )
                return
            self._handle_reactions_post(client_ip)
            return
        if subpath == ["api", "telemetry"]:
            self._handle_telemetry_post()
            return

        if self.server.state.is_client_muted(client_ip, self.headers.get("Cookie", "")):
            self._send_json(
                HTTPStatus.LOCKED,
                {"ok": False, "error": "Input muted by admin"},
            )
            return

        if not (len(subpath) >= 2 and subpath[0] == "api" and subpath[1] == "handoff"):
            holder = self.server.state.stage_handoff_blocker(client_ip, self.headers.get("Cookie", ""))
            if holder:
                self._send_json(
                    HTTPStatus.LOCKED,
                    {"ok": False, "error": f"Stage control is currently held by {holder}"},
                )
                return

        self._dispatch_unmuted_post(subpath, client_ip, user_agent)

    def do_DELETE(self) -> None:
        if getattr(self.server.state, "is_standby", False):
            self.close_connection = True
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error_code": "server_standby", "error": "Server is in Standby mode"},
            )
            return
        if self.server.state.is_stopping():
            self.close_connection = True
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error": "Server is shutting down"},
            )
            return
        subpath = self._authorize_request()
        if subpath is None:
            return
        if not self._is_same_origin():
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Cross-origin DELETE rejected"})
            return
        if len(subpath) >= 3 and subpath[:3] == ["api", "v1", "local"]:
            handle_local_api_delete(self, subpath[3:])
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})

    def log_message(self, format: str, *args: object) -> None:
        msg = sanitize_terminal_text(format % args)
        if "/api/admin/logs" in msg and '"GET ' in msg:
            return
        token = self.server.state.config.token
        if token:
            msg = mask_token_in_text(msg, token)
        logger.debug("%s - %s", self.address_string(), msg)


def _pick_random_port() -> int:
    span = RANDOM_PORT_MAX - RANDOM_PORT_MIN + 1
    return RANDOM_PORT_MIN + secrets.randbelow(span)


def _bind_server_instance(
    host: str,
    port: int,
    *,
    random_port: bool,
    state: ServerState,
    ssl_context: ssl.SSLContext | None,
) -> SliderHTTPServer:
    if not random_port:
        try:
            return SliderHTTPServer((host, port), state, ssl_context=ssl_context)
        except Exception:
            state.close()
            raise

    retry_errnos = {errno.EADDRINUSE, errno.EACCES}
    for attr in ("WSAEADDRINUSE", "WSAEACCES"):
        code = getattr(errno, attr, None)
        if isinstance(code, int):
            retry_errnos.add(code)

    for _ in range(32):
        candidate = _pick_random_port()
        try:
            return SliderHTTPServer((host, candidate), state, ssl_context=ssl_context)
        except OSError as exc:
            if isinstance(exc, PermissionError) or exc.errno in retry_errnos:
                continue
            state.close()
            raise

    try:
        return SliderHTTPServer((host, 0), state, ssl_context=ssl_context)
    except Exception:
        state.close()
        raise


def create_server(
    config: RemoteConfig,
    backend: InputBackend,
    *,
    on_client_locked: Callable[[str], None] | None = None,
    on_shutdown_requested: Callable[[], None] | None = None,
    client_resolver: ClientResolver | None = None,
    presentation: PresentationState | None = None,
    window_inspector: WindowInspector | None = None,
    preview_cache: PreviewCache | None = None,
    ssl_context: ssl.SSLContext | None = None,
    trust_store: TrustStore | None = None,
    invite_url: str = "",
    ctl_secret: str = "",
    tls_sha256: str = "",
    log_buffer: LogBufferHandler | None = None,
) -> SliderHTTPServer:
    """Create a configured ``SliderHTTPServer`` instance."""
    state = ServerState(
        config=config,
        backend=backend,
        on_client_locked=on_client_locked,
        on_shutdown_requested=on_shutdown_requested,
        client_resolver=client_resolver or ClientResolver(),
        presentation=presentation,
        window_inspector=window_inspector or WindowInspector(),
        preview_cache=preview_cache,
        trust_store=trust_store,
        invite_url=invite_url,
        ctl_secret=ctl_secret,
        tls_sha256=tls_sha256,
        log_buffer=log_buffer or LogBufferHandler(),
    )
    return _bind_server_instance(
        config.host,
        config.port,
        random_port=config.random_port,
        state=state,
        ssl_context=ssl_context,
    )
