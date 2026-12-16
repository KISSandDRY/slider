"""HTTP server, SSE event stream, WebSocket transport, and API routing for Phone Slider."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import gzip
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import queue
import socket
import ssl
import sys
import threading
import time
from typing import Any, TypeGuard
from urllib.parse import parse_qs, urlsplit

from .backends.base import BackendError, InputBackend
from .config import RemoteConfig
from .log_buffer import LogBufferHandler
from .presentation import DeckError, PresentationState
from .preview import PreviewCache
from .qr import encode_qr_matrix, format_qr_svg
from .state import ServerState, TransferRateLimitError
from .trust_store import TrustStore
from .window_info import WindowInspector
from .ws import (
    OP_CLOSE,
    OP_PING,
    OP_PONG,
    OP_TEXT,
    WebSocketError,
    compute_accept_key,
    encode_ws_frame,
    read_ws_frame,
)

__all__ = [
    "LogBufferHandler",
    "PhoneSliderHTTPServer",
    "RemoteRequestHandler",
    "ServerState",
    "create_server",
]

logger = logging.getLogger(__name__)

STATIC_MIME_TYPES: dict[str, str] = {
    "style.css": "text/css; charset=utf-8",
    "admin.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "remote_pad.js": "application/javascript; charset=utf-8",
    "presenter.js": "application/javascript; charset=utf-8",
    "admin.js": "application/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml; charset=utf-8",
}

MAX_JSON_BODY_BYTES = 4096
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
    "object-src 'none'; frame-ancestors 'none'"
)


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


def _is_strict_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_keyboard_keys(raw_keys: object) -> list[str] | None:
    if (
        not isinstance(raw_keys, list)
        or not raw_keys
        or len(raw_keys) > 4
        or not all(isinstance(k, str) and k.strip() for k in raw_keys)
    ):
        return None
    return [k.strip() for k in raw_keys]


class PhoneSliderHTTPServer(ThreadingHTTPServer):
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
        super().__init__(server_address, RemoteRequestHandler)

    def finish_request(
        self, request: socket.socket | tuple[bytes, socket.socket], client_address: Any
    ) -> None:
        if self.ssl_context is not None and isinstance(request, socket.socket):
            try:
                wrapped = self.ssl_context.wrap_socket(request, server_side=True)
            except (ssl.SSLError, OSError, EOFError) as exc:
                logger.debug("TLS handshake failed/aborted from %s: %s", client_address, exc)
                with contextlib.suppress(OSError):
                    request.close()
                return
            try:
                super().finish_request(wrapped, client_address)
            finally:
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

    def server_close(self) -> None:
        self.state.close()
        super().server_close()


class RemoteRequestHandler(BaseHTTPRequestHandler):
    """HTTP/1.1 handler serving the remote UI, SSE updates, WebSocket stream, and admin APIs."""

    server: PhoneSliderHTTPServer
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
        raw_path = urlsplit(self.path).path
        segments = [seg for seg in raw_path.split("/") if seg]
        client_ip = self.client_address[0]
        user_agent = self.headers.get("User-Agent", "")
        if self.server.state.is_token_rate_limited(client_ip):
            self._send_json(
                HTTPStatus.TOO_MANY_REQUESTS,
                {"ok": False, "error": "Too many failed authorization attempts."},
                send_body=send_body,
            )
            return None
        if not segments:
            self.server.state.record_token_failure(client_ip)
            logger.warning("Rejected unauthorized %s %s from %s", self.command, raw_path, client_ip)
            self._send_forbidden(send_body=send_body)
            return None
        if not self.server.state.authorize(segments[0], client_ip, user_agent=user_agent):
            if not self.server.state.has_valid_token(segments[0]):
                self.server.state.record_token_failure(client_ip)
            logger.warning("Rejected unauthorized %s %s from %s", self.command, raw_path, client_ip)
            self._send_forbidden(send_body=send_body)
            return None
        return segments[1:]

    def _read_json_body(self) -> dict[str, Any] | None:
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            return None
        if length == 0:
            return {}
        if length < 0 or length > MAX_JSON_BODY_BYTES:
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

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
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", _CSP_HEADER)
            self.end_headers()
            if send_body and out_body:
                self.wfile.write(out_body)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            logger.debug("Client disconnected before response completed (%s)", self.client_address[0])

    def _is_same_origin(self) -> bool:
        sec_fetch = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch == "cross-site":
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if not origin:
            return True
        host_hdr = (self.headers.get("Host") or "").strip()
        parsed_origin = urlsplit(origin)
        expected_scheme = "https" if self.server.is_tls else "http"
        return bool(
            host_hdr
            and parsed_origin.scheme.lower() == expected_scheme
            and parsed_origin.netloc.lower() == host_hdr.lower()
        )

    def _send_not_modified(self, etag: str, *, cache_control: str = "no-store") -> None:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", cache_control)
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()

    def _send_json(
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

    def _send_forbidden(self, *, send_body: bool = True) -> None:
        self._send_bytes(
            HTTPStatus.FORBIDDEN,
            b"Forbidden",
            "text/plain; charset=utf-8",
            send_body=send_body,
        )

    def _require_admin(self, *, send_body: bool = True) -> bool:
        if self.server.state.is_admin_request(self.client_address[0], self.headers.get("Cookie", "")):
            return True
        self._send_json(
            HTTPStatus.FORBIDDEN,
            {"ok": False, "error": "Admin access required."},
            send_body=send_body,
        )
        return False

    def _admin_cookie_header(self, session_value: str, *, max_age: int | None = None) -> str:
        token = self.server.state.config.token
        parts = [f"ps_admin={session_value}", "HttpOnly", "SameSite=Strict", f"Path=/{token}"]
        if self.server.is_tls:
            parts.append("Secure")
        if max_age is not None:
            parts.append(f"Max-Age={max_age}")
        return "; ".join(parts)

    def _handle_sse_events(self) -> None:
        self.close_connection = True
        client_ip = self.client_address[0]
        with contextlib.suppress(OSError):
            self.connection.settimeout(None)
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        self.server.state.ensure_desktop_watcher()
        sub = self.server.state.event_bus.subscribe()
        self.server.state.register_sse(sub, client_ip)
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()

            initial = self.server.state.get_presentation_snapshot(client_ip=client_ip)
            self.wfile.write(f"event: state\ndata: {json.dumps(initial)}\n\n".encode())
            self.wfile.flush()

            while True:
                try:
                    msg = sub.get(timeout=8.0)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if msg is None:
                    break
                payload = json.dumps(msg.data)
                self.wfile.write(f"event: {msg.event}\ndata: {payload}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            logger.debug("SSE client disconnected (%s)", client_ip)
        finally:
            self.server.state.unregister_sse(sub)
            sub.close()

    def _handle_api_get(self, subpath: list[str], query: str, *, send_body: bool) -> None:
        if subpath == ["api", "config"]:
            cookie_hdr = self.headers.get("Cookie", "")
            client_ip = self.client_address[0]
            is_admin = self.server.state.is_admin_request(client_ip, cookie_hdr)
            payload = self.server.state.config.to_public_dict(
                client_ip=client_ip,
                is_admin=is_admin,
            )
            payload["client_ip"] = client_ip
            payload["client_muted"] = self.server.state.is_client_muted(client_ip, cookie_hdr)
            self._send_json(HTTPStatus.OK, payload, send_body=send_body)
            return

        if subpath == ["api", "health"]:
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "backend": self.server.state.backend.name},
                send_body=send_body,
            )
            return

        if subpath == ["api", "state"]:
            cookie_hdr = self.headers.get("Cookie", "")
            client_ip = self.client_address[0]
            snap = self.server.state.get_presentation_snapshot(client_ip=client_ip)
            snap["client_ip"] = client_ip
            snap["client_muted"] = self.server.state.is_client_muted(client_ip, cookie_hdr)
            snap["is_admin"] = self.server.state.is_admin_request(client_ip, cookie_hdr)
            snap["admin_ip"] = self.server.state.get_admin_ip()
            self._send_json(HTTPStatus.OK, snap, send_body=send_body)
            return

        if subpath == ["api", "events"] and send_body:
            self._handle_sse_events()
            return

        if subpath == ["api", "preview"]:
            cache = self.server.state.preview_cache
            if cache is None or not cache.enabled:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"ok": False, "error": "Preview disabled"}, send_body=send_body
                )
                return
            qs = parse_qs(query)
            force = qs.get("force", ["0"])[0] in ("1", "true")
            window = self.server.state.window_inspector.get_active_window()
            pres = self.server.state.presentation
            if (
                not self.server.state.config.pointer_mode
                and pres is not None
                and not pres.is_active_presentation(window)
            ):
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "No presentation in focus"},
                    send_body=send_body,
                )
                return
            frame, not_modified = cache.get_preview(
                window,
                force=force,
                if_none_match=self.headers.get("If-None-Match"),
            )
            if not_modified:
                self._send_not_modified(f'"{cache.version}"')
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
                and self.server.state.config.presentation_hud
                and self.server.state.presentation is not None
                and window.parsed_slide is None
                and self.server.state.presentation.matches_active_window(window)
                and self.server.state.presentation.identify_slide_from_image(
                    frame.data, frame.content_type
                )
            ):
                self.server.state.notify_state_changed(invalidate_preview=False)
            self._send_bytes(
                HTTPStatus.OK,
                frame.data,
                frame.content_type,
                send_body=send_body,
                etag=frame.etag,
            )
            return

        if subpath == ["api", "admin", "state"]:
            if not self._require_admin(send_body=send_body):
                return
            self._send_json(HTTPStatus.OK, self.server.state.get_admin_snapshot(), send_body=send_body)
            return

        if subpath == ["api", "admin", "logs"]:
            if not self._require_admin(send_body=send_body):
                return
            qs = parse_qs(query)
            try:
                since = int(qs.get("since", ["0"])[0])
            except ValueError:
                since = 0
            try:
                limit = int(qs.get("limit", ["200"])[0])
            except ValueError:
                limit = 200
            level = qs.get("level", ["ALL"])[0]
            entries, latest_seq = self.server.state.log_buffer.snapshot(
                since=since, min_level=level, limit=limit
            )
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "entries": entries, "latest_seq": latest_seq},
                send_body=send_body,
            )
            return

        if subpath == ["api", "admin", "invite"]:
            if not self._require_admin(send_body=send_body):
                return
            invite_url = self.server.state.invite_url
            if not invite_url:
                scheme = "https" if self.server.is_tls else "http"
                host_hdr = (self.headers.get("Host") or "").strip() or (
                    f"127.0.0.1:{self.server.server_address[1]}"
                )
                invite_url = f"{scheme}://{host_hdr}/{self.server.state.config.token}/"
            qr_svg = ""
            try:
                qr_svg = format_qr_svg(encode_qr_matrix(invite_url))
            except ValueError:
                qr_svg = ""
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "url": invite_url,
                    "qr_svg": qr_svg,
                    "lock_ip": self.server.state.config.lock_ip,
                    "hotspot": self.server.state.hotspot_info,
                },
                send_body=send_body,
            )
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
            deck = pres.deck if pres else None
            qs_deck = parse_qs(query).get("d", [""])[0]
            if (
                pres is None
                or deck is None
                or (qs_deck.isdigit() and int(qs_deck) > 0 and int(qs_deck) != deck.deck_id)
            ):
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "Thumbnail not available"},
                    send_body=send_body,
                )
                return
            window = self.server.state.window_inspector.get_active_window()
            if pres._auto_deck_path is not None and not pres.window_matches_loaded_deck(window):
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "Thumbnail not available"},
                    send_body=send_body,
                )
                return
            thumb = deck.get_thumbnail_bytes(slide_num)
            if thumb is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"ok": False, "error": "Thumbnail not available"},
                    send_body=send_body,
                )
                return
            deck_tag = hashlib.sha256(str(deck.source_path).encode("utf-8")).hexdigest()[:12]
            etag = f'"{deck_tag}-{deck.deck_id}-{slide_num}"'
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
        parsed = urlsplit(self.path)
        raw_path = parsed.path
        if raw_path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            return

        subpath = self._authorize_request(send_body=send_body)
        if subpath is None:
            return

        if subpath == ["ws"] and send_body:
            self._handle_websocket()
            return

        if not subpath:
            if not raw_path.endswith("/"):
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", f"/{self.server.state.config.token}/")
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                return
            self._send_bytes(
                HTTPStatus.OK,
                self.server.state._assets["index.html"],
                "text/html; charset=utf-8",
                send_body=send_body,
                gzip_body=self.server.state._assets_gz["index.html"],
            )
            return

        if subpath == ["admin"]:
            self._send_bytes(
                HTTPStatus.OK,
                self.server.state._assets["index.html"],
                "text/html; charset=utf-8",
                send_body=send_body,
                gzip_body=self.server.state._assets_gz["index.html"],
            )
            return

        if len(subpath) == 2 and subpath[0] == "admin" and subpath[1] in STATIC_MIME_TYPES:
            filename = subpath[1]
            self._send_bytes(
                HTTPStatus.OK,
                self.server.state._assets[filename],
                STATIC_MIME_TYPES[filename],
                send_body=send_body,
                gzip_body=self.server.state._assets_gz[filename],
            )
            return

        if len(subpath) == 1 and subpath[0] in STATIC_MIME_TYPES:
            filename = subpath[0]
            self._send_bytes(
                HTTPStatus.OK,
                self.server.state._assets[filename],
                STATIC_MIME_TYPES[filename],
                send_body=send_body,
                gzip_body=self.server.state._assets_gz[filename],
            )
            return

        self._handle_api_get(subpath, parsed.query, send_body=send_body)

    def do_GET(self) -> None:
        self._handle_get_or_head(send_body=True)

    def do_HEAD(self) -> None:
        self._handle_get_or_head(send_body=False)

    def _handle_websocket(self) -> None:
        upgrade = (self.headers.get("Upgrade") or "").strip().lower()
        conn_hdr = (self.headers.get("Connection") or "").lower()
        ws_key = (self.headers.get("Sec-WebSocket-Key") or "").strip()
        if upgrade != "websocket" or "upgrade" not in conn_hdr or not ws_key:
            logger.warning(
                "Rejected invalid WebSocket headers from %s (upgrade=%r, conn=%r)",
                self.client_address[0],
                upgrade,
                conn_hdr,
            )
            self._send_json(
                HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Expected WebSocket upgrade request"}
            )
            return

        if not self._is_same_origin():
            logger.warning(
                "Rejected WebSocket from %s due to Origin/Host mismatch (origin=%r, host=%r)",
                self.client_address[0],
                self.headers.get("Origin", ""),
                self.headers.get("Host", ""),
            )
            self._send_json(
                HTTPStatus.FORBIDDEN, {"ok": False, "error": "Cross-origin WebSocket rejected"}
            )
            return

        self.close_connection = True
        with contextlib.suppress(OSError):
            self.connection.settimeout(None)
        client_ip = self.client_address[0]
        user_agent = self.headers.get("User-Agent", "")
        state = self.server.state

        try:
            self.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", compute_accept_key(ws_key))
            self.end_headers()
            self.wfile.flush()
        except OSError:
            return

        send_lock = threading.Lock()
        last_mute_warn = 0.0
        cookie_header = self.headers.get("Cookie", "")

        def send_frame(opcode: int, payload: bytes = b"") -> None:
            frame = encode_ws_frame(opcode, payload)
            with send_lock:
                self.wfile.write(frame)
                self.wfile.flush()

        def send_json(data: dict[str, Any]) -> None:
            send_frame(OP_TEXT, json.dumps(data).encode("utf-8"))

        state.register_ws(self.connection, client_ip, send_frame=send_frame)
        if state.config.pointer_mode:
            state.ensure_desktop_watcher()
        logger.info("WebSocket connected from %s (%s)", client_ip, user_agent or "browser")
        try:
            while not state._stop_event.is_set():
                msg_frame = read_ws_frame(self.rfile)
                if msg_frame is None:
                    break
                opcode, payload = msg_frame
                if opcode == OP_CLOSE:
                    with contextlib.suppress(OSError):
                        send_frame(OP_CLOSE)
                    break
                if opcode == OP_PING:
                    send_frame(OP_PONG, payload)
                    continue
                if opcode != OP_TEXT:
                    continue
                try:
                    msg = json.loads(payload.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    send_json({"t": "err", "error": "Invalid JSON message"})
                    continue
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("t")
                if kind in ("m", "s", "c", "kt", "kk") and state.is_client_muted(
                    client_ip, cookie_header
                ):
                    now = time.monotonic()
                    if now - last_mute_warn > 2.0 or kind in ("c", "kt", "kk"):
                        last_mute_warn = now
                        send_json({"t": "err", "error": "Input muted by admin"})
                    continue
                self._dispatch_ws_message(msg, client_ip, user_agent, send_json)
        except (WebSocketError, BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError):
            logger.debug("WebSocket disconnected (%s)", client_ip)
        finally:
            state.unregister_ws(self.connection)

    def _dispatch_ws_message(
        self,
        msg: dict[str, Any],
        client_ip: str,
        user_agent: str,
        send_json: Callable[[dict[str, Any]], None],
    ) -> None:
        kind = msg.get("t")
        state = self.server.state
        try:
            if kind == "m":
                dx, dy = msg.get("dx", 0), msg.get("dy", 0)
                if _is_strict_int(dx) and _is_strict_int(dy):
                    state.queue_mouse_move(dx, dy, client_ip=client_ip, user_agent=user_agent)
                return
            if kind == "s":
                dy = msg.get("dy", 0)
                if _is_strict_int(dy):
                    state.queue_mouse_scroll(dy, client_ip=client_ip, user_agent=user_agent)
                return
            if kind == "c":
                state.click_mouse(
                    str(msg.get("button", "left")), client_ip=client_ip, user_agent=user_agent
                )
                return
            if kind == "kt":
                raw_text = msg.get("text")
                if isinstance(raw_text, str) and 1 <= len(raw_text) <= 1000:
                    state.type_text(raw_text, client_ip=client_ip, user_agent=user_agent)
                else:
                    send_json({"t": "err", "error": "'text' must be 1..1000 characters"})
                return
            if kind == "kk":
                keys = _validate_keyboard_keys(msg.get("keys"))
                if keys is not None:
                    state.press_keyboard_combo(keys, client_ip=client_ip, user_agent=user_agent)
                else:
                    send_json({"t": "err", "error": "'keys' must be 1..4 non-empty strings"})
                return
            if kind == "ping":
                send_json({"t": "pong"})
                return
        except BackendError as exc:
            send_json({"t": "err", "error": str(exc)})

    def _handle_admin_post(self, tail: list[str], client_ip: str) -> None:
        if tail == ["login"]:
            body = self._read_json_body()
            if body is None or not isinstance(body.get("password"), str):
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'password' must be a string"}
                )
                return
            ok, status, val = self.server.state.attempt_admin_login(client_ip, body["password"])
            if not ok:
                self._send_json(status, {"ok": False, "error": val})
                return
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "is_admin": True},
                extra_headers={"Set-Cookie": self._admin_cookie_header(val)},
            )
            return

        if tail == ["logout"]:
            self.server.state.revoke_admin_session(self.headers.get("Cookie", ""))
            self._send_json(
                HTTPStatus.OK,
                {"ok": True},
                extra_headers={"Set-Cookie": self._admin_cookie_header("", max_age=0)},
            )
            return

        if tail == ["transfer", "respond"]:
            body = self._read_json_body()
            if body is None or not isinstance(body.get("accept"), bool):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": 'Expected JSON {"accept": bool}'},
                )
                return
            password = str(body.get("password", ""))
            try:
                accepted, msg = self.server.state.respond_admin_transfer(
                    client_ip,
                    accept=body["accept"],
                    password=password,
                )
            except TransferRateLimitError as exc:
                self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"ok": False, "error": str(exc)})
                return
            except PermissionError as exc:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": str(exc)})
                return
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "accepted": accepted,
                    "is_admin": self.server.state.is_admin_request(
                        client_ip, self.headers.get("Cookie", "")
                    ),
                    "message": msg,
                },
            )
            return

        if not self._require_admin():
            return

        if tail == ["logs", "clear"]:
            cleared = self.server.state.log_buffer.clear()
            self._send_json(HTTPStatus.OK, {"ok": True, "cleared": cleared})
            return

        if tail == ["ip-lock", "release"]:
            prev = self.server.state.release_ip_lock()
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "released": prev, "state": self.server.state.get_admin_snapshot()},
            )
            return

        if tail == ["ip-lock"]:
            body = self._read_json_body()
            if body is None or not isinstance(body.get("lock_ip"), bool):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": 'Expected JSON {"lock_ip": bool}'},
                )
                return
            locked = self.server.state.set_lock_ip(body["lock_ip"])
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "lock_ip": locked, "state": self.server.state.get_admin_snapshot()},
            )
            return

        if tail == ["policy"]:
            body = self._read_json_body()
            if body is None or not isinstance(body.get("policy"), str):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": 'Expected JSON {"policy": "allow|muted|reject"}'},
                )
                return
            try:
                updated_policy = self.server.state.set_join_policy(body["policy"])
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "join_policy": updated_policy,
                    "state": self.server.state.get_admin_snapshot(),
                },
            )
            return

        if tail == ["profile"]:
            body = self._read_json_body()
            if body is None or not isinstance(body.get("profile"), str):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": 'Expected JSON {"profile": str}'},
                )
                return
            try:
                updated_profile = self.server.state.set_profile(body["profile"])
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "profile": updated_profile,
                    "state": self.server.state.get_admin_snapshot(),
                },
            )
            return

        if tail == ["trust"]:
            body = self._read_json_body()
            if body is None or not isinstance(body.get("trusted"), bool):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": 'Expected JSON {"trusted": bool, ...}'},
                )
                return
            raw_mac = body.get("mac", "")
            raw_ip = body.get("ip", "")
            raw_label = body.get("label", "")
            if (
                not isinstance(raw_mac, str)
                or not isinstance(raw_ip, str)
                or not isinstance(raw_label, str)
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "'mac', 'ip', and 'label' must be strings"},
                )
                return
            try:
                snap = self.server.state.trust_client(
                    mac=raw_mac,
                    ip=raw_ip,
                    trusted=body["trusted"],
                    label=raw_label,
                )
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "state": snap})
            return

        if tail == ["transfer", "request"]:
            body = self._read_json_body()
            if body is None or not isinstance(body.get("ip"), str):
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"ip": str}'}
                )
                return
            try:
                pending = self.server.state.request_admin_transfer(body["ip"], from_ip=client_ip)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "pending_transfer": pending,
                    "state": self.server.state.get_admin_snapshot(),
                },
            )
            return

        if tail == ["transfer", "cancel"]:
            self.server.state.cancel_admin_transfer()
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "state": self.server.state.get_admin_snapshot()},
            )
            return

        if tail == ["transfer"]:
            body = self._read_json_body()
            if body is None or not isinstance(body.get("ip"), str):
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"ip": str}'}
                )
                return
            try:
                self.server.state.transfer_admin(body["ip"])
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            caller_is_admin = self.server.state.is_admin_request(
                self.client_address[0], self.headers.get("Cookie", "")
            )
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "caller_is_admin": caller_is_admin,
                    "state": self.server.state.get_admin_snapshot(),
                },
            )
            return

        if tail == ["clients", "mute-all"]:
            body = self._read_json_body()
            if body is None or not isinstance(body.get("muted"), bool):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": 'Expected JSON {"muted": bool}'},
                )
                return
            self.server.state.set_all_clients_muted(body["muted"])
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "state": self.server.state.get_admin_snapshot()},
            )
            return

        if tail in (["clients", "ban"], ["clients", "mute"]):
            action_kind = tail[1]
            body = self._read_json_body()
            field_name = "banned" if action_kind == "ban" else "muted"
            if (
                body is None
                or not isinstance(body.get("ip"), str)
                or not isinstance(body.get(field_name), bool)
            ):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": f'Expected JSON {{"ip": str, "{field_name}": bool}}'},
                )
                return
            try:
                if action_kind == "ban":
                    self.server.state.set_client_banned(body["ip"], body[field_name])
                else:
                    self.server.state.set_client_muted(body["ip"], body[field_name])
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "state": self.server.state.get_admin_snapshot()},
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Unknown admin endpoint"})

    def _handle_mouse_post(self, endpoint: str, client_ip: str, user_agent: str) -> None:
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return

        try:
            if endpoint == "move":
                raw_dx, raw_dy = body.get("dx", 0), body.get("dy", 0)
                if not _is_strict_int(raw_dx) or not _is_strict_int(raw_dy):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'dx' and 'dy' must be integers"}
                    )
                    return
                dx = max(-500, min(500, raw_dx))
                dy = max(-500, min(500, raw_dy))
                if body.get("q") is True:
                    self.server.state.queue_mouse_move(
                        dx,
                        dy,
                        client_ip=client_ip,
                        user_agent=user_agent,
                    )
                    if body.get("fast") is True:
                        self.send_response(HTTPStatus.NO_CONTENT)
                        self.send_header("Content-Length", "0")
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        return
                else:
                    self.server.state.move_mouse(
                        dx,
                        dy,
                        client_ip=client_ip,
                        user_agent=user_agent,
                    )
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if endpoint == "click":
                button = str(body.get("button", "left"))
                self.server.state.click_mouse(button, client_ip=client_ip, user_agent=user_agent)
                self._send_json(HTTPStatus.OK, {"ok": True, "button": button})
                return

            if endpoint == "scroll":
                raw_dy = body.get("dy", 0)
                if not _is_strict_int(raw_dy):
                    self._send_json(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'dy' must be an integer"}
                    )
                    return
                dy = max(-20, min(20, raw_dy))
                if body.get("q") is True:
                    self.server.state.queue_mouse_scroll(
                        dy,
                        client_ip=client_ip,
                        user_agent=user_agent,
                    )
                    if body.get("fast") is True:
                        self.send_response(HTTPStatus.NO_CONTENT)
                        self.send_header("Content-Length", "0")
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        return
                else:
                    self.server.state.scroll_mouse(
                        dy,
                        client_ip=client_ip,
                        user_agent=user_agent,
                    )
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
                if len(raw_text) > 1000:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"ok": False, "error": "'text' exceeds 1000 character limit"},
                    )
                    return
                self.server.state.type_text(raw_text, client_ip=client_ip, user_agent=user_agent)
                self._send_json(HTTPStatus.OK, {"ok": True, "length": len(raw_text)})
                return

            if endpoint == "key":
                keys = _validate_keyboard_keys(body.get("keys"))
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
        if not self.server.state.config.presentation_hud or self.server.state.presentation is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Slide jump is only available in presentation profiles"},
            )
            return
        body = self._read_json_body()
        if body is None or "slide" not in body:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": 'Expected JSON {"slide": N}'})
            return
        raw_slide = body.get("slide")
        if not _is_strict_int(raw_slide):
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
        if not self.server.state.config.presentation_hud or pres is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "Slide settings are only available in presentation profiles"},
            )
            return
        body = self._read_json_body()
        if body is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
            return
        try:
            cur = body.get("current_slide")
            tot = body.get("total_slides")
            if cur is not None and not _is_strict_int(cur):
                raise DeckError("'current_slide' must be an integer.")
            if tot is not None and not _is_strict_int(tot):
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

    def do_POST(self) -> None:
        subpath = self._authorize_request()
        if subpath is None:
            return
        if not self._is_same_origin():
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Cross-origin POST rejected"})
            return

        client_ip = self.client_address[0]
        user_agent = self.headers.get("User-Agent", "")

        if len(subpath) >= 2 and subpath[0] == "api" and subpath[1] == "admin":
            self._handle_admin_post(subpath[2:], client_ip)
            return

        if self.server.state.is_client_muted(client_ip, self.headers.get("Cookie", "")):
            self._send_json(
                HTTPStatus.LOCKED,
                {"ok": False, "error": "Input muted by admin"},
            )
            return

        if subpath == ["api", "state"]:
            self._handle_state_post(client_ip)
            return

        if len(subpath) == 3 and subpath[0] == "api" and subpath[1] == "mouse":
            self._handle_mouse_post(subpath[2], client_ip, user_agent)
            return

        if len(subpath) == 3 and subpath[0] == "api" and subpath[1] == "keyboard":
            self._handle_keyboard_post(subpath[2], client_ip, user_agent)
            return

        if subpath == ["api", "jump"]:
            self._handle_jump_post(client_ip, user_agent)
            return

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
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        response_payload: dict[str, Any] = {"ok": True, "action": action_id}
        if self.server.state.config.presentation_hud and self.server.state.presentation is not None:
            response_payload["current_slide"] = self.server.state.presentation.current_slide
            response_payload["total_slides"] = self.server.state.presentation.total_slides
        self._send_json(HTTPStatus.OK, response_payload)

    def log_message(self, format: str, *args: object) -> None:
        msg = format % args
        token = self.server.state.config.token
        if token:
            msg = msg.replace(f"/{token}", "/<token>")
        logger.debug("%s - %s", self.address_string(), msg)


def create_server(
    config: RemoteConfig,
    backend: InputBackend,
    *,
    on_client_locked: Callable[[str], None] | None = None,
    presentation: PresentationState | None = None,
    window_inspector: WindowInspector | None = None,
    preview_cache: PreviewCache | None = None,
    ssl_context: ssl.SSLContext | None = None,
    trust_store: TrustStore | None = None,
    invite_url: str = "",
) -> PhoneSliderHTTPServer:
    """Create a configured ``PhoneSliderHTTPServer`` instance."""
    state = ServerState(
        config=config,
        backend=backend,
        on_client_locked=on_client_locked,
        presentation=presentation,
        window_inspector=window_inspector or WindowInspector(),
        preview_cache=preview_cache,
        trust_store=trust_store,
        invite_url=invite_url,
    )
    return PhoneSliderHTTPServer((config.host, config.port), state, ssl_context=ssl_context)
