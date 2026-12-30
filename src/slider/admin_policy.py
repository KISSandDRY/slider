"""Admin authentication, rate-limiting, session TTL, and role-transfer workflow."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from http import HTTPStatus
import logging
import secrets
import threading
import time
from typing import Any

from ._security import const_eq, extract_cookie_value
from .config import RemoteConfig
from .network import is_local_host_ip

logger = logging.getLogger(__name__)

ADMIN_SESSION_TTL_S = 12 * 3600.0
MAX_ADMIN_SESSIONS = 64
FAILURE_WINDOW_S = 30.0
MAX_ADMIN_FAILURES = 5
MAX_TOKEN_FAILURES = 20
MAX_FAILURE_IPS = 256


class TransferRateLimitError(PermissionError):
    """Raised when too many invalid admin transfer password guesses occur."""


class PendingAdminTransfer:
    """In-flight admin role transfer waiting for target client confirmation."""

    __slots__ = ("created_at", "expires_at", "from_ip", "target_ip", "transfer_id")

    def __init__(
        self,
        *,
        transfer_id: str,
        target_ip: str,
        from_ip: str,
        created_at: float,
        expires_at: float,
    ) -> None:
        self.transfer_id = transfer_id
        self.target_ip = target_ip
        self.from_ip = from_ip
        self.created_at = created_at
        self.expires_at = expires_at


def _prune_window_failures(
    store: dict[str, list[float]],
    client_ip: str,
    now: float,
    limit: int,
) -> bool:
    """Return True if *client_ip* is currently over *limit* within ``FAILURE_WINDOW_S``."""
    recent = [t for t in store.get(client_ip, []) if now - t < FAILURE_WINDOW_S]
    if recent:
        if isinstance(store, OrderedDict):
            store[client_ip] = recent
            store.move_to_end(client_ip)
        else:
            store.pop(client_ip, None)
            store[client_ip] = recent
    else:
        store.pop(client_ip, None)
    return len(recent) >= limit


def _record_window_failure(store: dict[str, list[float]], client_ip: str, now: float) -> None:
    recent = [t for t in store.get(client_ip, []) if now - t < FAILURE_WINDOW_S]
    recent.append(now)
    if client_ip not in store and len(store) >= MAX_FAILURE_IPS:
        if isinstance(store, OrderedDict):
            store.popitem(last=False)
        else:
            store.pop(next(iter(store)), None)
    if isinstance(store, OrderedDict):
        store[client_ip] = recent
        store.move_to_end(client_ip)
    else:
        store.pop(client_ip, None)
        store[client_ip] = recent


class AdminAuthPolicy:
    """Thread-safe coordinator for Admin auth cookies, brute-force throttles, and transfers."""

    def __init__(
        self,
        *,
        config: RemoteConfig,
        stop_event: threading.Event,
        notify_change: Callable[[], None],
    ) -> None:
        self._config = config
        self._stop_event = stop_event
        self._notify_change = notify_change
        self._admin_lock = threading.Lock()
        self._timer_lock = threading.Lock()
        self.admin_ip: str | None = None
        self._admin_sessions: OrderedDict[str, float] = OrderedDict()
        self._admin_session_ips: dict[str, str] = {}
        self._pending_transfer: PendingAdminTransfer | None = None
        self._transfer_timer: threading.Timer | None = None
        self._transfer_outcome: tuple[float, str, str] | None = None
        self._admin_failures: OrderedDict[str, list[float]] = OrderedDict()
        self._transfer_failures: OrderedDict[str, list[float]] = OrderedDict()
        self._token_failures: OrderedDict[str, list[float]] = OrderedDict()

    def get_admin_ip(self) -> str | None:
        with self._admin_lock:
            return self.admin_ip

    def is_token_rate_limited(self, client_ip: str) -> bool:
        now = time.monotonic()
        with self._admin_lock:
            return _prune_window_failures(self._token_failures, client_ip, now, MAX_TOKEN_FAILURES)

    def record_token_failure(self, client_ip: str) -> None:
        now = time.monotonic()
        with self._admin_lock:
            _record_window_failure(self._token_failures, client_ip, now)

    @staticmethod
    def extract_admin_cookie(cookie_header: str) -> str:
        return extract_cookie_value(cookie_header, "slider_admin", "ps_admin")

    def has_valid_admin_cookie(self, cookie_header: str) -> bool:
        tok = self.extract_admin_cookie(cookie_header)
        if not tok:
            return False
        now = time.monotonic()
        with self._admin_lock:
            expired = [k for k, exp in self._admin_sessions.items() if exp <= now]
            for k in expired:
                self._admin_sessions.pop(k, None)
            sessions = list(self._admin_sessions.keys())
        matched = False
        for session in sessions:
            if const_eq(tok, session):
                matched = True
        return matched

    def is_admin_request(self, client_ip: str, cookie_header: str = "") -> bool:
        if self._config.admin_mode == "password":
            return self.has_valid_admin_cookie(cookie_header)
        with self._admin_lock:
            current_admin = self.admin_ip
        return is_local_host_ip(client_ip) or (current_admin is not None and client_ip == current_admin)

    def attempt_admin_login(self, client_ip: str, password: str) -> tuple[bool, int, str]:
        """Verify preset admin password with rate limiting and return session token or error."""
        expected = self._config.admin_password
        if self._config.admin_mode != "password" or not expected:
            return False, int(HTTPStatus.BAD_REQUEST), "Password admin mode is not enabled."
        now = time.monotonic()
        with self._admin_lock:
            if _prune_window_failures(self._admin_failures, client_ip, now, MAX_ADMIN_FAILURES):
                return (
                    False,
                    int(HTTPStatus.TOO_MANY_REQUESTS),
                    "Too many failed attempts. Wait 30 seconds before retrying.",
                )

            if const_eq(password, expected):
                self._admin_failures.pop(client_ip, None)
                expired = [k for k, exp in self._admin_sessions.items() if exp <= now]
                for k in expired:
                    self._admin_sessions.pop(k, None)
                    self._admin_session_ips.pop(k, None)
                while len(self._admin_sessions) >= MAX_ADMIN_SESSIONS:
                    evicted, _ = self._admin_sessions.popitem(last=False)
                    self._admin_session_ips.pop(evicted, None)
                session_tok = secrets.token_urlsafe(32)
                self._admin_sessions[session_tok] = now + ADMIN_SESSION_TTL_S
                if client_ip:
                    self._admin_session_ips[session_tok] = client_ip
                ok = True
            else:
                _record_window_failure(self._admin_failures, client_ip, now)
                session_tok = ""
                ok = False

        if ok:
            logger.info("Admin console unlocked for %s", client_ip)
            return True, int(HTTPStatus.OK), session_tok
        logger.warning("Failed admin password attempt from %s", client_ip)
        return False, int(HTTPStatus.FORBIDDEN), "Invalid admin password."

    def get_active_admin_ips(self) -> set[str]:
        """Return IPs holding active password-mode Admin sessions (spared during token rotation)."""
        now = time.monotonic()
        with self._admin_lock:
            expired = [k for k, exp in self._admin_sessions.items() if exp <= now]
            for k in expired:
                self._admin_sessions.pop(k, None)
                self._admin_session_ips.pop(k, None)
            return {
                ip for tok, ip in self._admin_session_ips.items() if tok in self._admin_sessions and ip
            }

    def revoke_admin_session(self, cookie_header: str) -> None:
        tok = self.extract_admin_cookie(cookie_header)
        if not tok:
            return
        with self._admin_lock:
            for existing in list(self._admin_sessions):
                if const_eq(tok, existing):
                    self._admin_sessions.pop(existing, None)
                    self._admin_session_ips.pop(existing, None)

    def _cancel_transfer_timer_locked(self) -> None:
        with self._timer_lock:
            if self._transfer_timer is not None:
                self._transfer_timer.cancel()
                self._transfer_timer = None

    def _expire_pending_transfer_locked(self, now: float) -> bool:
        if self._pending_transfer is not None and now >= self._pending_transfer.expires_at:
            target = self._pending_transfer.target_ip
            self._pending_transfer = None
            self._transfer_outcome = (now, "expired", target)
            self._cancel_transfer_timer_locked()
            logger.info("Admin transfer request to %s timed out", target)
            return True
        return False

    def _on_transfer_timeout(self, transfer_id: str) -> None:
        if self._stop_event.is_set():
            return
        expired = False
        with self._admin_lock:
            if self._pending_transfer and self._pending_transfer.transfer_id == transfer_id:
                expired = self._expire_pending_transfer_locked(time.monotonic())
        if expired:
            self._notify_change()

    def get_pending_transfer_public(self, *, client_ip: str = "") -> dict[str, Any] | None:
        now = time.monotonic()
        res: dict[str, Any] | None = None
        with self._admin_lock:
            expired = self._expire_pending_transfer_locked(now)
            if self._pending_transfer is not None:
                pt = self._pending_transfer
                res = {
                    "id": pt.transfer_id,
                    "target_ip": pt.target_ip,
                    "from_ip": pt.from_ip,
                    "expires_in_s": max(1, round(pt.expires_at - now)),
                    "requires_password": bool(self._config.transfer_password),
                    "for_me": bool(client_ip and client_ip == pt.target_ip),
                }
        if expired:
            self._notify_change()
        return res

    def snapshot_stats(self) -> tuple[str | None, int, dict[str, str] | None]:
        now = time.monotonic()
        with self._admin_lock:
            current_admin_ip = self.admin_ip
            admin_sessions = sum(1 for exp in self._admin_sessions.values() if exp > now)
            self._expire_pending_transfer_locked(now)
            outcome = self._transfer_outcome
            recent_outcome = (
                {"status": outcome[1], "target_ip": outcome[2]}
                if outcome is not None and (now - outcome[0]) < 8.0
                else None
            )
        return current_admin_ip, admin_sessions, recent_outcome

    def cancel_transfer_for_ip(self, client_ip: str, *, reason: str = "left") -> bool:
        cancelled = False
        with self._admin_lock:
            if self._pending_transfer and self._pending_transfer.target_ip == client_ip:
                self._pending_transfer = None
                self._transfer_outcome = (time.monotonic(), reason, client_ip)
                self._cancel_transfer_timer_locked()
                cancelled = True
        if cancelled:
            logger.info("Cancelled pending admin transfer for %s (%s)", client_ip, reason)
        return cancelled

    def cancel_on_client_offline(self, client_ip: str) -> None:
        self.cancel_transfer_for_ip(client_ip, reason="left")

    def request_transfer(self, ip: str, *, from_ip: str) -> dict[str, Any]:
        now = time.monotonic()
        timeout_s = float(self._config.transfer_timeout)
        tid = secrets.token_urlsafe(8)
        with self._admin_lock:
            if self.admin_ip == ip:
                raise ValueError("Client is already the active Admin.")
            self._pending_transfer = PendingAdminTransfer(
                transfer_id=tid,
                target_ip=ip,
                from_ip=from_ip,
                created_at=now,
                expires_at=now + timeout_s,
            )
            self._transfer_outcome = None
        with self._timer_lock:
            if self._transfer_timer is not None:
                self._transfer_timer.cancel()
            timer = threading.Timer(timeout_s + 0.05, self._on_transfer_timeout, args=(tid,))
            timer.daemon = True
            self._transfer_timer = timer
            timer.start()

        logger.info(
            "Admin transfer requested for %s by %s (timeout=%ds)",
            ip,
            from_ip,
            self._config.transfer_timeout,
        )
        self._notify_change()
        pending = self.get_pending_transfer_public()
        return (
            pending
            if pending is not None
            else {
                "id": tid,
                "target_ip": ip,
                "from_ip": from_ip,
                "expires_in_s": max(1, round(timeout_s)),
                "requires_password": bool(self._config.transfer_password),
                "for_me": False,
            }
        )

    def cancel_transfer(self) -> None:
        now = time.monotonic()
        with self._admin_lock:
            if self._pending_transfer is None:
                return
            target = self._pending_transfer.target_ip
            self._pending_transfer = None
            self._transfer_outcome = (now, "cancelled", target)
            self._cancel_transfer_timer_locked()
        logger.info("Admin transfer request cancelled")
        self._notify_change()

    def respond_transfer(self, client_ip: str, *, accept: bool, password: str = "") -> bool:
        """Process transfer acceptance/decline and return True when accepted."""
        now = time.monotonic()
        with self._admin_lock:
            expired = self._expire_pending_transfer_locked(now)
            pt = self._pending_transfer
            if pt is None:
                msg = "Admin transfer request expired." if expired else "No pending admin transfer."
                raise ValueError(msg)
            if client_ip != pt.target_ip:
                raise PermissionError("This admin transfer request is for another device.")
            if not accept:
                self._pending_transfer = None
                self._transfer_outcome = (now, "declined", client_ip)
                self._cancel_transfer_timer_locked()
                return False

            expected = self._config.transfer_password
            if expected:
                if _prune_window_failures(self._transfer_failures, client_ip, now, MAX_ADMIN_FAILURES):
                    raise TransferRateLimitError(
                        "Too many wrong transfer password attempts. Wait 30 seconds before retrying."
                    )
                if not const_eq(password, expected):
                    _record_window_failure(self._transfer_failures, client_ip, now)
                    logger.warning("Wrong admin transfer password from %s", client_ip)
                    raise PermissionError("Incorrect transfer password.")
                self._transfer_failures.pop(client_ip, None)
            self._pending_transfer = None
            self._transfer_outcome = (now, "accepted", client_ip)
            self._cancel_transfer_timer_locked()
            return True

    def close(self) -> None:
        self._cancel_transfer_timer_locked()
