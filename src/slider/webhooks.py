"""Signed outgoing webhook dispatcher and strict HMAC-SHA256 verification helpers."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import contextlib
from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import math
import queue
import threading
import time
from typing import Any
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import uuid

from . import __version__
from ._security import const_eq

logger = logging.getLogger(__name__)

WEBHOOK_EVENTS: tuple[str, ...] = (
    "on_slide_change",
    "on_qa_approved",
    "on_black_screen",
    "on_mode_change",
    "on_client_join",
    "on_client_leave",
    "on_rehearsal_overtime",
)
VALID_WEBHOOK_EVENTS: frozenset[str] = frozenset(WEBHOOK_EVENTS)
MAX_WEBHOOK_SUBSCRIPTIONS = 16
MAX_WEBHOOK_QUEUE = 128
WEBHOOK_TIMEOUT_S = 2.5
DEFAULT_HMAC_MAX_SKEW_S = 60.0


def validate_webhook_url(raw_url: str) -> str:
    """Validate and normalize an outgoing HTTP/HTTPS webhook target URL."""
    url = (raw_url or "").strip()
    if not url or len(url) > 512:
        raise ValueError("Webhook URL must be 1-512 characters.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise ValueError("Webhook URL must not contain control characters.")
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("Webhook URL must use http:// or https:// with a valid hostname.")
    return url


def normalize_webhook_events(raw_events: Sequence[str] | None) -> tuple[str, ...]:
    """Validate and normalize an optional event filter list (empty/None = all events)."""
    if not raw_events:
        return WEBHOOK_EVENTS
    seen: list[str] = []
    for item in raw_events:
        ev = str(item).strip()
        if ev == "*":
            return WEBHOOK_EVENTS
        if ev not in VALID_WEBHOOK_EVENTS:
            raise ValueError(f"Unknown webhook event {ev!r}; valid events: {', '.join(WEBHOOK_EVENTS)}.")
        if ev not in seen:
            seen.append(ev)
    return tuple(seen) if seen else WEBHOOK_EVENTS


def sign_payload(secret: str, timestamp: str, body: bytes) -> str:
    """Compute ``sha256=<hex>`` HMAC over ``<timestamp>.<body>`` for outgoing webhooks."""
    msg = f"{timestamp}.".encode() + body
    digest = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def sign_http_request(secret: str, timestamp: str, method: str, path: str, body: bytes = b"") -> str:
    """Compute ``sha256=<hex>`` HMAC over ``<timestamp>.<METHOD>.<path>.<body>``."""
    prefix = f"{timestamp}.{method.upper()}.{path}.".encode()
    digest = hmac.new(secret.encode("utf-8"), prefix + body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _parse_timestamp(raw_timestamp: str, *, max_skew_s: float, now: float) -> tuple[bool, str]:
    ts_text = (raw_timestamp or "").strip()
    if not ts_text:
        return False, "Missing X-Slider-Timestamp header."
    try:
        ts = float(ts_text)
    except ValueError:
        return False, "Invalid X-Slider-Timestamp header."
    if not math.isfinite(ts) or abs(now - ts) > max_skew_s:
        return False, "Request timestamp outside allowed replay window."
    return True, ""


def verify_webhook_signature(
    secret: str,
    timestamp: str,
    body: bytes,
    signature: str,
    *,
    max_skew_s: float = DEFAULT_HMAC_MAX_SKEW_S,
    now: float | None = None,
) -> bool:
    """Verify an outgoing webhook ``X-Slider-Signature`` header in constant time."""
    if not secret or not signature:
        return False
    cur = time.time() if now is None else float(now)
    ok_ts, _ = _parse_timestamp(timestamp, max_skew_s=max_skew_s, now=cur)
    if not ok_ts:
        return False
    expected = sign_payload(secret, timestamp.strip(), body)
    return const_eq(signature.strip(), expected)


def verify_http_signature(
    secret: str,
    timestamp: str,
    method: str,
    path: str,
    body: bytes,
    signature: str,
    *,
    max_skew_s: float = DEFAULT_HMAC_MAX_SKEW_S,
    now: float | None = None,
) -> tuple[bool, str]:
    """Strictly verify an incoming local REST HMAC-SHA256 request signature."""
    if not secret:
        return False, "Local API signing secret is not configured."
    cur = time.time() if now is None else float(now)
    ok_ts, ts_err = _parse_timestamp(timestamp, max_skew_s=max_skew_s, now=cur)
    if not ok_ts:
        return False, ts_err
    sig = (signature or "").strip()
    if not sig.startswith("sha256="):
        return False, "Missing or malformed X-Slider-Signature header (expected sha256=<hex>)."
    expected = sign_http_request(secret, timestamp.strip(), method, path, body)
    if not const_eq(sig, expected):
        return False, "HMAC signature verification failed."
    return True, ""


@dataclass(frozen=True, slots=True)
class WebhookSubscription:
    """Registered outgoing webhook endpoint subscription."""

    id: str
    url: str
    events: tuple[str, ...] = WEBHOOK_EVENTS
    enabled: bool = True
    label: str = ""
    created_at: float = 0.0

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "events": list(self.events),
            "enabled": self.enabled,
            "label": self.label,
            "created_at": round(self.created_at, 3),
        }


def _default_post_sender(url: str, headers: dict[str, str], body: bytes, timeout: float) -> int:
    req = Request(url, data=body, headers=headers, method="POST")
    with urlopen(req, timeout=timeout) as resp:
        return int(getattr(resp, "status", 200))


class WebhookDispatcher:
    """Non-blocking background HMAC-SHA256 webhook delivery engine."""

    def __init__(
        self,
        *,
        secret: str,
        initial_urls: Sequence[str] = (),
        timeout_s: float = WEBHOOK_TIMEOUT_S,
        sender: Callable[[str, dict[str, str], bytes, float], int] | None = None,
    ) -> None:
        self._secret = secret
        self._timeout_s = max(0.2, float(timeout_s))
        self._sender = sender or _default_post_sender
        self._lock = threading.Lock()
        self._subs: dict[str, WebhookSubscription] = {}
        self._queue: queue.Queue[tuple[str, str, bytes] | None] = queue.Queue(maxsize=MAX_WEBHOOK_QUEUE)
        self._worker: threading.Thread | None = None
        self._closed = False
        self._delivered = 0
        self._failed = 0
        self._dropped = 0
        self._last_error = ""
        for raw_url in initial_urls:
            self.add_subscription(raw_url, label="config")

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None or self._closed:
            return
        self._worker = threading.Thread(target=self._worker_loop, name="slider-webhooks", daemon=True)
        self._worker.start()

    def list_subscriptions(self) -> list[dict[str, Any]]:
        with self._lock:
            return [sub.to_public_dict() for sub in self._subs.values()]

    def subscription_count(self) -> int:
        with self._lock:
            return len(self._subs)

    def add_subscription(
        self,
        url: str,
        *,
        events: Sequence[str] | None = None,
        label: str = "",
        enabled: bool = True,
    ) -> WebhookSubscription:
        clean_url = validate_webhook_url(url)
        clean_events = normalize_webhook_events(events)
        clean_label = str(label or "").strip()[:48]
        with self._lock:
            if len(self._subs) >= MAX_WEBHOOK_SUBSCRIPTIONS:
                raise ValueError(f"Maximum of {MAX_WEBHOOK_SUBSCRIPTIONS} webhooks reached.")
            sub = WebhookSubscription(
                id=uuid.uuid4().hex[:10],
                url=clean_url,
                events=clean_events,
                enabled=bool(enabled),
                label=clean_label,
                created_at=time.time(),
            )
            self._subs[sub.id] = sub
            return sub

    def remove_subscription(self, sub_id: str) -> bool:
        with self._lock:
            return self._subs.pop(str(sub_id).strip(), None) is not None

    def emit(self, event: str, payload: dict[str, Any]) -> int:
        """Enqueue a signed event delivery to all matching enabled subscriptions."""
        if event not in VALID_WEBHOOK_EVENTS and event != "on_test":
            return 0
        with self._lock:
            if self._closed or not self._subs:
                return 0
            targets = [
                sub.url
                for sub in self._subs.values()
                if sub.enabled and (event == "on_test" or event in sub.events)
            ]
            if not targets:
                return 0
            self._ensure_worker_locked()

        envelope = {
            "event": event,
            "timestamp": round(time.time(), 3),
            "version": __version__,
            "data": payload,
        }
        body = json.dumps(envelope, separators=(",", ":"), sort_keys=True, default=str).encode("utf-8")
        queued = 0
        for url in targets:
            try:
                self._queue.put_nowait((event, url, body))
                queued += 1
            except queue.Full:
                with self._lock:
                    self._dropped += 1
        return queued

    def send_test_ping(self, *, sub_id: str | None = None) -> int:
        """Enqueue a signed ``on_test`` ping to one or all enabled subscriptions."""
        with self._lock:
            if self._closed:
                return 0
            if sub_id:
                sub = self._subs.get(sub_id.strip())
                targets = [sub.url] if (sub is not None and sub.enabled) else []
            else:
                targets = [sub.url for sub in self._subs.values() if sub.enabled]
            if not targets:
                return 0
            self._ensure_worker_locked()
        envelope = {
            "event": "on_test",
            "timestamp": round(time.time(), 3),
            "version": __version__,
            "data": {"message": "Slider webhook connectivity test"},
        }
        body = json.dumps(envelope, separators=(",", ":"), sort_keys=True).encode("utf-8")
        queued = 0
        for url in targets:
            try:
                self._queue.put_nowait(("on_test", url, body))
                queued += 1
            except queue.Full:
                with self._lock:
                    self._dropped += 1
        return queued

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "subscriptions": len(self._subs),
                "delivered": self._delivered,
                "failed": self._failed,
                "dropped": self._dropped,
                "last_error": self._last_error,
            }

    def _deliver_one(self, event: str, url: str, body: bytes) -> None:
        ts = str(int(time.time()))
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": f"Slider-Webhook/{__version__}",
            "X-Slider-Event": event,
            "X-Slider-Delivery": uuid.uuid4().hex,
            "X-Slider-Timestamp": ts,
            "X-Slider-Signature": sign_payload(self._secret, ts, body),
        }
        last_exc = ""
        for attempt in range(2):
            try:
                status = self._sender(url, headers, body, self._timeout_s)
                if 200 <= status < 300:
                    with self._lock:
                        self._delivered += 1
                    return
                last_exc = f"HTTP {status}"
            except (URLError, TimeoutError, OSError, ValueError) as exc:
                last_exc = str(exc)
            if attempt == 0 and not self._closed:
                time.sleep(0.15)
        with self._lock:
            self._failed += 1
            self._last_error = f"{event} -> {url}: {last_exc}"[:180]
        logger.debug("Webhook delivery failed (%s -> %s): %s", event, url, last_exc)

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                event, url, body = item
                self._deliver_one(event, url, body)
            finally:
                self._queue.task_done()

    def close(self) -> None:
        """Stop the background webhook delivery worker cleanly (idempotent)."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            worker = self._worker
        if worker is not None:
            with contextlib.suppress(queue.Full):
                self._queue.put_nowait(None)
            worker.join(timeout=1.5)
