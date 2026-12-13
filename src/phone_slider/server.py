"""HTTP server and request handler for Phone Slider."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
import json
import logging
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from .backends.base import BackendError, InputBackend
from .config import ActionConfig, RemoteConfig

logger = logging.getLogger(__name__)

STATIC_MIME_TYPES: dict[str, str] = {
    "style.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml; charset=utf-8",
}


def _load_web_asset(filename: str) -> bytes:
    return resources.files("phone_slider.web").joinpath(filename).read_bytes()


@dataclass
class ServerState:
    """Thread-safe shared state across HTTP request handler threads."""

    config: RemoteConfig
    backend: InputBackend
    on_client_locked: Callable[[str], None] | None = None
    authorized_ip: str | None = None
    _ip_lock: threading.Lock = field(default_factory=threading.Lock)
    _input_lock: threading.Lock = field(default_factory=threading.Lock)
    _actions_by_id: dict[str, ActionConfig] = field(init=False)
    _assets: dict[str, bytes] = field(init=False)

    def __post_init__(self) -> None:
        self._actions_by_id = self.config.action_map()
        self._assets = {
            "index.html": _load_web_asset("index.html"),
            "style.css": _load_web_asset("style.css"),
            "app.js": _load_web_asset("app.js"),
            "favicon.svg": _load_web_asset("favicon.svg"),
        }

    def authorize(self, token_segment: str, client_ip: str) -> bool:
        """Verify URL token in constant time and enforce optional first-IP lock."""
        if not token_segment or not secrets.compare_digest(token_segment, self.config.token):
            return False

        if not self.config.lock_ip:
            return True

        newly_locked = False
        with self._ip_lock:
            if self.authorized_ip is None:
                self.authorized_ip = client_ip
                newly_locked = True
            allowed = client_ip == self.authorized_ip

        if newly_locked:
            logger.info("Remote locked to device IP: %s", client_ip)
            if self.on_client_locked is not None:
                self.on_client_locked(client_ip)
        return allowed

    def get_action(self, action_id: str) -> ActionConfig | None:
        return self._actions_by_id.get(action_id)

    def trigger_action(self, action: ActionConfig, *, client_ip: str = "unknown") -> float:
        start = time.perf_counter()
        with self._input_lock:
            self.backend.press_keys(action.keys)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        logger.info(
            "Action %r (%s) triggered by %s in %.1f ms",
            action.id,
            "+".join(action.keys),
            client_ip,
            elapsed_ms,
        )
        return elapsed_ms


class PhoneSliderHTTPServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server holding shared ``ServerState``."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        state: ServerState,
    ) -> None:
        self.state = state
        super().__init__(server_address, RemoteRequestHandler)

    def handle_error(self, request: object, client_address: tuple[str, int] | object) -> None:
        logger.debug("Unhandled socket error from %s", client_address, exc_info=True)


class RemoteRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the remote UI and dispatching action triggers."""

    server: PhoneSliderHTTPServer

    def _parse_authorized_subpath(self) -> list[str] | None:
        raw_path = urlsplit(self.path).path
        segments = [seg for seg in raw_path.split("/") if seg]
        if not segments:
            return None
        client_ip = self.client_address[0]
        if not self.server.state.authorize(segments[0], client_ip):
            logger.warning("Rejected unauthorized %s %s from %s", self.command, raw_path, client_ip)
            return None
        return segments[1:]

    def _send_bytes(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        *,
        send_body: bool = True,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'",
            )
            self.end_headers()
            if send_body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            logger.debug("Client disconnected before response completed (%s)", self.client_address[0])

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any], *, send_body: bool = True) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self._send_bytes(status, encoded, "application/json; charset=utf-8", send_body=send_body)

    def _send_forbidden(self, *, send_body: bool = True) -> None:
        self._send_bytes(
            HTTPStatus.FORBIDDEN,
            b"Forbidden",
            "text/plain; charset=utf-8",
            send_body=send_body,
        )

    def _handle_get_or_head(self, *, send_body: bool) -> None:
        raw_path = urlsplit(self.path).path
        if raw_path == "/favicon.ico":
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        subpath = self._parse_authorized_subpath()
        if subpath is None:
            self._send_forbidden(send_body=send_body)
            return

        if not subpath:
            if not urlsplit(self.path).path.endswith("/"):
                self.send_response(HTTPStatus.FOUND)
                self.send_header("Location", f"/{self.server.state.config.token}/")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                return
            self._send_bytes(
                HTTPStatus.OK,
                self.server.state._assets["index.html"],
                "text/html; charset=utf-8",
                send_body=send_body,
            )
            return

        if len(subpath) == 1 and subpath[0] in STATIC_MIME_TYPES:
            filename = subpath[0]
            self._send_bytes(
                HTTPStatus.OK,
                self.server.state._assets[filename],
                STATIC_MIME_TYPES[filename],
                send_body=send_body,
            )
            return

        if subpath == ["api", "config"]:
            self._send_json(HTTPStatus.OK, self.server.state.config.to_public_dict(), send_body=send_body)
            return

        if subpath == ["api", "health"]:
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "backend": self.server.state.backend.name},
                send_body=send_body,
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"}, send_body=send_body)

    def do_GET(self) -> None:
        self._handle_get_or_head(send_body=True)

    def do_HEAD(self) -> None:
        self._handle_get_or_head(send_body=False)

    def do_POST(self) -> None:
        subpath = self._parse_authorized_subpath()
        if subpath is None:
            self._send_forbidden()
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
            self.server.state.trigger_action(action, client_ip=self.client_address[0])
        except BackendError as exc:
            logger.error("Backend error for action %s: %s", action_id, exc)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": str(exc)},
            )
            return

        if legacy:
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        self._send_json(HTTPStatus.OK, {"ok": True, "action": action_id})

    def log_message(self, format: str, *args: object) -> None:
        logger.debug("%s - %s", self.address_string(), format % args)


def create_server(
    config: RemoteConfig,
    backend: InputBackend,
    *,
    on_client_locked: Callable[[str], None] | None = None,
) -> PhoneSliderHTTPServer:
    """Create a configured ``PhoneSliderHTTPServer`` instance."""
    state = ServerState(
        config=config,
        backend=backend,
        on_client_locked=on_client_locked,
    )
    return PhoneSliderHTTPServer((config.host, config.port), state)
