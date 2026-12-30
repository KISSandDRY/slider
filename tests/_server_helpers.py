"""Shared fast loopback server test helpers and condition-wait utilities."""

from __future__ import annotations

from collections.abc import Callable
import http.client
from pathlib import Path
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from slider.backends.base import BackendError
from slider.backends.mock import MockBackend
from slider.client_info import ClientResolver
from slider.config import RemoteConfig
from slider.preview import PreviewCache
from slider.server import SliderHTTPServer, create_server
from slider.window_info import WindowInfo

FAST_POLL_INTERVAL = 0.01


def wait_until(
    predicate: Callable[[], object],
    *,
    timeout: float = 2.0,
    interval: float = 0.005,
) -> bool:
    """Wait until *predicate()* becomes truthy or *timeout* elapses."""
    deadline = time.monotonic() + timeout
    while True:
        if predicate():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def start_http_server(server: SliderHTTPServer) -> threading.Thread:
    """Start *server* in a daemon thread with a fast shutdown poll interval."""
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": FAST_POLL_INTERVAL},
        daemon=True,
    )
    thread.start()
    return thread


def stop_http_server(server: SliderHTTPServer, thread: threading.Thread) -> None:
    """Shut down *server*, release resources, and join *thread*."""
    server.state.close()
    server.shutdown()
    server.server_close()
    thread.join(timeout=2.0)


def http_request(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 3.0,
) -> tuple[int, dict[str, str], bytes]:
    """Perform a single loopback HTTP request and return ``(status, headers, body)``."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        resp_body = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, resp_body
    finally:
        conn.close()


class FailingBackend(MockBackend):
    def press_keys(self, keys: list[str]) -> None:  # type: ignore[override]
        raise BackendError("Simulated failure")


class ServerTestBase(unittest.TestCase):
    """Base test case running an ephemeral loopback SliderHTTPServer."""

    def setUp(self) -> None:
        self.token = "test-secret-token"
        self.backend = MockBackend()
        self.config = RemoteConfig(
            host="127.0.0.1",
            port=0,
            token=self.token,
            mode="presentation",
            lock_ip=True,
        )
        self.capture_calls = 0

        def _fake_capture(_win: WindowInfo) -> tuple[bytes, str]:
            self.capture_calls += 1
            return (b"JPGDATA", "image/jpeg")

        self.server = create_server(
            self.config,
            self.backend,
            client_resolver=ClientResolver(enable_dns=False),
            preview_cache=PreviewCache(enabled=True, capturer=_fake_capture),
        )
        self.server.state.window_inspector.get_active_window = lambda force_refresh=False: WindowInfo(
            title="Presenting: Demo.pptx — LibreOffice Impress",
            app_id="impress",
            icon_key="impress",
            is_fullscreen=True,
            source="test",
            window_role="audience_slideshow",
        )
        self.server.state.window_inspector._probe_presentation_uncached = lambda _mon: None
        self.port = self.server.server_address[1]
        self.thread = start_http_server(self.server)

    def tearDown(self) -> None:
        stop_http_server(self.server, self.thread)

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        return http_request(self.port, method, path, body=body, headers=headers)
