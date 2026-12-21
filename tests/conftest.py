"""Shared pytest fixtures and src-path wiring (stdlib unittest remains zero-dependency)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
import sys
import threading
from typing import Any

SRC_DIR = str(Path(__file__).resolve().parents[1] / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

try:
    import pytest
except ImportError:  # pragma: no cover - stdlib unittest runs without pytest
    pytest = None  # type: ignore[assignment]

if pytest is not None:
    from slider.backends.mock import MockBackend
    from slider.client_info import ClientResolver
    from slider.config import RemoteConfig
    from slider.server import SliderHTTPServer, create_server

    @pytest.fixture
    def ephemeral_server() -> Iterator[Callable[..., SliderHTTPServer]]:
        """Yield a factory creating ephemeral loopback SliderHTTPServers cleaned up on teardown."""
        started: list[tuple[SliderHTTPServer, threading.Thread]] = []

        def _make(**cfg_kwargs: Any) -> SliderHTTPServer:
            defaults: dict[str, Any] = {
                "host": "127.0.0.1",
                "port": 0,
                "token": "test-fixture-token",
                "lock_ip": False,
                "enable_preview": False,
            }
            defaults.update(cfg_kwargs)
            srv = create_server(
                RemoteConfig(**defaults),
                MockBackend(),
                client_resolver=ClientResolver(enable_dns=False),
            )
            thread = threading.Thread(
                target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
            )
            thread.start()
            started.append((srv, thread))
            return srv

        try:
            yield _make
        finally:
            for srv, thread in reversed(started):
                srv.shutdown()
                srv.server_close()
                srv.state.close()
                thread.join(timeout=2.0)
