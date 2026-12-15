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
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from . import __version__
from .backends.base import BackendError, InputBackend
from .client_info import ClientResolver
from .config import ActionConfig, RemoteConfig
from .network import is_loopback_host
from .presentation import DeckError, PresentationState
from .preview import PreviewCache
from .window_info import WindowInspector

logger = logging.getLogger(__name__)

STATIC_MIME_TYPES: dict[str, str] = {
    "style.css": "text/css; charset=utf-8",
    "app.js": "application/javascript; charset=utf-8",
    "favicon.svg": "image/svg+xml; charset=utf-8",
}

MAX_JSON_BODY_BYTES = 4096


def _load_web_asset(filename: str) -> bytes:
    return resources.files("phone_slider.web").joinpath(filename).read_bytes()


@dataclass
class ServerState:
    """Thread-safe shared state across HTTP request handler threads."""

    config: RemoteConfig
    backend: InputBackend
    on_client_locked: Callable[[str], None] | None = None
    client_resolver: ClientResolver = field(default_factory=ClientResolver)
    window_inspector: WindowInspector = field(default_factory=WindowInspector)
    presentation: PresentationState | None = None
    preview_cache: PreviewCache | None = None
    hotspot_info: dict[str, Any] | None = None
    authorized_ip: str | None = None
    started_at: float = field(default_factory=time.time)
    _ip_lock: threading.Lock = field(default_factory=threading.Lock)
    _input_lock: threading.Lock = field(default_factory=threading.Lock)
    _actions_by_id: dict[str, ActionConfig] = field(init=False)
    _assets: dict[str, bytes] = field(init=False)

    def __post_init__(self) -> None:
        self._actions_by_id = self.config.action_map()
        if self.presentation is None:
            self.presentation = PresentationState(
                total_slides=self.config.total_slides,
                current_slide=self.config.initial_slide,
                jump_mode=self.config.jump_mode,
            )
        if self.preview_cache is None:
            self.preview_cache = PreviewCache(enabled=self.config.enable_preview)
        self._assets = {
            "index.html": _load_web_asset("index.html"),
            "style.css": _load_web_asset("style.css"),
            "app.js": _load_web_asset("app.js"),
            "favicon.svg": _load_web_asset("favicon.svg"),
        }

    def authorize(
        self,
        token_segment: str,
        client_ip: str,
        *,
        user_agent: str = "",
    ) -> bool:
        """Verify URL token in constant time and enforce optional first-IP lock."""
        if not token_segment or not secrets.compare_digest(token_segment, self.config.token):
            return False

        if not self.config.lock_ip:
            self.client_resolver.observe(client_ip, user_agent=user_agent)
            return True

        newly_locked = False
        with self._ip_lock:
            if self.authorized_ip is None:
                self.authorized_ip = client_ip
                newly_locked = True
            allowed = client_ip == self.authorized_ip

        if allowed:
            identity = self.client_resolver.observe(client_ip, user_agent=user_agent)
            if newly_locked:
                logger.info("Remote locked to device: %s", identity.format_log_tag())
                if self.on_client_locked is not None:
                    self.on_client_locked(identity.format_log_tag())
        return allowed

    def get_action(self, action_id: str) -> ActionConfig | None:
        return self._actions_by_id.get(action_id)

    def trigger_action(
        self,
        action: ActionConfig,
        *,
        client_ip: str = "unknown",
        user_agent: str = "",
    ) -> float:
        start = time.perf_counter()
        with self._input_lock:
            self.backend.press_keys(action.keys)
        elapsed_ms = (time.perf_counter() - start) * 1000.0

        identity = self.client_resolver.observe(
            client_ip,
            user_agent=user_agent,
            action_id=action.id,
        )
        slide_tag = ""
        if self.config.presentation_hud and self.presentation is not None:
            cur = self.presentation.apply_action(action.id)
            tot = self.presentation.total_slides
            slide_tag = f" [slide={cur}/{tot}]" if tot else f" [slide={cur}]"

        logger.info(
            "Action %r (%s) triggered by %s%s in %.1f ms",
            action.id,
            "+".join(action.keys),
            identity.format_log_tag(),
            slide_tag,
            elapsed_ms,
        )
        return elapsed_ms

    def jump_to_slide(
        self,
        target: int,
        *,
        client_ip: str = "unknown",
        user_agent: str = "",
    ) -> int:
        assert self.presentation is not None
        start = time.perf_counter()
        with self._input_lock:
            new_slide = self.presentation.jump_to_slide(target, self.backend)
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        identity = self.client_resolver.observe(
            client_ip,
            user_agent=user_agent,
            action_id=f"jump:{target}",
        )
        tot = self.presentation.total_slides
        slide_desc = f"{new_slide}/{tot}" if tot else str(new_slide)
        logger.info(
            "Jump to slide %s (%s) triggered by %s in %.1f ms",
            slide_desc,
            self.presentation.jump_mode,
            identity.format_log_tag(),
            elapsed_ms,
        )
        return new_slide

    def is_debug_allowed(self, client_ip: str) -> bool:
        return bool(self.config.allow_client_debug or is_loopback_host(client_ip))

    def move_mouse(self, dx: int, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        with self._input_lock:
            self.backend.move_mouse(dx, dy)
        self.client_resolver.observe(client_ip, user_agent=user_agent, action_id="mouse:move")

    def click_mouse(self, button: str, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        with self._input_lock:
            self.backend.click_mouse(button)
        identity = self.client_resolver.observe(client_ip, user_agent=user_agent, action_id=f"mouse:{button}")
        logger.info("Mouse click %r triggered by %s", button, identity.format_log_tag())

    def scroll_mouse(self, dy: int, *, client_ip: str = "unknown", user_agent: str = "") -> None:
        with self._input_lock:
            self.backend.scroll_mouse(dy)
        self.client_resolver.observe(client_ip, user_agent=user_agent, action_id="mouse:scroll")

    def get_presentation_snapshot(self, *, force_window_refresh: bool = False) -> dict[str, Any]:
        assert self.presentation is not None
        window = self.window_inspector.get_active_window(force_refresh=force_window_refresh)
        self.presentation.sync_from_window(window)
        return self.presentation.to_public_dict(
            window=window,
            preview_available=bool(self.preview_cache and self.preview_cache.enabled),
        )

    def get_debug_snapshot(self) -> dict[str, Any]:
        window = self.window_inspector.get_active_window()
        payload: dict[str, Any] = {
            "version": __version__,
            "platform": sys.platform,
            "profile": self.config.profile,
            "backend": self.backend.name,
            "lock_ip": self.config.lock_ip,
            "authorized_ip": self.authorized_ip,
            "uptime_s": round(max(0.0, time.time() - self.started_at), 1),
            "window_source": self.window_inspector.detect_source_name(),
            "window": window.to_public_dict(),
            "clients": self.client_resolver.snapshot_all(),
        }
        if self.config.presentation_hud and self.presentation is not None:
            payload["presentation"] = {
                "current_slide": self.presentation.current_slide,
                "total_slides": self.presentation.total_slides,
                "jump_mode": self.presentation.jump_mode,
                "deck": self.presentation.deck.source_path.name if self.presentation.deck else None,
                "thumbs_ready": self.presentation.deck.thumbs_ready if self.presentation.deck else False,
            }
        if self.hotspot_info:
            payload["hotspot"] = self.hotspot_info
        return payload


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
        user_agent = self.headers.get("User-Agent", "")
        if not self.server.state.authorize(segments[0], client_ip, user_agent=user_agent):
            logger.warning("Rejected unauthorized %s %s from %s", self.command, raw_path, client_ip)
            return None
        return segments[1:]

    def _read_json_body(self) -> dict[str, Any] | None:
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            return None
        if length <= 0 or length > MAX_JSON_BODY_BYTES:
            return {} if length == 0 else None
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
            if not raw_path.endswith("/"):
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
            self._send_json(
                HTTPStatus.OK,
                self.server.state.config.to_public_dict(client_ip=self.client_address[0]),
                send_body=send_body,
            )
            return

        if subpath == ["api", "health"]:
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "backend": self.server.state.backend.name},
                send_body=send_body,
            )
            return

        if subpath == ["api", "state"]:
            self._send_json(
                HTTPStatus.OK,
                self.server.state.get_presentation_snapshot(),
                send_body=send_body,
            )
            return

        if subpath == ["api", "preview"]:
            cache = self.server.state.preview_cache
            if cache is None or not cache.enabled:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Preview disabled"}, send_body=send_body)
                return
            window = self.server.state.window_inspector.get_active_window()
            frame = cache.get_preview(window)
            if frame is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Preview unavailable"}, send_body=send_body)
                return
            self._send_bytes(HTTPStatus.OK, frame.data, frame.content_type, send_body=send_body)
            return

        if subpath == ["api", "debug"]:
            if not self.server.state.is_debug_allowed(self.client_address[0]):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error": "Debug info is restricted to the host machine."},
                    send_body=send_body,
                )
                return
            self._send_json(
                HTTPStatus.OK,
                self.server.state.get_debug_snapshot(),
                send_body=send_body,
            )
            return

        if len(subpath) == 4 and subpath[0] == "api" and subpath[1] == "slides" and subpath[3] == "thumb":
            try:
                slide_num = int(subpath[2])
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid slide number"}, send_body=send_body)
                return
            pres = self.server.state.presentation
            thumb = pres.deck.get_thumbnail_bytes(slide_num) if pres and pres.deck else None
            if thumb is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Thumbnail not available"}, send_body=send_body)
                return
            self._send_bytes(HTTPStatus.OK, thumb, "image/jpeg", send_body=send_body)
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

        client_ip = self.client_address[0]
        user_agent = self.headers.get("User-Agent", "")

        if subpath == ["api", "jump"]:
            body = self._read_json_body()
            if body is None or "slide" not in body:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Expected JSON {\"slide\": N}"})
                return
            raw_slide = body.get("slide")
            if isinstance(raw_slide, bool) or not isinstance(raw_slide, int):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'slide' must be an integer"})
                return
            try:
                if "jump_mode" in body and self.server.state.presentation is not None:
                    self.server.state.presentation.set_jump_mode(str(body["jump_mode"]))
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

            payload = self.server.state.get_presentation_snapshot()
            payload["ok"] = True
            payload["current_slide"] = new_slide
            self._send_json(HTTPStatus.OK, payload)
            return

        if subpath == ["api", "state"]:
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
                return
            pres = self.server.state.presentation
            assert pres is not None
            try:
                cur = body.get("current_slide")
                tot = body.get("total_slides")
                if cur is not None and (isinstance(cur, bool) or not isinstance(cur, int)):
                    raise DeckError("'current_slide' must be an integer.")
                if tot is not None and (isinstance(tot, bool) or not isinstance(tot, int)):
                    raise DeckError("'total_slides' must be an integer.")
                pres.update_bounds(current_slide=cur, total_slides=tot)
                if "jump_mode" in body:
                    pres.set_jump_mode(str(body["jump_mode"]))
            except DeckError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                return
            payload = self.server.state.get_presentation_snapshot()
            payload["ok"] = True
            self._send_json(HTTPStatus.OK, payload)
            return

        if subpath == ["api", "mouse", "move"]:
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
                return
            raw_dx, raw_dy = body.get("dx", 0), body.get("dy", 0)
            if isinstance(raw_dx, bool) or isinstance(raw_dy, bool) or not isinstance(raw_dx, int) or not isinstance(raw_dy, int):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'dx' and 'dy' must be integers"})
                return
            dx = max(-500, min(500, raw_dx))
            dy = max(-500, min(500, raw_dy))
            try:
                self.server.state.move_mouse(dx, dy, client_ip=client_ip, user_agent=user_agent)
            except BackendError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if subpath == ["api", "mouse", "click"]:
            body = self._read_json_body() or {}
            button = str(body.get("button", "left"))
            try:
                self.server.state.click_mouse(button, client_ip=client_ip, user_agent=user_agent)
            except BackendError as exc:
                status = HTTPStatus.BAD_REQUEST if "Unsupported mouse button" in str(exc) else HTTPStatus.INTERNAL_SERVER_ERROR
                self._send_json(status, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True, "button": button})
            return

        if subpath == ["api", "mouse", "scroll"]:
            body = self._read_json_body()
            if body is None:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON payload"})
                return
            raw_dy = body.get("dy", 0)
            if isinstance(raw_dy, bool) or not isinstance(raw_dy, int):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "'dy' must be an integer"})
                return
            dy = max(-20, min(20, raw_dy))
            try:
                self.server.state.scroll_mouse(dy, client_ip=client_ip, user_agent=user_agent)
            except BackendError as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})
                return
            self._send_json(HTTPStatus.OK, {"ok": True})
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
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        response_payload: dict[str, Any] = {"ok": True, "action": action_id}
        if self.server.state.config.presentation_hud and self.server.state.presentation is not None:
            response_payload["current_slide"] = self.server.state.presentation.current_slide
            response_payload["total_slides"] = self.server.state.presentation.total_slides
        self._send_json(HTTPStatus.OK, response_payload)

    def log_message(self, format: str, *args: object) -> None:
        logger.debug("%s - %s", self.address_string(), format % args)


def create_server(
    config: RemoteConfig,
    backend: InputBackend,
    *,
    on_client_locked: Callable[[str], None] | None = None,
    presentation: PresentationState | None = None,
    window_inspector: WindowInspector | None = None,
    preview_cache: PreviewCache | None = None,
) -> PhoneSliderHTTPServer:
    """Create a configured ``PhoneSliderHTTPServer`` instance."""
    state = ServerState(
        config=config,
        backend=backend,
        on_client_locked=on_client_locked,
        presentation=presentation,
        window_inspector=window_inspector or WindowInspector(),
        preview_cache=preview_cache,
    )
    return PhoneSliderHTTPServer((config.host, config.port), state)
