"""QR-with-PIN join gating, per-IP PIN backoff, token rotation with grace window, and short-lived QR invites."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
import re
import secrets
import threading
import time
from typing import Any

from ._security import const_eq, extract_cookie_value, sanitize_terminal_text

PIN_RE = re.compile(r"^[A-Za-z0-9]{4,8}$")
VALID_INVITE_ROLES = frozenset({"presenter", "moderator", "viewer"})
VALID_INVITE_VIEWS = frozenset({"presenter", "qa", "confidence", "captions"})

MAX_PIN_FAILURE_IPS = 256
MAX_PIN_COOKIES = 512
MAX_GRACE_TOKENS = 4
MAX_ACTIVE_INVITES = 64
MAX_GRACE_SECONDS = 600.0
MIN_INVITE_TTL_S = 15.0
MAX_INVITE_TTL_S = 86_400.0
MAX_INVITE_USES = 100

PIN_BACKOFF_SCHEDULE_S: tuple[float, ...] = (15.0, 30.0, 60.0, 120.0, 300.0)
PIN_FREE_ATTEMPTS = 2  # 3rd failure triggers 15s lockout


class PinRateLimitError(PermissionError):
    """Raised when a client IP is temporarily locked out due to repeated invalid PINs."""

    def __init__(self, message: str, *, retry_after_s: int) -> None:
        super().__init__(message)
        self.retry_after_s = max(1, int(retry_after_s))


class InviteTokenError(PermissionError):
    """Raised when a short-lived or single-use QR invite token is invalid, expired, or exhausted."""

    def __init__(self, message: str, *, expired: bool = False) -> None:
        super().__init__(message)
        self.expired = expired


@dataclass(slots=True)
class ShortLivedInvite:
    """Single-use or short-lived QR invite token metadata."""

    id: str
    token: str
    role: str
    view: str
    label: str
    created_at_wall: float
    expires_at_mono: float
    expires_at_wall: float
    max_uses: int
    uses: int = 0
    bypass_pin: bool = True
    revoked: bool = False

    def to_public_dict(self, *, now_mono: float, include_token: bool = False) -> dict[str, Any]:
        remaining_s = max(0, int(self.expires_at_mono - now_mono))
        exhausted = self.uses >= self.max_uses
        active = not self.revoked and not exhausted and remaining_s > 0
        data: dict[str, Any] = {
            "id": self.id,
            "role": self.role,
            "view": self.view,
            "label": self.label,
            "max_uses": self.max_uses,
            "uses": self.uses,
            "remaining_uses": max(0, self.max_uses - self.uses),
            "remaining_s": remaining_s,
            "bypass_pin": self.bypass_pin,
            "active": active,
            "revoked": self.revoked,
            "created_at": round(self.created_at_wall, 1),
            "expires_at": round(self.expires_at_wall, 1),
        }
        if include_token:
            data["token"] = self.token
        return data


def generate_join_pin(digits: int = 6) -> str:
    """Generate a cryptographically random numeric join PIN (default 6 digits)."""
    width = max(4, min(8, int(digits)))
    return f"{secrets.randbelow(10**width):0{width}d}"


def validate_join_pin(raw: str) -> str:
    """Validate and strip a 4-8 character alphanumeric join PIN."""
    cleaned = raw.strip()
    if not PIN_RE.fullmatch(cleaned):
        raise ValueError("Join PIN must be 4-8 letters or digits.")
    return cleaned


class JoinSecurityManager:
    """Thread-safe manager for Join PIN gating, exponential PIN backoff, token rotation, and invites."""

    def __init__(
        self,
        *,
        initial_token: str,
        initial_pin: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._wall_clock = wall_clock

        self._active_token: str = initial_token
        self._rotation_count: int = 0
        # List of (old_token, expires_at_mono)
        self._grace_tokens: list[tuple[str, float]] = []

        self._pin: str | None = validate_join_pin(initial_pin) if initial_pin else None
        self._verified_ips: OrderedDict[str, None] = OrderedDict()
        self._pin_cookies: OrderedDict[str, str] = OrderedDict()
        # ip -> (consecutive_failures, locked_until_mono)
        self._pin_failures: OrderedDict[str, tuple[int, float]] = OrderedDict()

        # invite_id -> ShortLivedInvite
        self._invites: OrderedDict[str, ShortLivedInvite] = OrderedDict()

    # ── Token Rotation & Validation ───────────────────────────────────────────

    @property
    def active_token(self) -> str:
        with self._lock:
            return self._active_token

    def _prune_grace_locked(self, now: float) -> None:
        self._grace_tokens = [(tok, exp) for tok, exp in self._grace_tokens if exp > now]

    def validate_url_token(self, candidate: str) -> tuple[str, int]:
        """Validate *candidate* in constant time; return ``('current'|'grace'|'invalid', grace_rem_s)``."""
        if not candidate:
            return ("invalid", 0)
        now = float(self._clock())
        with self._lock:
            self._prune_grace_locked(now)
            if const_eq(candidate, self._active_token):
                return ("current", 0)
            matched_rem = 0
            matched = False
            for old_tok, exp in self._grace_tokens:
                if const_eq(candidate, old_tok):
                    matched = True
                    matched_rem = max(1, int(exp - now + 0.99))
            if matched:
                return ("grace", matched_rem)
        return ("invalid", 0)

    def rotate_token(
        self,
        *,
        grace_seconds: float = 60.0,
        new_token: str | None = None,
        clear_grace: bool = False,
    ) -> tuple[str, str, float]:
        """Rotate the active session token, keeping the previous token valid for *grace_seconds*."""
        if isinstance(grace_seconds, bool) or not isinstance(grace_seconds, int | float):
            raise ValueError("grace_seconds must be a number between 0 and 600.")
        grace = 0.0 if clear_grace else max(0.0, min(MAX_GRACE_SECONDS, float(grace_seconds)))
        fresh = (new_token or secrets.token_urlsafe(16)).strip()
        if not fresh or len(fresh) < 8:
            raise ValueError("New token must be at least 8 characters.")
        now = float(self._clock())
        with self._lock:
            if clear_grace:
                self._grace_tokens.clear()
            else:
                self._prune_grace_locked(now)
            old_tok = self._active_token
            if grace > 0.0 and old_tok and not const_eq(old_tok, fresh):
                self._grace_tokens.append((old_tok, now + grace))
                if len(self._grace_tokens) > MAX_GRACE_TOKENS:
                    self._grace_tokens = self._grace_tokens[-MAX_GRACE_TOKENS:]
            self._active_token = fresh
            self._rotation_count += 1
        return old_tok, fresh, grace

    def revoke_pin_for_ips(self, ips: list[str] | set[str]) -> None:
        """Revoke cached PIN verifications and PIN cookies bound to *ips*."""
        targets = {ip.strip() for ip in ips if ip and ip.strip()}
        if not targets:
            return
        with self._lock:
            for ip in targets:
                self._verified_ips.pop(ip, None)
            stale = [tok for tok, bound_ip in self._pin_cookies.items() if bound_ip in targets]
            for tok in stale:
                self._pin_cookies.pop(tok, None)

    def token_status(self) -> dict[str, Any]:
        now = float(self._clock())
        with self._lock:
            self._prune_grace_locked(now)
            max_rem = max((int(exp - now + 0.99) for _t, exp in self._grace_tokens), default=0)
            return {
                "rotation_count": self._rotation_count,
                "grace_active": bool(self._grace_tokens),
                "grace_remaining_s": max(0, max_rem),
            }

    # ── Join PIN Gating & Per-IP Exponential Backoff ──────────────────────────

    @property
    def pin_required(self) -> bool:
        with self._lock:
            return self._pin is not None

    @property
    def current_pin(self) -> str | None:
        with self._lock:
            return self._pin

    def set_pin(
        self,
        pin: str | None,
        *,
        exempt_ips: tuple[str, ...] | list[str] | set[str] = (),
    ) -> str | None:
        """Enable/change join PIN (validated) or disable with ``None``/empty string.

        Any IP in *exempt_ips* (such as the Admin who configured the PIN) remains verified
        so setting or rotating a PIN never kicks the active Admin.
        """
        next_pin = validate_join_pin(pin) if (pin and pin.strip()) else None
        exempt_clean = {ip.strip() for ip in exempt_ips if ip and ip.strip()}
        with self._lock:
            changed = next_pin != self._pin
            self._pin = next_pin
            if changed:
                self._verified_ips.clear()
                self._pin_cookies.clear()
                self._pin_failures.clear()
            if next_pin is not None:
                for ip in exempt_clean:
                    self._verified_ips[ip] = None
                    self._verified_ips.move_to_end(ip)
        return next_pin

    def grant_pin_for_ip(self, client_ip: str) -> str:
        """Mark *client_ip* as PIN-verified and return a fresh ``slider_pin`` cookie token."""
        ip = client_ip.strip() or "unknown"
        with self._lock:
            self._pin_failures.pop(ip, None)
            return self._issue_pin_cookie_locked(ip)

    def _issue_pin_cookie_locked(self, client_ip: str) -> str:
        tok = secrets.token_urlsafe(24)
        self._pin_cookies[tok] = client_ip
        self._pin_cookies.move_to_end(tok)
        while len(self._pin_cookies) > MAX_PIN_COOKIES:
            self._pin_cookies.popitem(last=False)
        self._verified_ips[client_ip] = None
        self._verified_ips.move_to_end(client_ip)
        while len(self._verified_ips) > MAX_PIN_COOKIES:
            self._verified_ips.popitem(last=False)
        return tok

    def is_pin_verified(
        self,
        client_ip: str,
        cookie_header: str = "",
        *,
        is_host: bool = False,
        is_ctl: bool = False,
    ) -> bool:
        """Return True when PIN is disabled, request is host/ctl, or client verified the PIN."""
        if is_host or is_ctl:
            return True
        incoming = extract_cookie_value(cookie_header, "slider_pin")
        with self._lock:
            if self._pin is None:
                return True
            if client_ip in self._verified_ips:
                return True
            if incoming:
                matched = False
                for tok in self._pin_cookies:
                    if const_eq(incoming, tok):
                        matched = True
                if matched:
                    self._verified_ips[client_ip] = None
                    self._verified_ips.move_to_end(client_ip)
                    return True
        return False

    def verify_pin(self, client_ip: str, candidate: str) -> tuple[bool, str, int]:
        """Verify *candidate* PIN with per-IP exponential backoff.

        Returns ``(ok, pin_cookie_or_msg, remaining_attempts_before_lockout)``.
        Raises ``PinRateLimitError`` when *client_ip* is currently locked out.
        """
        ip = client_ip.strip() or "unknown"
        now = float(self._clock())
        with self._lock:
            if self._pin is None:
                return True, self._issue_pin_cookie_locked(ip), 0
            fails, locked_until = self._pin_failures.get(ip, (0, 0.0))
            if locked_until > now:
                retry_after = max(1, int(locked_until - now + 0.99))
                raise PinRateLimitError(
                    f"Too many incorrect PIN attempts. Try again in {retry_after}s.",
                    retry_after_s=retry_after,
                )
            if candidate and const_eq(candidate.strip(), self._pin):
                self._pin_failures.pop(ip, None)
                return True, self._issue_pin_cookie_locked(ip), 0

            # Wrong PIN -> increment failure count and apply exponential backoff once threshold reached.
            fails += 1
            next_lock = 0.0
            if fails > PIN_FREE_ATTEMPTS:
                idx = min(len(PIN_BACKOFF_SCHEDULE_S) - 1, fails - PIN_FREE_ATTEMPTS - 1)
                backoff_s = PIN_BACKOFF_SCHEDULE_S[idx]
                next_lock = now + backoff_s
            self._pin_failures[ip] = (fails, next_lock)
            self._pin_failures.move_to_end(ip)
            while len(self._pin_failures) > MAX_PIN_FAILURE_IPS:
                self._pin_failures.popitem(last=False)
            if next_lock > now:
                retry_after = max(1, int(next_lock - now + 0.99))
                raise PinRateLimitError(
                    f"Incorrect PIN. Locked out for {retry_after}s.",
                    retry_after_s=retry_after,
                )
            rem_attempts = max(0, PIN_FREE_ATTEMPTS - fails + 1)
            return (
                False,
                f"Incorrect PIN ({rem_attempts} attempt(s) left before cooldown).",
                rem_attempts,
            )

    def pin_status(self) -> dict[str, Any]:
        now = float(self._clock())
        with self._lock:
            locked_ips = sum(1 for _f, until in self._pin_failures.values() if until > now)
            return {
                "enabled": self._pin is not None,
                "pin": self._pin or "",
                "verified_count": len(self._verified_ips),
                "locked_out_ips": locked_ips,
            }

    # ── Short-Lived / Single-Use QR Invite Tokens ─────────────────────────────

    def _prune_invites_locked(self, now: float) -> None:
        # Keep recently expired/used invites bounded; drop oldest beyond MAX_ACTIVE_INVITES.
        while len(self._invites) > MAX_ACTIVE_INVITES:
            stale_id = next(
                (
                    iid
                    for iid, inv in self._invites.items()
                    if inv.revoked or inv.uses >= inv.max_uses or inv.expires_at_mono <= now
                ),
                next(iter(self._invites)),
            )
            self._invites.pop(stale_id, None)

    def create_invite(
        self,
        *,
        ttl_seconds: float = 120.0,
        max_uses: int = 1,
        role: str = "presenter",
        view: str = "presenter",
        label: str = "",
        bypass_pin: bool = True,
    ) -> ShortLivedInvite:
        """Mint a short-lived or single-use QR invite token."""
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int | float):
            raise ValueError("ttl_seconds must be numeric.")
        ttl = float(ttl_seconds)
        if not (MIN_INVITE_TTL_S <= ttl <= MAX_INVITE_TTL_S):
            raise ValueError(
                f"ttl_seconds must be between {int(MIN_INVITE_TTL_S)} and {int(MAX_INVITE_TTL_S)}."
            )
        if (
            isinstance(max_uses, bool)
            or not isinstance(max_uses, int)
            or not (1 <= max_uses <= MAX_INVITE_USES)
        ):
            raise ValueError(f"max_uses must be an integer between 1 and {MAX_INVITE_USES}.")
        norm_role = role.strip().lower()
        if norm_role not in VALID_INVITE_ROLES:
            raise ValueError(f"Invalid invite role {role!r}; expected {sorted(VALID_INVITE_ROLES)}.")
        norm_view = view.strip().lower()
        if norm_view not in VALID_INVITE_VIEWS:
            raise ValueError(f"Invalid invite view {view!r}; expected {sorted(VALID_INVITE_VIEWS)}.")
        clean_label = " ".join(sanitize_terminal_text(label).split())[:48]

        now_mono = float(self._clock())
        now_wall = float(self._wall_clock())
        inv = ShortLivedInvite(
            id=secrets.token_hex(4),
            token=secrets.token_urlsafe(16),
            role=norm_role,
            view=norm_view,
            label=clean_label,
            created_at_wall=now_wall,
            expires_at_mono=now_mono + ttl,
            expires_at_wall=now_wall + ttl,
            max_uses=max_uses,
            bypass_pin=bool(bypass_pin),
        )
        with self._lock:
            self._invites[inv.id] = inv
            self._invites.move_to_end(inv.id)
            self._prune_invites_locked(now_mono)
        return inv

    def redeem_invite(self, candidate_token: str, client_ip: str) -> tuple[ShortLivedInvite, str]:
        """Redeem a short-lived/single-use invite token; return ``(invite, optional_pin_cookie)``."""
        cleaned = candidate_token.strip()
        if not cleaned:
            raise InviteTokenError("Missing invite token.")
        now = float(self._clock())
        with self._lock:
            matched: ShortLivedInvite | None = None
            for inv in self._invites.values():
                if const_eq(cleaned, inv.token):
                    matched = inv
            if matched is None:
                raise InviteTokenError("Invalid invite link.")
            if matched.revoked:
                raise InviteTokenError("This invite link has been revoked.", expired=True)
            if matched.expires_at_mono <= now:
                raise InviteTokenError("This invite link has expired.", expired=True)
            if matched.uses >= matched.max_uses:
                raise InviteTokenError("This invite link has already been used.", expired=True)
            matched.uses += 1
            pin_cookie = ""
            if matched.bypass_pin and self._pin is not None:
                pin_cookie = self._issue_pin_cookie_locked(client_ip)
            return matched, pin_cookie

    def revoke_invite(self, invite_id: str = "", *, revoke_all: bool = False) -> int:
        with self._lock:
            if revoke_all:
                count = 0
                for inv in self._invites.values():
                    if not inv.revoked:
                        inv.revoked = True
                        count += 1
                return count
            found = self._invites.get(invite_id.strip())
            if found is None:
                raise KeyError(f"Unknown invite id: {invite_id!r}")
            found.revoked = True
            return 1

    def list_invites(self) -> list[dict[str, Any]]:
        now = float(self._clock())
        with self._lock:
            self._prune_invites_locked(now)
            return [
                inv.to_public_dict(now_mono=now, include_token=False)
                for inv in reversed(list(self._invites.values()))
            ]
